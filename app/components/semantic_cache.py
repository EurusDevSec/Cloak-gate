"""Semantic_Cache (R7).

Bộ nhớ đệm ngữ nghĩa dựa trên vector nhúng của prompt. Bám sát phần
"Semantic_Cache & Embedding_Engine (R7)" của design.md:

  - ``is_cacheable(body)``  : bỏ qua cache khi ``temperature > 0`` hoặc
    ``stream == true`` (R7.6).
  - ``lookup(...)``         : nhúng prompt, chỉ xét mục CÙNG Tenant và CHƯA hết
    TTL, chọn mục có Cosine_Similarity cao nhất; Hit khi cosine >= ngưỡng cấu
    hình (mặc định 0.92) (R7.2, R7.3). Miss khi dưới ngưỡng hoặc không có mục
    nào (R7.4). Lỗi Redis/Embedding -> Miss (fail-open) kèm ghi nhận metrics
    (R7.8).
  - ``store(...)``          : ghi mục cache trong phạm vi Tenant với TTL, tiền tố
    khóa ``tenant:{tenant_id}:cache:`` (R7.4, R7.5, R7.7).

Nguyên tắc cách ly Tenant (R7.5): MỌI khóa Redis đều mang tiền tố
``tenant:{tenant_id}:cache:`` và giá trị ``tenant_id`` lưu trong mục cache được
kiểm tra lại khi đọc, nên thao tác lookup/store không bao giờ chạm tới mục của
Tenant khác.

Thiết kế phụ thuộc:
- Redis client được TIÊM (injectable) và MOCKABLE qua giao diện ``RedisClient``.
  Việc import ``redis`` được bao bọc trong ``try/except`` (LAZY) để module vẫn
  import sạch ngay cả khi gói chưa được cài (ví dụ môi trường test).
- Embedding_Engine được tiêm để tính vector nhúng cục bộ (R7.1).
- Observability_Service (tùy chọn) để ghi nhận Cache_Hit/Cache_Miss và sự kiện
  lỗi fail-open (R7.8, R7.9).
"""

from __future__ import annotations

import json
import logging
import math
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Iterable, Protocol, runtime_checkable

from app.models.core import CacheEntry

logger = logging.getLogger(__name__)

# Tiền tố khóa Redis theo Tenant (R7.5). Định dạng đầy đủ:
#   tenant:{tenant_id}:cache:{entry_id}
_KEY_PREFIX_TEMPLATE = "tenant:{tenant_id}:cache:"

# Ngưỡng cosine mặc định (R7.3).
DEFAULT_CACHE_THRESHOLD = 0.92

# TTL mặc định tính bằng giây (R7.7).
DEFAULT_CACHE_TTL_S = 3600


# ---------------------------------------------------------------------------
# Giao diện phụ thuộc (tiêm được, mock được)
# ---------------------------------------------------------------------------


@runtime_checkable
class RedisClient(Protocol):
    """Giao diện tối thiểu của một Redis client bất đồng bộ.

    Chỉ khai báo đúng các phương thức Semantic_Cache cần dùng nên rất dễ mock
    trong test. Tương thích với ``redis.asyncio.Redis`` của redis-py.
    """

    async def set(self, key: str, value: Any, *, ex: int | None = None) -> Any:  # pragma: no cover - protocol
        ...

    async def get(self, key: str) -> Any:  # pragma: no cover - protocol
        ...

    async def keys(self, pattern: str) -> Iterable[Any]:  # pragma: no cover - protocol
        ...


@runtime_checkable
class Embedder(Protocol):
    """Giao diện tối thiểu của Embedding_Engine (R7.1)."""

    def embed(self, text: str) -> list[float]:  # pragma: no cover - protocol
        ...


@runtime_checkable
class MetricsSink(Protocol):
    """Giao diện tối thiểu của Observability_Service dùng cho cache (R7.8, R7.9)."""

    def inc_cache(self, result: str) -> None:  # pragma: no cover - protocol
        ...


