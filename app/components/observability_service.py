"""Observability_Service (R11).

Thu thập và phơi bày (expose) các metric vận hành của Cloak Gate theo định dạng
Prometheus exposition format:

- ``inc_cache(result)``        : đếm cache hit/miss (R11.2, R11.3, R7.9)
- ``inc_provider_429(provider)``: đếm lỗi HTTP 429 theo Provider (R11.4)
- ``add_tokens_saved(source, amount)``: tổng token tiết kiệm, đơn điệu không
  giảm và không âm, có nhãn nguồn (R11.5)
- ``observe_latency(provider, latency_ms)``: histogram độ trễ theo Provider (R11.6)
- ``render_prometheus()``      : sinh exposition format trong <= 1000ms (R11.1)

Nguyên tắc **fail-open** (R11.7): lỗi khi cập nhật/thu thập một metric riêng lẻ
KHÔNG được làm gián đoạn luồng xử lý request chính và KHÔNG ném lỗi ra ngoài.
Mọi thao tác cập nhật đều được bao bởi khối bắt lỗi và chỉ ghi log.

Triển khai cố tình không phụ thuộc thư viện ngoài (``prometheus_client``) để
module luôn import được trong mọi môi trường; renderer exposition tự chứa và
tuân đúng cú pháp text-based format của Prometheus.
"""

from __future__ import annotations

import logging
import threading
from typing import Literal

logger = logging.getLogger(__name__)

# Kiểu nhãn hợp lệ ------------------------------------------------------------
CacheResult = Literal["hit", "miss"]
TokensSavedSource = Literal["nén prompt", "cache hit"]

# Hai giá trị nguồn tiết kiệm token hợp lệ (R11.5).
_VALID_TOKENS_SAVED_SOURCES: tuple[str, ...] = ("nén prompt", "cache hit")

# Buckets (mili-giây) cho histogram độ trễ Provider (R11.6). Giá trị "+Inf"
# luôn được thêm khi render để phản ánh tổng số quan sát.
_DEFAULT_LATENCY_BUCKETS_MS: tuple[float, ...] = (
    5.0, 10.0, 25.0, 50.0, 100.0, 250.0, 500.0,
    1000.0, 2500.0, 5000.0, 10000.0,
)

# Tên metric -----------------------------------------------------------------
_CACHE_METRIC = "cloak_gate_cache_lookups_total"
_PROVIDER_429_METRIC = "cloak_gate_provider_429_errors_total"
_TOKENS_SAVED_METRIC = "cloak_gate_tokens_saved_total"
_LATENCY_METRIC = "cloak_gate_provider_latency_ms"


def _format_le(value: float) -> str:
    """Định dạng cận trên (``le``) cho nhãn bucket của histogram."""
    if value == float("inf"):
        return "+Inf"
    # Số nguyên hiển thị gọn (100 thay vì 100.0), còn lại giữ nguyên.
    if value == int(value):
        return str(int(value))
    return repr(value)


def _escape_label_value(value: str) -> str:
    """Escape giá trị nhãn theo quy tắc exposition format của Prometheus.

    Ký tự ``\\``, ``"`` và xuống dòng phải được escape để đầu ra hợp lệ với
    nhãn chứa nội dung tùy ý (ví dụ tên Provider từ cấu hình).
    """
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


