"""Console_Backend FastAPI routers (R2, R11, R15).

Module này đăng ký các router FastAPI cho Console. Hiện đã hiện thực Trace_API
(`GET /v1/trace/{request_id}`); các router khác (Comparison_API, StressTest_API,
Settings_API, Savings) sẽ được bổ sung ở task 13.1.

Nguyên tắc thiết kế của module:
- **Router theo factory, tách rời (decoupled):** mỗi router được tạo qua một hàm
  factory nhận vào phụ thuộc (Trace_Store, dependency xác thực, Error_Mapper).
  Điều này giúp router dễ kiểm thử độc lập và cho phép task 13.1 nối router vào
  `create_app(...)` bằng cách truyền `_authenticate` thật của gateway.
- **Tái dùng auth của app, KHÔNG nhân bản logic:** factory nhận một dependency
  callable trả về `Tenant` (chính là `_authenticate` của gateway). Nếu không
  truyền, một dependency fallback nhẹ (đọc header tenant) được dùng để router
  chạy được độc lập trong test.
- **Định dạng lỗi thống nhất:** phản hồi 404 đi qua Error_Mapper để dùng đúng
  định dạng lỗi OpenAI (R15.4).
"""

from __future__ import annotations

import inspect
import json
import uuid
from dataclasses import asdict
from datetime import datetime
from typing import Any, Awaitable, Callable, Iterable

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from app.components.error_mapper import ErrorMapper
from app.console.models import (
    DecisionTrace,
    ProviderKeyEntry,
    ProviderProfile,
)
from app.console.stress import StressParamError, StressTestHandle
from app.console.trace import TraceStore
from app.console.viewmodels import build_savings_view
from app.models.core import Tenant

__all__ = [
    "decision_trace_to_dict",
    "create_trace_router",
    "create_comparison_router",
    "create_stress_router",
    "create_settings_router",
    "create_savings_router",
    "register_console_routers",
]

# Header dùng bởi dependency fallback để suy ra Tenant khi router chạy độc lập
# (chỉ dùng cho test/standalone — PRODUCTION dùng `_authenticate` thật của gateway).
_FALLBACK_TENANT_HEADER = "x-tenant-id"

# Kiểu của dependency xác thực: một callable (có thể async) mà FastAPI giải quyết
# thành một `Tenant`. Trong app thật, đây là `app.gateway._authenticate`.
AuthenticateDependency = Callable[..., Tenant] | Callable[..., Awaitable[Tenant]]


# ---------------------------------------------------------------------------
# Serialization
# ---------------------------------------------------------------------------


def _json_safe(value: Any) -> Any:
    """Chuyển đệ quy các giá trị không JSON-able (datetime) sang dạng JSON-able."""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


def decision_trace_to_dict(trace: DecisionTrace) -> dict:
    """Tuần tự hóa một `DecisionTrace` (đã che bí mật) thành dict JSON-able.

    Dùng `dataclasses.asdict` để lấy toàn bộ cấu trúc (stages + summary lồng
    nhau), rồi chuẩn hóa các giá trị không JSON-able như `datetime.created_at`
    về chuỗi ISO-8601. Trace lưu trong Trace_Store ĐÃ được Trace_Recorder che bí
    mật trước khi lưu (R3), nên endpoint chỉ việc trả nguyên trạng.
    """
    return _json_safe(asdict(trace))


# ---------------------------------------------------------------------------
# Trace_API (R2, R11, R15)
# ---------------------------------------------------------------------------


async def _default_authenticate(request: Request) -> Tenant:
    """Dependency fallback nhẹ dùng khi router chạy độc lập (test/standalone).

    Đọc `tenant_id` từ header `x-tenant-id`; nếu thiếu, dùng "unknown". KHÔNG
    thực hiện xác thực Virtual_Key thật — PRODUCTION phải truyền
    `authenticate_dependency` thật (gateway `_authenticate`) qua factory.
    """
    tenant_id = request.headers.get(_FALLBACK_TENANT_HEADER, "unknown")
    return Tenant(tenant_id=tenant_id, display_name=tenant_id)


