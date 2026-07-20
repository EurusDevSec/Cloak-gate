"""API_Gateway — cổng API tương thích chuẩn OpenAI (R1).

Thành phần lõi dựa trên FastAPI, expose các endpoint tương thích OpenAI và điều
phối các bước đầu của pipeline theo đúng thứ tự thiết kế:

    Auth_Middleware (R2)  ->  Schema_Validator (R1)  ->  kiểm tra model mapping
    (R1.8/R15.3)  ->  Pipeline (Router/Provider — được tiêm vào ở task sau).

Endpoints (R1):
- ``POST /v1/chat/completions`` — chat completions, hỗ trợ ``stream`` (R1.1, R1.4, R1.5).
- ``POST /v1/embeddings``       — tạo embedding (R1.2).
- ``GET  /v1/models``           — danh sách model khả dụng (R1.3).
- ``GET  /metrics``             — Prometheus exposition format (R11.1).

Mọi phản hồi lỗi đều đi qua Error_Mapper để tuân đúng định dạng lỗi OpenAI và
đính kèm ``request_id`` (R15). Trên các route ``/v1/*``, Auth_Middleware chạy
trước mọi logic nghiệp vụ: xác thực thất bại trả 401 và KHÔNG chuyển tiếp request
(R2.1–2.3); vượt hạn mức Virtual_Key trả 429 (R2.6).

Lời gọi Provider thực tế (Router/pipeline) chưa được triển khai (task 6+/13+),
nên được mô hình hóa bằng một phụ thuộc tiêm vào (``RequestPipeline``). Mặc định
là ``UnavailablePipeline`` trả lỗi 503 an toàn; các thành phần sau sẽ thay thế.
"""

from __future__ import annotations

import os
import logging
import time
import uuid
from typing import Any, AsyncIterator, Mapping, Protocol, runtime_checkable

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse

from app.components.auth_middleware import AuthMiddleware, set_current_tenant
from app.components.error_mapper import ErrorMapper
from app.components.health_service import HealthService
from app.components.observability_service import ObservabilityService
from app.components.schema_validator import SchemaValidationError, SchemaValidator
from app.console.api import register_console_routers
from app.console.mode import ModeResolver
from app.console.trace import TraceStore
from app.models.core import Config, Tenant

logger = logging.getLogger("cloak_gate.gateway")


# ID header phản hồi để truy vết (R15.6).
_REQUEST_ID_HEADER = "x-request-id"


# ---------------------------------------------------------------------------
# Lỗi HTTP nội bộ mang payload lỗi OpenAI đã dựng sẵn
# ---------------------------------------------------------------------------


class CloakGateHTTPError(Exception):
    """Lỗi mang sẵn ``(status_code, payload)`` theo định dạng OpenAI (R15).

    Payload đã được Error_Mapper dựng, nên exception handler chỉ việc phát ra
    ``JSONResponse`` tương ứng.
    """

    def __init__(self, status_code: int, payload: dict) -> None:
        super().__init__(payload.get("error", {}).get("message", "error"))
        self.status_code = status_code
        self.payload = payload


class PipelineUnavailable(Exception):
    """Pipeline (Router/Provider) chưa sẵn sàng phục vụ request.

    Được dùng bởi ``UnavailablePipeline`` mặc định để báo rằng các thành phần
    downstream (Router, Provider) chưa được nối. Gateway ánh xạ thành 503.
    """


# ---------------------------------------------------------------------------
# Model registry — ánh xạ model cấu hình & trạng thái khả dụng (R1.3, R1.8)
# ---------------------------------------------------------------------------


class ModelRegistry:
    """Theo dõi model được cấu hình và trạng thái health check gần nhất (R1.3).

    - ``is_configured(model)``: model có nằm trong ánh xạ cấu hình không (R1.8).
    - ``available_models()``: các model có health check gần nhất thành công (R1.3).
    """

    def __init__(self, models: Mapping[str, bool] | None = None) -> None:
        # model_id -> healthy (True nếu health check gần nhất thành công).
        self._models: dict[str, bool] = dict(models or {})

    def add_model(self, model: str, healthy: bool = True) -> None:
        self._models[model] = healthy

    def set_health(self, model: str, healthy: bool) -> None:
        if model in self._models:
            self._models[model] = healthy

    def is_configured(self, model: str) -> bool:
        return model in self._models

    def available_models(self) -> list[str]:
        return [m for m, healthy in self._models.items() if healthy]

    @property
    def configured_models(self) -> list[str]:
        return list(self._models.keys())


