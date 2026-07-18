"""Prompt_Compressor (R8).

Nén prompt đầu vào để giảm số token gửi tới Provider, theo hai tầng:

- ``compress_heuristic(prompt)`` (R8.1, R8.2) — tầng nén rẻ chạy trên CPU, LUÔN
  áp dụng khi bật nén. Thu gọn mọi chuỗi khoảng trắng liên tiếp (dấu cách, tab,
  xuống dòng) thành MỘT khoảng trắng đơn, loại bỏ khoảng trắng đầu/cuối prompt,
  và chuẩn hóa định dạng JSON/Markdown bằng cách loại bỏ khoảng trắng/xuống dòng
  dư thừa nằm NGOÀI nội dung có nghĩa (R8.1). Đồng thời GIỮ NGUYÊN từng ký tự
  đối với nội dung nằm trong khối mã (fenced ```...``` và inline `...`) và các
  chuỗi được bao bởi dấu ngoặc kép (R8.2).

- ``compress(...)`` (R8.3–R8.7) — tầng nén sâu dựa trên perplexity (LLMLingua)
  kèm cơ chế fail-safe và ghi metrics. Được TRIỂN KHAI Ở TASK 12.2; task này chỉ
  đặt nền tảng heuristic và giữ chỗ để 12.2 bổ sung mà không phải sửa cấu trúc.

Vùng được bảo vệ (protected regions) được nhận diện theo thứ tự ưu tiên:

1. Fenced code block:  ```...```  (giữ nguyên cả nội dung nhiều dòng bên trong).
2. Inline code:        `...`      (một cặp backtick đơn).
3. Double-quoted string: "..."    (hỗ trợ ký tự escape ``\\"`` bên trong).

Thứ tự ưu tiên bảo đảm một dấu ngoặc kép nằm trong khối mã KHÔNG bị hiểu nhầm là
ranh giới chuỗi. Các vùng bảo vệ không kết thúc (unterminated) sẽ không khớp và
được coi là văn bản thường — tránh nuốt phần còn lại của prompt.
"""

from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from dataclasses import dataclass
from typing import Callable, Optional, Protocol, runtime_checkable

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Import LLMLingua có bảo vệ (R8.3)
# ---------------------------------------------------------------------------
# LLMLingua là phụ thuộc nặng (GPU/torch), có thể không cài trong mọi môi
# trường. Bọc import trong try/except để module LUÔN import được; khi thư viện
# vắng mặt, tầng nén sâu tự suy biến an toàn về prompt gốc (fail-safe R8.5).
try:  # pragma: no cover - phụ thuộc môi trường
    from llmlingua import PromptCompressor as _LLMLinguaCompressor  # type: ignore
except Exception:  # noqa: BLE001 - thiếu thư viện là hợp lệ, không được vỡ import
    _LLMLinguaCompressor = None

# True nếu thư viện LLMLingua sẵn sàng để dựng bộ nén sâu mặc định.
LLMLINGUA_AVAILABLE: bool = _LLMLinguaCompressor is not None

# ---------------------------------------------------------------------------
# Kiểu kết quả nén (chuẩn bị cho tầng nén sâu ở task 12.2)
# ---------------------------------------------------------------------------


@dataclass
class CompressResult:
    """Kết quả một lần nén prompt (R8.4).

    Task 12.1 chỉ dùng tầng heuristic nên chưa tạo ra ``CompressResult``; kiểu
    này được định nghĩa sẵn để ``compress(...)`` ở task 12.2 ghi nhận metrics
    token trước/sau và tỷ lệ nén mà không phải đổi cấu trúc module.
    """

    prompt: str                 # prompt cuối cùng gửi đi (đã nén hoặc gốc)
    original_tokens: int        # số token trước khi nén
    compressed_tokens: int      # số token sau khi nén
    ratio: float                # compressed_tokens / original_tokens
    deep_applied: bool = False  # True nếu đã áp dụng nén sâu (LLMLingua)
    fell_back: bool = False     # True nếu fail-safe -> trả prompt gốc


# ---------------------------------------------------------------------------
# Hằng số cấu hình cho tầng nén sâu (R8.3, R8.7)
# ---------------------------------------------------------------------------