def create_trace_router(
    trace_store: TraceStore,
    authenticate_dependency: AuthenticateDependency | None = None,
    error_mapper: ErrorMapper | None = None,
) -> APIRouter:
    """Tạo router FastAPI cho Trace_API (`GET /v1/trace/{request_id}`) (R2, R11).

    Tham số:
      - ``trace_store``            : ``TraceStore`` để đọc Decision_Trace theo
        Tenant + retention (đã cách ly tenant và lọc quá hạn bên trong `get`).
      - ``authenticate_dependency``: dependency callable trả về ``Tenant`` (chính
        là `_authenticate` của gateway). Nếu None, dùng fallback đọc header —
        chỉ phục vụ test/standalone.
      - ``error_mapper``           : ``ErrorMapper`` để dựng payload lỗi 404 theo
        định dạng OpenAI (R15.4). Mặc định tạo mới.

    Hành vi endpoint:
      - 200: trả `DecisionTrace` JSON có cấu trúc (đã che bí mật) khi tồn tại,
        cùng Tenant với Virtual_Key và còn trong hạn retention (R2.2, R2.5, R11.1).
      - 404: `not_found_error` theo định dạng OpenAI khi trace không tồn tại, quá
        hạn, hoặc thuộc Tenant khác (R2.3, R2.4, R2.5).
    """
    auth_dep = authenticate_dependency or _default_authenticate
    mapper = error_mapper or ErrorMapper()

    router = APIRouter()

    @router.get("/v1/trace/{request_id}")
    async def get_trace(  # type: ignore[no-untyped-def]
        request_id: str,
        request: Request,
        tenant: Tenant = Depends(auth_dep),
    ):
        # `request_id` phục vụ truy vết trong payload lỗi (R15.6). Ưu tiên
        # request_id do middleware gateway gắn nếu có.
        trace = await trace_store.get(request_id, tenant.tenant_id)

        if trace is None:
            # Không tồn tại / quá hạn / thuộc Tenant khác -> 404 (R2.3, R2.4, R2.5).
            status, payload = mapper.to_openai_error(
                message=f"Trace '{request_id}' not found.",
                error_type="not_found_error",
                http_status=404,
                code="trace_not_found",
                request_id=request_id,
            )
            return JSONResponse(status_code=status, content=payload)

        # Trace đã được che bí mật khi lưu (R3); chỉ việc trả về (R2.2, R11.1).
        return JSONResponse(status_code=200, content=decision_trace_to_dict(trace))

    return router


# ---------------------------------------------------------------------------
# Helpers dùng chung cho các router Console (parse body, dựng lỗi OpenAI)
# ---------------------------------------------------------------------------


def _request_id_of(request: Request) -> str:
    """Lấy ``request_id`` do middleware gateway gắn (phục vụ truy vết — R15.6)."""
    return getattr(request.state, "request_id", "")


def _openai_error_response(
    mapper: ErrorMapper,
    *,
    message: str,
    error_type: str,
    http_status: int,
    request_id: str,
    code: str | None = None,
    param: str | None = None,
) -> JSONResponse:
    """Dựng ``JSONResponse`` lỗi theo định dạng OpenAI qua Error_Mapper (R15.4).

    KHÔNG BAO GIỜ nhúng giá trị Provider_Key hay body request vào ``message``;
    caller chỉ truyền thông điệp an toàn (ví dụ tên trường bị thiếu).
    """
    status, payload = mapper.to_openai_error(
        message=message,
        error_type=error_type,
        http_status=http_status,
        code=code,
        param=param,
        request_id=request_id,
    )
    return JSONResponse(status_code=status, content=payload)