# ---------------------------------------------------------------------------
# Kết quả lookup
# ---------------------------------------------------------------------------


@dataclass
class CacheResult:
    """Kết quả một lần tra cứu Semantic_Cache.

    - ``hit``        : True nếu là Cache_Hit (cosine >= ngưỡng).
    - ``response``   : payload đã lưu khi Hit; None khi Miss.
    - ``similarity`` : Cosine_Similarity của mục tốt nhất tìm thấy (None nếu không
      có mục nào hợp lệ hoặc xảy ra lỗi fail-open).
    - ``entry``      : mục cache tốt nhất (chỉ điền khi Hit) để phục vụ truy vết.
    """

    hit: bool
    response: dict | None = None
    similarity: float | None = None
    entry: CacheEntry | None = None

    @property
    def is_hit(self) -> bool:
        return self.hit


# ---------------------------------------------------------------------------
# Tiện ích nội bộ
# ---------------------------------------------------------------------------


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """Tính Cosine_Similarity giữa hai vector bằng Python thuần.

    Trả về giá trị trong khoảng [-1.0, 1.0]. Trả 0.0 cho vector rỗng, khác chiều,
    hoặc có chuẩn (norm) bằng 0 để tránh chia cho 0.
    """
    if not a or not b or len(a) != len(b):
        return 0.0

    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for x, y in zip(a, b):
        dot += x * y
        norm_a += x * x
        norm_b += y * y

    if norm_a <= 0.0 or norm_b <= 0.0:
        return 0.0

    return dot / (math.sqrt(norm_a) * math.sqrt(norm_b))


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