def build_model_registry_from_config(config: Config) -> ModelRegistry:
    """Dựng ``ModelRegistry`` từ ``Config``.

    Model được cấu hình là hợp của: (1) các khóa trong ``model_routes`` và (2) các
    model khai báo trên từng Provider_Key. Mặc định coi là khả dụng (healthy) cho
    tới khi health check cập nhật khác đi.
    """
    registry = ModelRegistry()
    for model_name in config.model_routes:
        registry.add_model(model_name, healthy=True)
    for provider in config.providers:
        for key in provider.keys:
            for model in key.models:
                if not registry.is_configured(model):
                    registry.add_model(model, healthy=True)
    return registry


# ---------------------------------------------------------------------------
# Giao diện pipeline (được tiêm vào; Router/Provider triển khai ở task sau)
# ---------------------------------------------------------------------------


@runtime_checkable
class RequestPipeline(Protocol):
    """Giao diện downstream mà API_Gateway chuyển tiếp tới sau khi validate.

    Được tiêm vào để tách API_Gateway khỏi Router/Provider (chưa triển khai).
    """

    async def chat_completion(
        self, body: dict, tenant: Tenant, request_id: str, **kwargs: Any
    ) -> dict:
        ...

    def chat_completion_stream(
        self, body: dict, tenant: Tenant, request_id: str, **kwargs: Any
    ) -> AsyncIterator[str]:
        ...

    async def embeddings(
        self, body: dict, tenant: Tenant, request_id: str, **kwargs: Any
    ) -> dict:
        ...


class UnavailablePipeline:
    """Pipeline mặc định khi Router/Provider chưa được nối.

    Trả lỗi ``PipelineUnavailable`` cho mọi thao tác. Gateway ánh xạ thành HTTP
    503 theo định dạng OpenAI, không để lộ chi tiết nội bộ (R15.4).
    """

    async def chat_completion(
        self, body: dict, tenant: Tenant, request_id: str, **kwargs: Any
    ) -> dict:
        raise PipelineUnavailable("Request pipeline is not configured yet.")

    async def chat_completion_stream(
        self, body: dict, tenant: Tenant, request_id: str, **kwargs: Any
    ) -> AsyncIterator[str]:
        raise PipelineUnavailable("Request pipeline is not configured yet.")
        yield  # pragma: no cover - làm hàm trở thành async generator

    async def embeddings(
        self, body: dict, tenant: Tenant, request_id: str, **kwargs: Any
    ) -> dict:
        raise PipelineUnavailable("Request pipeline is not configured yet.")


# ---------------------------------------------------------------------------
# Tạo app
# ---------------------------------------------------------------------------


