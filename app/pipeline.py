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
from app.console.models import RequestOverrides, TraceSummary
from app.console.trace import TraceRecorder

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
        trace_recorder: TraceRecorder | None = None,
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
        # Optional Trace_Recorder (Console). Khi None, pipeline chạy y như cũ,
        # không phát sinh bất kỳ hành vi ghi trace nào (R15.5).
        self._trace_recorder = trace_recorder

        # Track history for alerting per provider: dict[provider_name, list[(timestamp, success_flag)]]
        self._provider_history: dict[str, list[tuple[datetime, bool]]] = {}

    # ------------------------------------------------------------------
    # Trace hooks (Console) — luôn fail-safe, không bao giờ gián đoạn request
    # ------------------------------------------------------------------

    @staticmethod
    def _infer_trace_mode(overrides: RequestOverrides | None) -> str:
        """Suy ra chế độ trace từ overrides: baseline khi tắt toàn bộ tối ưu."""
        if overrides is not None and overrides == RequestOverrides.baseline():
            return "baseline"
        return "optimized"

    def _trace_start(
        self,
        request_id: str | None,
        tenant_id: str,
        mode: str | None,
        overrides: RequestOverrides | None,
    ):
        """Khởi tạo TraceBuilder nếu Trace_Recorder được bật; ngược lại trả None."""
        if self._trace_recorder is None or not request_id:
            return None
        try:
            resolved_mode = mode or self._infer_trace_mode(overrides)
            return self._trace_recorder.start(request_id, tenant_id, resolved_mode)
        except Exception:  # noqa: BLE001 - trace không bao giờ gián đoạn request
            logger.debug("Trace_Recorder.start thất bại, bỏ qua tracing", exc_info=True)
            return None

    def _trace_stage(
        self,
        builder,
        stage: str,
        status: str,
        reason: str | None = None,
        metrics: dict | None = None,
    ) -> None:
        """Ghi một stage vào builder (fail-safe)."""
        if builder is None or self._trace_recorder is None:
            return
        try:
            self._trace_recorder.record_stage(
                builder, stage, status, reason=reason, metrics=metrics
            )
        except Exception:  # noqa: BLE001
            logger.debug("Trace record_stage thất bại, bỏ qua", exc_info=True)

    def _trace_cache(
        self, builder, similarity: float, threshold: float, tokens_saved: int
    ) -> None:
        """Ghi stage Semantic_Cache áp quy tắc hit theo ngưỡng (fail-safe)."""
        if builder is None or self._trace_recorder is None:
            return
        try:
            self._trace_recorder.record_cache_stage(
                builder,
                similarity=similarity,
                threshold=threshold,
                tokens_saved=tokens_saved,
            )
        except Exception:  # noqa: BLE001
            logger.debug("Trace record_cache_stage thất bại, bỏ qua", exc_info=True)

    def _trace_finalize(self, builder, summary: TraceSummary) -> None:
        """Lên lịch finalize không chặn luồng chính (fail-safe, R2.6)."""
        if builder is None or self._trace_recorder is None:
            return
        try:
            asyncio.create_task(self._trace_recorder.finalize(builder, summary))
        except Exception:  # noqa: BLE001 - kể cả lỗi lên lịch cũng không được nổi bọt
            logger.debug("Lên lịch finalize trace thất bại, bỏ qua", exc_info=True)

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
        self,
        body: dict,
        tenant: Tenant,
        request_id: str,
        overrides: RequestOverrides | None = None,
        mode: str | None = None,
    ) -> dict:
        """Handle synchronous Chat Completion request through the pipeline.

        When ``overrides`` is None the behavior is identical to the default
        optimized pipeline (R15.5). A request-scoped ``RequestOverrides`` may
        disable individual optimization stages (R4) without mutating the global
        ``Config``. When a ``Trace_Recorder`` is configured, an optional ``mode``
        (``"baseline"``/``"optimized"``) labels the Decision_Trace; if omitted it
        is inferred from ``overrides``.
        """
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

        # 2. Check Collapser (R5). Baseline/override may disable the collapser,
        # in which case we call the core processing directly (R4.1).
        disable_collapser = overrides is not None and overrides.disable_collapser
        if not disable_collapser and self._request_collapser.is_collapsible(body):
            hash_key = self._request_collapser.compute_hash(tenant.tenant_id, model, body)
            
            async def coro_factory() -> Any:
                return await self._process_chat_completion(
                    body, tenant, model, history_messages, new_query,
                    overrides, request_id, mode,
                )
            
            return await self._request_collapser.collapse_or_forward(hash_key, coro_factory)
        
        return await self._process_chat_completion(
            body, tenant, model, history_messages, new_query,
            overrides, request_id, mode,
        )

    async def _process_chat_completion(
        self,
        body: dict,
        tenant: Tenant,
        model: str,
        history_messages: list[Message],
        new_query: Message,
        overrides: RequestOverrides | None = None,
        request_id: str | None = None,
        mode: str | None = None,
    ) -> dict:
        """Core Chat Completion logic (Cache -> RAG -> Context -> Compressor -> Router).

        Each optimization stage is gated on the corresponding ``overrides`` flag.
        When ``overrides`` is None behavior is identical to the default optimized
        pipeline (R15.5).

        When a ``Trace_Recorder`` is configured, a Decision_Trace is assembled
        from REAL per-stage metrics and finalized without blocking the main flow
        (R1). When it is not configured, ``builder`` stays ``None`` and no trace
        behavior runs at all (R15.5).
        """
        # -- Trace bootstrap (no-op khi Trace_Recorder không bật) --------------
        builder = self._trace_start(request_id, tenant.tenant_id, mode, overrides)
        trace_start_perf = time.perf_counter()

        # -- Trace stage: Request_Collapser (quyết định đã lấy ở chat_completion) --
        if builder is not None:
            if overrides is not None and overrides.disable_collapser:
                self._trace_stage(
                    builder, "request_collapser", "skipped", reason="baseline mode"
                )
            elif self._request_collapser.is_collapsible(body):
                self._trace_stage(builder, "request_collapser", "applied")
            else:
                self._trace_stage(
                    builder,
                    "request_collapser",
                    "skipped",
                    reason="non-deterministic or streaming request",
                )

        # 1. Semantic Cache (R7). Baseline/override skips lookup entirely and does
        # NOT consult the cache (R4.1, R4.2).
        prompt_for_cache = self._extract_prompt_from_messages(history_messages + [new_query])
        disable_cache = overrides is not None and overrides.disable_cache
        cacheable = self._semantic_cache.is_cacheable(body)
        if not disable_cache and cacheable:
            cache_res = await self._semantic_cache.lookup(
                tenant.tenant_id, prompt_for_cache, now=datetime.now(timezone.utc)
            )
            if cache_res.hit and cache_res.response:
                # Record saved tokens (R11.5)
                usage = cache_res.response.get("usage", {})
                saved_tokens = usage.get("total_tokens", 0)
                if saved_tokens > 0:
                    self._observability.add_tokens_saved("cache hit", saved_tokens)
                # Trace: Cache_Hit + finalize (request kết thúc ở đây, 0 provider call).
                if builder is not None:
                    self._trace_cache(
                        builder,
                        cache_res.similarity if cache_res.similarity is not None else 0.0,
                        self._config.cache_threshold,
                        saved_tokens or 0,
                    )
                    latency_ms = (time.perf_counter() - trace_start_perf) * 1000.0
                    self._trace_finalize(
                        builder,
                        TraceSummary(
                            provider_calls=0,
                            estimated_cost_usd=0.0,
                            latency_ms=latency_ms,
                        ),
                    )
                return cache_res.response
            # Cache_Miss: ghi similarity thật (dưới ngưỡng hoặc không có mục nào).
            if builder is not None:
                self._trace_cache(
                    builder,
                    cache_res.similarity if cache_res.similarity is not None else 0.0,
                    self._config.cache_threshold,
                    0,
                )
        elif builder is not None:
            if disable_cache:
                self._trace_stage(
                    builder, "semantic_cache", "skipped", reason="baseline mode"
                )
            else:
                skip_reason = (
                    "streaming response"
                    if body.get("stream") is True
                    else "non-deterministic request (temperature > 0)"
                )
                self._trace_stage(
                    builder, "semantic_cache", "skipped", reason=skip_reason
                )

        # 2. RAG Plugin Retrieval (R10)
        # Check if tenant collection exists in Qdrant (R10.2)
        collection_name = f"tenant_{tenant.tenant_id}"
        disable_rag = overrides is not None and overrides.disable_rag
        qdrant_accessible = False
        if self._qdrant_client is not None and not disable_rag:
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

        # Trace stage: RAG_Plugin
        if builder is not None:
            if disable_rag:
                self._trace_stage(
                    builder, "rag_plugin", "skipped", reason="baseline mode"
                )
            elif self._qdrant_client is None:
                self._trace_stage(
                    builder, "rag_plugin", "skipped", reason="no vector store configured"
                )
            elif not qdrant_accessible:
                self._trace_stage(
                    builder, "rag_plugin", "skipped", reason="no tenant collection"
                )
            else:
                self._trace_stage(
                    builder,
                    "rag_plugin",
                    "applied",
                    metrics={"chunks_retrieved": len(chunks)},
                )

        # 3. Context Worker (R9)
        session_id = body.get("session_id") or f"session_{tenant.tenant_id}"
        history_tokens = sum(m.token_count for m in history_messages)
        threshold = self._config.context_token_threshold
        k = self._config.context_k_recent

        disable_context = overrides is not None and overrides.disable_context
        context_applied = False
        context_summarized = False
        if not disable_context and self._context_worker.needs_summarization(history_tokens, threshold):
            old_messages, k_recent = self._context_worker.split_history(history_messages, k)
            
            # Retrieve cached summary or trigger async enqueue
            cached_summary = self._context_worker.get_cached_summary(session_id)
            if cached_summary is None:
                # Run async summarization (R9.2)
                asyncio.create_task(self._context_worker.enqueue_summary(session_id, old_messages))
            
            prompt_messages = self._context_worker.build_prompt(
                cached_summary, k_recent, new_query, threshold
            )
            context_applied = True
            context_summarized = cached_summary is not None
        else:
            # Baseline/override skips summarization (R4.1): use raw history + query.
            prompt_messages = history_messages + [new_query]

        # Trace stage: Context_Worker
        if builder is not None:
            if disable_context:
                self._trace_stage(
                    builder, "context_worker", "skipped", reason="baseline mode"
                )
            elif context_applied:
                self._trace_stage(
                    builder,
                    "context_worker",
                    "applied",
                    metrics={"summarized": context_summarized, "tokens_trimmed": 0},
                )
            else:
                self._trace_stage(
                    builder,
                    "context_worker",
                    "skipped",
                    reason="history below token threshold",
                )

        # Insert RAG chunks at the beginning of the prompt (R10.4)
        if chunks:
            context_text = "\n\n".join(chunk.text for chunk in chunks)
            rag_system_message = Message(
                role="system",
                content=f"Context information from retrieved documents:\n{context_text}",
                token_count=estimate_tokens(context_text)
            )
            prompt_messages.insert(0, rag_system_message)

        # 4. Prompt Compressor (R8). Baseline/override skips compression
        # regardless of the body compress flag (R4.1).
        disable_compressor = overrides is not None and overrides.disable_compressor
        compress_enabled = bool(body.get("compress", False)) and not disable_compressor
        deep_compress = bool(body.get("compress_deep", False))
        
        has_gpu = False
        if compress_enabled:
            try:
                import torch
                has_gpu = torch.cuda.is_available()
            except ImportError:
                pass

        final_messages = []
        comp_applied = False
        comp_tokens_before = 0
        comp_tokens_after = 0
        comp_fell_back = False
        for msg in prompt_messages:
            if compress_enabled and isinstance(msg.content, str):
                comp_res = self._prompt_compressor.compress(
                    msg.content,
                    deep=deep_compress,
                    has_gpu=has_gpu,
                    timeout_s=self._config.summary_timeout_s # Or default 5s
                )
                comp_applied = True
                comp_tokens_before += comp_res.original_tokens
                comp_tokens_after += comp_res.compressed_tokens
                comp_fell_back = comp_fell_back or comp_res.fell_back
                final_messages.append(
                    Message(
                        role=msg.role,
                        content=comp_res.prompt,
                        token_count=comp_res.compressed_tokens
                    )
                )
            else:
                final_messages.append(msg)

        # Trace stage: Prompt_Compressor (ratio được Trace_Recorder chuẩn hóa từ
        # tokens_before/after theo R1.8).
        if builder is not None:
            if disable_compressor:
                self._trace_stage(
                    builder, "prompt_compressor", "skipped", reason="baseline mode"
                )
            elif comp_applied:
                self._trace_stage(
                    builder,
                    "prompt_compressor",
                    "applied",
                    metrics={
                        "tokens_before": comp_tokens_before,
                        "tokens_after": comp_tokens_after,
                        "fell_back": comp_fell_back,
                    },
                )
            else:
                self._trace_stage(
                    builder, "prompt_compressor", "skipped", reason="compress flag off"
                )

        # 5. Stateful Router Fallback Execution (R3, R4)
        model_route = self._config.model_routes.get(model)
        fallback_chain = model_route.fallback_chain if model_route else None

        # Best-effort capture of REAL router execution details for the trace:
        # ``key_id`` (NEVER the key value), provider, and number of attempts.
        router_info = {"key_id": None, "provider": None, "attempts": 0}

        async def _call_func(state: ProviderKeyState, resolved_model: str) -> Any:
            router_info["key_id"] = state.key_id
            router_info["provider"] = state.provider
            router_info["attempts"] += 1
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
            # Trace: router bị bỏ qua (không provider nào thành công) + finalize.
            if builder is not None:
                fallback_attempts = max(0, router_info["attempts"] - 1)
                self._trace_stage(
                    builder,
                    "router",
                    "skipped",
                    reason="all providers failed",
                    metrics={
                        "key_id": router_info["key_id"],
                        "fallback_attempts": fallback_attempts,
                    },
                )
                latency_ms = (time.perf_counter() - trace_start_perf) * 1000.0
                self._trace_finalize(
                    builder,
                    TraceSummary(
                        provider_calls=router_info["attempts"],
                        estimated_cost_usd=0.0,
                        latency_ms=latency_ms,
                    ),
                )
            raise exc

        # Trace stage: Router (thành công). fallback_attempts = số lần thử - 1.
        if builder is not None:
            fallback_attempts = max(0, router_info["attempts"] - 1)
            router_reason = (
                None if fallback_attempts == 0 else "primary failed, used fallback"
            )
            self._trace_stage(
                builder,
                "router",
                "applied",
                reason=router_reason,
                metrics={
                    "key_id": router_info["key_id"],
                    "provider": router_info["provider"],
                    "fallback_attempts": fallback_attempts,
                },
            )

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

        # 6. Store response in Semantic Cache if cacheable (R7.4). Baseline/override
        # does NOT write to Semantic_Cache (R4.2).
        if not disable_cache and self._semantic_cache.is_cacheable(body):
            asyncio.create_task(
                self._semantic_cache.store(
                    tenant.tenant_id,
                    prompt_for_cache,
                    response_dict,
                    ttl_s=self._config.cache_ttl_s
                )
            )

        # 7. Finalize Decision_Trace with a REAL summary; scheduled so trace work
        # never blocks the main response (R1.10, R2.6).
        if builder is not None:
            latency_ms = (time.perf_counter() - trace_start_perf) * 1000.0
            self._trace_finalize(
                builder,
                TraceSummary(
                    provider_calls=router_info["attempts"] or 1,
                    estimated_cost_usd=0.0,
                    latency_ms=latency_ms,
                ),
            )

        return response_dict

    async def chat_completion_stream(
        self,
        body: dict,
        tenant: Tenant,
        request_id: str,
        overrides: RequestOverrides | None = None,
        mode: str | None = None,
    ) -> AsyncIterator[str]:
        """Handle streaming Chat Completion request through the pipeline.

        When ``overrides`` is None the behavior is identical to the default
        optimized pipeline (R15.5). Optimization stages are gated on the
        request-scoped ``RequestOverrides`` flags (R4).

        Best-effort Decision_Trace: streaming requests are neither collapsible
        nor cacheable, so those stages are recorded as skipped and the remaining
        stages (RAG, context, compressor, router) are captured with real metrics.
        The trace is finalized after the stream completes, never blocking output.
        """
        model = body["model"]

        # -- Trace bootstrap (no-op khi Trace_Recorder không bật) --------------
        builder = self._trace_start(request_id, tenant.tenant_id, mode, overrides)
        trace_start_perf = time.perf_counter()
        if builder is not None:
            # Streaming không gộp và không cache được (R5.4, R7.6).
            self._trace_stage(
                builder, "request_collapser", "skipped", reason="streaming response"
            )
            self._trace_stage(
                builder, "semantic_cache", "skipped", reason="streaming response"
            )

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

        # RAG Plugin Retrieval (R10). Baseline/override skips retrieval (R4.1).
        collection_name = f"tenant_{tenant.tenant_id}"
        disable_rag = overrides is not None and overrides.disable_rag
        qdrant_accessible = False
        if self._qdrant_client is not None and not disable_rag:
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
                if builder is not None:
                    self._trace_stage(
                        builder, "rag_plugin", "skipped", reason="rag retrieval failed"
                    )
                    latency_ms = (time.perf_counter() - trace_start_perf) * 1000.0
                    self._trace_finalize(
                        builder,
                        TraceSummary(
                            provider_calls=0,
                            estimated_cost_usd=0.0,
                            latency_ms=latency_ms,
                        ),
                    )
                yield f"data: {json.dumps(payload)}\n\n"
                return
            chunks = rag_res.chunks

        # Trace stage: RAG_Plugin
        if builder is not None:
            if disable_rag:
                self._trace_stage(
                    builder, "rag_plugin", "skipped", reason="baseline mode"
                )
            elif self._qdrant_client is None:
                self._trace_stage(
                    builder, "rag_plugin", "skipped", reason="no vector store configured"
                )
            elif not qdrant_accessible:
                self._trace_stage(
                    builder, "rag_plugin", "skipped", reason="no tenant collection"
                )
            else:
                self._trace_stage(
                    builder,
                    "rag_plugin",
                    "applied",
                    metrics={"chunks_retrieved": len(chunks)},
                )

        # Context Worker (R9)
        session_id = body.get("session_id") or f"session_{tenant.tenant_id}"
        history_tokens = sum(m.token_count for m in history_messages)
        threshold = self._config.context_token_threshold
        k = self._config.context_k_recent

        disable_context = overrides is not None and overrides.disable_context
        context_applied = False
        context_summarized = False
        if not disable_context and self._context_worker.needs_summarization(history_tokens, threshold):
            old_messages, k_recent = self._context_worker.split_history(history_messages, k)
            cached_summary = self._context_worker.get_cached_summary(session_id)
            if cached_summary is None:
                asyncio.create_task(self._context_worker.enqueue_summary(session_id, old_messages))
            
            prompt_messages = self._context_worker.build_prompt(
                cached_summary, k_recent, new_query, threshold
            )
            context_applied = True
            context_summarized = cached_summary is not None
        else:
            # Baseline/override skips summarization (R4.1): use raw history + query.
            prompt_messages = history_messages + [new_query]

        # Trace stage: Context_Worker
        if builder is not None:
            if disable_context:
                self._trace_stage(
                    builder, "context_worker", "skipped", reason="baseline mode"
                )
            elif context_applied:
                self._trace_stage(
                    builder,
                    "context_worker",
                    "applied",
                    metrics={"summarized": context_summarized, "tokens_trimmed": 0},
                )
            else:
                self._trace_stage(
                    builder,
                    "context_worker",
                    "skipped",
                    reason="history below token threshold",
                )

        # Insert RAG chunks
        if chunks:
            context_text = "\n\n".join(chunk.text for chunk in chunks)
            rag_system_message = Message(
                role="system",
                content=f"Context information from retrieved documents:\n{context_text}",
                token_count=estimate_tokens(context_text)
            )
            prompt_messages.insert(0, rag_system_message)

        # Prompt Compressor (R8). Baseline/override skips compression regardless
        # of the body compress flag (R4.1).
        disable_compressor = overrides is not None and overrides.disable_compressor
        compress_enabled = bool(body.get("compress", False)) and not disable_compressor
        deep_compress = bool(body.get("compress_deep", False))
        
        has_gpu = False
        if compress_enabled:
            try:
                import torch
                has_gpu = torch.cuda.is_available()
            except ImportError:
                pass

        final_messages = []
        comp_applied = False
        comp_tokens_before = 0
        comp_tokens_after = 0
        comp_fell_back = False
        for msg in prompt_messages:
            if compress_enabled and isinstance(msg.content, str):
                comp_res = self._prompt_compressor.compress(
                    msg.content,
                    deep=deep_compress,
                    has_gpu=has_gpu,
                    timeout_s=self._config.summary_timeout_s
                )
                comp_applied = True
                comp_tokens_before += comp_res.original_tokens
                comp_tokens_after += comp_res.compressed_tokens
                comp_fell_back = comp_fell_back or comp_res.fell_back
                final_messages.append(
                    Message(
                        role=msg.role,
                        content=comp_res.prompt,
                        token_count=comp_res.compressed_tokens
                    )
                )
            else:
                final_messages.append(msg)

        # Trace stage: Prompt_Compressor
        if builder is not None:
            if disable_compressor:
                self._trace_stage(
                    builder, "prompt_compressor", "skipped", reason="baseline mode"
                )
            elif comp_applied:
                self._trace_stage(
                    builder,
                    "prompt_compressor",
                    "applied",
                    metrics={
                        "tokens_before": comp_tokens_before,
                        "tokens_after": comp_tokens_after,
                        "fell_back": comp_fell_back,
                    },
                )
            else:
                self._trace_stage(
                    builder, "prompt_compressor", "skipped", reason="compress flag off"
                )

        # Stateful Router Fallback Execution
        model_route = self._config.model_routes.get(model)
        fallback_chain = model_route.fallback_chain if model_route else None

        router_info = {"key_id": None, "provider": None, "attempts": 0}

        async def _call_func(state: ProviderKeyState, resolved_model: str) -> Any:
            router_info["key_id"] = state.key_id
            router_info["provider"] = state.provider
            router_info["attempts"] += 1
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
            if builder is not None:
                fallback_attempts = max(0, router_info["attempts"] - 1)
                self._trace_stage(
                    builder,
                    "router",
                    "skipped",
                    reason="all providers failed",
                    metrics={
                        "key_id": router_info["key_id"],
                        "fallback_attempts": fallback_attempts,
                    },
                )
                latency_ms = (time.perf_counter() - trace_start_perf) * 1000.0
                self._trace_finalize(
                    builder,
                    TraceSummary(
                        provider_calls=router_info["attempts"],
                        estimated_cost_usd=0.0,
                        latency_ms=latency_ms,
                    ),
                )
            yield f"data: {json.dumps(payload)}\n\n"
            return

        # Trace stage: Router (stream mở thành công).
        if builder is not None:
            fallback_attempts = max(0, router_info["attempts"] - 1)
            router_reason = (
                None if fallback_attempts == 0 else "primary failed, used fallback"
            )
            self._trace_stage(
                builder,
                "router",
                "applied",
                reason=router_reason,
                metrics={
                    "key_id": router_info["key_id"],
                    "provider": router_info["provider"],
                    "fallback_attempts": fallback_attempts,
                },
            )

        # Pass generator to StreamingHandler
        async for sse_event in self._streaming_handler.stream(
            stream_res,
            request_id=request_id
        ):
            yield sse_event

        # Finalize Decision_Trace after the stream completes (non-blocking).
        if builder is not None:
            latency_ms = (time.perf_counter() - trace_start_perf) * 1000.0
            self._trace_finalize(
                builder,
                TraceSummary(
                    provider_calls=router_info["attempts"] or 1,
                    estimated_cost_usd=0.0,
                    latency_ms=latency_ms,
                ),
            )

    async def embeddings(
        self,
        body: dict,
        tenant: Tenant,
        request_id: str,
        overrides: RequestOverrides | None = None,
        mode: str | None = None,
    ) -> dict:
        """Handle synchronous Embeddings request through the pipeline.

        When ``overrides`` is None the behavior is identical to the default
        optimized pipeline (R15.5). Baseline/override may disable the collapser
        (R4.1). The ``mode`` parameter is accepted for interface parity with
        chat completions; embeddings tracing is out of scope for this hook.
        """
        model = body["model"]

        # Run through Collapser (R5). Baseline/override skips the collapser and
        # calls the core processing directly (R4.1).
        # Note: Embedding is completely deterministic, so is_collapsible is always True
        disable_collapser = overrides is not None and overrides.disable_collapser
        if disable_collapser:
            return await self._process_embeddings(body, tenant, model, overrides)

        hash_key = self._request_collapser.compute_hash(tenant.tenant_id, model, body)
        
        async def coro_factory() -> Any:
            return await self._process_embeddings(body, tenant, model, overrides)
        
        return await self._request_collapser.collapse_or_forward(hash_key, coro_factory)

    async def _process_embeddings(
        self,
        body: dict,
        tenant: Tenant,
        model: str,
        overrides: RequestOverrides | None = None,
    ) -> dict:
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
