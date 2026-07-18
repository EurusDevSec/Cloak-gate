"""Context_Worker (R9).

Quản trị cửa sổ ngữ cảnh hội thoại dài theo chiến lược lai "Summary + K-Recent":

- ``needs_summarization(history_tokens, threshold)`` : xác định khi nào cần tóm
  tắt dựa trên tổng token lịch sử so với ngưỡng cấu hình [500..32000] (R9.1).
- ``split_history(messages, k)``                     : tách lịch sử thành phần
  tin nhắn cũ (đem tóm tắt) và đúng K tin nhắn gần nhất, K trong [1..50] (R9.1).
- ``enqueue_summary(session_id, old_messages)``      : đưa tác vụ tóm tắt vào
  message broker (RabbitMQ/Celery) BẤT ĐỒNG BỘ, hoàn tất thao tác đưa vào hàng
  đợi trong <= 100ms và KHÔNG chặn luồng xử lý request chính (R9.2). Tác vụ tóm
  tắt mang thời gian chờ (timeout) mặc định 10s (R9.5).

Thiết kế broker:
- Broker được trừu tượng hóa qua Protocol ``SummaryBroker`` nên có thể tiêm
  (injectable) và MOCKABLE trong test — không cần cài Celery/pika thật.
- Bộ nạp broker mặc định dùng Celery, import LAZY và được bao bọc ``try/except``
  để module này luôn import sạch kể cả khi Celery/pika chưa được cài (ví dụ môi
  trường test).
- Việc publish lên broker (có thể chạm mạng) được đẩy sang thread executor bằng
  ``run_in_executor`` để KHÔNG chặn event loop của luồng request chính (R9.2).
  ``enqueue_summary`` trả về ngay khi đã lên lịch publish, KHÔNG chờ kết quả
  tóm tắt.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import asdict
from typing import Any, Callable, Protocol, runtime_checkable

from app.models.core import Message

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Hằng số phạm vi cấu hình (bám sát Data Models trong design.md / R9)
# ---------------------------------------------------------------------------

# Ngưỡng token lịch sử để kích hoạt tóm tắt (R9.1). Mặc định 2000, phạm vi
# hợp lệ [500..32000].
DEFAULT_TOKEN_THRESHOLD = 2000
MIN_TOKEN_THRESHOLD = 500
MAX_TOKEN_THRESHOLD = 32000

# Số tin nhắn gần nhất được giữ lại nguyên văn (R9.1). Mặc định 6, phạm vi
# hợp lệ [1..50].
DEFAULT_K_RECENT = 6
MIN_K_RECENT = 1
MAX_K_RECENT = 50

# Thời gian chờ tóm tắt (R9.5). Mặc định 10s, phạm vi hợp lệ [1..60].
DEFAULT_SUMMARY_TIMEOUT_S = 10
MIN_SUMMARY_TIMEOUT_S = 1
MAX_SUMMARY_TIMEOUT_S = 60

# Tên tác vụ Celery mặc định cho việc tóm tắt hội thoại.
DEFAULT_SUMMARY_TASK_NAME = "cloak_gate.summarize_history"


def _clamp(value: int, low: int, high: int) -> int:
    """Kẹp ``value`` vào đoạn [low, high]."""
    return max(low, min(high, value))


# Vai trò mặc định gán cho tin nhắn tóm tắt khi dựng prompt (R9.3). Phần tóm tắt
# lịch sử được đặt như một chỉ dẫn hệ thống ở đầu prompt.
SUMMARY_MESSAGE_ROLE = "system"

# Số ký tự trung bình xấp xỉ cho một token — dùng để ước lượng token_count của
# phần tóm tắt (chuỗi thuần) khi dựng ``Message``. Đây là heuristic nhẹ, không
# gọi tokenizer bên ngoài; các tin nhắn lịch sử đã mang sẵn ``token_count``.
_CHARS_PER_TOKEN = 4


def estimate_tokens(text: str) -> int:
    """Ước lượng số token của ``text`` bằng heuristic ~4 ký tự/token.

    Trả về 0 cho chuỗi rỗng/toàn khoảng trắng; ngược lại trả về ít nhất 1.
    """
    stripped = text.strip()
    if not stripped:
        return 0
    return max(1, (len(stripped) + _CHARS_PER_TOKEN - 1) // _CHARS_PER_TOKEN)


# ---------------------------------------------------------------------------
# Trừu tượng hóa broker (injectable / mockable)
# ---------------------------------------------------------------------------


@runtime_checkable
class SummaryBroker(Protocol):
    """Giao diện tối thiểu để đưa một tác vụ tóm tắt vào hàng đợi.

    Việc publish là ĐỒNG BỘ (có thể chạm mạng); ``ContextWorker`` sẽ tự đẩy lời
    gọi này sang thread executor để không chặn event loop. Cài đặt phải trả về
    ngay sau khi publish, KHÔNG chờ tác vụ tóm tắt chạy xong.
    """

    def enqueue(self, session_id: str, payload: dict[str, Any], timeout_s: int) -> None:
        """Publish tác vụ tóm tắt cho ``session_id`` với ``payload`` và timeout."""
        ...


# Kiểu của một bộ nạp broker: gọi không tham số, trả về một SummaryBroker.
BrokerLoader = Callable[[], SummaryBroker]


class CelerySummaryBroker:
    """Broker mặc định publish tác vụ tóm tắt lên Celery (RabbitMQ) (R9.2).

    Import Celery được thực hiện LAZY khi khởi tạo broker (không phải khi import
    module) và được bao bọc ``try/except`` để việc thiếu Celery/pika không làm
    hỏng quá trình import ``context_worker``.
    """

    def __init__(
        self,
        broker_url: str,
        task_name: str = DEFAULT_SUMMARY_TASK_NAME,
        app_name: str = "cloak_gate",
    ) -> None:
        try:
            from celery import Celery  # type: ignore import-not-found
        except ImportError as exc:  # pragma: no cover - phụ thuộc môi trường
            raise RuntimeError(
                "Celery chưa được cài đặt. Cài 'celery' (và broker RabbitMQ/pika) "
                "để dùng CelerySummaryBroker, hoặc tiêm 'broker' khi khởi tạo "
                "ContextWorker."
            ) from exc

        self._task_name = task_name
        self._celery = Celery(app_name, broker=broker_url)

    def enqueue(self, session_id: str, payload: dict[str, Any], timeout_s: int) -> None:
        """Gửi tác vụ tóm tắt bất đồng bộ qua ``send_task`` (không chờ kết quả).

        ``send_task`` publish message rồi trả về ngay một ``AsyncResult`` mà
        KHÔNG chờ worker xử lý — bảo đảm không block chờ kết quả tóm tắt (R9.2).
        Timeout tác vụ được truyền qua ``soft_time_limit``/``time_limit`` để
        worker hủy tác vụ khi vượt quá (R9.5).
        """
        self._celery.send_task(
            self._task_name,
            kwargs={"session_id": session_id, "payload": payload},
            soft_time_limit=timeout_s,
            time_limit=timeout_s + 1,
        )


class ContextWorker:
    """Quản trị cửa sổ ngữ cảnh hội thoại (R9).

    Args:
        broker: Broker tùy chọn để đưa tác vụ tóm tắt vào hàng đợi. Có thể tiêm
            một broker giả trong test. Nếu bỏ trống, ``enqueue_summary`` yêu cầu
            broker đã được cấu hình (qua ``broker_loader`` hoặc ``broker``).
        broker_loader: Bộ nạp broker lười (lazy) tùy chọn — chỉ được gọi khi cần
            broker lần đầu. Hữu ích khi muốn hoãn kết nối Celery/RabbitMQ.
        token_threshold: Ngưỡng token kích hoạt tóm tắt, kẹp về [500..32000].
        k_recent: Số tin nhắn gần nhất giữ lại, kẹp về [1..50].
        summary_timeout_s: Thời gian chờ tóm tắt, kẹp về [1..60].
    """

    def __init__(
        self,
        broker: SummaryBroker | None = None,
        broker_loader: BrokerLoader | None = None,
        token_threshold: int = DEFAULT_TOKEN_THRESHOLD,
        k_recent: int = DEFAULT_K_RECENT,
        summary_timeout_s: int = DEFAULT_SUMMARY_TIMEOUT_S,
    ) -> None:
        self._broker = broker
        self._broker_loader = broker_loader
        self._token_threshold = _clamp(
            token_threshold, MIN_TOKEN_THRESHOLD, MAX_TOKEN_THRESHOLD
        )
        self._k_recent = _clamp(k_recent, MIN_K_RECENT, MAX_K_RECENT)
        self._summary_timeout_s = _clamp(
            summary_timeout_s, MIN_SUMMARY_TIMEOUT_S, MAX_SUMMARY_TIMEOUT_S
        )
        # Cache phần tóm tắt đã hoàn tất theo session_id để tái sử dụng cho các
        # request kế tiếp trong cùng phiên (R9.6).
        self._summary_cache: dict[str, str] = {}

    # ------------------------------------------------------------------
    # Quyết định tóm tắt (R9.1)
    # ------------------------------------------------------------------
    def needs_summarization(
        self, history_tokens: int, threshold: int | None = None
    ) -> bool:
        """Trả True khi tổng token lịch sử VƯỢT ngưỡng cấu hình (R9.1).

        Args:
            history_tokens: Tổng số token của lịch sử hội thoại (không âm).
            threshold: Ngưỡng token tùy chọn; nếu bỏ trống dùng ngưỡng của
                worker. Giá trị được kẹp về [500..32000].

        Returns:
            ``True`` nếu ``history_tokens`` lớn hơn ngưỡng, ngược lại ``False``.
        """
        effective = (
            self._token_threshold
            if threshold is None
            else _clamp(threshold, MIN_TOKEN_THRESHOLD, MAX_TOKEN_THRESHOLD)
        )
        # "vượt ngưỡng" = lớn hơn hẳn (R9.1).
        return history_tokens > effective

    # ------------------------------------------------------------------
    # Tách lịch sử: old + K tin gần nhất (R9.1)
    # ------------------------------------------------------------------
    def split_history(
        self, messages: list[Message], k: int | None = None
    ) -> tuple[list[Message], list[Message]]:
        """Tách ``messages`` thành ``(old_messages, k_recent)`` (R9.1).

        Giữ lại ĐÚNG K tin nhắn gần nhất (K kẹp về [1..50]); các tin còn lại
        (cũ hơn) là phần được đem đi tóm tắt. Thứ tự thời gian được bảo toàn.

        - Nếu số tin <= K: ``old_messages`` rỗng, ``k_recent`` là toàn bộ.
        - Danh sách trả về là bản sao nông (shallow copy) để tránh chia sẻ
          tham chiếu tới danh sách gốc.
        """
        effective_k = (
            self._k_recent if k is None else _clamp(k, MIN_K_RECENT, MAX_K_RECENT)
        )
        if len(messages) <= effective_k:
            return [], list(messages)
        return list(messages[:-effective_k]), list(messages[-effective_k:])

    # ------------------------------------------------------------------
    # Enqueue tóm tắt bất đồng bộ (R9.2, R9.5)
    # ------------------------------------------------------------------
    def _get_broker(self) -> SummaryBroker:
        """Lấy broker đã tiêm, hoặc nạp lười qua ``broker_loader``."""
        if self._broker is None:
            if self._broker_loader is None:
                raise RuntimeError(
                    "Chưa cấu hình broker cho ContextWorker. Hãy tiêm 'broker' "
                    "hoặc cung cấp 'broker_loader' khi khởi tạo."
                )
            self._broker = self._broker_loader()
        return self._broker

    async def enqueue_summary(
        self, session_id: str, old_messages: list[Message]
    ) -> None:
        """Đưa tác vụ tóm tắt ``old_messages`` vào hàng đợi bất đồng bộ (R9.2).

        Bảo đảm:
        - KHÔNG chặn event loop: việc publish (có thể chạm mạng) được đẩy sang
          thread executor qua ``run_in_executor``.
        - KHÔNG chờ kết quả tóm tắt: hàm trả về ngay sau khi publish xong.
        - Tác vụ mang timeout ``summary_timeout_s`` (mặc định 10s) để worker hủy
          khi vượt quá (R9.5).

        Nếu thao tác publish vượt quá ~100ms, một cảnh báo được ghi log để phục
        vụ giám sát ngân sách độ trễ của R9.2 (không ném lỗi ra luồng chính).
        """
        payload = {
            "messages": [asdict(m) for m in old_messages],
            "timeout_s": self._summary_timeout_s,
        }

        broker = self._get_broker()
        loop = asyncio.get_running_loop()

        start = time.perf_counter()
        # Đẩy publish sang executor để không chặn event loop (R9.2).
        await loop.run_in_executor(
            None,
            broker.enqueue,
            session_id,
            payload,
            self._summary_timeout_s,
        )
        elapsed_ms = (time.perf_counter() - start) * 1000.0

        if elapsed_ms > 100.0:
            logger.warning(
                "enqueue_summary cho session=%s mất %.1fms (> ngân sách 100ms, R9.2)",
                session_id,
                elapsed_ms,
            )

    # ------------------------------------------------------------------
    # Dựng prompt: [summary] + [k_recent] + [new_query] / fallback (R9.3, R9.4)
    # ------------------------------------------------------------------
    def build_prompt(
        self,
        summary: str | None,
        k_recent: list[Message],
        new_query: Message,
        token_threshold: int | None = None,
    ) -> list[Message]:
        """Dựng danh sách ``Message`` gửi tới model chính (R9.3, R9.4).

        - Khi CÓ tóm tắt hợp lệ (``summary`` không rỗng): trả về đúng thứ tự ba
          phần ``[summary] + [k_recent] + [new_query]`` (R9.3). Phần tóm tắt được
          bọc thành một ``Message`` vai trò ``system`` với ``token_count`` ước
          lượng nhẹ.
        - Khi tóm tắt THẤT BẠI/CHƯA XONG (``summary`` là ``None`` hoặc rỗng):
          fallback dùng lịch sử (``k_recent``) cắt bớt sao cho tổng token KHÔNG
          vượt ngưỡng token cấu hình, ƯU TIÊN giữ các tin nhắn gần nhất, rồi nối
          ``new_query`` (R9.4). ``new_query`` luôn được giữ lại vì đó là câu hỏi
          hiện tại cần gửi đi.

        Args:
            summary: Chuỗi tóm tắt lịch sử, hoặc ``None`` nếu chưa có.
            k_recent: K tin nhắn gần nhất (thứ tự thời gian tăng dần).
            new_query: Câu hỏi mới của người dùng.
            token_threshold: Ngưỡng token tùy chọn cho nhánh fallback; nếu bỏ
                trống dùng ngưỡng của worker. Giá trị được kẹp về [500..32000].

        Returns:
            Danh sách ``Message`` theo đúng thứ tự để gửi tới model.
        """
        if summary is not None and summary.strip():
            summary_message = Message(
                role=SUMMARY_MESSAGE_ROLE,
                content=summary.strip(),
                token_count=estimate_tokens(summary),
            )
            return [summary_message, *k_recent, new_query]

        # Nhánh fallback (R9.4): tóm tắt thất bại/chưa xong.
        return self._build_truncated_prompt(k_recent, new_query, token_threshold)

    def _build_truncated_prompt(
        self,
        history: list[Message],
        new_query: Message,
        token_threshold: int | None,
    ) -> list[Message]:
        """Cắt ``history`` để tổng token <= ngưỡng, ưu tiên tin gần nhất (R9.4).

        ``new_query`` luôn được giữ (kể cả khi tự nó đã vượt ngưỡng), sau đó nạp
        thêm các tin nhắn lịch sử từ gần nhất tới cũ nhất chừng nào còn nằm trong
        ngân sách token. Thứ tự thời gian của kết quả được bảo toàn.
        """
        effective_threshold = (
            self._token_threshold
            if token_threshold is None
            else _clamp(token_threshold, MIN_TOKEN_THRESHOLD, MAX_TOKEN_THRESHOLD)
        )

        # new_query luôn có mặt; phần ngân sách còn lại dành cho lịch sử.
        remaining_budget = effective_threshold - max(0, new_query.token_count)

        selected_reversed: list[Message] = []
        # Duyệt từ tin gần nhất tới cũ nhất để ưu tiên giữ tin gần nhất.
        for message in reversed(history):
            cost = max(0, message.token_count)
            if cost <= remaining_budget:
                selected_reversed.append(message)
                remaining_budget -= cost
            else:
                # Vượt ngân sách -> dừng, các tin cũ hơn cũng bị cắt bỏ.
                break

        selected = list(reversed(selected_reversed))
        selected.append(new_query)
        return selected

    # ------------------------------------------------------------------
    # Cache tóm tắt theo session_id (R9.6)
    # ------------------------------------------------------------------
    def cache_summary(self, session_id: str, summary: str) -> None:
        """Lưu phần tóm tắt đã hoàn tất cho ``session_id`` để tái sử dụng (R9.6)."""
        self._summary_cache[session_id] = summary

    def get_cached_summary(self, session_id: str) -> str | None:
        """Lấy phần tóm tắt đã cache cho ``session_id`` (``None`` nếu chưa có)."""
        return self._summary_cache.get(session_id)

    def invalidate_summary(self, session_id: str) -> None:
        """Xóa tóm tắt đã cache của ``session_id`` (an toàn nếu không tồn tại).

        Được gọi khi lịch sử hội thoại vượt ngưỡng token lần kế tiếp, buộc kích
        hoạt lại quá trình tóm tắt thay vì tái dùng bản cũ (R9.6).
        """
        self._summary_cache.pop(session_id, None)