def create_app(
    *,
    auth_middleware: AuthMiddleware | None = None,
    error_mapper: ErrorMapper | None = None,
    observability: ObservabilityService | None = None,
    schema_validator: SchemaValidator | None = None,
    model_registry: ModelRegistry | None = None,
    pipeline: RequestPipeline | None = None,
    health_service: HealthService | None = None,
    config: Config | None = None,
    mode_resolver: ModeResolver | None = None,
    trace_store: "TraceStore | None" = None,
    comparison_engine: Any = None,
    stress_runner: Any = None,
    settings_service: Any = None,
    savings_aggregator: Any = None,
    savings_trace_source: Any = None,
) -> FastAPI:
    """Dựng và trả về FastAPI app của API_Gateway với các phụ thuộc được tiêm.

    Mọi phụ thuộc đều tùy chọn để dễ kiểm thử; giá trị mặc định an toàn được dùng
    khi không cung cấp. Nếu có ``config`` mà không có ``model_registry`` thì
    registry được dựng từ ``config``.

    Các phụ thuộc Console_Backend (``trace_store``, ``comparison_engine``,
    ``stress_runner``, ``settings_service``, ``savings_aggregator``,
    ``savings_trace_source``) đều tùy chọn. Router Console CHỈ được đăng ký cho
    những phụ thuộc được cung cấp (khác None); khi không cung cấp gì thì KHÔNG có
    route Console nào và hành vi ``/v1/*`` hiện có giữ nguyên (R15.5). Khi đăng
    ký, router dùng chính dependency ``_authenticate`` của gateway để thực thi
    xác thực Virtual_Key như các route ``/v1/*`` (R8/R2) và cùng ``Error_Mapper``
    để mọi phản hồi lỗi theo định dạng OpenAI (R15.4).
    """
    app = FastAPI(title="Cloak Gate", version="0.1.0")

    if model_registry is None:
        model_registry = (
            build_model_registry_from_config(config) if config is not None else ModelRegistry()
        )

    app.state.auth_middleware = auth_middleware or AuthMiddleware()
    app.state.error_mapper = error_mapper or ErrorMapper()
    app.state.observability = observability or ObservabilityService()
    app.state.schema_validator = schema_validator or SchemaValidator()
    app.state.model_registry = model_registry
    app.state.pipeline = pipeline or UnavailablePipeline()
    app.state.health_service = health_service or HealthService()
    app.state.config = config
    # Optional Mode_Resolver (Console). Khi None, các route /v1/* giữ nguyên hành
    # vi hiện tại: không phân giải Baseline_Mode và không truyền overrides/mode
    # xuống pipeline (R15.5).
    app.state.mode_resolver = mode_resolver

    _register_middleware(app)
    _register_exception_handlers(app)
    _register_routes(app)

    # Đăng ký router Console_Backend khi có phụ thuộc tương ứng. Dùng chính
    # `_authenticate` của gateway làm dependency xác thực (R8/R2) và cùng
    # Error_Mapper của app (R15.4). Không cung cấp phụ thuộc -> không route nào
    # được thêm, hành vi /v1/* giữ nguyên (R15.5).
    register_console_routers(
        app,
        trace_store=trace_store,
        comparison_engine=comparison_engine,
        stress_runner=stress_runner,
        settings_service=settings_service,
        savings_aggregator=savings_aggregator,
        savings_trace_source=savings_trace_source,
        authenticate_dependency=_authenticate,
        error_mapper=app.state.error_mapper,
    )
    return app


# ---------------------------------------------------------------------------
# Middleware & exception handlers
# ---------------------------------------------------------------------------


def _register_middleware(app: FastAPI) -> None:
    @app.middleware("http")
    async def _assign_request_id(request: Request, call_next):  # type: ignore[no-untyped-def]
        # Sinh request_id cho mọi request để phục vụ truy vết (R15.6). Ưu tiên
        # giá trị client cung cấp qua header nếu có.
        request_id = request.headers.get(_REQUEST_ID_HEADER) or f"req_{uuid.uuid4().hex}"
        request.state.request_id = request_id
        response = await call_next(request)
        response.headers.setdefault(_REQUEST_ID_HEADER, request_id)
        return response


def _register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(CloakGateHTTPError)
    async def _handle_gateway_error(request: Request, exc: CloakGateHTTPError):  # type: ignore[no-untyped-def]
        return JSONResponse(
            status_code=exc.status_code,
            content=exc.payload,
            headers={_REQUEST_ID_HEADER: getattr(request.state, "request_id", "")},
        )

    @app.exception_handler(Exception)
    async def _handle_unexpected_error(request: Request, exc: Exception):  # type: ignore[no-untyped-def]
        # Lỗi nội bộ không xử lý tường minh -> 500 an toàn, không lộ stack trace,
        # Provider_Key hay cấu hình nội bộ (R15.4).
        mapper: ErrorMapper = request.app.state.error_mapper
        request_id = getattr(request.state, "request_id", "")
        status, payload = mapper.from_internal_error(request_id=request_id)
        return JSONResponse(
            status_code=status,
            content=payload,
            headers={_REQUEST_ID_HEADER: request_id},
        )


# ---------------------------------------------------------------------------
# Auth dependency (R2)
# ---------------------------------------------------------------------------


async def _authenticate(request: Request) -> Tenant:
    """Xác thực Virtual_Key và gắn Tenant cho các route ``/v1/*`` (R2).

    Thất bại xác thực -> 401; vượt hạn mức -> 429. Trong cả hai trường hợp KHÔNG
    chuyển tiếp request tới Provider (dependency dừng trước khi vào endpoint).
    """
    auth: AuthMiddleware = request.app.state.auth_middleware
    mapper: ErrorMapper = request.app.state.error_mapper
    request_id: str = getattr(request.state, "request_id", "")

    header = request.headers.get("authorization")
    result = auth.authenticate(header)
    if not result.is_ok:
        status, payload = mapper.to_openai_error(
            message="Invalid authentication credentials.",
            error_type="authentication_error",
            http_status=401,
            code="invalid_api_key",
            request_id=request_id,
        )
        raise CloakGateHTTPError(status, payload)

    if result.virtual_key is not None and not auth.check_rate_limit(result.virtual_key):
        status, payload = mapper.to_openai_error(
            message=(
                "Rate limit exceeded for this key. Please wait and retry your request."
            ),
            error_type="rate_limit_error",
            http_status=429,
            code="rate_limit_exceeded",
            request_id=request_id,
        )
        raise CloakGateHTTPError(status, payload)

    tenant = result.tenant or Tenant(tenant_id="unknown", display_name="unknown")
    # Gắn Tenant vào request context xuyên suốt quá trình xử lý (R2.5).
    request.state.tenant = tenant
    set_current_tenant(tenant)
    return tenant