async def _read_json_body(
    request: Request, mapper: ErrorMapper
) -> tuple[Any, JSONResponse | None]:
    """Đọc + phân tích JSON body; trả ``(body, None)`` hoặc ``(None, error_response)``.

    Lỗi phân tích -> 400 ``invalid_request_error`` theo định dạng OpenAI (R15.4).
    """
    raw = await request.body()
    if not raw:
        return {}, None
    try:
        return json.loads(raw), None
    except (ValueError, TypeError):
        return None, _openai_error_response(
            mapper,
            message="Request body is not valid JSON.",
            error_type="invalid_request_error",
            http_status=400,
            request_id=_request_id_of(request),
            code="invalid_json",
        )


def _internal_error_response(mapper: ErrorMapper, request_id: str) -> JSONResponse:
    """Dựng lỗi nội bộ 500 an toàn (không lộ stack trace/bí mật — R15.4)."""
    status, payload = mapper.from_internal_error(request_id=request_id)
    return JSONResponse(status_code=status, content=payload)


# ---------------------------------------------------------------------------
# Comparison_API (R5, R12)
# ---------------------------------------------------------------------------


def create_comparison_router(
    comparison_engine: Any,
    authenticate_dependency: AuthenticateDependency | None = None,
    error_mapper: ErrorMapper | None = None,
) -> APIRouter:
    """Tạo router cho Comparison_API (`POST /v1/console/comparison`) (R5, R12).

    Body JSON:
      - ``request``     : body request tương thích OpenAI (bắt buộc).
      - ``iterations``  : số lần lặp R cho mỗi chế độ (số nguyên dương, mặc định 1).
      - ``timeout_s``   : thời gian chờ mỗi lần chạy (giây, mặc định 60).

    Trả về ``ComparisonResult`` (baseline/optimized metrics, delta, quality_score).
    Lỗi tham số (iterations không hợp lệ) -> 400 ``invalid_request_error`` (R15.4).
    """
    auth_dep = authenticate_dependency or _default_authenticate
    mapper = error_mapper or ErrorMapper()

    router = APIRouter()

    @router.post("/v1/console/comparison")
    async def run_comparison(  # type: ignore[no-untyped-def]
        request: Request,
        tenant: Tenant = Depends(auth_dep),
    ):
        request_id = _request_id_of(request)
        body, error = await _read_json_body(request, mapper)
        if error is not None:
            return error

        request_body = body.get("request") if isinstance(body, dict) else None
        if not isinstance(request_body, dict):
            return _openai_error_response(
                mapper,
                message="Field 'request' (an OpenAI-compatible request body) is required.",
                error_type="invalid_request_error",
                http_status=400,
                request_id=request_id,
                code="missing_request",
                param="request",
            )

        iterations = body.get("iterations", 1)
        timeout_s = body.get("timeout_s", 60)
        try:
            result = await comparison_engine.run(
                request_body, tenant, iterations=iterations, timeout_s=timeout_s
            )
        except ValueError as exc:
            return _openai_error_response(
                mapper,
                message=str(exc) or "Invalid comparison parameters.",
                error_type="invalid_request_error",
                http_status=400,
                request_id=request_id,
                code="invalid_request",
            )
        except Exception:  # noqa: BLE001 - lỗi nội bộ -> 500 an toàn
            return _internal_error_response(mapper, request_id)

        return JSONResponse(status_code=200, content=_json_safe(asdict(result)))

    return router


# ---------------------------------------------------------------------------
# StressTest_API (R7)
# ---------------------------------------------------------------------------