# Ngưỡng an toàn tỷ lệ nén (R8.3, R8.6): số token sau nén KHÔNG được thấp hơn
# 50% số token gốc, nếu không kết quả nén bị loại bỏ và trả prompt gốc.
DEFAULT_MIN_RATIO: float = 0.5

# Thời gian tối đa (giây) cho một lần nén sâu trước khi hủy và fail-safe (R8.7).
DEFAULT_TIMEOUT_S: int = 5


# ---------------------------------------------------------------------------
# Kiểu phụ thuộc có thể tiêm/giả lập (injectable) cho nén sâu và đo lường
# ---------------------------------------------------------------------------

# Bộ nén sâu: nhận prompt và trả prompt đã nén. Trừu tượng hóa LLMLingua để dễ
# thay thế/giả lập trong kiểm thử mà không cần GPU.
DeepCompressor = Callable[[str], str]

# Bộ đếm token: ánh xạ chuỗi -> số token (không âm). Cho phép tiêm tokenizer
# thật (ví dụ tiktoken) hoặc bộ đếm heuristic đơn giản.
TokenCounter = Callable[[str], int]


@runtime_checkable
class MetricsSink(Protocol):
    """Giao diện tối thiểu để ghi nhận metric token nén (R8.4).

    Tương thích với ``ObservabilityService.add_tokens_saved``. Nếu sink cung cấp
    thêm phương thức ``record_compression(original, compressed, ratio)`` thì bộ
    nén sẽ ưu tiên dùng để ghi đầy đủ token trước/sau/tỷ lệ.
    """

    def add_tokens_saved(self, source: str, amount: int) -> None:  # pragma: no cover - protocol
        ...


def _default_token_counter(text: str) -> int:
    """Bộ đếm token mặc định: đếm theo khoảng trắng (word-based).

    Đủ dùng để đánh giá ngưỡng an toàn tỷ lệ nén khi chưa tiêm tokenizer thật.
    Chuỗi rỗng/toàn khoảng trắng cho 0 token.
    """
    if not text:
        return 0
    return len(text.split())


def _build_llmlingua_compressor(min_ratio: float) -> DeepCompressor:
    """Dựng adapter gọi LLMLingua thật thành ``DeepCompressor`` (R8.3).

    Chỉ được gọi khi ``LLMLINGUA_AVAILABLE`` là True. Việc khởi tạo có thể tải
    mô hình (tốn tài nguyên) nên được hoãn tới khi thực sự cần nén sâu.
    """
    engine = _LLMLinguaCompressor()  # type: ignore[misc]

    def _compress(prompt: str) -> str:
        # ``rate`` là tỷ lệ token muốn giữ lại; giữ >= ngưỡng an toàn để tôn
        # trọng R8.3 (>= 50% token gốc).
        rate = max(float(min_ratio), DEFAULT_MIN_RATIO)
        result = engine.compress_prompt(prompt, rate=rate)  # type: ignore[attr-defined]
        if isinstance(result, dict):
            return result.get("compressed_prompt", prompt)
        return str(result)

    return _compress


# ---------------------------------------------------------------------------
# Nhận diện vùng được bảo vệ (R8.2)
# ---------------------------------------------------------------------------

# Alternation được thử tuần tự trái -> phải tại mỗi vị trí, nên fenced (dài nhất)
# đứng trước inline, và inline đứng trước double-quoted string.
_PROTECTED_PATTERN = re.compile(
    r"(?P<fenced>```[\s\S]*?```)"      # ```...``` nhiều dòng, non-greedy
    r"|(?P<inline>`[^`]*`)"            # `...` inline, không chứa backtick
    r'|(?P<dquote>"(?:[^"\\]|\\.)*")'  # "..." có hỗ trợ escape \" bên trong
)

# Mọi chuỗi khoảng trắng liên tiếp (dấu cách, tab, xuống dòng, ...).
_WHITESPACE_RUN = re.compile(r"\s+")