# ---------------------------------------------------------------------------
# Helpers dùng chung trong route
# ---------------------------------------------------------------------------


async def _parse_json_body(request: Request) -> Any:
    """Đọc body thô và phân tích JSON; lỗi phân tích -> 400 OpenAI (R1.6)."""
    mapper: ErrorMapper = request.app.state.error_mapper
    request_id: str = getattr(request.state, "request_id", "")
    raw = await request.body()
    try:
        import json

        return json.loads(raw)
    except (ValueError, TypeError):
        status, payload = mapper.to_openai_error(
            message="Request body is not valid JSON.",
            error_type="invalid_request_error",
            http_status=400,
            code="invalid_json",
            request_id=request_id,
        )
        raise CloakGateHTTPError(status, payload)


def _schema_error_to_http(request: Request, exc: SchemaValidationError) -> CloakGateHTTPError:
    """Ánh xạ ``SchemaValidationError`` thành lỗi 400 OpenAI (R1.7)."""
    mapper: ErrorMapper = request.app.state.error_mapper
    request_id: str = getattr(request.state, "request_id", "")
    status, payload = mapper.to_openai_error(
        message=exc.message,
        error_type="invalid_request_error",
        http_status=400,
        param=exc.param,
        code=exc.code,
        request_id=request_id,
    )
    return CloakGateHTTPError(status, payload)


def _resolve_mode_kwargs(request: Request, body: dict) -> dict:
    """Phân giải ``(mode, overrides)`` qua Mode_Resolver nếu được cấu hình.

    Trả về dict kwargs để nối vào lời gọi pipeline. Khi không có Mode_Resolver
    trên ``app.state`` (mặc định), trả về dict rỗng để giữ nguyên hành vi hiện
    tại của các route ``/v1/*`` (backward compatible — R15.5).
    """
    mode_resolver: ModeResolver | None = getattr(request.app.state, "mode_resolver", None)
    if mode_resolver is None:
        return {}
    mode, overrides = mode_resolver.resolve(request.headers, body)
    return {"overrides": overrides, "mode": mode}


def _ensure_model_supported(request: Request, model: str) -> None:
    """Kiểm tra model nằm trong ánh xạ cấu hình; nếu không -> 404 (R1.8, R15.3)."""
    registry: ModelRegistry = request.app.state.model_registry
    if not registry.is_configured(model):
        mapper: ErrorMapper = request.app.state.error_mapper
        request_id: str = getattr(request.state, "request_id", "")
        status, payload = mapper.from_model_not_found(model=model, request_id=request_id)
        raise CloakGateHTTPError(status, payload)


async def _pipeline_error_to_http(request: Request, exc: Exception) -> CloakGateHTTPError:
    """Ánh xạ lỗi pipeline (chưa nối) thành 503 OpenAI an toàn."""
    mapper: ErrorMapper = request.app.state.error_mapper
    request_id: str = getattr(request.state, "request_id", "")
    status, payload = mapper.to_openai_error(
        message="The service is temporarily unable to handle the request.",
        error_type="api_error",
        http_status=503,
        code="service_unavailable",
        request_id=request_id,
    )
    return CloakGateHTTPError(status, payload)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