class SemanticCache:
    """Cache ngữ nghĩa theo Tenant, fail-open (R7).

    Tham số:
      - ``redis``        : Redis client bất đồng bộ (tiêm/mock được). Nếu None,
        cache hoạt động ở chế độ "không có kho lưu trữ": mọi lookup trả Miss và
        store là no-op (fail-open).
      - ``embedder``     : Embedding_Engine để nhúng prompt cục bộ (R7.1).
      - ``threshold``    : ngưỡng cosine quyết định Hit/Miss (mặc định 0.92).
      - ``default_ttl_s``: TTL mặc định cho mục cache (mặc định 3600s).
      - ``observability``: (tùy chọn) sink ghi nhận metrics cache hit/miss (R7.8, R7.9).
    """

    def __init__(
        self,
        redis: RedisClient | None,
        embedder: Embedder,
        *,
        threshold: float = DEFAULT_CACHE_THRESHOLD,
        default_ttl_s: int = DEFAULT_CACHE_TTL_S,
        observability: MetricsSink | None = None,
    ) -> None:
        self._redis = redis
        self._embedder = embedder
        self._threshold = threshold
        self._default_ttl_s = default_ttl_s
        self._obs = observability

    # -- Điều kiện cache ---------------------------------------------------------

    def is_cacheable(self, body: dict) -> bool:
        """Trả False nếu ``temperature > 0`` hoặc ``stream == true`` (R7.6).

        Request không xác định (temperature dương) hoặc streaming sẽ bỏ qua cả đọc
        lẫn ghi cache. ``body`` không phải dict cũng bị coi là không cache được.
        """
        if not isinstance(body, dict):
            return False

        temperature = body.get("temperature")
        if isinstance(temperature, (int, float)) and not isinstance(temperature, bool):
            if temperature > 0:
                return False

        if body.get("stream") is True:
            return False

        return True

    # -- Lookup ------------------------------------------------------------------

    async def lookup(self, tenant_id: str, prompt: str, now: datetime) -> CacheResult:
        """Tra cứu mục cache cùng Tenant, còn hạn, cosine cao nhất (R7.2–7.4, 7.7, 7.8).

        Quy trình:
          1. Nhúng ``prompt`` cục bộ.
          2. Đọc mọi mục cache thuộc đúng ``tenant_id`` (tiền tố khóa) — cách ly
             Tenant (R7.5).
          3. Loại mục đã hết TTL (R7.7).
          4. Chọn mục có Cosine_Similarity cao nhất (R7.2).
          5. Hit nếu cosine >= ngưỡng (R7.3); ngược lại Miss (R7.4).

        Lỗi Redis/Embedding -> Miss (fail-open) và ghi nhận metrics (R7.8).
        """
        if self._redis is None:
            # Không có kho lưu trữ: coi như Miss (fail-open), không gián đoạn.
            self._record_miss()
            return CacheResult(hit=False)

        try:
            query_vec = self._embedder.embed(prompt)
        except Exception:  # noqa: BLE001 - fail-open (R7.8)
            logger.exception("Embedding_Engine lỗi khi lookup, coi là Cache_Miss (fail-open)")
            self._record_miss()
            return CacheResult(hit=False)

        try:
            entries = await self._load_tenant_entries(tenant_id)
        except Exception:  # noqa: BLE001 - fail-open (R7.8)
            logger.exception("Redis lỗi khi lookup, coi là Cache_Miss (fail-open)")
            self._record_miss()
            return CacheResult(hit=False)

        best_entry: CacheEntry | None = None
        best_score = -1.0
        for entry in entries:
            # Cách ly Tenant lần hai: bỏ qua mục không đúng Tenant (R7.5).
            if entry.tenant_id != tenant_id:
                continue
            # Loại mục hết hạn TTL (R7.7).
            if entry.is_expired(_normalize_now(now, entry.created_at)):
                continue
            score = cosine_similarity(query_vec, entry.embedding)
            if score > best_score:
                best_score = score
                best_entry = entry

        if best_entry is not None and best_score >= self._threshold:
            # Cache_Hit (R7.3).
            self._record_hit()
            return CacheResult(
                hit=True,
                response=best_entry.response,
                similarity=best_score,
                entry=best_entry,
            )

        # Cache_Miss: dưới ngưỡng hoặc không có mục nào (R7.4).
        self._record_miss()
        return CacheResult(
            hit=False,
            similarity=best_score if best_entry is not None else None,
        )

    # -- Store -------------------------------------------------------------------

    async def store(
        self,
        tenant_id: str,
        prompt: str,
        response: dict,
        ttl_s: int | None = None,
        *,
        now: datetime | None = None,
    ) -> None:
        """Ghi mục cache trong phạm vi Tenant với TTL (R7.4, R7.5, R7.7).

        Khóa Redis mang tiền tố ``tenant:{tenant_id}:cache:`` để cách ly Tenant
        (R7.5). Mục cache tự hết hạn theo TTL của Redis (``ex``) và cũng lưu
        ``ttl_s`` để lookup lọc lại phòng khi Redis chưa kịp xóa (R7.7).

        Fail-open: lỗi Embedding/Redis chỉ được log, không ném ra ngoài để không
        làm gián đoạn việc xử lý request (R7.8).
        """
        if self._redis is None:
            return

        ttl = ttl_s if ttl_s is not None else self._default_ttl_s
        created_at = now if now is not None else datetime.now(timezone.utc)

        try:
            embedding = self._embedder.embed(prompt)
        except Exception:  # noqa: BLE001 - fail-open (R7.8)
            logger.exception("Embedding_Engine lỗi khi store, bỏ qua ghi cache (fail-open)")
            return

        entry = CacheEntry(
            tenant_id=tenant_id,
            embedding=embedding,
            prompt=prompt,
            response=response,
            created_at=created_at,
            ttl_s=ttl,
        )
        key = self._make_key(tenant_id)
        payload = self._serialize(entry)

        try:
            # TTL >= 1s cho Redis expiry; nếu ttl <= 0 thì không đặt ex (lưu không hạn).
            ex = ttl if ttl and ttl > 0 else None
            await self._redis.set(key, payload, ex=ex)
        except Exception:  # noqa: BLE001 - fail-open (R7.8)
            logger.exception("Redis lỗi khi store, bỏ qua ghi cache (fail-open)")

    # -- Nội bộ ------------------------------------------------------------------

    def _make_key(self, tenant_id: str) -> str:
        """Sinh khóa Redis duy nhất trong phạm vi Tenant (R7.5)."""
        prefix = _KEY_PREFIX_TEMPLATE.format(tenant_id=tenant_id)
        return f"{prefix}{uuid.uuid4().hex}"

    def _key_pattern(self, tenant_id: str) -> str:
        """Mẫu tìm mọi khóa cache của một Tenant (R7.5)."""
        return f"{_KEY_PREFIX_TEMPLATE.format(tenant_id=tenant_id)}*"

    async def _load_tenant_entries(self, tenant_id: str) -> list[CacheEntry]:
        """Đọc và giải mã mọi mục cache thuộc đúng ``tenant_id`` (R7.5)."""
        assert self._redis is not None  # đã kiểm tra ở lookup
        raw_keys = await self._maybe_await(self._redis.keys(self._key_pattern(tenant_id)))
        keys = [_as_text(k) for k in (raw_keys or [])]

        entries: list[CacheEntry] = []
        for key in keys:
            raw = await self._maybe_await(self._redis.get(key))
            if raw is None:
                continue
            entry = self._deserialize(_as_text(raw))
            if entry is not None:
                entries.append(entry)
        return entries

    @staticmethod
    async def _maybe_await(value: Any) -> Any:
        """Cho phép client trả về giá trị đồng bộ (mock) hoặc awaitable (redis thật)."""
        if isinstance(value, Awaitable):
            return await value
        return value

    @staticmethod
    def _serialize(entry: CacheEntry) -> str:
        """Tuần tự hóa CacheEntry thành JSON để lưu Redis."""
        return json.dumps(
            {
                "tenant_id": entry.tenant_id,
                "embedding": entry.embedding,
                "prompt": entry.prompt,
                "response": entry.response,
                "created_at": entry.created_at.isoformat(),
                "ttl_s": entry.ttl_s,
            },
            ensure_ascii=False,
        )

    @staticmethod
    def _deserialize(raw: str) -> CacheEntry | None:
        """Giải mã JSON thành CacheEntry; trả None nếu dữ liệu hỏng (fail-open)."""
        try:
            data = json.loads(raw)
            return CacheEntry(
                tenant_id=data["tenant_id"],
                embedding=[float(x) for x in data["embedding"]],
                prompt=data["prompt"],
                response=data["response"],
                created_at=datetime.fromisoformat(data["created_at"]),
                ttl_s=int(data["ttl_s"]),
            )
        except Exception:  # noqa: BLE001 - dữ liệu hỏng không làm gián đoạn lookup
            logger.warning("Bỏ qua mục cache không giải mã được", exc_info=True)
            return None

    # -- Metrics (fail-open) -----------------------------------------------------

    def _record_hit(self) -> None:
        """Ghi nhận Cache_Hit vào metrics (R7.9). Không bao giờ ném lỗi."""
        if self._obs is None:
            return
        try:
            self._obs.inc_cache("hit")
        except Exception:  # noqa: BLE001 - metrics không được chặn request (R7.8)
            logger.exception("Ghi nhận metrics cache hit thất bại, bỏ qua")

    def _record_miss(self) -> None:
        """Ghi nhận Cache_Miss / sự kiện fail-open vào metrics (R7.8). Không ném lỗi."""
        if self._obs is None:
            return
        try:
            self._obs.inc_cache("miss")
        except Exception:  # noqa: BLE001 - metrics không được chặn request (R7.8)
            logger.exception("Ghi nhận metrics cache miss thất bại, bỏ qua")