class PromptCompressor:
    """Nén prompt thích ứng (R8).

    - ``compress_heuristic`` (R8.1, R8.2) — tầng nén rẻ chạy trên CPU, luôn áp
      dụng khi bật nén.
    - ``compress`` (R8.3–R8.7) — tầng nén sâu (LLMLingua) khi bật cờ nén sâu và
      có GPU, kèm cơ chế fail-safe (lỗi/timeout/vượt ngưỡng an toàn -> trả prompt
      gốc) và ghi metrics token trước/sau/tỷ lệ.

    Các phụ thuộc nặng (bộ nén sâu, tokenizer, metrics sink) đều có thể tiêm vào
    qua constructor để dễ giả lập trong kiểm thử và tránh phụ thuộc GPU.
    """

    def __init__(
        self,
        deep_compressor: Optional[DeepCompressor] = None,
        token_counter: Optional[TokenCounter] = None,
        metrics: Optional[MetricsSink] = None,
        min_ratio: float = DEFAULT_MIN_RATIO,
    ) -> None:
        """Khởi tạo bộ nén với các phụ thuộc tùy chọn có thể tiêm/giả lập.

        Args:
            deep_compressor: Bộ nén sâu (LLMLingua) dạng ``Callable[[str], str]``.
                Nếu bỏ trống, bộ nén sẽ cố dựng adapter LLMLingua thật khi cần
                (chỉ khi thư viện khả dụng); nếu không có, tầng nén sâu fail-safe.
            token_counter: Bộ đếm token; mặc định đếm theo khoảng trắng.
            metrics: Sink ghi nhận metric token nén (R8.4); tương thích với
                ``ObservabilityService``. Fail-open nếu ghi metric lỗi.
            min_ratio: Ngưỡng an toàn tỷ lệ token sau/trước nén (R8.3, R8.6),
                kẹp về [0.0, 1.0]; mặc định 0.5.
        """
        self._deep_compressor = deep_compressor
        self._token_counter: TokenCounter = token_counter or _default_token_counter
        self._metrics = metrics
        try:
            ratio = float(min_ratio)
        except (TypeError, ValueError):
            ratio = DEFAULT_MIN_RATIO
        # Kẹp ngưỡng an toàn về khoảng hợp lệ [0.0, 1.0].
        self._min_ratio = min(1.0, max(0.0, ratio))

    def compress_heuristic(self, prompt: str) -> str:
        """Nén heuristic: thu gọn khoảng trắng ngoài vùng bảo vệ (R8.1, R8.2).

        Xử lý:
        - Thu gọn mọi chuỗi khoảng trắng liên tiếp thành MỘT khoảng trắng đơn ở
          các đoạn văn bản thường (R8.1).
        - Loại bỏ khoảng trắng ở đầu và cuối prompt (R8.1).
        - GIỮ NGUYÊN từng ký tự đối với nội dung trong code block (fenced/inline)
          và chuỗi trong dấu ngoặc kép (R8.2).

        Args:
            prompt: Prompt gốc cần nén. Không phải chuỗi -> ép về ``str``.

        Returns:
            Prompt đã thu gọn khoảng trắng, bảo toàn nguyên vẹn vùng được bảo vệ.
        """
        if not isinstance(prompt, str):
            prompt = str(prompt)

        parts: list[str] = []
        last_end = 0

        for match in _PROTECTED_PATTERN.finditer(prompt):
            # Đoạn văn bản thường trước vùng được bảo vệ -> thu gọn khoảng trắng.
            normal = prompt[last_end : match.start()]
            if normal:
                parts.append(_WHITESPACE_RUN.sub(" ", normal))
            # Vùng được bảo vệ -> giữ nguyên từng ký tự (R8.2).
            parts.append(match.group(0))
            last_end = match.end()

        # Đoạn văn bản thường còn lại sau vùng bảo vệ cuối cùng.
        tail = prompt[last_end:]
        if tail:
            parts.append(_WHITESPACE_RUN.sub(" ", tail))

        # Trim đầu/cuối toàn bộ prompt (R8.1). ``strip`` không đụng tới nội dung
        # bên trong vùng bảo vệ vì các vùng đó nằm giữa chuỗi kết quả.
        return "".join(parts).strip()

    # ------------------------------------------------------------------
    # Nén sâu + fail-safe (R8.3–R8.7)
    # ------------------------------------------------------------------
    def compress(
        self,
        prompt: str,
        deep: bool,
        has_gpu: bool,
        timeout_s: int = DEFAULT_TIMEOUT_S,
    ) -> CompressResult:
        """Nén thích ứng với cơ chế fail-safe và ghi metrics (R8.3–R8.7).

        Luồng xử lý:

        1. Đếm token prompt gốc và LUÔN áp dụng nén heuristic (R8.1) làm bước
           tiền xử lý khi bật nén.
        2. Nếu KHÔNG bật nén sâu hoặc KHÔNG có GPU: trả kết quả heuristic.
        3. Nếu bật nén sâu VÀ có GPU: chạy LLMLingua trong giới hạn ``timeout_s``
           giây (mặc định 5) sao cho số token sau nén >= 50% token gốc (R8.3).
        4. Fail-safe: nếu nén phát sinh lỗi (R8.5), quá thời gian (R8.7), hoặc
           kết quả vượt ngưỡng an toàn (< 50% token gốc, R8.6), loại bỏ kết quả
           nén và trả về prompt gốc CHƯA nén, giữ nguyên nội dung.
        5. Ghi metrics token trước/sau/tỷ lệ vào sink (R8.4), theo cơ chế
           fail-open (lỗi metric không làm gián đoạn request).

        Args:
            prompt: Prompt gốc cần nén. Không phải chuỗi -> ép về ``str``.
            deep: Cờ bật nén sâu (perplexity/LLMLingua).
            has_gpu: Có ít nhất một GPU khả dụng hay không.
            timeout_s: Giới hạn thời gian nén sâu (giây), mặc định 5 (R8.7).

        Returns:
            ``CompressResult`` mô tả prompt cuối cùng và metric token.
        """
        if not isinstance(prompt, str):
            prompt = str(prompt)

        original_prompt = prompt
        original_tokens = self._count_tokens(original_prompt)

        # (1) Heuristic luôn áp dụng khi bật nén (R8.1).
        heuristic_prompt = self.compress_heuristic(original_prompt)

        # (2) Không nén sâu hoặc không có GPU -> dừng ở kết quả heuristic.
        if not (deep and has_gpu):
            compressed_tokens = self._count_tokens(heuristic_prompt)
            result = CompressResult(
                prompt=heuristic_prompt,
                original_tokens=original_tokens,
                compressed_tokens=compressed_tokens,
                ratio=self._ratio(original_tokens, compressed_tokens),
                deep_applied=False,
                fell_back=False,
            )
            self._record_metrics(result)
            return result

        # (3) Nén sâu: cần một bộ nén khả dụng.
        deep_compressor = self._resolve_deep_compressor()
        if deep_compressor is None:
            # Không có bộ nén sâu -> fail-safe trả prompt gốc (R8.5).
            return self._fallback(
                original_prompt, original_tokens, "không có bộ nén sâu khả dụng"
            )

        try:
            deep_prompt = self._run_with_timeout(
                deep_compressor, heuristic_prompt, timeout_s
            )
        except FutureTimeoutError:
            # (R8.7) Quá thời gian -> hủy và trả prompt gốc.
            return self._fallback(
                original_prompt, original_tokens, "nén sâu vượt quá thời gian cho phép"
            )
        except Exception:  # noqa: BLE001 - (R8.5) mọi lỗi -> fail-safe
            logger.exception("Nén sâu phát sinh lỗi, fail-safe trả prompt gốc")
            return self._fallback(
                original_prompt, original_tokens, "nén sâu phát sinh lỗi"
            )

        # Kết quả nén sâu không hợp lệ -> fail-safe (R8.5).
        if not isinstance(deep_prompt, str) or not deep_prompt:
            return self._fallback(
                original_prompt, original_tokens, "kết quả nén sâu không hợp lệ"
            )

        compressed_tokens = self._count_tokens(deep_prompt)

        # (R8.3, R8.6) Ngưỡng an toàn: số token sau nén không được thấp hơn 50%
        # token gốc. Vi phạm -> loại kết quả nén, trả prompt gốc.
        if original_tokens > 0 and compressed_tokens < self._min_ratio * original_tokens:
            return self._fallback(
                original_prompt,
                original_tokens,
                "kết quả nén vượt ngưỡng an toàn tỷ lệ token",
            )

        result = CompressResult(
            prompt=deep_prompt,
            original_tokens=original_tokens,
            compressed_tokens=compressed_tokens,
            ratio=self._ratio(original_tokens, compressed_tokens),
            deep_applied=True,
            fell_back=False,
        )
        self._record_metrics(result)
        return result

    # ------------------------------------------------------------------
    # Helpers nội bộ
    # ------------------------------------------------------------------
    def _fallback(
        self, original_prompt: str, original_tokens: int, reason: str
    ) -> CompressResult:
        """Tạo kết quả fail-safe: trả prompt gốc chưa nén (R8.5, R8.6, R8.7)."""
        logger.warning("Prompt_Compressor fail-safe (%s) -> trả prompt gốc", reason)
        result = CompressResult(
            prompt=original_prompt,
            original_tokens=original_tokens,
            compressed_tokens=original_tokens,
            ratio=1.0,
            deep_applied=False,
            fell_back=True,
        )
        self._record_metrics(result)
        return result

    def _resolve_deep_compressor(self) -> Optional[DeepCompressor]:
        """Trả bộ nén sâu đã tiêm, hoặc dựng adapter LLMLingua thật nếu có."""
        if self._deep_compressor is not None:
            return self._deep_compressor
        if LLMLINGUA_AVAILABLE:
            try:
                self._deep_compressor = _build_llmlingua_compressor(self._min_ratio)
                return self._deep_compressor
            except Exception:  # noqa: BLE001 - không dựng được -> fail-safe (R8.5)
                logger.exception("Không khởi tạo được LLMLingua, sẽ fail-safe")
                return None
        return None

    def _run_with_timeout(
        self, fn: DeepCompressor, prompt: str, timeout_s: int
    ) -> str:
        """Chạy ``fn(prompt)`` với giới hạn thời gian; quá hạn -> TimeoutError (R8.7).

        Dùng luồng riêng để không chặn luồng gọi vô hạn. Khi quá hạn, luồng nền
        bị bỏ mặc (LLMLingua không hỗ trợ hủy giữa chừng) nhưng luồng gọi không
        chờ nữa nhờ ``shutdown(wait=False)``.
        """
        try:
            timeout = float(timeout_s)
        except (TypeError, ValueError):
            timeout = float(DEFAULT_TIMEOUT_S)
        if timeout <= 0:
            timeout = float(DEFAULT_TIMEOUT_S)

        executor = ThreadPoolExecutor(max_workers=1)
        try:
            future = executor.submit(fn, prompt)
            return future.result(timeout=timeout)
        finally:
            # Không chờ luồng nền để tránh chặn khi nén sâu treo (R8.7).
            executor.shutdown(wait=False)

    def _count_tokens(self, text: str) -> int:
        """Đếm token qua bộ đếm đã tiêm, fail-open về đếm theo khoảng trắng."""
        try:
            count = int(self._token_counter(text))
            return count if count >= 0 else 0
        except Exception:  # noqa: BLE001 - lỗi tokenizer không được làm vỡ luồng
            logger.exception("Bộ đếm token lỗi, dùng bộ đếm khoảng trắng thay thế")
            return _default_token_counter(text)

    @staticmethod
    def _ratio(original_tokens: int, compressed_tokens: int) -> float:
        """Tỷ lệ nén = token sau / token gốc; tránh chia cho 0 (R8.4)."""
        if original_tokens <= 0:
            return 1.0
        return compressed_tokens / original_tokens

    def _record_metrics(self, result: CompressResult) -> None:
        """Ghi metrics token trước/sau/tỷ lệ vào sink, fail-open (R8.4, R11.7)."""
        if self._metrics is None:
            return
        try:
            # Ưu tiên API giàu thông tin nếu sink hỗ trợ ghi đủ trước/sau/tỷ lệ.
            recorder = getattr(self._metrics, "record_compression", None)
            if callable(recorder):
                recorder(
                    result.original_tokens,
                    result.compressed_tokens,
                    result.ratio,
                )
                return
            # Tương thích ObservabilityService: ghi số token tiết kiệm được.
            add_tokens_saved = getattr(self._metrics, "add_tokens_saved", None)
            if callable(add_tokens_saved):
                saved = result.original_tokens - result.compressed_tokens
                if saved > 0:
                    add_tokens_saved("nén prompt", saved)
        except Exception:  # noqa: BLE001 - fail-open, lỗi metric không chặn request
            logger.exception("Ghi metrics nén thất bại, bỏ qua (fail-open)")