def _register_routes(app: FastAPI) -> None:
    @app.post("/v1/chat/completions")
    async def chat_completions(request: Request, tenant: Tenant = Depends(_authenticate)):  # type: ignore[no-untyped-def]
        validator: SchemaValidator = request.app.state.schema_validator
        pipeline: RequestPipeline = request.app.state.pipeline
        request_id: str = getattr(request.state, "request_id", "")

        body = await _parse_json_body(request)
        try:
            validator.validate_chat_completion(body)
        except SchemaValidationError as exc:
            raise _schema_error_to_http(request, exc)

        _ensure_model_supported(request, body["model"])

        # Phân giải Baseline_Mode theo từng request nếu Mode_Resolver được cấu
        # hình; ngược lại giữ nguyên hành vi cũ (không truyền overrides/mode).
        extra = _resolve_mode_kwargs(request, body)

        stream = bool(body.get("stream", False))
        try:
            if stream:
                # Streaming (R1.5, R6.1): trả SSE. Streaming_Handler (task 15) sẽ
                # cung cấp generator chunk thực tế; ở đây chỉ nối luồng.
                generator = pipeline.chat_completion_stream(body, tenant, request_id, **extra)
                return StreamingResponse(
                    generator,
                    media_type="text/event-stream",
                    headers={_REQUEST_ID_HEADER: request_id},
                )
            result = await pipeline.chat_completion(body, tenant, request_id, **extra)
            return JSONResponse(
                status_code=200,
                content=result,
                headers={_REQUEST_ID_HEADER: request_id},
            )
        except PipelineUnavailable as exc:
            raise await _pipeline_error_to_http(request, exc)

    @app.post("/v1/embeddings")
    async def embeddings(request: Request, tenant: Tenant = Depends(_authenticate)):  # type: ignore[no-untyped-def]
        validator: SchemaValidator = request.app.state.schema_validator
        pipeline: RequestPipeline = request.app.state.pipeline
        request_id: str = getattr(request.state, "request_id", "")

        body = await _parse_json_body(request)
        try:
            validator.validate_embeddings(body)
        except SchemaValidationError as exc:
            raise _schema_error_to_http(request, exc)

        _ensure_model_supported(request, body["model"])

        extra = _resolve_mode_kwargs(request, body)

        try:
            result = await pipeline.embeddings(body, tenant, request_id, **extra)
            return JSONResponse(
                status_code=200,
                content=result,
                headers={_REQUEST_ID_HEADER: request_id},
            )
        except PipelineUnavailable as exc:
            raise await _pipeline_error_to_http(request, exc)

    @app.get("/v1/models")
    async def list_models(request: Request, tenant: Tenant = Depends(_authenticate)):  # type: ignore[no-untyped-def]
        # Chỉ trả model có health check gần nhất thành công (R1.3), theo cấu trúc
        # response Models của OpenAI.
        registry: ModelRegistry = request.app.state.model_registry
        request_id: str = getattr(request.state, "request_id", "")
        created = int(time.time())
        data = [
            {
                "id": model,
                "object": "model",
                "created": created,
                "owned_by": "cloak-gate",
            }
            for model in registry.available_models()
        ]
        return JSONResponse(
            status_code=200,
            content={"object": "list", "data": data},
            headers={_REQUEST_ID_HEADER: request_id},
        )

    @app.get("/metrics")
    async def metrics(request: Request):  # type: ignore[no-untyped-def]
        # Prometheus exposition format (R11.1). Không yêu cầu xác thực.
        observability: ObservabilityService = request.app.state.observability
        return PlainTextResponse(
            content=observability.render_prometheus(),
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )

    @app.get("/health")
    async def health(request: Request):  # type: ignore[no-untyped-def]
        # Trạng thái sẵn sàng của hệ thống và phụ thuộc bắt buộc (R13.5, R14.6).
        # Không yêu cầu xác thực. Trả trong <=2s: 200 khi "sẵn sàng", 503 kèm
        # danh sách phụ thuộc lỗi khi "không sẵn sàng".
        health_service: HealthService = request.app.state.health_service
        request_id: str = getattr(request.state, "request_id", "")
        report = await health_service.check()
        return JSONResponse(
            status_code=report.http_status,
            content=report.to_dict(),
            headers={_REQUEST_ID_HEADER: request_id},
        )