class ObservabilityService:
    """Bộ thu thập metric trong bộ nhớ, an toàn luồng và fail-open (R11)."""

    def __init__(
        self,
        latency_buckets_ms: tuple[float, ...] = _DEFAULT_LATENCY_BUCKETS_MS,
    ) -> None:
        # Khóa bảo vệ toàn bộ trạng thái metric khỏi cập nhật đồng thời.
        self._lock = threading.Lock()

        # Counter cache theo nhãn result ("hit" / "miss") (R11.2, R11.3).
        self._cache_counts: dict[str, int] = {"hit": 0, "miss": 0}

        # Counter lỗi 429 theo Provider (R11.4).
        self._provider_429: dict[str, int] = {}

        # Tổng token tiết kiệm theo nguồn, không âm & đơn điệu không giảm (R11.5).
        self._tokens_saved: dict[str, int] = {source: 0 for source in _VALID_TOKENS_SAVED_SOURCES}

        # Histogram độ trễ theo Provider (R11.6): mỗi provider giữ số đếm theo
        # bucket, tổng (sum) và tổng số quan sát (count).
        self._latency_buckets: tuple[float, ...] = tuple(sorted(latency_buckets_ms))
        self._latency: dict[str, dict[str, float]] = {}

    # ------------------------------------------------------------------
    # Cache hit/miss (R11.2, R11.3, R7.9)
    # ------------------------------------------------------------------
    def inc_cache(self, result: CacheResult) -> None:
        """Tăng đúng 1 đơn vị counter cache cho nhãn ``result`` ("hit"/"miss").

        Fail-open: nhãn không hợp lệ hoặc lỗi bất kỳ chỉ được log, không ném ra.
        """
        try:
            if result not in ("hit", "miss"):
                logger.warning("inc_cache nhận nhãn result không hợp lệ: %r", result)
                return
            with self._lock:
                self._cache_counts[result] += 1
        except Exception:  # noqa: BLE001 - fail-open (R11.7)
            logger.exception("inc_cache thất bại, bỏ qua để không chặn request")

    # ------------------------------------------------------------------
    # Lỗi 429 theo Provider (R11.4)
    # ------------------------------------------------------------------
    def inc_provider_429(self, provider: str) -> None:
        """Tăng đúng 1 đơn vị counter lỗi 429 cho ``provider``.

        Fail-open: mọi lỗi chỉ được log, không ném ra ngoài (R11.7).
        """
        try:
            if not provider:
                logger.warning("inc_provider_429 nhận provider rỗng, bỏ qua")
                return
            with self._lock:
                self._provider_429[provider] = self._provider_429.get(provider, 0) + 1
        except Exception:  # noqa: BLE001 - fail-open (R11.7)
            logger.exception("inc_provider_429 thất bại, bỏ qua để không chặn request")

    # ------------------------------------------------------------------
    # Token tiết kiệm (R11.5)
    # ------------------------------------------------------------------
    def add_tokens_saved(self, source: TokensSavedSource, amount: int) -> None:
        """Cộng dồn token tiết kiệm cho ``source`` ("nén prompt"/"cache hit").

        Giá trị luôn không âm và đơn điệu không giảm: ``amount`` âm sẽ bị bỏ qua
        để bảo toàn tính đơn điệu (R11.5). Fail-open theo R11.7.
        """
        try:
            if source not in _VALID_TOKENS_SAVED_SOURCES:
                logger.warning("add_tokens_saved nhận source không hợp lệ: %r", source)
                return
            if amount is None or amount < 0:
                # Bỏ qua giá trị âm/không hợp lệ để giữ đơn điệu không giảm.
                logger.warning(
                    "add_tokens_saved bỏ qua amount không hợp lệ (%r) cho source=%r",
                    amount, source,
                )
                return
            with self._lock:
                self._tokens_saved[source] += int(amount)
        except Exception:  # noqa: BLE001 - fail-open (R11.7)
            logger.exception("add_tokens_saved thất bại, bỏ qua để không chặn request")

    # ------------------------------------------------------------------
    # Độ trễ Provider (R11.6)
    # ------------------------------------------------------------------
    def observe_latency(self, provider: str, latency_ms: float) -> None:
        """Ghi nhận một quan sát độ trễ (ms) vào histogram của ``provider``.

        Fail-open: provider rỗng, giá trị không hợp lệ (âm/không phải số) hoặc
        lỗi bất kỳ chỉ được log, không ném ra ngoài (R11.7).
        """
        try:
            if not provider:
                logger.warning("observe_latency nhận provider rỗng, bỏ qua")
                return
            value = float(latency_ms)
            if value < 0 or value != value:  # loại giá trị âm và NaN
                logger.warning(
                    "observe_latency bỏ qua latency không hợp lệ (%r) cho provider=%r",
                    latency_ms, provider,
                )
                return
            with self._lock:
                hist = self._latency.get(provider)
                if hist is None:
                    hist = {"sum": 0.0, "count": 0.0}
                    for bucket in self._latency_buckets:
                        hist[f"le:{bucket}"] = 0.0
                    self._latency[provider] = hist
                hist["sum"] += value
                hist["count"] += 1.0
                for bucket in self._latency_buckets:
                    if value <= bucket:
                        hist[f"le:{bucket}"] += 1.0
        except Exception:  # noqa: BLE001 - fail-open (R11.7)
            logger.exception("observe_latency thất bại, bỏ qua để không chặn request")

    # ------------------------------------------------------------------
    # Prometheus exposition (R11.1)
    # ------------------------------------------------------------------
    def render_prometheus(self) -> str:
        """Sinh toàn bộ metric theo Prometheus exposition format (R11.1).

        Thao tác đọc thuần trong bộ nhớ nên hoàn tất tức thời (<< 1000ms). Fail-open:
        nếu render lỗi vẫn trả về chuỗi (rỗng) thay vì ném lỗi cho client (R11.7).
        """
        try:
            with self._lock:
                cache_counts = dict(self._cache_counts)
                provider_429 = dict(self._provider_429)
                tokens_saved = dict(self._tokens_saved)
                latency = {p: dict(h) for p, h in self._latency.items()}
                latency_buckets = self._latency_buckets

            lines: list[str] = []

            # -- Cache lookups (counter) --------------------------------------
            lines.append(f"# HELP {_CACHE_METRIC} Tổng số lần tra cứu cache theo kết quả.")
            lines.append(f"# TYPE {_CACHE_METRIC} counter")
            for result in ("hit", "miss"):
                label = _escape_label_value(result)
                lines.append(f'{_CACHE_METRIC}{{result="{label}"}} {cache_counts.get(result, 0)}')

            # -- Provider 429 (counter) ---------------------------------------
            lines.append(f"# HELP {_PROVIDER_429_METRIC} Tổng số lỗi HTTP 429 theo Provider.")
            lines.append(f"# TYPE {_PROVIDER_429_METRIC} counter")
            for provider in sorted(provider_429):
                label = _escape_label_value(provider)
                lines.append(f'{_PROVIDER_429_METRIC}{{provider="{label}"}} {provider_429[provider]}')

            # -- Tokens saved (counter đơn điệu) ------------------------------
            lines.append(f"# HELP {_TOKENS_SAVED_METRIC} Tổng token tiết kiệm theo nguồn.")
            lines.append(f"# TYPE {_TOKENS_SAVED_METRIC} counter")
            for source in _VALID_TOKENS_SAVED_SOURCES:
                label = _escape_label_value(source)
                lines.append(f'{_TOKENS_SAVED_METRIC}{{source="{label}"}} {tokens_saved.get(source, 0)}')

            # -- Latency (histogram) ------------------------------------------
            lines.append(f"# HELP {_LATENCY_METRIC} Độ trễ xử lý request tới Provider (ms).")
            lines.append(f"# TYPE {_LATENCY_METRIC} histogram")
            for provider in sorted(latency):
                hist = latency[provider]
                plabel = _escape_label_value(provider)
                cumulative = 0.0
                for bucket in latency_buckets:
                    cumulative = hist.get(f"le:{bucket}", 0.0)
                    le = _format_le(bucket)
                    lines.append(
                        f'{_LATENCY_METRIC}_bucket{{provider="{plabel}",le="{le}"}} '
                        f"{int(cumulative)}"
                    )
                count = hist.get("count", 0.0)
                lines.append(
                    f'{_LATENCY_METRIC}_bucket{{provider="{plabel}",le="+Inf"}} {int(count)}'
                )
                lines.append(f'{_LATENCY_METRIC}_sum{{provider="{plabel}"}} {hist.get("sum", 0.0)}')
                lines.append(f'{_LATENCY_METRIC}_count{{provider="{plabel}"}} {int(count)}')

            return "\n".join(lines) + "\n"
        except Exception:  # noqa: BLE001 - fail-open (R11.7)
            logger.exception("render_prometheus thất bại, trả về nội dung rỗng")
            return ""