def create_stress_router(
    stress_runner: Any,
    authenticate_dependency: AuthenticateDependency | None = None,
    error_mapper: ErrorMapper | None = None,
) -> APIRouter:
    """Tạo router cho StressTest_API (start + progress + cancel) (R7).

    Endpoints:
      - ``POST /v1/console/stress``                 : khởi chạy, trả ``handle_id`` + tiến độ.
      - ``GET  /v1/console/stress/{handle_id}``     : tiến độ ``completed/total`` (R7.5).
      - ``POST /v1/console/stress/{handle_id}/cancel``: hủy, trả báo cáo (R7.6).

    LƯU Ý (bảo mật/vận hành): registry ánh xạ ``handle_id -> handle`` là
    **process-local in-memory** (không an toàn đa worker). Chấp nhận cho MVP
    self-hosted một tiến trình; khi mở rộng đa worker cần một store chia sẻ.

    Body JSON của start:
      - ``request``         : body request tương thích OpenAI (bắt buộc).
      - ``n``               : tổng số request (số nguyên dương).
      - ``duplicate_ratio`` : tỷ lệ trùng lặp ∈ [0.0, 1.0] (mặc định 0.0).
      - ``concurrency``     : mức đồng thời (số nguyên dương, mặc định 1).

    Tham số ngoài miền (``StressParamError``) -> 400 ``invalid_request_error``.
    Handle không tồn tại/khác tenant -> 404 ``not_found_error``.
    """
    auth_dep = authenticate_dependency or _default_authenticate
    mapper = error_mapper or ErrorMapper()

    router = APIRouter()

    # Registry process-local: handle_id -> (tenant_id, StressTestHandle).
    # Ghi chú: KHÔNG chia sẻ giữa các worker; chỉ dùng cho MVP self-hosted.
    _handles: dict[str, tuple[str, StressTestHandle]] = {}

    def _progress_payload(handle_id: str, handle: StressTestHandle) -> dict:
        task = getattr(handle, "_task", None)
        done = bool(task.done()) if task is not None else True
        return {
            "handle_id": handle_id,
            "completed": handle.completed,
            "total": handle.total,
            "cancelled": handle.cancelled,
            "done": done,
        }

    def _lookup(handle_id: str, tenant: Tenant) -> StressTestHandle | None:
        entry = _handles.get(handle_id)
        if entry is None or entry[0] != tenant.tenant_id:
            # Cách ly tenant: không tiết lộ handle thuộc tenant khác.
            return None
        return entry[1]

    @router.post("/v1/console/stress")
    async def start_stress(  # type: ignore[no-untyped-def]
        request: Request,
        tenant: Tenant = Depends(auth_dep),
    ):
        request_id = _request_id_of(request)
        body, error = await _read_json_body(request, mapper)
        if error is not None:
            return error

        request_body = body.get("request") if isinstance(body, dict) else None
        if not isinstance(request_body, dict):
            return _openai_error_response(
                mapper,
                message="Field 'request' (an OpenAI-compatible request body) is required.",
                error_type="invalid_request_error",
                http_status=400,
                request_id=request_id,
                code="missing_request",
                param="request",
            )

        n = body.get("n")
        duplicate_ratio = body.get("duplicate_ratio", 0.0)
        concurrency = body.get("concurrency", 1)
        try:
            handle = await stress_runner.run(
                request_body, tenant, n, duplicate_ratio, concurrency
            )
        except StressParamError as exc:
            return _openai_error_response(
                mapper,
                message=str(exc) or "Invalid stress-test parameters.",
                error_type="invalid_request_error",
                http_status=400,
                request_id=request_id,
                code="invalid_request",
            )
        except Exception:  # noqa: BLE001
            return _internal_error_response(mapper, request_id)

        handle_id = uuid.uuid4().hex
        _handles[handle_id] = (tenant.tenant_id, handle)
        return JSONResponse(
            status_code=202, content=_progress_payload(handle_id, handle)
        )

    @router.get("/v1/console/stress/{handle_id}")
    async def get_stress_progress(  # type: ignore[no-untyped-def]
        handle_id: str,
        request: Request,
        tenant: Tenant = Depends(auth_dep),
    ):
        request_id = _request_id_of(request)
        handle = _lookup(handle_id, tenant)
        if handle is None:
            return _openai_error_response(
                mapper,
                message=f"Stress test '{handle_id}' not found.",
                error_type="not_found_error",
                http_status=404,
                request_id=request_id,
                code="stress_not_found",
            )
        return JSONResponse(
            status_code=200, content=_progress_payload(handle_id, handle)
        )

    @router.post("/v1/console/stress/{handle_id}/cancel")
    async def cancel_stress(  # type: ignore[no-untyped-def]
        handle_id: str,
        request: Request,
        tenant: Tenant = Depends(auth_dep),
    ):
        request_id = _request_id_of(request)
        handle = _lookup(handle_id, tenant)
        if handle is None:
            return _openai_error_response(
                mapper,
                message=f"Stress test '{handle_id}' not found.",
                error_type="not_found_error",
                http_status=404,
                request_id=request_id,
                code="stress_not_found",
            )
        try:
            report = await stress_runner.cancel(handle)
        except Exception:  # noqa: BLE001
            return _internal_error_response(mapper, request_id)
        return JSONResponse(status_code=200, content=_json_safe(asdict(report)))

    return router


