"""Streaming_Handler — chuyển tiếp phản hồi dạng luồng SSE (R6).

Thành phần này biến một luồng chunk nhận từ Provider thành một luồng
Server-Sent Events (SSE) tương thích định dạng streaming của OpenAI Chat
Completions, để API_Gateway trả về cho client với ``Content-Type:
text/event-stream`` (R1.5, R6.1).

Bảo đảm cốt lõi bám sát acceptance criteria của Requirement 6:

- Chuyển tiếp từng chunk theo ĐÚNG thứ tự nhận được, KHÔNG thay đổi nội dung
  chunk và KHÔNG gộp nhiều chunk thành một — mỗi chunk upstream sinh ra đúng
  một sự kiện ``data:`` (R6.2).
- Khi luồng kết thúc bình thường, sự kiện cuối cùng gửi tới client là
  ``data: [DONE]`` rồi đóng luồng (R6.3).
- Nếu không nhận được chunk ĐẦU TIÊN trong vòng 30 giây, gửi một chunk lỗi định
  dạng OpenAI cho biết hết thời gian chờ chunk đầu rồi đóng luồng, và KHÔNG gửi
  ``data: [DONE]`` (R6.4).
- Nếu khoảng cách giữa hai chunk liên tiếp vượt quá 60 giây, hoặc kết nối tới
  Provider bị ngắt giữa chừng, gửi một chunk lỗi định dạng OpenAI cho biết luồng
  bị gián đoạn rồi đóng luồng, và KHÔNG gửi ``data: [DONE]`` (R6.5).
- Khi client ngắt kết nối trong lúc đang truyền, hủy request đang mở tới Provider
  và giải phóng tài nguyên liên quan trong vòng 5 giây (R6.6).

Thiết kế: ``StreamingHandler.stream`` là một async generator sinh ra các chuỗi
SSE đã định dạng, nhận vào một async iterator/iterable chunk từ Provider (được
tiêm vào nên dễ mock/kiểm thử). Mỗi phần tử của iterator là "phần dữ liệu" của
một chunk (một ``dict`` sẽ được JSON-encode, hoặc một chuỗi/bytes đã sẵn sàng);
handler bọc mỗi phần tử thành đúng một sự kiện ``data: <payload>\n\n``.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from typing import Any, AsyncIterator, Awaitable, Callable

from app.components.error_mapper import ErrorMapper

# Thời gian chờ chunk đầu tiên từ Provider (R6.4).
DEFAULT_FIRST_CHUNK_TIMEOUT_S = 30.0

# Khoảng cách tối đa cho phép giữa hai chunk liên tiếp (R6.5).
DEFAULT_INTER_CHUNK_TIMEOUT_S = 60.0

# Giới hạn thời gian hủy request upstream khi client ngắt kết nối (R6.6).
DEFAULT_CANCEL_TIMEOUT_S = 5.0

# Sự kiện SSE báo kết thúc luồng bình thường (R6.3).
DONE_EVENT = "data: [DONE]\n\n"

# Hàm hủy request Provider đang mở (đồng bộ hoặc bất đồng bộ).
CancelHook = Callable[[], Any]


class StreamingHandler:
    """Chuyển tiếp luồng chunk Provider thành SSE tương thích OpenAI (R6)."""

    def __init__(
        self,
        *,
        error_mapper: ErrorMapper | None = None,
        first_chunk_timeout_s: float = DEFAULT_FIRST_CHUNK_TIMEOUT_S,
        inter_chunk_timeout_s: float = DEFAULT_INTER_CHUNK_TIMEOUT_S,
        cancel_timeout_s: float = DEFAULT_CANCEL_TIMEOUT_S,
    ) -> None:
        self._error_mapper = error_mapper or ErrorMapper()
        self._first_chunk_timeout_s = first_chunk_timeout_s
        self._inter_chunk_timeout_s = inter_chunk_timeout_s
        self._cancel_timeout_s = cancel_timeout_s

    # ------------------------------------------------------------------
    # Luồng SSE chính (R6.1–R6.6)
    # ------------------------------------------------------------------

    async def stream(
        self,
        upstream: AsyncIterator[Any],
        *,
        request_id: str = "",
        on_cancel: CancelHook | None = None,
    ) -> AsyncIterator[str]:
        """Sinh luồng SSE từ ``upstream`` (async iterator các chunk Provider).

        Tham số:
        - ``upstream``: async iterator/iterable sinh ra từng chunk theo thứ tự
          Provider trả về. Kết thúc bình thường bằng ``StopAsyncIteration``.
        - ``request_id``: định danh truy vết đính kèm vào chunk lỗi (R15.6).
        - ``on_cancel``: hàm (tùy chọn, đồng bộ/bất đồng bộ) hủy request đang mở
          tới Provider khi client ngắt kết nối (R6.6). Ngoài ra handler cũng gọi
          ``aclose()`` của iterator nếu có.

        Sinh ra các chuỗi SSE đã định dạng. Kết thúc bình thường -> phát
        ``data: [DONE]``. Timeout/gián đoạn -> phát chunk lỗi OpenAI, KHÔNG phát
        ``[DONE]``. Client ngắt kết nối -> hủy upstream trong <= 5 giây.
        """
        aiterator = self._as_async_iterator(upstream)
        normal_completion = False
        try:
            # --- Chunk đầu tiên: áp ngưỡng chờ 30s (R6.4) ---
            try:
                chunk = await asyncio.wait_for(
                    aiterator.__anext__(), timeout=self._first_chunk_timeout_s
                )
            except asyncio.TimeoutError:
                yield self._error_event(
                    message=(
                        "Timed out waiting for the first streaming chunk from the "
                        "upstream provider."
                    ),
                    request_id=request_id,
                    http_status=504,
                    code="stream_first_chunk_timeout",
                )
                return
            except StopAsyncIteration:
                # Luồng rỗng nhưng kết thúc hợp lệ -> coi là kết thúc bình thường.
                normal_completion = True
                yield DONE_EVENT
                return
            except (asyncio.CancelledError, GeneratorExit):
                raise
            except Exception:
                # Kết nối tới Provider bị ngắt trước cả chunk đầu (R6.5).
                yield self._error_event(
                    message="The upstream provider stream was interrupted.",
                    request_id=request_id,
                    http_status=502,
                    code="stream_interrupted",
                )
                return

            yield self._format_chunk(chunk)

            # --- Các chunk tiếp theo: áp ngưỡng gián đoạn 60s (R6.5) ---
            while True:
                try:
                    chunk = await asyncio.wait_for(
                        aiterator.__anext__(), timeout=self._inter_chunk_timeout_s
                    )
                except StopAsyncIteration:
                    break
                except asyncio.TimeoutError:
                    yield self._error_event(
                        message=(
                            "The upstream provider stream stalled: exceeded the "
                            "maximum gap allowed between chunks."
                        ),
                        request_id=request_id,
                        http_status=504,
                        code="stream_stalled",
                    )
                    return
                except (asyncio.CancelledError, GeneratorExit):
                    raise
                except Exception:
                    # Kết nối tới Provider bị ngắt giữa chừng (R6.5).
                    yield self._error_event(
                        message="The upstream provider stream was interrupted.",
                        request_id=request_id,
                        http_status=502,
                        code="stream_interrupted",
                    )
                    return

                yield self._format_chunk(chunk)

            # --- Kết thúc bình thường: phát [DONE] rồi đóng luồng (R6.3) ---
            normal_completion = True
            yield DONE_EVENT
        finally:
            # Bất kỳ kết thúc bất thường nào (timeout, gián đoạn, client ngắt kết
            # nối) đều phải hủy request upstream và giải phóng tài nguyên (R6.6).
            # Không được ``yield`` trong finally khi đang bị đóng generator; chỉ
            # thực hiện thao tác dọn dẹp bất đồng bộ có giới hạn thời gian.
            if not normal_completion:
                await self._cancel_upstream(aiterator, on_cancel)

    # ------------------------------------------------------------------
    # Định dạng SSE
    # ------------------------------------------------------------------

    def _format_chunk(self, chunk: Any) -> str:
        """Bọc một chunk Provider thành đúng một sự kiện SSE ``data:`` (R6.2).

        Nội dung chunk được giữ nguyên (không thay đổi, không gộp). ``dict``/danh
        sách được JSON-encode; ``bytes`` được decode UTF-8; chuỗi giữ nguyên.
        """
        data = self._chunk_to_data(chunk)
        return f"data: {data}\n\n"

    @staticmethod
    def _chunk_to_data(chunk: Any) -> str:
        """Chuyển phần dữ liệu chunk thành chuỗi payload cho dòng ``data:``."""
        if isinstance(chunk, (bytes, bytearray)):
            return bytes(chunk).decode("utf-8")
        if isinstance(chunk, str):
            return chunk
        # dict / list / số ... -> JSON compact, giữ nguyên Unicode.
        return json.dumps(chunk, ensure_ascii=False, separators=(",", ":"))

    def _error_event(
        self,
        *,
        message: str,
        request_id: str,
        http_status: int,
        code: str,
    ) -> str:
        """Dựng một sự kiện SSE mang đối tượng lỗi định dạng OpenAI (R6.4, R6.5).

        Không kèm ``[DONE]`` sau chunk lỗi — caller đóng luồng ngay sau đó.
        """
        _status, payload = self._error_mapper.to_openai_error(
            message=message,
            error_type="api_error",
            http_status=http_status,
            code=code,
            request_id=request_id,
        )
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        return f"data: {data}\n\n"

    # ------------------------------------------------------------------
    # Hủy upstream / dọn dẹp tài nguyên (R6.6)
    # ------------------------------------------------------------------

    async def _cancel_upstream(
        self, aiterator: AsyncIterator[Any], on_cancel: CancelHook | None
    ) -> None:
        """Hủy request Provider đang mở trong vòng ``cancel_timeout_s`` (R6.6).

        Chạy thao tác dọn dẹp như một task độc lập để không bị hủy lây khi chính
        generator đang bị đóng/hủy, đồng thời giới hạn thời gian chờ ở 5 giây.
        """
        cleanup_task = asyncio.ensure_future(self._run_cleanup(aiterator, on_cancel))
        try:
            await asyncio.wait_for(asyncio.shield(cleanup_task), self._cancel_timeout_s)
        except asyncio.TimeoutError:
            # Quá 5s: trả quyền điều khiển; task dọn dẹp tiếp tục chạy nền.
            pass
        except asyncio.CancelledError:
            # Bản thân đang bị hủy: để task dọn dẹp chạy tiếp nhằm giải phóng
            # tài nguyên, không chặn việc lan truyền hủy.
            pass
        except Exception:
            # Lỗi khi dọn dẹp không được che khuất việc đóng luồng.
            pass

    @staticmethod
    async def _run_cleanup(
        aiterator: AsyncIterator[Any], on_cancel: CancelHook | None
    ) -> None:
        """Gọi hook hủy (nếu có) rồi đóng iterator upstream (nếu hỗ trợ)."""
        if on_cancel is not None:
            try:
                result = on_cancel()
                if inspect.isawaitable(result):
                    await result
            except Exception:
                pass

        aclose = getattr(aiterator, "aclose", None)
        if callable(aclose):
            try:
                await aclose()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Trợ giúp
    # ------------------------------------------------------------------

    @staticmethod
    def _as_async_iterator(upstream: Any) -> AsyncIterator[Any]:
        """Lấy async iterator từ một async iterable hoặc async iterator sẵn có."""
        if hasattr(upstream, "__anext__"):
            return upstream  # type: ignore[return-value]
        if hasattr(upstream, "__aiter__"):
            return upstream.__aiter__()
        raise TypeError(
            "upstream phải là async iterator hoặc async iterable of chunks"
        )
