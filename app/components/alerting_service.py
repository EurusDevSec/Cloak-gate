"""Alerting_Service (R12).

Đánh giá tỷ lệ lỗi của một Provider và gửi cảnh báo qua webhook (Telegram/Discord).
Bám sát phần "Alerting_Service (R12)" của design.md:

- ``evaluate(provider, window, now) -> AlertDecision``:
    Quyết định cảnh báo khi ``error_rate >= threshold`` (mặc định 50%) được tính
    trên **tối thiểu 20 request** trong cửa sổ quan sát cấu hình (mặc định 5 phút),
    đồng thời **tôn trọng cooldown** (mặc định 15 phút) kể từ lần cảnh báo gửi
    thành công gần nhất cho cùng Provider (R12.1, R12.5).

- ``async send(alert) -> SendResult``:
    Gửi cảnh báo tới webhook trong <= 10s, kèm ĐỦ trường bắt buộc: tên Provider,
    tỷ lệ lỗi (%), số request quan sát, khoảng thời gian quan sát, và dấu thời gian
    phát hiện (R12.2). Nếu gửi thất bại thì ghi log và thử lại tối đa theo số lần
    cấu hình (mặc định 3) với khoảng cách cấu hình (mặc định 30s) (R12.3). Khi hết
    số lần thử, ghi log chỉ báo đã hết retry và DỪNG gửi tiếp sự kiện đó (R12.4).
    Khi gửi thành công, ghi nhận thời điểm để phục vụ cooldown (R12.5).

Thiết kế phụ thuộc:
- Webhook sender được TIÊM (injectable) và MOCKABLE qua giao diện ``WebhookSender``.
  Việc import HTTP client (``httpx``) được bao bọc LAZY trong ``try/except`` để
  module luôn import sạch kể cả khi gói chưa được cài (ví dụ môi trường test).
- Hàm ``sleep`` (mặc định ``asyncio.sleep``) và ``clock`` (mặc định giờ UTC hiện
  tại) được tiêm để test không phải chờ thật giữa các lần retry.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Protocol, runtime_checkable

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Hằng số cấu hình mặc định (bám sát R12)
# ---------------------------------------------------------------------------

# Ngưỡng tỷ lệ lỗi kích hoạt cảnh báo (R12.1). Mặc định 50% = 0.5.
DEFAULT_ERROR_RATE_THRESHOLD = 0.5

# Số request tối thiểu trong cửa sổ để tỷ lệ lỗi có ý nghĩa (R12.1).
DEFAULT_MIN_REQUESTS = 20

# Độ dài cửa sổ quan sát mặc định tính bằng giây (R12.1). Mặc định 5 phút.
DEFAULT_WINDOW_SECONDS = 300

# Khoảng lặng (cooldown) giữa hai cảnh báo cho cùng Provider (R12.5). Mặc định 15 phút.
DEFAULT_COOLDOWN_SECONDS = 900

# Số lần thử gửi webhook tối đa (R12.3). Mặc định 3.
DEFAULT_MAX_RETRIES = 3

# Khoảng cách giữa các lần thử gửi (R12.3). Mặc định 30 giây.
DEFAULT_RETRY_INTERVAL_SECONDS = 30

# Thời gian chờ tối đa cho một lần gửi webhook (R12.1, R12.2). Mặc định 10 giây.
DEFAULT_SEND_TIMEOUT_SECONDS = 10.0


# ---------------------------------------------------------------------------
# Kiểu dữ liệu
# ---------------------------------------------------------------------------


@dataclass
class ErrorWindow:
    """Cửa sổ quan sát tỷ lệ lỗi của một Provider (R12.1).

    - ``total_requests`` : tổng số request quan sát trong cửa sổ (>= 0).
    - ``error_count``    : số request lỗi trong cửa sổ (0 <= error_count <= total).
    - ``window_seconds`` : độ dài cửa sổ quan sát tính bằng giây.
    """

    total_requests: int
    error_count: int
    window_seconds: int = DEFAULT_WINDOW_SECONDS

    @property
    def error_rate(self) -> float:
        """Tỷ lệ lỗi trong khoảng [0.0, 1.0]; trả 0.0 khi chưa có request nào."""
        if self.total_requests <= 0:
            return 0.0
        return self.error_count / self.total_requests


@dataclass
class Alert:
    """Nội dung một cảnh báo, chứa ĐỦ trường bắt buộc theo R12.2."""

    provider: str
    error_rate: float          # phân số [0.0, 1.0]
    observed_requests: int     # số request đã quan sát
    window_seconds: int        # khoảng thời gian quan sát (giây)
    detected_at: datetime      # dấu thời gian phát hiện

    @property
    def error_rate_pct(self) -> float:
        """Tỷ lệ lỗi biểu diễn theo phần trăm (R12.2)."""
        return round(self.error_rate * 100.0, 2)

    def to_payload(self) -> dict:
        """Dựng payload webhook gồm đủ trường bắt buộc (R12.2)."""
        return {
            "provider": self.provider,
            "error_rate_pct": self.error_rate_pct,
            "observed_requests": self.observed_requests,
            "observation_window_seconds": self.window_seconds,
            "detected_at": self.detected_at.isoformat(),
            "message": self.render_text(),
        }

    def render_text(self) -> str:
        """Dựng thông điệp cảnh báo dạng văn bản đủ trường bắt buộc (R12.2)."""
        return (
            f"[Cloak Gate] Cảnh báo tỷ lệ lỗi Provider '{self.provider}': "
            f"{self.error_rate_pct}% trên {self.observed_requests} request "
            f"trong cửa sổ {self.window_seconds}s "
            f"(phát hiện lúc {self.detected_at.isoformat()})."
        )


@dataclass
class AlertDecision:
    """Kết quả đánh giá cảnh báo của ``evaluate`` (R12.1, R12.5).

    - ``should_alert`` : True nếu cần gửi cảnh báo.
    - ``reason``       : lý do quyết định (phục vụ log/truy vết).
    - ``alert``        : đối tượng ``Alert`` khi ``should_alert`` là True; None nếu không.
    """

    should_alert: bool
    reason: str
    alert: Alert | None = None


@dataclass
class SendResult:
    """Kết quả một lần ``send`` (R12.3, R12.4).

    - ``delivered`` : True nếu webhook gửi thành công trong giới hạn retry.
    - ``attempts``  : tổng số lần thử đã thực hiện (<= max_retries) (R12.3).
    - ``exhausted`` : True nếu đã cạn số lần thử mà vẫn thất bại (R12.4).
    """

    delivered: bool
    attempts: int
    exhausted: bool = False


# ---------------------------------------------------------------------------
# Giao diện phụ thuộc (tiêm được, mock được)
# ---------------------------------------------------------------------------


@runtime_checkable
class WebhookSender(Protocol):
    """Giao diện tối thiểu để gửi payload cảnh báo tới webhook.

    Cài đặt phải NÉM lỗi khi gửi thất bại (để Alerting_Service thực hiện retry).
    Dễ mock trong test; tương thích với một bộ gửi HTTP thực (ví dụ httpx).
    """

    async def send(self, payload: dict) -> Any:  # pragma: no cover - protocol
        ...


class HttpxWebhookSender:
    """Bộ gửi webhook mặc định dùng ``httpx`` (import LAZY, guard được).

    Import ``httpx`` được hoãn tới lúc gửi thật và bao bởi ``try/except`` để module
    ``alerting_service`` luôn import sạch kể cả khi ``httpx`` chưa được cài.
    """

    def __init__(self, webhook_url: str, *, timeout_s: float = DEFAULT_SEND_TIMEOUT_SECONDS) -> None:
        self._webhook_url = webhook_url
        self._timeout_s = timeout_s

    async def send(self, payload: dict) -> Any:
        try:
            import httpx  # noqa: PLC0415 - import LAZY để guard phụ thuộc ngoài
        except ImportError as exc:  # pragma: no cover - phụ thuộc bên ngoài
            raise RuntimeError(
                "httpx chưa được cài đặt; hãy tiêm WebhookSender khác để gửi cảnh báo"
            ) from exc

        async with httpx.AsyncClient(timeout=self._timeout_s) as client:
            response = await client.post(self._webhook_url, json=payload)
            response.raise_for_status()
            return response


# ---------------------------------------------------------------------------
# Alerting_Service
# ---------------------------------------------------------------------------


def _default_clock() -> datetime:
    """Đồng hồ mặc định trả về thời điểm hiện tại theo UTC (aware)."""
    return datetime.now(timezone.utc)


def _normalize_dt(reference: datetime, other: datetime) -> datetime:
    """Chuẩn hóa ``other`` để so sánh an toàn với ``reference`` (aware/naive)."""
    if reference.tzinfo is None and other.tzinfo is not None:
        return other.replace(tzinfo=None)
    if reference.tzinfo is not None and other.tzinfo is None:
        return other.replace(tzinfo=timezone.utc)
    return other


class AlertingService:
    """Đánh giá và gửi cảnh báo tỷ lệ lỗi Provider (R12).

    Tham số:
      - ``sender``          : bộ gửi webhook (tiêm/mock được). Nếu None, ``send``
        coi như thất bại mọi lần và sẽ cạn retry (fail-safe cho môi trường thiếu
        cấu hình webhook).
      - ``threshold``       : ngưỡng tỷ lệ lỗi kích hoạt cảnh báo (mặc định 0.5).
      - ``min_requests``    : số request tối thiểu để đánh giá (mặc định 20).
      - ``window_seconds``  : độ dài cửa sổ quan sát mặc định (mặc định 300s).
      - ``cooldown_seconds``: khoảng lặng giữa hai cảnh báo cùng Provider (mặc định 900s).
      - ``max_retries``     : số lần thử gửi tối đa (mặc định 3).
      - ``retry_interval_s``: khoảng cách giữa các lần thử (mặc định 30s).
      - ``send_timeout_s``  : thời gian chờ tối đa cho một lần gửi (mặc định 10s).
      - ``sleep``           : hàm chờ bất đồng bộ (mặc định ``asyncio.sleep``), tiêm để test.
      - ``clock``           : hàm trả thời điểm hiện tại (mặc định UTC now), tiêm để test.
    """

    def __init__(
        self,
        sender: WebhookSender | None = None,
        *,
        threshold: float = DEFAULT_ERROR_RATE_THRESHOLD,
        min_requests: int = DEFAULT_MIN_REQUESTS,
        window_seconds: int = DEFAULT_WINDOW_SECONDS,
        cooldown_seconds: int = DEFAULT_COOLDOWN_SECONDS,
        max_retries: int = DEFAULT_MAX_RETRIES,
        retry_interval_s: float = DEFAULT_RETRY_INTERVAL_SECONDS,
        send_timeout_s: float = DEFAULT_SEND_TIMEOUT_SECONDS,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._sender = sender
        self._threshold = threshold
        self._min_requests = min_requests
        self._window_seconds = window_seconds
        self._cooldown_seconds = cooldown_seconds
        self._max_retries = max(1, int(max_retries))
        self._retry_interval_s = retry_interval_s
        self._send_timeout_s = send_timeout_s
        self._sleep = sleep if sleep is not None else asyncio.sleep
        self._clock = clock if clock is not None else _default_clock

        # Thời điểm cảnh báo gửi thành công gần nhất theo Provider (phục vụ cooldown R12.5).
        self._last_alert_at: dict[str, datetime] = {}

    # ------------------------------------------------------------------
    # Đánh giá cảnh báo (R12.1, R12.5)
    # ------------------------------------------------------------------
    def evaluate(self, provider: str, window: ErrorWindow, now: datetime) -> AlertDecision:
        """Quyết định có cảnh báo cho ``provider`` hay không (R12.1, R12.5).

        Cảnh báo khi thỏa TẤT CẢ điều kiện:
          1. Số request quan sát >= ngưỡng tối thiểu (mặc định 20) (R12.1).
          2. Tỷ lệ lỗi >= ngưỡng cấu hình (mặc định 50%) (R12.1).
          3. Ngoài khoảng cooldown kể từ lần cảnh báo gửi thành công gần nhất cho
             cùng Provider (mặc định 15 phút) (R12.5).
        """
        # Điều kiện tối thiểu số request (R12.1).
        if window.total_requests < self._min_requests:
            return AlertDecision(
                should_alert=False,
                reason=(
                    f"Số request quan sát ({window.total_requests}) dưới ngưỡng tối thiểu "
                    f"({self._min_requests})"
                ),
            )

        # Điều kiện ngưỡng tỷ lệ lỗi (R12.1).
        if window.error_rate < self._threshold:
            return AlertDecision(
                should_alert=False,
                reason=(
                    f"Tỷ lệ lỗi ({window.error_rate:.4f}) dưới ngưỡng ({self._threshold})"
                ),
            )

        # Điều kiện cooldown theo Provider (R12.5).
        last_at = self._last_alert_at.get(provider)
        if last_at is not None:
            elapsed = (now - _normalize_dt(now, last_at)).total_seconds()
            if 0 <= elapsed < self._cooldown_seconds:
                return AlertDecision(
                    should_alert=False,
                    reason=(
                        f"Đang trong cooldown ({elapsed:.0f}s < {self._cooldown_seconds}s) "
                        f"kể từ cảnh báo gần nhất của Provider '{provider}'"
                    ),
                )

        alert = Alert(
            provider=provider,
            error_rate=window.error_rate,
            observed_requests=window.total_requests,
            window_seconds=window.window_seconds,
            detected_at=now,
        )
        return AlertDecision(
            should_alert=True,
            reason=(
                f"Tỷ lệ lỗi {alert.error_rate_pct}% >= ngưỡng {self._threshold * 100:.0f}% "
                f"trên {window.total_requests} request"
            ),
            alert=alert,
        )

    # ------------------------------------------------------------------
    # Gửi cảnh báo (R12.2, R12.3, R12.4)
    # ------------------------------------------------------------------
    async def send(self, alert: Alert) -> SendResult:
        """Gửi cảnh báo qua webhook, có timeout, retry và ghi log (R12.2–12.4).

        - Mỗi lần gửi giới hạn thời gian chờ ``send_timeout_s`` (mặc định 10s) (R12.1, R12.2).
        - Thất bại thì ghi log và thử lại tối đa ``max_retries`` lần, cách nhau
          ``retry_interval_s`` (R12.3).
        - Cạn số lần thử vẫn thất bại: ghi log chỉ báo hết retry và DỪNG (R12.4).
        - Thành công: ghi nhận thời điểm để phục vụ cooldown (R12.5).
        """
        payload = alert.to_payload()

        if self._sender is None:
            logger.error(
                "Không có WebhookSender được cấu hình; không thể gửi cảnh báo cho Provider '%s'",
                alert.provider,
            )
            return SendResult(delivered=False, attempts=0, exhausted=True)

        attempts = 0
        for attempt in range(1, self._max_retries + 1):
            attempts = attempt
            try:
                await asyncio.wait_for(
                    self._sender.send(payload), timeout=self._send_timeout_s
                )
                # Gửi thành công: ghi nhận thời điểm cho cooldown (R12.5).
                self._last_alert_at[alert.provider] = self._clock()
                logger.info(
                    "Đã gửi cảnh báo cho Provider '%s' ở lần thử %d/%d",
                    alert.provider, attempt, self._max_retries,
                )
                return SendResult(delivered=True, attempts=attempts, exhausted=False)
            except asyncio.TimeoutError:
                logger.warning(
                    "Gửi cảnh báo cho Provider '%s' quá thời gian chờ (%.0fs) ở lần thử %d/%d",
                    alert.provider, self._send_timeout_s, attempt, self._max_retries,
                )
            except Exception:  # noqa: BLE001 - ghi log và thử lại (R12.3)
                logger.warning(
                    "Gửi cảnh báo cho Provider '%s' thất bại ở lần thử %d/%d",
                    alert.provider, attempt, self._max_retries, exc_info=True,
                )

            # Còn lần thử kế tiếp: chờ khoảng cách cấu hình rồi thử lại (R12.3).
            if attempt < self._max_retries:
                await self._sleep(self._retry_interval_s)

        # Hết số lần thử mà vẫn thất bại (R12.4).
        logger.error(
            "Đã hết %d lần thử gửi cảnh báo cho Provider '%s'; dừng gửi sự kiện cảnh báo này",
            self._max_retries, alert.provider,
        )
        return SendResult(delivered=False, attempts=attempts, exhausted=True)