# ---------------------------------------------------------------------------
# Settings_API (R8, R9)
# ---------------------------------------------------------------------------


def _build_provider_profile(body: Any) -> tuple[ProviderProfile, dict[str, str]]:
    """Dựng ``ProviderProfile`` + ``key_values`` từ body JSON của Settings_API.

    Các trường chuỗi bắt buộc (``profile_id``/``provider_type``/``base_url``) được
    lấy với mặc định rỗng để SettingsService tự phát hiện thiếu trường và từ chối
    (R8.5) thay vì API tự validate. Giá trị key (``key_values``) KHÔNG bao giờ
    được ghi log hay dội lại trong phản hồi (R9.4).

    Raises:
        ValueError/TypeError: khi cấu trúc ``keys``/``key_values`` sai kiểu.
    """
    data = body if isinstance(body, dict) else {}

    raw_keys = data.get("keys", []) or []
    if not isinstance(raw_keys, list):
        raise ValueError("Field 'keys' must be a list of key entries.")

    entries: list[ProviderKeyEntry] = []
    for item in raw_keys:
        if not isinstance(item, dict):
            raise ValueError("Each entry in 'keys' must be an object.")
        entries.append(
            ProviderKeyEntry(
                key_id=str(item.get("key_id", "")),
                quota=int(item.get("quota", 0)),
                fallback_order=int(item.get("fallback_order", 0)),
            )
        )

    raw_key_values = data.get("key_values", {}) or {}
    if not isinstance(raw_key_values, dict):
        raise ValueError("Field 'key_values' must be an object mapping key_id to value.")
    key_values = {str(k): str(v) for k, v in raw_key_values.items()}

    profile = ProviderProfile(
        profile_id=str(data.get("profile_id", "") or ""),
        provider_type=str(data.get("provider_type", "") or ""),
        base_url=str(data.get("base_url", "") or ""),
        keys=entries,
    )
    return profile, key_values