def build_default_app() -> FastAPI:
    config_path = os.environ.get("CONFIG_PATH", "config.yaml")

    # If the config file does not exist, build the gateway with mock/unavailable pipeline
    # (keeps it safe for tests or when config is not yet supplied)
    if not os.path.exists(config_path):
        return create_app()

    try:
        # 1. Load config and secrets
        from app.components.config_loader import ConfigLoader
        config_loader = ConfigLoader()
        config = config_loader.load(config_path, os.environ)
        secret_manager = config_loader.secret_manager

        # 2. Initialize Redis client
        import redis.asyncio as aioredis
        redis_url = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
        redis_client = aioredis.from_url(redis_url)

        # 3. Initialize Qdrant / Vector Store
        from qdrant_client import QdrantClient
        from app.components.rag_plugin import QdrantVectorStore
        qdrant_url = os.environ.get("QDRANT_URL", "http://localhost:6333")
        qdrant_client = QdrantClient(url=qdrant_url)
        vector_store = QdrantVectorStore(client=qdrant_client)

        # 4. Instantiate services
        error_mapper = ErrorMapper()
        observability = ObservabilityService()

        # Webhook sender for alerting (R12)
        from app.components.alerting_service import AlertingService, HttpxWebhookSender
        webhook_url = os.environ.get("ALERT_WEBHOOK_URL")
        webhook_sender = HttpxWebhookSender(webhook_url) if webhook_url else None
        alerting = AlertingService(sender=webhook_sender)

        from app.components.router import Router
        router = Router.from_config(config)

        from app.components.request_collapser import RequestCollapser
        request_collapser = RequestCollapser()

        # Embedder for cache and RAG (R7.1, R10.1)
        from app.components.embedding_engine import EmbeddingEngine
        embedding_engine = EmbeddingEngine()

        from app.components.semantic_cache import SemanticCache
        semantic_cache = SemanticCache(
            redis=redis_client,
            embedder=embedding_engine,
            threshold=config.cache_threshold,
            default_ttl_s=config.cache_ttl_s,
            observability=observability
        )

        from app.components.rag_plugin import RAGPlugin
        rag_plugin = RAGPlugin(
            vector_store=vector_store,
            embedding_engine=embedding_engine,
            error_mapper=error_mapper
        )

        from app.components.context_worker import ContextWorker
        context_worker = ContextWorker(
            token_threshold=config.context_token_threshold,
            k_recent=config.context_k_recent,
            summary_timeout_s=config.summary_timeout_s
        )

        from app.components.prompt_compressor import PromptCompressor
        prompt_compressor = PromptCompressor(
            metrics=observability,
            min_ratio=config.compression_min_ratio
        )

        from app.components.streaming_handler import StreamingHandler
        streaming_handler = StreamingHandler(error_mapper=error_mapper)

        # 5. Build pipeline
        from app.pipeline import CloakGatePipeline
        pipeline = CloakGatePipeline(
            config=config,
            router=router,
            request_collapser=request_collapser,
            semantic_cache=semantic_cache,
            rag_plugin=rag_plugin,
            context_worker=context_worker,
            prompt_compressor=prompt_compressor,
            streaming_handler=streaming_handler,
            observability=observability,
            alerting=alerting,
            error_mapper=error_mapper,
            secret_manager=secret_manager,
            qdrant_client=qdrant_client
        )

        # 6. Configure health check probes (R13.5)
        health_service = HealthService()

        # API_Gateway probe (always True)
        async def _probe_gateway() -> bool:
            return True
        health_service.register_probe("API_Gateway", _probe_gateway)

        # Redis probe
        async def _probe_redis() -> bool:
            try:
                await redis_client.ping()
                return True
            except Exception:
                return False
        health_service.register_probe("Redis", _probe_redis)

        # Qdrant probe
        async def _probe_qdrant() -> bool:
            try:
                qdrant_client.get_collections()
                return True
            except Exception:
                return False
        health_service.register_probe("Vector_DB", _probe_qdrant)

        # Celery/Message broker probe
        async def _probe_broker() -> bool:
            try:
                broker_url = os.environ.get("RABBITMQ_URL", "amqp://localhost:5672//")
                from celery import Celery
                cel_app = Celery(broker=broker_url)
                with cel_app.connection() as conn:
                    conn.connect()
                return True
            except Exception:
                return False
        health_service.register_probe("message broker", _probe_broker)

        # 7. Create app
        auth_middleware = AuthMiddleware()
        schema_validator = SchemaValidator()
        model_registry = build_model_registry_from_config(config)

        return create_app(
            auth_middleware=auth_middleware,
            error_mapper=error_mapper,
            observability=observability,
            schema_validator=schema_validator,
            model_registry=model_registry,
            pipeline=pipeline,
            health_service=health_service,
            config=config
        )
    except Exception as exc:
        logger.exception("Failed to build Cloak Gate pipeline during initialization, fail-fast")
        raise exc


# App mặc định ở cấp module để chạy ``uvicorn app.gateway:app`` (dùng phụ thuộc
# mặc định an toàn; sẽ được cấu hình đầy đủ khi nối pipeline ở task tích hợp).
app = build_default_app()

