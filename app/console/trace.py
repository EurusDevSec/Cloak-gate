"""Trace_Recorder, Secret_Redactor và Trace_Store (R1, R2, R3).

Module này sẽ hiện thực việc thu thập sự kiện từng stage, lắp ráp thành
`DecisionTrace`, che bí mật Provider_Key trước khi lưu, và lưu/đọc trace theo
Tenant + retention. Hiện là stub — logic được bổ sung ở các task sau.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from typing import (
    Any,
    Awaitable,
    Callable,
    Iterable,
    Literal,
    Protocol,
    runtime_checkable,
)

from app.console.models import DecisionTrace, StageName, StageRecord, TraceSummary

__all__ = [
    "DecisionTrace",
    "StageRecord",
    "TraceSummary",
    "TraceStore",
    "SecretRedactor",
    "TraceBuilder",
    "TraceRecorder",
]

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Trace_Store (R2)
# ---------------------------------------------------------------------------

# Tiền tố khóa Redis theo Tenant để cách ly (R2.5). Định dạng đầy đủ:
#   tenant:{tenant_id}:trace:{request_id}
_TRACE_KEY_TEMPLATE = "tenant:{tenant_id}:trace:{request_id}"

# Retention mặc định tính bằng giây (R2.4). Cấu hình qua ``trace_retention_s``.
DEFAULT_TRACE_RETENTION_S = 86400


@runtime_checkable
class RedisClient(Protocol):
    """Giao diện tối thiểu của một Redis client bất đồng bộ cho Trace_Store.

    Chỉ khai báo đúng các phương thức cần dùng nên dễ mock trong test. Tương
    thích với ``redis.asyncio.Redis`` của redis-py và tái dùng được instance
    của Semantic_Cache.
    """

    async def set(self, key: str, value: Any, *, ex: int | None = None) -> Any:  # pragma: no cover - protocol
        ...

    async def get(self, key: str) -> Any:  # pragma: no cover - protocol
        ...


def _as_text(value: Any) -> str:
    """Chuẩn hóa giá trị Redis (str/bytes) về ``str``."""
    if isinstance(value, bytes):
        return value.decode("utf-8")
    return value


def _normalize_now(now: datetime, created_at: datetime) -> datetime:
    """Chuẩn hóa ``now`` để so sánh an toàn với ``created_at`` (aware/naive)."""
    if created_at.tzinfo is None and now.tzinfo is not None:
        return now.replace(tzinfo=None)
    if created_at.tzinfo is not None and now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now


class TraceStore:
    """Lưu/đọc Decision_Trace theo Tenant + retention (R2).

    Tham số:
      - ``redis``              : Redis client bất đồng bộ (tiêm/mock được). Nếu
        None, dùng kho in-memory (``dict``) làm fallback — hữu ích cho test và
        môi trường không có Redis.
      - ``default_retention_s``: retention mặc định (giây) khi ``put`` không nêu
        rõ. Mặc định 86400s (cấu hình ``trace_retention_s``).

    Cách ly Tenant (R2.5): MỌI khóa Redis đều mang tiền tố
    ``tenant:{tenant_id}:trace:`` và ``tenant_id`` lưu trong trace được kiểm tra
    lại khi đọc, nên ``get`` không bao giờ chạm tới trace của Tenant khác.

    Retention (R2.4): trace quá hạn (``now - created_at >= retention_s``) bị loại
    khỏi kết quả truy vấn nhưng KHÔNG bị xóa vật lý — dữ liệu vẫn giữ lại để kiểm
    toán/khôi phục. Vì vậy Trace_Store không đặt TTL hết hạn của Redis.
    """

    def __init__(
        self,
        redis: RedisClient | None = None,
        *,
        default_retention_s: int = DEFAULT_TRACE_RETENTION_S,
    ) -> None:
        self._redis = redis
        self._default_retention_s = default_retention_s
        # Kho in-memory fallback: khóa -> payload JSON (đồng nhất với Redis).
        self._memory: dict[str, str] = {}

    # -- API công khai -----------------------------------------------------------

    async def put(self, trace: DecisionTrace, retention_s: int) -> None:
        """Lưu ``trace`` kèm ``retention_s``. Khóa mang tiền tố tenant (R2.5).

        Retention được lưu cùng trace để ``get`` lọc logic theo tuổi trace. Không
        đặt TTL hết hạn của Redis để đảm bảo dữ liệu quá hạn vẫn được giữ lại
        (không xóa vật lý — R2.4).
        """
        retention = retention_s if retention_s is not None else self._default_retention_s
        key = self._make_key(trace.tenant_id, trace.request_id)
        payload = self._serialize(trace, retention)

        if self._redis is None:
            self._memory[key] = payload
            return

        # ``ex=None``: không đặt TTL hết hạn để giữ trace quá hạn cho kiểm toán.
        await self._maybe_await(self._redis.set(key, payload, ex=None))

    async def get(
        self,
        request_id: str,
        tenant_id: str,
        *,
        now: datetime | None = None,
    ) -> DecisionTrace | None:
        """Trả trace CHỈ khi thuộc đúng Tenant VÀ chưa hết retention (R2.4, R2.5).

        Trả None khi: không tồn tại, sai Tenant, hoặc tuổi trace >= retention_s
        (``now - created_at >= retention_s``). Trace quá hạn vẫn nằm trong kho
        (không xóa vật lý).
        """
        key = self._make_key(tenant_id, request_id)

        if self._redis is None:
            raw = self._memory.get(key)
        else:
            raw = await self._maybe_await(self._redis.get(key))

        if raw is None:
            return None

        decoded = self._deserialize(_as_text(raw))
        if decoded is None:
            return None
        trace, retention_s = decoded

        # Cách ly Tenant lần hai: bỏ qua trace không đúng Tenant (R2.5).
        if trace.tenant_id != tenant_id:
            return None

        # Lọc retention logic (R2.4): loại trace quá hạn khỏi kết quả.
        current = now if now is not None else datetime.now(timezone.utc)
        current = _normalize_now(current, trace.created_at)
        age_s = (current - trace.created_at).total_seconds()
        if age_s >= retention_s:
            return None

        return trace

    # -- Nội bộ ------------------------------------------------------------------

    def _make_key(self, tenant_id: str, request_id: str) -> str:
        """Sinh khóa Redis trong phạm vi Tenant (R2.5)."""
        return _TRACE_KEY_TEMPLATE.format(tenant_id=tenant_id, request_id=request_id)

    @staticmethod
    async def _maybe_await(value: Any) -> Any:
        """Cho phép client trả về giá trị đồng bộ (mock) hoặc awaitable (redis thật)."""
        if isinstance(value, Awaitable):
            return await value
        return value

    @staticmethod
    def _serialize(trace: DecisionTrace, retention_s: int) -> str:
        """Tuần tự hóa DecisionTrace + retention thành JSON để lưu trữ."""
        return json.dumps(
            {
                "retention_s": retention_s,
                "trace": {
                    "request_id": trace.request_id,
                    "tenant_id": trace.tenant_id,
                    "mode": trace.mode,
                    "created_at": trace.created_at.isoformat(),
                    "stages": [
                        {
                            "stage": s.stage,
                            "status": s.status,
                            "reason": s.reason,
                            "metrics": s.metrics,
                        }
                        for s in trace.stages
                    ],
                    "summary": {
                        "provider_calls": trace.summary.provider_calls,
                        "estimated_cost_usd": trace.summary.estimated_cost_usd,
                        "latency_ms": trace.summary.latency_ms,
                    },
                },
            },
            ensure_ascii=False,
        )

    @staticmethod
    def _deserialize(raw: str) -> tuple[DecisionTrace, int] | None:
        """Giải mã JSON thành ``(DecisionTrace, retention_s)``.

        Trả None nếu dữ liệu hỏng để ``get`` coi như không tìm thấy (không ném lỗi).
        """
        try:
            data = json.loads(raw)
            t = data["trace"]
            summary = TraceSummary(
                provider_calls=int(t["summary"]["provider_calls"]),
                estimated_cost_usd=float(t["summary"]["estimated_cost_usd"]),
                latency_ms=float(t["summary"]["latency_ms"]),
            )
            stages = [
                StageRecord(
                    stage=s["stage"],
                    status=s["status"],
                    reason=s.get("reason"),
                    metrics=s.get("metrics") or {},
                )
                for s in t["stages"]
            ]
            trace = DecisionTrace(
                request_id=t["request_id"],
                tenant_id=t["tenant_id"],
                mode=t["mode"],
                created_at=datetime.fromisoformat(t["created_at"]),
                stages=stages,
                summary=summary,
            )
            return trace, int(data["retention_s"])
        except Exception:  # noqa: BLE001 - dữ liệu hỏng không làm gián đoạn truy vấn
            logger.warning("Bỏ qua trace không giải mã được", exc_info=True)
            return None


# ---------------------------------------------------------------------------
# Secret_Redactor (R3)
# ---------------------------------------------------------------------------

# Chuỗi che dùng chung: bốn dấu chấm tròn + tối đa 4 ký tự cuối (dạng ``••••abcd``)
# thống nhất với ``MaskedKeyView`` trong models.py (R9.2).
MASK_PREFIX = "••••"

# Token che dùng cho các trường nhạy cảm (stack trace / cấu hình nội bộ chứa bí
# mật) mà toàn bộ giá trị bị loại khỏi trace theo R3.5.
REDACTED_TOKEN = "[REDACTED]"

# Chiến lược (2): regex các mẫu Provider_Key phổ biến của các Provider tương
# thích OpenAI. Chỉ phần khớp bị thay bằng chuỗi che, phần văn bản còn lại giữ
# nguyên (R3.3).
_KEY_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"sk-[A-Za-z0-9_\-]{8,}"),        # OpenAI / Anthropic (sk-, sk-ant-, sk-proj-)
    re.compile(r"AIza[A-Za-z0-9_\-]{10,}"),      # Google / Gemini
    re.compile(r"gsk_[A-Za-z0-9]{16,}"),         # Groq
    re.compile(r"glm-[A-Za-z0-9]{16,}"),         # GLM / Zhipu (dạng token)
)

# Tên trường (key trong dict) mang stack trace hoặc cấu hình nội bộ chứa bí mật.
# Toàn bộ giá trị của các trường này bị loại khỏi trace (R3.5), không chỉ che
# theo mẫu — vì stack trace/cấu hình có thể chứa bí mật ở định dạng bất kỳ.
_SENSITIVE_FIELD_NAMES = frozenset(
    {
        "authorization",
        "api_key",
        "apikey",
        "provider_key",
        "providerkey",
        "provider_keys",
        "secret",
        "secrets",
        "password",
        "passwd",
        "token",
        "access_token",
        "refresh_token",
        "traceback",
        "stack_trace",
        "stacktrace",
        "stack",
        "exc_info",
    }
)


class SecretRedactor:
    """Che mọi giá trị Provider_Key khỏi nội dung ghi vào Decision_Trace / log (R3).

    Áp dụng đồng thời hai chiến lược:

    1. So khớp danh sách secret đã biết do ``SecretManager`` cung cấp (thay mọi
       lần xuất hiện chính xác của giá trị bí mật bằng chuỗi che).
    2. So khớp regex các mẫu key phổ biến (``sk-...`` cho OpenAI, ``AIza...`` cho
       Google/Gemini, v.v.).

    Ngoài ra loại bỏ hoàn toàn giá trị của các trường mang stack trace / cấu hình
    nội bộ chứa bí mật (R3.5).

    Nguyên tắc an toàn (R3.4): ``redact`` KHÔNG BAO GIỜ ném lỗi hay từ chối
    payload. Kể cả khi sau khi che vẫn còn một mẫu khớp Provider_Key, phương thức
    vẫn trả về một payload lưu được.
    """

    def redact(self, payload: Any, known_secrets: Iterable[str]) -> Any:
        """Trả về ``payload`` đã che mọi giá trị Provider_Key.

        Đệ quy xử lý dict, list/tuple/set, và chuỗi lồng nhau. Các kiểu vô hại
        (số, bool, None) được giữ nguyên. Không bao giờ ném lỗi (R3.4).
        """
        try:
            secrets = self._prepare_secrets(known_secrets)
            return self._redact_value(payload, secrets, in_sensitive=False)
        except Exception:  # noqa: BLE001 - fail-safe tuyệt đối (R3.4)
            # Không để bất kỳ lỗi nào làm trace bị từ chối (R3.4). Nếu không thể
            # che an toàn, trả về token che thay vì rò rỉ nội dung gốc.
            return REDACTED_TOKEN

    # ------------------------------------------------------------------
    # Nội bộ
    # ------------------------------------------------------------------

    def _prepare_secrets(self, known_secrets: Iterable[str]) -> list[str]:
        """Chuẩn hóa danh sách secret: bỏ rỗng/trùng, sắp giảm dần theo độ dài.

        Sắp theo độ dài giảm dần để secret dài được thay trước, tránh trường hợp
        một secret là tiền tố của secret khác bị che thiếu.
        """
        seen: set[str] = set()
        result: list[str] = []
        if not known_secrets:
            return result
        for secret in known_secrets:
            if isinstance(secret, str) and secret and secret not in seen:
                seen.add(secret)
                result.append(secret)
        result.sort(key=len, reverse=True)
        return result

    def _redact_value(self, value: Any, secrets: list[str], in_sensitive: bool) -> Any:
        """Đệ quy che giá trị theo kiểu dữ liệu."""
        if isinstance(value, str):
            if in_sensitive:
                return REDACTED_TOKEN
            return self._redact_string(value, secrets)

        if isinstance(value, dict):
            redacted: dict[Any, Any] = {}
            for key, item in value.items():
                sensitive = in_sensitive or self._is_sensitive_key(key)
                redacted[key] = self._redact_value(item, secrets, sensitive)
            return redacted

        if isinstance(value, list):
            return [self._redact_value(item, secrets, in_sensitive) for item in value]

        if isinstance(value, tuple):
            return tuple(self._redact_value(item, secrets, in_sensitive) for item in value)

        if isinstance(value, (set, frozenset)):
            redacted_items = {
                self._redact_value(item, secrets, in_sensitive) for item in value
            }
            return type(value)(redacted_items)

        # Số, bool, None và các kiểu không chứa bí mật -> giữ nguyên.
        return value

    def _redact_string(self, text: str, secrets: list[str]) -> str:
        """Che một chuỗi bằng cả hai chiến lược (secret đã biết + regex)."""
        result = text
        # Chiến lược (1): thay mọi lần xuất hiện chính xác của secret đã biết.
        for secret in secrets:
            if secret in result:
                result = result.replace(secret, self._mask(secret))
        # Chiến lược (2): thay các phần khớp mẫu key phổ biến.
        for pattern in _KEY_PATTERNS:
            result = pattern.sub(lambda m: self._mask(m.group(0)), result)
        return result

    @staticmethod
    def _mask(secret: str) -> str:
        """Trả về chuỗi che: ``••••`` + tối đa 4 ký tự cuối của bí mật."""
        if len(secret) <= 4:
            return MASK_PREFIX
        return MASK_PREFIX + secret[-4:]

    @staticmethod
    def _is_sensitive_key(key: Any) -> bool:
        """True nếu tên trường mang stack trace / cấu hình bí mật (R3.5)."""
        if not isinstance(key, str):
            return False
        return key.strip().lower() in _SENSITIVE_FIELD_NAMES


# ---------------------------------------------------------------------------
# Trace_Recorder (R1, R3)
# ---------------------------------------------------------------------------

# Nguồn cung cấp secret đã biết: hoặc một iterable trực tiếp, hoặc một callable
# trả về iterable (ví dụ ``SecretManager.list_secret_values``). Cho phép inject
# lười (lazy) để mỗi lần finalize lấy danh sách secret mới nhất.
KnownSecretsSource = Callable[[], Iterable[str]] | Iterable[str] | None

# Các trạng thái stage hợp lệ dùng chung.
_CACHE_HIT = "hit"
_CACHE_MISS = "miss"

# Tên trường trong metrics của router có thể vô tình mang giá trị key thật.
# Trace_Recorder chỉ chấp nhận ``key_id`` cho router; các trường này bị loại bỏ
# ngay khi ghi để bảo đảm giá trị Provider_Key không bao giờ đi vào trace (R3.1).
_ROUTER_FORBIDDEN_FIELDS = frozenset(
    {
        "key",
        "key_value",
        "api_key",
        "apikey",
        "provider_key",
        "providerkey",
        "secret",
        "value",
    }
)


def cache_status_for(similarity: float, threshold: float) -> Literal["hit", "miss"]:
    """Áp quy tắc hit theo ngưỡng cosine (R1.4).

    Trả ``"hit"`` khi ``similarity >= threshold`` (kể cả khi cả hai bằng 0.0),
    ngược lại ``"miss"``.
    """
    return _CACHE_HIT if similarity >= threshold else _CACHE_MISS


def compression_ratio(tokens_before: int, tokens_after: int) -> float:
    """Tính tỷ lệ nén thực từ số token trước/sau (R1.7, R1.8).

    Trả ``tokens_after / tokens_before`` khi cả hai dương (thuộc (0.0, 1.0] nếu
    ``tokens_after <= tokens_before``). Trả đúng ``0.0`` khi nén thất bại hoặc
    tạo ra 0 token (``tokens_after <= 0`` hoặc ``tokens_before <= 0``) — chấp
    nhận giá trị nằm ngoài khoảng (0.0, 1.0] theo R1.8.
    """
    if tokens_before <= 0 or tokens_after <= 0:
        return 0.0
    return tokens_after / tokens_before


class TraceBuilder:
    """Tích lũy StageRecord + metadata của một request để lắp ráp DecisionTrace.

    Được ``TraceRecorder.start`` tạo ra và gắn với ``request_id``/``tenant_id``.
    Các stage được thêm dần qua ``TraceRecorder.record_stage``; khi hoàn tất,
    ``build`` tạo ra một ``DecisionTrace`` bất biến kèm ``TraceSummary``.
    """

    def __init__(
        self,
        request_id: str,
        tenant_id: str,
        mode: Literal["baseline", "optimized"],
        created_at: datetime,
    ) -> None:
        self.request_id = request_id
        self.tenant_id = tenant_id
        self.mode = mode
        self.created_at = created_at
        self.stages: list[StageRecord] = []

    def add_stage(self, record: StageRecord) -> None:
        """Thêm một StageRecord vào builder (theo thứ tự xử lý của pipeline)."""
        self.stages.append(record)

    def build(self, summary: TraceSummary) -> DecisionTrace:
        """Lắp ráp một ``DecisionTrace`` từ metadata + stages đã tích lũy."""
        return DecisionTrace(
            request_id=self.request_id,
            tenant_id=self.tenant_id,
            mode=self.mode,
            created_at=self.created_at,
            stages=list(self.stages),
            summary=summary,
        )


class TraceRecorder:
    """Thu thập sự kiện từng stage và lắp ráp thành ``DecisionTrace`` (R1, R3).

    Tham số khởi tạo (tiêm phụ thuộc để dễ test):
      - ``store``        : ``TraceStore`` để lưu trace đã che bí mật.
      - ``redactor``     : ``SecretRedactor`` chạy trước khi lưu (R3).
      - ``retention_s``  : retention khi lưu (giây), mặc định 86400.
      - ``known_secrets``: iterable secret đã biết hoặc callable trả về iterable
        (ví dụ từ ``SecretManager``). Được giải quyết lười mỗi lần ``finalize``.

    Trace_Recorder KHÔNG bao giờ nhận hay lưu giá trị Provider_Key; Router chỉ
    cung cấp ``key_id`` (R3.1). ``finalize`` chạy Secret_Redactor trên toàn bộ
    nội dung trace trước khi lưu, và nuốt mọi lỗi lưu trữ để không gián đoạn
    request chính (R2.6).
    """

    def __init__(
        self,
        store: TraceStore,
        redactor: SecretRedactor,
        *,
        retention_s: int = DEFAULT_TRACE_RETENTION_S,
        known_secrets: KnownSecretsSource = None,
    ) -> None:
        self._store = store
        self._redactor = redactor
        self._retention_s = retention_s
        self._known_secrets = known_secrets

    # -- API công khai -----------------------------------------------------------

    def start(
        self,
        request_id: str,
        tenant_id: str,
        mode: Literal["baseline", "optimized"],
    ) -> TraceBuilder:
        """Khởi tạo một ``TraceBuilder`` gắn với ``request_id`` và Tenant (R1.1)."""
        return TraceBuilder(
            request_id=request_id,
            tenant_id=tenant_id,
            mode=mode,
            created_at=datetime.now(timezone.utc),
        )

    def record_stage(
        self,
        builder: TraceBuilder,
        stage: StageName,
        status: str,
        reason: str | None = None,
        metrics: dict | None = None,
    ) -> None:
        """Ghi trạng thái + số liệu thật cho một stage (applied/skipped/hit/miss).

        Số liệu (``metrics``) đến từ đối tượng kết quả thật của stage (R1.11).
        Với stage ``router``, mọi trường có thể chứa giá trị key thật bị loại bỏ
        — chỉ ``key_id`` được giữ lại (R3.1). Với ``prompt_compressor``, tỷ lệ
        nén được chuẩn hóa về 0.0 khi nén thất bại/0 token (R1.8).
        """
        safe_metrics = dict(metrics) if metrics else {}

        if stage == "router":
            safe_metrics = self._sanitize_router_metrics(safe_metrics)
        elif stage == "prompt_compressor":
            safe_metrics = self._normalize_compression_metrics(safe_metrics)

        builder.add_stage(
            StageRecord(
                stage=stage,
                status=status,
                reason=reason,
                metrics=safe_metrics,
            )
        )

    def record_cache_stage(
        self,
        builder: TraceBuilder,
        *,
        similarity: float,
        threshold: float,
        tokens_saved: int,
    ) -> None:
        """Tiện ích ghi stage Semantic_Cache áp đúng quy tắc hit (R1.3, R1.4).

        Suy ra ``status`` từ ``similarity``/``threshold`` bằng quy tắc
        ``similarity >= threshold`` -> ``"hit"`` (kể cả 0.0/0.0), rồi ghi kèm
        ``tokens_saved`` (số nguyên không âm).
        """
        status = cache_status_for(similarity, threshold)
        self.record_stage(
            builder,
            "semantic_cache",
            status,
            metrics={
                "similarity": similarity,
                "threshold": threshold,
                "tokens_saved": tokens_saved,
            },
        )

    async def finalize(self, builder: TraceBuilder, summary: TraceSummary) -> None:
        """Che bí mật (Secret_Redactor) rồi lưu vào Trace_Store (R2.6, R3).

        Mọi lỗi trong quá trình che/lưu bị nuốt và ghi log — KHÔNG re-raise — để
        luồng xử lý request chính không bao giờ bị gián đoạn vì lý do trace.
        """
        try:
            trace = builder.build(summary)
            redacted = self._redact_trace(trace)
            await self._store.put(redacted, self._retention_s)
        except Exception:  # noqa: BLE001 - fail-safe (R2.6)
            logger.warning(
                "Không lưu được Decision_Trace (bỏ qua để không gián đoạn request)",
                exc_info=True,
            )

    # -- Nội bộ ------------------------------------------------------------------

    def _sanitize_router_metrics(self, metrics: dict) -> dict:
        """Loại mọi trường có thể mang giá trị key thật khỏi metrics router (R3.1)."""
        return {
            k: v
            for k, v in metrics.items()
            if not (isinstance(k, str) and k.strip().lower() in _ROUTER_FORBIDDEN_FIELDS)
        }

    def _normalize_compression_metrics(self, metrics: dict) -> dict:
        """Chuẩn hóa ``ratio`` của Prompt_Compressor theo token trước/sau (R1.8)."""
        result = dict(metrics)
        if "tokens_before" in result and "tokens_after" in result:
            try:
                result["ratio"] = compression_ratio(
                    int(result["tokens_before"]),
                    int(result["tokens_after"]),
                )
            except (TypeError, ValueError):
                # Số token không hợp lệ -> coi như nén thất bại (R1.8).
                result["ratio"] = 0.0
        return result

    def _resolve_known_secrets(self) -> list[str]:
        """Giải quyết nguồn secret (iterable hoặc callable) thành danh sách str."""
        source = self._known_secrets
        if source is None:
            return []
        if callable(source):
            try:
                source = source()
            except Exception:  # noqa: BLE001 - không để lỗi nguồn secret chặn finalize
                logger.warning("Không lấy được danh sách secret đã biết", exc_info=True)
                return []
        return [s for s in source if isinstance(s, str) and s]

    def _redact_trace(self, trace: DecisionTrace) -> DecisionTrace:
        """Chạy Secret_Redactor trên nội dung trace, giữ nguyên cấu trúc (R3).

        Chỉ che các phần có thể chứa văn bản tự do/bí mật (``reason`` và
        ``metrics`` từng stage). Các trường định danh (``request_id``,
        ``tenant_id``, ``mode``, ``created_at``) và summary số học được giữ nguyên.
        """
        secrets = self._resolve_known_secrets()
        redacted_stages = [
            StageRecord(
                stage=s.stage,
                status=s.status,
                reason=self._redactor.redact(s.reason, secrets),
                metrics=self._redactor.redact(s.metrics, secrets),
            )
            for s in trace.stages
        ]
        return DecisionTrace(
            request_id=trace.request_id,
            tenant_id=trace.tenant_id,
            mode=trace.mode,
            created_at=trace.created_at,
            stages=redacted_stages,
            summary=trace.summary,
        )