def create_settings_router(
    settings_service: Any,
    authenticate_dependency: AuthenticateDependency | None = None,
    error_mapper: ErrorMapper | None = None,
) -> APIRouter:
    """Tạo router cho Settings_API (Provider/Key) (R8, R9).

    Endpoints:
      - ``POST /v1/console/settings/providers``               : tạo/lưu Provider_Profile.
      - ``GET  /v1/console/settings/providers/{profile_id}``  : trả view đã che key.

    POST xây ``ProviderProfile`` từ body và gọi ``save_profile``. Khi thiếu trường
    bắt buộc (``SaveResult.ok == False``) -> 400 ``invalid_request_error`` nêu rõ
    trường bị thiếu, TUYỆT ĐỐI KHÔNG dội lại giá trị key (R8.5, R9.4). Thành công
    -> trả về ``ProviderProfileView`` (key đã che ``••••abcd`` — R9.2).

    GET trả view đã che; profile không tồn tại -> 404 ``not_found_error``.
    """
    auth_dep = authenticate_dependency or _default_authenticate
    mapper = error_mapper or ErrorMapper()

    router = APIRouter()

    @router.post("/v1/console/settings/providers")
    async def save_provider(  # type: ignore[no-untyped-def]
        request: Request,
        tenant: Tenant = Depends(auth_dep),
    ):
        request_id = _request_id_of(request)
        body, error = await _read_json_body(request, mapper)
        if error is not None:
            return error

        try:
            profile, key_values = _build_provider_profile(body)
        except (ValueError, TypeError):
            # Cấu trúc keys/key_values sai kiểu -> 400; KHÔNG dội lại giá trị key.
            return _openai_error_response(
                mapper,
                message="Invalid Provider_Profile payload structure.",
                error_type="invalid_request_error",
                http_status=400,
                request_id=request_id,
                code="invalid_request",
            )

        try:
            result = settings_service.save_profile(profile, key_values)
        except Exception:  # noqa: BLE001
            return _internal_error_response(mapper, request_id)

        if not result.ok:
            # R8.5: nêu rõ trường bắt buộc bị thiếu, không lộ bất kỳ giá trị key nào.
            message = result.error or "Provider_Profile is missing required fields."
            param = ", ".join(result.missing_fields) if result.missing_fields else None
            return _openai_error_response(
                mapper,
                message=message,
                error_type="invalid_request_error",
                http_status=400,
                request_id=request_id,
                code="missing_required_fields",
                param=param,
            )

        # Thành công: trả view đã che (không bao giờ chứa giá trị key đầy đủ - R9.2).
        try:
            view = settings_service.get_profile_masked(result.profile_id)
            return JSONResponse(status_code=200, content=_json_safe(asdict(view)))
        except KeyError:
            return JSONResponse(
                status_code=200,
                content={"profile_id": result.profile_id, "ok": True},
            )

    @router.get("/v1/console/settings/providers/{profile_id}")
    async def get_provider(  # type: ignore[no-untyped-def]
        profile_id: str,
        request: Request,
        tenant: Tenant = Depends(auth_dep),
    ):
        request_id = _request_id_of(request)
        try:
            view = settings_service.get_profile_masked(profile_id)
        except KeyError:
            return _openai_error_response(
                mapper,
                message=f"Provider profile '{profile_id}' not found.",
                error_type="not_found_error",
                http_status=404,
                request_id=request_id,
                code="profile_not_found",
            )
        except Exception:  # noqa: BLE001
            return _internal_error_response(mapper, request_id)
        return JSONResponse(status_code=200, content=_json_safe(asdict(view)))

    return router


# ---------------------------------------------------------------------------
# Savings_API (R13)
# ---------------------------------------------------------------------------


# Kiểu nguồn trace cho Savings: (tenant_id, window_start, window_end) -> Iterable[DecisionTrace].
# Có thể là hàm đồng bộ hoặc coroutine. Khi None, Savings trả về empty state (R13.6).
SavingsTraceSource = Callable[
    [str, datetime, datetime],
    "Iterable[DecisionTrace] | Awaitable[Iterable[DecisionTrace]]",
]


