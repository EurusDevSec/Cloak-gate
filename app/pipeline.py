"""RequestPipeline implementation for Cloak Gate.

This module coordinates all processing stages: Request Collapser, Semantic Cache,
RAG, Context Worker, Prompt Compressor, Router, and Streaming Handler.
"""

from __future__ import annotations

import asyncio
import logging
import time
import os
import json
from datetime import datetime, timezone, timedelta
from typing import Any, AsyncIterator, Callable, Awaitable

from app.models.core import Tenant, Config, FallbackEntry, Message, ProviderKeyState
from app.components.config_loader import SecretManager
from app.components.router import Router, AllProvidersFailedError, NoKeysAvailableError
from app.components.request_collapser import RequestCollapser
from app.components.semantic_cache import SemanticCache
from app.components.rag_plugin import RAGPlugin
from app.components.context_worker import ContextWorker, estimate_tokens
from app.components.prompt_compressor import PromptCompressor
from app.components.streaming_handler import StreamingHandler
from app.components.observability_service import ObservabilityService
from app.components.alerting_service import AlertingService, ErrorWindow
from app.components.error_mapper import ErrorMapper

logger = logging.getLogger("cloak_gate.pipeline")


class CloakGatePipeline:
    """Integrated pipeline matching the design specification."""

    def __init__(
        self,
        config: Config,
        router: Router,
        request_collapser: RequestCollapser,
        semantic_cache: SemanticCache,
        rag_plugin: RAGPlugin,
        context_worker: ContextWorker,
        prompt_compressor: PromptCompressor,
        streaming_handler: StreamingHandler,
        observability: ObservabilityService,
        alerting: AlertingService,
        error_mapper: ErrorMapper,
        secret_manager: SecretManager,
        qdrant_client: Any = None,
    ) -> None:
        self._config = config
        self._router = router
        self._request_collapser = request_collapser
        self._semantic_cache = semantic_cache
        self._rag_plugin = rag_plugin
        self._context_worker = context_worker
        self._prompt_compressor = prompt_compressor
        self._streaming_handler = streaming_handler
        self._observability = observability
        self._alerting = alerting
        self._error_mapper = error_mapper
        self._secret_manager = secret_manager
        self._qdrant_client = qdrant_client

        # Track history for alerting per provider: dict[provider_name, list[(timestamp, success_flag)]]
        self._provider_history: dict[str, list[tuple[datetime, bool]]] = {}

    def _update_provider_error_window(self, provider_name: str, success: bool) -> None:
        """Update the error window for a provider and trigger alert evaluation (R12)."""
        now = datetime.now(timezone.utc)
        history = self._provider_history.setdefault(provider_name, [])
        history.append((now, success))

        # Keep history window to 5 minutes (300 seconds)
        cutoff = now - timedelta(seconds=300)
        history[:] = [h for h in history if h[0] >= cutoff]

        total_requests = len(history)
        error_count = sum(1 for h in history if not h[1])

        # Create window and evaluate (R12.1, R12.5)
        window = ErrorWindow(
            total_requests=total_requests,
            error_count=error_count,
            window_seconds=300
        )
        decision = self._alerting.evaluate(provider_name, window, now)
        if decision.should_alert and decision.alert is not None:
            # Fire alert asynchronously (R12.2–12.4)
            asyncio.create_task(self._alerting.send(decision.alert))

    async def _make_provider_call(
        self,
        body: dict,
        state: ProviderKeyState,
        resolved_model: str,
        final_messages: list[Message]
    ) -> Any:
        """Call the actual LLM provider using LiteLLM."""
        api_key = self._secret_manager.get(state.key_id)
        provider_cfg = next((p for p in self._config.providers if p.name == state.provider), None)
        api_base = provider_cfg.base_url if provider_cfg else None

        if "/" in resolved_model:
            litellm_model = resolved_model
        else:
            litellm_model = f"{state.provider}/{resolved_model}"

        extra_kwargs = {k: v for k, v in body.items() if k not in ("model", "stream", "messages")}

        start_time = time.perf_counter()
        success = False
        try:
            import litellm

            stream = bool(body.get("stream", False))
            response = await litellm.acompletion(
                model=litellm_model,
                messages=[{"role": m.role, "content": m.content} for m in final_messages],
                api_key=api_key,
                api_base=api_base,
                stream=stream,
                **extra_kwargs
            )

            # For non-streaming requests, record details immediately
            if not stream:
                latency_ms = (time.perf_counter() - start_time) * 1000.0
                self._observability.observe_latency(state.provider, latency_ms)

                headers = getattr(response, "_response_headers", None)
                if headers:
                    self._router.on_response_headers(state.key_id, headers)
            
            success = True
            return response
        except Exception as exc:
            # Check if rate limited
            status_code = getattr(exc, "status_code", None)
            if status_code == 429 or "RateLimitError" in type(exc).__name__:
                self._observability.inc_provider_429(state.provider)

            raise exc
        finally:
            self._update_provider_error_window(state.provider, success)

    def _extract_prompt_from_messages(self, messages: list[Message]) -> str:
        """Format message list as a single prompt string for Semantic Cache."""
        return "\n".join(f"{msg.role}: {msg.content}" for msg in messages)

    async def chat_completion(
        self, body: dict, tenant: Tenant, request_id: str
    ) -> dict:
        """Handle synchronous Chat Completion request through the pipeline."""
        model = body["model"]
        
        # 1. Parse client messages to Message objects
        client_messages = body.get("messages", [])
        history_messages = [
            Message(
                role=msg["role"],
                content=msg["content"],
                token_count=estimate_tokens(msg["content"])
            )
            for msg in client_messages[:-1]
        ]
        new_query = Message(
            role=client_messages[-1]["role"],
            content=client_messages[-1]["content"],
            token_count=estimate_tokens(client_messages[-1]["content"])
        )

        # 2. Check Collapser (R5)
        if self._request_collapser.is_collapsible(body):
            hash_key = self._request_collapser.compute_hash(tenant.tenant_id, model, body)
            
            async def coro_factory() -> Any:
                return await self._process_chat_completion(
                    body, tenant, model, history_messages, new_query
                )
            
            return await self._request_collapser.collapse_or_forward(hash_key, coro_factory)
        
        return await self._process_chat_completion(
            body, tenant, model, history_messages, new_query
        )

    async def _process_chat_completion(
        self,
        body: dict,
        tenant: Tenant,
        model: str,
        history_messages: list[Message],
        new_query: Message
    ) -> dict:
        """Core Chat Completion logic (Cache -> RAG -> Context -> Compressor -> Router)."""
        # 1. Semantic Cache (R7)
        prompt_for_cache = self._extract_prompt_from_messages(history_messages + [new_query])
        if self._semantic_cache.is_cacheable(body):
            cache_res = await self._semantic_cache.lookup(
                tenant.tenant_id, prompt_for_cache, now=datetime.now(timezone.utc)
            )
            if cache_res.hit and cache_res.response:
                # Record saved tokens (R11.5)
                usage = cache_res.response.get("usage", {})
                saved_tokens = usage.get("total_tokens", 0)
                if saved_tokens > 0:
                    self._observability.add_tokens_saved("cache hit", saved_tokens)
                return cache_res.response

        # 2. RAG Plugin Retrieval (R10)
        # Check if tenant collection exists in Qdrant (R10.2)
        collection_name = f"tenant_{tenant.tenant_id}"
        qdrant_accessible = False
        if self._qdrant_client is not None:
            try:
                qdrant_accessible = self._qdrant_client.collection_exists(collection_name)
            except Exception:
                # If Qdrant is down, set to True to let retrieve fail and raise 503
                qdrant_accessible = True

        chunks = []
        if qdrant_accessible:
            rag_res = await self._rag_plugin.retrieve(tenant.tenant_id, new_query.content)
            if not rag_res.success:
                raise NoKeysAvailableError(f"RAG retrieval failed: {rag_res.error}")
            chunks = rag_res.chunks

        # 3. Context Worker (R9)
        session_id = body.get("session_id") or f"session_{tenant.tenant_id}"
        history_tokens = sum(m.token_count for m in history_messages)
        threshold = self._config.context_token_threshold
        k = self._config.context_k_recent

        if self._context_worker.needs_summarization(history_tokens, threshold):
            old_messages, k_recent = self._context_worker.split_history(history_messages, k)
            
            # Retrieve cached summary or trigger async enqueue
            cached_summary = self._context_worker.get_cached_summary(session_id)
            if cached_summary is None:
                # Run async summarization (R9.2)
                asyncio.create_task(self._context_worker.enqueue_summary(session_id, old_messages))
            
            prompt_messages = self._context_worker.build_prompt(
                cached_summary, k_recent, new_query, threshold
            )
        else:
            prompt_messages = history_messages + [new_query]

        # Insert RAG chunks at the beginning of the prompt (R10.4)
        if chunks:
            context_text = "\n\n".join(chunk.text for chunk in chunks)
            rag_system_message = Message(
                role="system",
                content=f"Context information from retrieved documents:\n{context_text}",
                token_count=estimate_tokens(context_text)
            )
            prompt_messages.insert(0, rag_system_message)

        # 4. Prompt Compressor (R8)
        compress_enabled = bool(body.get("compress", False))
        deep_compress = bool(body.get("compress_deep", False))
        
        has_gpu = False
        if compress_enabled:
            try:
                import torch
                has_gpu = torch.cuda.is_available()
            except ImportError:
                pass

        final_messages = []
        for msg in prompt_messages:
            if compress_enabled and isinstance(msg.content, str):
                comp_res = self._prompt_compressor.compress(
                    msg.content,
                    deep=deep_compress,
                    has_gpu=has_gpu,
                    timeout_s=self._config.summary_timeout_s # Or default 5s
                )
                final_messages.append(
                    Message(
                        role=msg.role,
                        content=comp_res.prompt,
                        token_count=comp_res.compressed_tokens
                    )
                )
            else:
                final_messages.append(msg)

        # 5. Stateful Router Fallback Execution (R3, R4)
        model_route = self._config.model_routes.get(model)
        fallback_chain = model_route.fallback_chain if model_route else None

        async def _call_func(state: ProviderKeyState, resolved_model: str) -> Any:
            return await self._make_provider_call(body, state, resolved_model, final_messages)

        try:
            response = await self._router.execute_with_fallback(
                requested_model=model,
                fallback_chain=fallback_chain,
                api_call_func=_call_func,
                max_fallback_retries=self._config.max_fallback_retries,
            )
        except (NoKeysAvailableError, AllProvidersFailedError) as exc:
            # Map exception to HTTP 502/503 OpenAI error format
            http_status = 502 if isinstance(exc, AllProvidersFailedError) else 503
            status, payload = self._error_mapper.to_openai_error(
                message=str(exc),
                error_type="api_error",
                http_status=http_status,
                code="service_error",
            )
            raise exc

        # Cast Response to dict
        response_dict = response
        if not isinstance(response_dict, dict):
            # Parse litellm Response to dict
            try:
                response_dict = response.json()
                if isinstance(response_dict, str):
                    response_dict = json.loads(response_dict)
            except Exception:
                # Fallback mapping
                response_dict = dict(response)

        # 6. Store response in Semantic Cache if cacheable (R7.4)
        if self._semantic_cache.is_cacheable(body):
            asyncio.create_task(
                self._semantic_cache.store(
                    tenant.tenant_id,
                    prompt_for_cache,
                    response_dict,
                    ttl_s=self._config.cache_ttl_s
                )
            )

        return response_dict

    async def chat_completion_stream(
        self, body: dict, tenant: Tenant, request_id: str
    ) -> AsyncIterator[str]:
        """Handle streaming Chat Completion request through the pipeline."""
        model = body["model"]
        
        # Parse client messages to Message objects
        client_messages = body.get("messages", [])
        history_messages = [
            Message(
                role=msg["role"],
                content=msg["content"],
                token_count=estimate_tokens(msg["content"])
            )
            for msg in client_messages[:-1]
        ]
        new_query = Message(
            role=client_messages[-1]["role"],
            content=client_messages[-1]["content"],
            token_count=estimate_tokens(client_messages[-1]["content"])
        )

        # RAG Plugin Retrieval (R10)
        collection_name = f"tenant_{tenant.tenant_id}"
        qdrant_accessible = False
        if self._qdrant_client is not None:
            try:
                qdrant_accessible = self._qdrant_client.collection_exists(collection_name)
            except Exception:
                qdrant_accessible = True

        chunks = []
        if qdrant_accessible:
            rag_res = await self._rag_plugin.retrieve(tenant.tenant_id, new_query.content)
            if not rag_res.success:
                status, payload = self._error_mapper.to_openai_error(
                    message=f"RAG retrieval failed: {rag_res.error}",
                    error_type="api_error",
                    http_status=503,
                    request_id=request_id
                )
                yield f"data: {json.dumps(payload)}\n\n"
                return
            chunks = rag_res.chunks

        # Context Worker (R9)
        session_id = body.get("session_id") or f"session_{tenant.tenant_id}"
        history_tokens = sum(m.token_count for m in history_messages)
        threshold = self._config.context_token_threshold
        k = self._config.context_k_recent

        if self._context_worker.needs_summarization(history_tokens, threshold):
            old_messages, k_recent = self._context_worker.split_history(history_messages, k)
            cached_summary = self._context_worker.get_cached_summary(session_id)
            if cached_summary is None:
                asyncio.create_task(self._context_worker.enqueue_summary(session_id, old_messages))
            
            prompt_messages = self._context_worker.build_prompt(
                cached_summary, k_recent, new_query, threshold
            )
        else:
            prompt_messages = history_messages + [new_query]

        # Insert RAG chunks
        if chunks:
            context_text = "\n\n".join(chunk.text for chunk in chunks)
            rag_system_message = Message(
                role="system",
                content=f"Context information from retrieved documents:\n{context_text}",
                token_count=estimate_tokens(context_text)
            )
            prompt_messages.insert(0, rag_system_message)

        # Prompt Compressor (R8)
        compress_enabled = bool(body.get("compress", False))
        deep_compress = bool(body.get("compress_deep", False))
        
        has_gpu = False
        if compress_enabled:
            try:
                import torch
                has_gpu = torch.cuda.is_available()
            except ImportError:
                pass

        final_messages = []
        for msg in prompt_messages:
            if compress_enabled and isinstance(msg.content, str):
                comp_res = self._prompt_compressor.compress(
                    msg.content,
                    deep=deep_compress,
                    has_gpu=has_gpu,
                    timeout_s=self._config.summary_timeout_s
                )
                final_messages.append(
                    Message(
                        role=msg.role,
                        content=comp_res.prompt,
                        token_count=comp_res.compressed_tokens
                    )
                )
            else:
                final_messages.append(msg)

        # Stateful Router Fallback Execution
        model_route = self._config.model_routes.get(model)
        fallback_chain = model_route.fallback_chain if model_route else None

        async def _call_func(state: ProviderKeyState, resolved_model: str) -> Any:
            return await self._make_provider_call(body, state, resolved_model, final_messages)

        try:
            stream_res = await self._router.execute_with_fallback(
                requested_model=model,
                fallback_chain=fallback_chain,
                api_call_func=_call_func,
                max_fallback_retries=self._config.max_fallback_retries,
            )
        except Exception as exc:
            # Format error as SSE chunk and close
            status, payload = self._error_mapper.to_openai_error(
                message=str(exc),
                error_type="api_error",
                http_status=getattr(exc, "status_code", 502),
                request_id=request_id
            )
            yield f"data: {json.dumps(payload)}\n\n"
            return

        # Pass generator to StreamingHandler
        async for sse_event in self._streaming_handler.stream(
            stream_res,
            request_id=request_id
        ):
            yield sse_event

    async def embeddings(self, body: dict, tenant: Tenant, request_id: str) -> dict:
        """Handle synchronous Embeddings request through the pipeline."""
        model = body["model"]

        # Run through Collapser (R5)
        # Note: Embedding is completely deterministic, so is_collapsible is always True
        hash_key = self._request_collapser.compute_hash(tenant.tenant_id, model, body)
        
        async def coro_factory() -> Any:
            return await self._process_embeddings(body, tenant, model)
        
        return await self._request_collapser.collapse_or_forward(hash_key, coro_factory)

    async def _process_embeddings(self, body: dict, tenant: Tenant, model: str) -> dict:
        """Core Embeddings call execution."""
        model_route = self._config.model_routes.get(model)
        fallback_chain = model_route.fallback_chain if model_route else None

        async def _call_func(state: ProviderKeyState, resolved_model: str) -> Any:
            api_key = self._secret_manager.get(state.key_id)
            provider_cfg = next((p for p in self._config.providers if p.name == state.provider), None)
            api_base = provider_cfg.base_url if provider_cfg else None

            if "/" in resolved_model:
                litellm_model = resolved_model
            else:
                litellm_model = f"{state.provider}/{resolved_model}"

            extra_kwargs = {k: v for k, v in body.items() if k not in ("model", "input")}

            start_time = time.perf_counter()
            success = False
            try:
                import litellm
                response = await litellm.aembedding(
                    model=litellm_model,
                    input=body["input"],
                    api_key=api_key,
                    api_base=api_base,
                    **extra_kwargs
                )

                latency_ms = (time.perf_counter() - start_time) * 1000.0
                self._observability.observe_latency(state.provider, latency_ms)

                headers = getattr(response, "_response_headers", None)
                if headers:
                    self._router.on_response_headers(state.key_id, headers)

                success = True
                return response
            except Exception as exc:
                status_code = getattr(exc, "status_code", None)
                if status_code == 429 or "RateLimitError" in type(exc).__name__:
                    self._observability.inc_provider_429(state.provider)
                raise exc
            finally:
                self._update_provider_error_window(state.provider, success)

        try:
            response = await self._router.execute_with_fallback(
                requested_model=model,
                fallback_chain=fallback_chain,
                api_call_func=_call_func,
                max_fallback_retries=self._config.max_fallback_retries,
            )
        except (NoKeysAvailableError, AllProvidersFailedError) as exc:
            http_status = 502 if isinstance(exc, AllProvidersFailedError) else 503
            status, payload = self._error_mapper.to_openai_error(
                message=str(exc),
                error_type="api_error",
                http_status=http_status,
                code="service_error",
            )
            raise exc

        response_dict = response
        if not isinstance(response_dict, dict):
            try:
                response_dict = response.json()
                if isinstance(response_dict, str):
                    response_dict = json.loads(response_dict)
            except Exception:
                response_dict = dict(response)

        return response_dict
