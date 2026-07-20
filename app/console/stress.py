"""Stress_Test_Runner (R7).

Bài kiểm thử tải: bắn N request ở Baseline_Mode (một key) và N request ở
Optimized_Mode (nhiều key + routing/fallback), giới hạn đồng thời bằng
``concurrency``, phát tiến độ ``completed/N``, hỗ trợ hủy giữa chừng, và đọc số
liệu từ Decision_Trace THẬT (R7.1–R7.6). Không sinh số liệu giả (R7.4).

Quy ước tiến độ & tổng số (đơn giản, đơn điệu, có tài liệu):

- Một Stress_Test gồm ĐÚNG ``N`` "logical request". Mỗi logical request được
  chạy ở CẢ hai chế độ (một lần Baseline + một lần Optimized). Vì vậy tổng số
  lần gọi pipeline khi không bị hủy là ``2N`` (N ở mỗi chế độ), khớp R7.2.
- ``StressTestReport.total == N``.
- ``StressTestHandle.completed`` đếm số logical request đã HOÀN TẤT trọn vẹn
  (cả hai chế độ đều đã phát và chạy xong). Nhờ đó ``0 <= completed <= N`` và
  đơn điệu không giảm (Property 23 / R7.5).

Quy ước duplicate_ratio (R7.1): ``floor(duplicate_ratio * N)`` request đầu tiên
tái sử dụng một body GIỐNG HỆT nhau (kích hoạt cache/collapse ở Optimized_Mode);
các request còn lại được gắn một dấu hiệu duy nhất (uniqueness marker) vào nội
dung tin nhắn cuối để trở thành biến thể khác nhau.

Hủy giữa chừng (R7.6): ``cancel(handle)`` bật cờ ``cancelled`` để KHÔNG phát
thêm request mới; các request đang bay (in-flight) vẫn được chạy xong; báo cáo
trả về mang ``cancelled=True`` và ``completed`` bằng số logical request đã hoàn
tất trọn vẹn tính đến thời điểm hủy.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import math
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from app.console.models import (
    RequestOverrides,
    StressModeSummary,
    StressTestReport,
)

if TYPE_CHECKING:  # pragma: no cover - chỉ dùng cho type hint, tránh import vòng
    from app.console.quality import QualityScorer
    from app.console.trace import TraceStore
    from app.models.core import Tenant

__all__ = [
    "StressModeSummary",
    "StressTestReport",
    "StressTestHandle",
    "StressTestRunner",
    "StressParamError",
]

logger = logging.getLogger(__name__)


class StressParamError(ValueError):
    """Tham số Stress_Test nằm ngoài miền hợp lệ (R7.1).

    Kế thừa ``ValueError`` để API layer (task 13.1) ánh xạ sang lỗi OpenAI dạng
    ``invalid_request_error``.
    """


@dataclass
class _Outcome:
    """Kết quả một lần phát request (nội bộ), dùng để tổng hợp báo cáo."""

    mode: str                        # "baseline" | "optimized"
    success: bool                    # pipeline trả về response hợp lệ, không lỗi
    is_429: bool                     # lỗi do rate-limit (HTTP 429)
    tokens_saved: int                # đọc từ trace thật (0 nếu không có trace)
    estimated_cost_usd: float        # đọc từ trace thật (0.0 nếu không có trace)
    answer: str | None               # nội dung câu trả lời (để chấm Quality_Score)


@dataclass
class StressTestHandle:
    """Điều khiển & quan sát một Stress_Test đang chạy (R7.5, R7.6).

    - ``total``     : tổng số logical request (== N).
    - ``completed`` : số logical request đã hoàn tất trọn vẹn (0 <= completed <= N),
      đơn điệu không giảm.
    - ``cancelled`` : True khi đã yêu cầu hủy (không phát thêm request mới).
    - ``result()``  : chờ tác vụ nền hoàn tất và trả về ``StressTestReport``.
    """

    total: int
    cancelled: bool = False
    _completed: int = 0
    _task: "asyncio.Task[StressTestReport] | None" = field(default=None, repr=False)
    _report: StressTestReport | None = field(default=None, repr=False)

    @property
    def completed(self) -> int:
        """Số logical request đã hoàn tất trọn vẹn tới hiện tại."""
        return self._completed

    @property
    def progress(self) -> tuple[int, int]:
        """Cặp ``(completed, total)`` để hiển thị tiến độ (R7.5)."""
        return (self._completed, self.total)

    async def result(self) -> StressTestReport:
        """Chờ tác vụ nền hoàn tất và trả về báo cáo cuối cùng."""
        if self._task is not None:
            return await self._task
        if self._report is not None:
            return self._report
        # Chưa từng khởi chạy: trả báo cáo rỗng an toàn.
        return StressTestReport(
            baseline=StressModeSummary(),
            optimized=StressModeSummary(),
            completed=self._completed,
            total=self.total,
            cancelled=self.cancelled,
        )


class StressTestRunner:
    """Thực thi Stress_Test và tổng hợp kết quả từ Decision_Trace thật (R7).

    Phụ thuộc được tiêm qua constructor để dễ kiểm thử:
      - ``pipeline``      : đối tượng có coroutine ``chat_completion(body, tenant,
        request_id, overrides=None, mode=None)`` (khớp ``CloakGatePipeline``).
      - ``trace_store``   : ``TraceStore`` để đọc lại số liệu thật theo request_id.
      - ``quality_scorer``: ``QualityScorer`` tùy chọn; nếu None, Quality_Score
        tổng hợp là None (R7.3 cho phép "không tính được").
    """

    # Số lần thử đọc lại trace (finalize chạy bất đồng bộ trong pipeline).
    _TRACE_READ_ATTEMPTS = 8

    def __init__(
        self,
        pipeline: Any,
        trace_store: "TraceStore",
        quality_scorer: "QualityScorer | None" = None,
    ) -> None:
        self._pipeline = pipeline
        self._trace_store = trace_store
        self._quality_scorer = quality_scorer

    # ------------------------------------------------------------------
    # API công khai
    # ------------------------------------------------------------------

    async def run(
        self,
        request_body: dict,
        tenant: "Tenant",
        n: int,
        duplicate_ratio: float,
        concurrency: int,
    ) -> StressTestHandle:
        """Khởi chạy Stress_Test và trả về ngay một ``StressTestHandle`` (R7.2).

        Xác thực tham số theo miền (R7.1); tham số ngoài miền -> ``StressParamError``.
        Tác vụ nền phát ``N`` request Baseline (một key — mô hình bằng
        Baseline_Mode override) và ``N`` request Optimized (routing/fallback đầy
        đủ), giới hạn in-flight bằng ``asyncio.Semaphore(concurrency)``.
        """
        self._validate_params(n, duplicate_ratio, concurrency)

        handle = StressTestHandle(total=n)
        semaphore = asyncio.Semaphore(concurrency)
        bodies = self._build_bodies(request_body, n, duplicate_ratio)

        task = asyncio.create_task(
            self._run_all(handle, semaphore, bodies, tenant, n)
        )
        handle._task = task
        return handle

    async def cancel(self, handle: StressTestHandle) -> StressTestReport:
        """Hủy Stress_Test: dừng phát request mới, báo cáo phần đã hoàn tất (R7.6).

        Bật cờ ``cancelled`` (các request chưa phát sẽ bị bỏ qua; request đang bay
        vẫn chạy xong), chờ tác vụ nền kết thúc, rồi trả báo cáo với
        ``cancelled=True`` và ``completed`` = số logical request đã hoàn tất.
        """
        handle.cancelled = True
        return await handle.result()

    # ------------------------------------------------------------------
    # Xác thực tham số (R7.1)
    # ------------------------------------------------------------------

    @staticmethod
    def _validate_params(n: int, duplicate_ratio: float, concurrency: int) -> None:
        """Chấp nhận iff N nguyên dương, duplicate_ratio ∈ [0,1], concurrency nguyên dương."""
        if isinstance(n, bool) or not isinstance(n, int) or n <= 0:
            raise StressParamError("N phải là số nguyên dương (N >= 1).")
        if isinstance(duplicate_ratio, bool) or not isinstance(
            duplicate_ratio, (int, float)
        ):
            raise StressParamError("duplicate_ratio phải là số trong khoảng [0.0, 1.0].")
        ratio = float(duplicate_ratio)
        if math.isnan(ratio) or not (0.0 <= ratio <= 1.0):
            raise StressParamError("duplicate_ratio phải thuộc [0.0, 1.0].")
        if isinstance(concurrency, bool) or not isinstance(concurrency, int) or concurrency <= 0:
            raise StressParamError("concurrency phải là số nguyên dương (concurrency >= 1).")

    # ------------------------------------------------------------------
    # Chuẩn bị body theo duplicate_ratio (R7.1)
    # ------------------------------------------------------------------

    def _build_bodies(
        self, request_body: dict, n: int, duplicate_ratio: float
    ) -> list[dict]:
        """Sinh ``N`` body: ``floor(duplicate_ratio*N)`` bản giống hệt, còn lại biến thể.

        Bản giống hệt kích hoạt cache/collapse ở Optimized_Mode; biến thể được
        gắn dấu hiệu duy nhất vào nội dung tin nhắn cuối để khác biệt thật sự.
        """
        duplicate_count = int(math.floor(duplicate_ratio * n))
        bodies: list[dict] = []
        for i in range(n):
            body = copy.deepcopy(request_body)
            if i >= duplicate_count:
                self._apply_uniqueness_marker(body, i)
            bodies.append(body)
        return bodies

    @staticmethod
    def _apply_uniqueness_marker(body: dict, index: int) -> None:
        """Thêm dấu hiệu duy nhất vào nội dung tin nhắn cuối (best-effort)."""
        marker = f" [stress-variant-{index}]"
        messages = body.get("messages")
        if isinstance(messages, list) and messages:
            last = messages[-1]
            if isinstance(last, dict) and isinstance(last.get("content"), str):
                last["content"] = last["content"] + marker
                return
        # Không có messages dạng chuẩn: gắn marker vào một trường phụ để vẫn khác biệt.
        body["_stress_variant"] = index

    # ------------------------------------------------------------------
    # Điều phối chạy
    # ------------------------------------------------------------------

    async def _run_all(
        self,
        handle: StressTestHandle,
        semaphore: asyncio.Semaphore,
        bodies: list[dict],
        tenant: "Tenant",
        n: int,
    ) -> StressTestReport:
        """Chạy ``N`` iteration; mỗi iteration phát 1 Baseline + 1 Optimized request.

        Cập nhật ``completed`` an toàn nhờ mô hình đơn luồng của event loop (không
        có song song thực sự giữa các coroutine).
        """
        results: list[tuple[_Outcome | None, _Outcome | None]] = [(None, None)] * n
        start_perf = time.perf_counter()

        async def _iteration(index: int) -> None:
            body = bodies[index]
            baseline_out = await self._run_single(handle, semaphore, "baseline", body, tenant)
            optimized_out = await self._run_single(handle, semaphore, "optimized", body, tenant)
            results[index] = (baseline_out, optimized_out)
            # Chỉ tính "hoàn tất trọn vẹn" khi CẢ hai chế độ đều đã phát & chạy xong.
            if baseline_out is not None and optimized_out is not None:
                handle._completed += 1

        await asyncio.gather(*(_iteration(i) for i in range(n)))

        duration_ms = (time.perf_counter() - start_perf) * 1000.0

        baseline_outcomes = [b for (b, _o) in results if b is not None]
        optimized_outcomes = [o for (_b, o) in results if o is not None]
        aggregate_quality = self._aggregate_quality(results)

        report = StressTestReport(
            baseline=self._summarize(baseline_outcomes, duration_ms, aggregate_quality),
            optimized=self._summarize(optimized_outcomes, duration_ms, aggregate_quality),
            completed=handle.completed,
            total=n,
            cancelled=handle.cancelled,
        )
        handle._report = report
        return report

    async def _run_single(
        self,
        handle: StressTestHandle,
        semaphore: asyncio.Semaphore,
        mode: str,
        body: dict,
        tenant: "Tenant",
    ) -> _Outcome | None:
        """Phát một request nếu chưa bị hủy; trả None khi bị bỏ qua do hủy (R7.6).

        Semaphore giới hạn số request đang bay đồng thời. Cờ ``cancelled`` được
        kiểm tra SAU khi giành được semaphore: request nào chưa bắt đầu tại thời
        điểm hủy sẽ không được phát (không có request MỚI sau khi hủy).
        """
        async with semaphore:
            if handle.cancelled:
                return None
            return await self._emit_request(mode, body, tenant)

    async def _emit_request(
        self, mode: str, body: dict, tenant: "Tenant"
    ) -> _Outcome:
        """Gọi pipeline cho một request và đọc số liệu thật từ trace tương ứng.

        Baseline dùng ``RequestOverrides.baseline()`` (tắt toàn bộ tối ưu — mô
        hình "một key" qua ràng buộc route của Router); Optimized không dùng
        override (routing/fallback đầy đủ).
        """
        request_id = uuid4().hex
        overrides = RequestOverrides.baseline() if mode == "baseline" else None

        success = False
        is_429 = False
        answer: str | None = None
        try:
            response = await self._pipeline.chat_completion(
                copy.deepcopy(body),
                tenant,
                request_id,
                overrides=overrides,
                mode=mode,
            )
            success = True
            answer = self._extract_answer(response)
        except Exception as exc:  # noqa: BLE001 - mọi lỗi tính là thất bại request
            is_429 = self._is_rate_limit_error(exc)
            success = False

        tokens_saved, cost = await self._read_trace_metrics(request_id, tenant)
        return _Outcome(
            mode=mode,
            success=success,
            is_429=is_429,
            tokens_saved=tokens_saved,
            estimated_cost_usd=cost,
            answer=answer,
        )

    # ------------------------------------------------------------------
    # Đọc số liệu thật từ trace (R7.4)
    # ------------------------------------------------------------------

    async def _read_trace_metrics(
        self, request_id: str, tenant: "Tenant"
    ) -> tuple[int, float]:
        """Đọc ``tokens_saved`` và ``estimated_cost_usd`` từ Decision_Trace thật.

        Trace được pipeline finalize bất đồng bộ, nên thử đọc lại vài lần (nhường
        event loop giữa các lần). Nếu không có trace, trả (0, 0.0) — KHÔNG bịa số.
        """
        trace = await self._get_trace_best_effort(request_id, tenant)
        if trace is None:
            return 0, 0.0

        tokens_saved = 0
        for stage in trace.stages:
            raw = stage.metrics.get("tokens_saved")
            if isinstance(raw, bool):
                continue
            if isinstance(raw, int) and raw > 0:
                tokens_saved += raw
        cost = float(getattr(trace.summary, "estimated_cost_usd", 0.0) or 0.0)
        return tokens_saved, cost

    async def _get_trace_best_effort(self, request_id: str, tenant: "Tenant"):
        """Thử đọc trace theo request_id trong cùng tenant, nhường loop giữa các lần."""
        tenant_id = getattr(tenant, "tenant_id", None)
        if tenant_id is None:
            return None
        for attempt in range(self._TRACE_READ_ATTEMPTS):
            try:
                trace = await self._trace_store.get(request_id, tenant_id)
            except Exception:  # noqa: BLE001 - lỗi đọc trace không được làm hỏng report
                logger.debug("Đọc trace thất bại, bỏ qua số liệu", exc_info=True)
                return None
            if trace is not None:
                return trace
            # Nhường event loop để tác vụ finalize (create_task) có cơ hội chạy.
            await asyncio.sleep(0)
        return None

    # ------------------------------------------------------------------
    # Tổng hợp báo cáo (R7.3)
    # ------------------------------------------------------------------

    @staticmethod
    def _summarize(
        outcomes: list[_Outcome], duration_ms: float, quality_score: float | None
    ) -> StressModeSummary:
        """Tổng hợp một chế độ: success_rate, số 429, thời gian, token, cost, quality."""
        total = len(outcomes)
        if total == 0:
            return StressModeSummary(
                success_rate_pct=0.0,
                error_429_count=0,
                duration_ms=duration_ms,
                tokens_saved=0,
                estimated_cost_usd=0.0,
                quality_score=quality_score,
            )
        successes = sum(1 for o in outcomes if o.success)
        return StressModeSummary(
            success_rate_pct=(successes / total) * 100.0,
            error_429_count=sum(1 for o in outcomes if o.is_429),
            duration_ms=duration_ms,
            tokens_saved=sum(o.tokens_saved for o in outcomes),
            estimated_cost_usd=sum(o.estimated_cost_usd for o in outcomes),
            quality_score=quality_score,
        )

    def _aggregate_quality(
        self, results: list[tuple[_Outcome | None, _Outcome | None]]
    ) -> float | None:
        """Quality_Score tổng hợp = trung bình cosine trên các cặp (baseline, optimized)
        đều thành công và có câu trả lời. Trả None nếu không có scorer/không tính được (R7.3).
        """
        if self._quality_scorer is None:
            return None
        scores: list[float] = []
        for baseline_out, optimized_out in results:
            if (
                baseline_out is not None
                and optimized_out is not None
                and baseline_out.success
                and optimized_out.success
                and baseline_out.answer
                and optimized_out.answer
            ):
                score = self._quality_scorer.score_cosine(
                    baseline_out.answer, optimized_out.answer
                )
                if score is not None:
                    scores.append(score)
        if not scores:
            return None
        return sum(scores) / len(scores)

    # ------------------------------------------------------------------
    # Tiện ích
    # ------------------------------------------------------------------

    @staticmethod
    def _extract_answer(response: Any) -> str | None:
        """Trích nội dung câu trả lời từ response OpenAI (choices[0].message.content)."""
        if not isinstance(response, dict):
            return None
        choices = response.get("choices")
        if not isinstance(choices, list) or not choices:
            return None
        first = choices[0]
        if not isinstance(first, dict):
            return None
        message = first.get("message")
        if isinstance(message, dict):
            content = message.get("content")
            return content if isinstance(content, str) else None
        # Một số response dùng trường "text".
        text = first.get("text")
        return text if isinstance(text, str) else None

    @staticmethod
    def _is_rate_limit_error(exc: BaseException) -> bool:
        """Phát hiện lỗi rate-limit (HTTP 429) từ exception của pipeline/Provider."""
        status_code = getattr(exc, "status_code", None)
        if status_code == 429:
            return True
        name = type(exc).__name__
        if "RateLimit" in name:
            return True
        return "429" in str(exc)