def _parse_iso_datetime(value: str) -> datetime:
    """Phân tích chuỗi ISO-8601 thành ``datetime`` (chấp nhận hậu tố 'Z')."""
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def create_savings_router(
    savings_aggregator: Any,
    trace_source: SavingsTraceSource | None = None,
    authenticate_dependency: AuthenticateDependency | None = None,
    error_mapper: ErrorMapper | None = None,
) -> APIRouter:
    """Tạo router cho Savings_API (`GET /v1/console/savings`) (R13).

    Query params:
      - ``window_start`` / ``window_end`` : mốc thời gian ISO-8601 (tùy chọn).
        Thiếu -> dùng ``datetime.min``/``datetime.max`` để bao trọn dữ liệu.

    Nguồn trace được tiêm qua ``trace_source(tenant_id, window_start, window_end)``.
    Khi KHÔNG có nguồn (chưa có API liệt kê toàn bộ trace), endpoint trả về
    ``SavingsSummary`` rỗng (empty state — R13.6) thay vì bịa số liệu.

    Trả về view-model ``SavingsView`` (luôn kèm ``quality_display`` để mỗi con số
    tiết kiệm đi cùng chỉ báo chất lượng — R6/R13.3).
    """
    auth_dep = authenticate_dependency or _default_authenticate
    mapper = error_mapper or ErrorMapper()

    router = APIRouter()

    @router.get("/v1/console/savings")
    async def get_savings(  # type: ignore[no-untyped-def]
        request: Request,
        tenant: Tenant = Depends(auth_dep),
    ):
        request_id = _request_id_of(request)
        raw_start = request.query_params.get("window_start")
        raw_end = request.query_params.get("window_end")
        try:
            window_start = _parse_iso_datetime(raw_start) if raw_start else datetime.min
            window_end = _parse_iso_datetime(raw_end) if raw_end else datetime.max
        except (ValueError, TypeError):
            return _openai_error_response(
                mapper,
                message="Query params 'window_start'/'window_end' must be ISO-8601 datetimes.",
                error_type="invalid_request_error",
                http_status=400,
                request_id=request_id,
                code="invalid_request",
            )

        traces: Iterable[DecisionTrace] = []
        try:
            if trace_source is not None:
                produced = trace_source(tenant.tenant_id, window_start, window_end)
                if inspect.isawaitable(produced):
                    produced = await produced
                traces = list(produced)  # type: ignore[arg-type]

            summary = savings_aggregator.aggregate(traces, window_start, window_end)
            view = build_savings_view(summary)
        except Exception:  # noqa: BLE001 - lỗi nội bộ -> 500 an toàn
            return _internal_error_response(mapper, request_id)

        return JSONResponse(status_code=200, content=_json_safe(asdict(view)))

    return router


# ---------------------------------------------------------------------------
# Đăng ký gộp các router Console vào FastAPI app (R15.1, R15.5)
# ---------------------------------------------------------------------------


def register_console_routers(
    app: Any,
    *,
    trace_store: TraceStore | None = None,
    comparison_engine: Any = None,
    stress_runner: Any = None,
    settings_service: Any = None,
    savings_aggregator: Any = None,
    savings_trace_source: SavingsTraceSource | None = None,
    authenticate_dependency: AuthenticateDependency | None = None,
    error_mapper: ErrorMapper | None = None,
) -> None:
    """Đăng ký các router Console_Backend vào ``app`` khi phụ thuộc được cung cấp.

    Chỉ những router có phụ thuộc tương ứng (khác None) mới được đăng ký; nếu
    không cung cấp gì, KHÔNG thêm route Console nào và hành vi ``/v1/*`` hiện có
    giữ nguyên (R15.5). Mọi router dùng chung một ``Error_Mapper`` và cùng một
    dependency xác thực (chính là ``_authenticate`` thật của gateway) để thực thi
    xác thực Virtual_Key như các route ``/v1/*`` (R8/R2).
    """
    mapper = error_mapper or ErrorMapper()

    if trace_store is not None:
        app.include_router(
            create_trace_router(trace_store, authenticate_dependency, mapper)
        )
    if comparison_engine is not None:
        app.include_router(
            create_comparison_router(comparison_engine, authenticate_dependency, mapper)
        )
    if stress_runner is not None:
        app.include_router(
            create_stress_router(stress_runner, authenticate_dependency, mapper)
        )
    if settings_service is not None:
        app.include_router(
            create_settings_router(settings_service, authenticate_dependency, mapper)
        )
    if savings_aggregator is not None:
        app.include_router(
            create_savings_router(
                savings_aggregator,
                savings_trace_source,
                authenticate_dependency,
                mapper,
            )
        )
