"""Request_Collapser — gộp các request giống hệt nhau đang chờ xử lý (R5).

Thành phần này giảm tải Provider và tiết kiệm token bằng cách gộp (collapse) các
request trùng nhau đang cùng in-flight: nhiều request có cùng khóa băm chỉ gọi
Provider đúng một lần và cùng chia sẻ một kết cục (kết quả / lỗi / timeout).

Bảo đảm cốt lõi bám sát acceptance criteria của Requirement 5:
- Khóa băm tính từ ``(tenant_id, model, normalized_body)`` với chuẩn hóa xác
  định: trim văn bản, sắp khóa theo alphabet tăng dần, loại trường null/không
  đặt — hai request tương đương cho ra cùng khóa (R5.1).
- Khi một khóa băm đang in-flight, request mới cùng khóa đăng ký (subscribe) vào
  phản hồi đang chờ thay vì gọi Provider lần nữa (R5.2).
- Không gộp request phi xác định hoặc streaming: ``temperature`` > 0, ``n`` > 1,
  hoặc ``stream`` == true (R5.3, R5.4).
- Khi hoàn tất (thành công / lỗi / timeout 60s), mọi subscriber nhận cùng kết
  cục và khóa băm được giải phóng khỏi tập đang chờ (R5.5, R5.6, R5.7).
- Khi số khóa băm đang chờ đồng thời đạt 1000, request mới không được gộp mà
  chuyển tiếp trực tiếp (R5.8).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Any, Awaitable, Callable

# Số khóa băm đang chờ đồng thời tối đa trước khi tắt gộp (R5.8).
DEFAULT_MAX_PENDING = 1000

# Thời gian chờ tối đa cho một phản hồi Provider đang được gộp (R5.7).
DEFAULT_TIMEOUT_S = 60.0

# Hàm tạo coroutine gọi Provider (được gọi đúng một lần cho mỗi khóa đang gộp).
CoroFactory = Callable[[], Awaitable[Any]]


class CollapseTimeoutError(Exception):
    """Provider không trả về phản hồi hoàn chỉnh trong thời gian chờ (R5.7).

    Được truyền tới mọi subscriber gắn vào khóa băm đang gộp. Pipeline phía trên
    (Error_Mapper) sẽ ánh xạ thành lỗi timeout theo định dạng OpenAI.
    """


class RequestCollapser:
    """Gộp các request trùng lặp đang in-flight theo khóa băm (R5)."""

    def __init__(
        self,
        max_pending: int = DEFAULT_MAX_PENDING,
        timeout_s: float = DEFAULT_TIMEOUT_S,
    ) -> None:
        self._max_pending = max_pending
        self._timeout_s = timeout_s
        # Ánh xạ khóa băm -> Task Provider đang chờ (dùng chung cho subscriber).
        self._pending: dict[str, "asyncio.Task[Any]"] = {}

    # ------------------------------------------------------------------
    # Tính & chuẩn hóa khóa băm (R5.1)
    # ------------------------------------------------------------------

    def compute_hash(self, tenant_id: str, model: str, body: dict) -> str:
        """Tính khóa băm xác định từ ``(tenant_id, model, normalized_body)`` (R5.1).

        Chuẩn hóa ``body`` trước khi băm để hai request tương đương về ngữ nghĩa
        (khác thứ tự khóa, thừa khoảng trắng đầu/cuối, chứa trường null/không đặt)
        cho ra cùng một khóa băm:

        - Loại bỏ khoảng trắng ở đầu/cuối mọi trường văn bản (``str.strip``).
        - Sắp xếp các khóa của mọi đối tượng theo bảng chữ cái tăng dần.
        - Loại bỏ các trường có giá trị ``None`` (null / không được đặt).
        """
        normalized = self._normalize(body)
        canonical = json.dumps(
            {"tenant_id": tenant_id, "model": model, "body": normalized},
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @staticmethod
    def _normalize(value: Any) -> Any:
        """Chuẩn hóa đệ quy một giá trị JSON theo quy tắc R5.1.

        - ``dict``: loại khóa có giá trị ``None``, sắp khóa tăng dần, chuẩn hóa
          đệ quy giá trị còn lại.
        - ``list``: chuẩn hóa từng phần tử, GIỮ NGUYÊN thứ tự (thứ tự tin nhắn có
          nghĩa).
        - ``str``: cắt khoảng trắng đầu/cuối.
        - Kiểu khác (số, bool, None): giữ nguyên.
        """
        if isinstance(value, dict):
            normalized: dict[str, Any] = {}
            for key in sorted(value.keys()):
                item = value[key]
                if item is None:
                    # Loại bỏ trường null / không được đặt.
                    continue
                normalized[key] = RequestCollapser._normalize(item)
            return normalized
        if isinstance(value, list):
            return [RequestCollapser._normalize(item) for item in value]
        if isinstance(value, str):
            return value.strip()
        return value

    # ------------------------------------------------------------------
    # Điều kiện gộp (R5.3, R5.4)
    # ------------------------------------------------------------------

    def is_collapsible(self, body: dict) -> bool:
        """True nếu request đủ điều kiện gộp; False nếu phi xác định/streaming.

        Không gộp khi (R5.3, R5.4):
        - ``temperature`` lớn hơn 0 (kết quả không xác định),
        - ``n`` lớn hơn 1 (nhiều lựa chọn),
        - ``stream`` bằng ``true`` (phản hồi dạng luồng).

        Khi các trường vắng mặt, dùng mặc định xác định: ``temperature`` = 0,
        ``n`` = 1, ``stream`` = false.
        """
        temperature = body.get("temperature", 0)
        if self._is_number(temperature) and temperature > 0:
            return False

        n = body.get("n", 1)
        if self._is_number(n) and n > 1:
            return False

        if body.get("stream") is True:
            return False

        return True

    @staticmethod
    def _is_number(value: Any) -> bool:
        """True nếu ``value`` là số thực/nguyên (loại trừ ``bool``)."""
        return isinstance(value, (int, float)) and not isinstance(value, bool)

    # ------------------------------------------------------------------
    # Gộp hoặc chuyển tiếp (R5.2, R5.5–R5.8)
    # ------------------------------------------------------------------

    async def collapse_or_forward(self, key: str, coro_factory: CoroFactory) -> Any:
        """Gộp request theo ``key`` hoặc chuyển tiếp trực tiếp.

        Hành vi:
        - Nếu ``key`` đang in-flight: đăng ký (subscribe) vào phản hồi đang chờ,
          KHÔNG gọi Provider lần nữa (R5.2).
        - Nếu ``key`` chưa in-flight và số khóa đang chờ đã đạt ngưỡng
          ``max_pending`` (1000): chuyển tiếp trực tiếp, không gộp (R5.8).
        - Ngược lại: tạo một request Provider mới (gọi ``coro_factory`` đúng một
          lần), đăng ký làm khóa in-flight để các request cùng khóa tới sau gộp
          vào.

        Mọi subscriber cùng khóa nhận cùng kết cục: cùng kết quả (R5.5), cùng đối
        tượng lỗi (R5.6), hoặc cùng lỗi timeout 60s (R5.7). Khóa băm được giải
        phóng khỏi tập đang chờ ngay khi phản hồi hoàn tất (bất kể thành/bại).

        ``coro_factory`` là hàm không tham số trả về coroutine gọi Provider; nó
        chỉ được gọi một lần cho mỗi khóa đang gộp để đảm bảo Provider được gọi
        đúng một lần (R5.2, Property 21).
        """
        # Đoạn kiểm tra + đăng ký dưới đây không có điểm await nào, nên là nguyên
        # tử trong vòng lặp sự kiện asyncio (không xảy ra chuyển ngữ cảnh).
        existing = self._pending.get(key)
        if existing is not None:
            # Khóa đang in-flight: gộp vào phản hồi đang chờ (R5.2).
            return await self._subscribe(existing)

        if len(self._pending) >= self._max_pending:
            # Đạt ngưỡng: không gộp, chuyển tiếp trực tiếp tới Router (R5.8).
            return await coro_factory()

        # Tạo request Provider mới và đăng ký làm khóa in-flight.
        task: "asyncio.Task[Any]" = asyncio.ensure_future(
            self._run_with_timeout(coro_factory)
        )
        self._pending[key] = task
        # Giải phóng khóa ngay khi Task hoàn tất (thành công/lỗi/timeout) để đảm
        # bảo dọn dẹp ngay cả khi owner bị hủy giữa chừng (R5.5, R5.6, R5.7).
        task.add_done_callback(lambda finished, k=key: self._release(k, finished))
        return await self._subscribe(task)

    async def _run_with_timeout(self, coro_factory: CoroFactory) -> Any:
        """Chạy coroutine Provider với giới hạn thời gian ``timeout_s`` (R5.7)."""
        try:
            return await asyncio.wait_for(coro_factory(), timeout=self._timeout_s)
        except asyncio.TimeoutError as exc:
            raise CollapseTimeoutError(
                f"Provider không phản hồi trong {self._timeout_s:.0f} giây"
            ) from exc

    @staticmethod
    async def _subscribe(task: "asyncio.Task[Any]") -> Any:
        """Chờ Task dùng chung mà không hủy nó khi subscriber riêng lẻ bị hủy.

        ``asyncio.shield`` bảo vệ Task Provider khỏi bị hủy lan truyền khi một
        subscriber cụ thể bị hủy (ví dụ client ngắt kết nối), để các subscriber
        còn lại vẫn nhận được cùng kết cục.
        """
        return await asyncio.shield(task)

    def _release(self, key: str, finished: "asyncio.Task[Any]") -> None:
        """Giải phóng khóa băm khỏi tập đang chờ nếu vẫn trỏ tới Task đã xong."""
        # Chỉ xóa khi mục hiện tại đúng là Task vừa hoàn tất (tránh xóa nhầm một
        # Task mới đã được đăng ký lại cho cùng khóa).
        if self._pending.get(key) is finished:
            self._pending.pop(key, None)

    # ------------------------------------------------------------------
    # Trợ giúp quan sát trạng thái
    # ------------------------------------------------------------------

    @property
    def pending_count(self) -> int:
        """Số khóa băm đang chờ xử lý đồng thời hiện tại."""
        return len(self._pending)

    def is_pending(self, key: str) -> bool:
        """True nếu ``key`` đang in-flight (có phản hồi đang chờ)."""
        return key in self._pending
