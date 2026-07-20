"""Comparison_Engine cho Cloak Gate Console (R5, R12).

Module này điều phối một Comparison_Run: chạy cùng một request ``iterations`` lần
ở Baseline_Mode và ``iterations`` lần ở Optimized_Mode qua pipeline in-process,
ĐỌC LẠI số liệu từ Decision_Trace THẬT của mỗi lần chạy, tổng hợp thành
``ModeMetrics`` cho từng chế độ, tính ``delta = optimized - baseline``, và đính
kèm Quality_Score khi CẢ HAI chế độ thành công.

Nguyên tắc (khớp design.md "Luồng Comparison_Run"):

- Dữ liệu thật, không bịa: mọi số liệu (latency, cost, provider_calls,
  prompt_tokens) bắt nguồn từ Decision_Trace thật hoặc từ response thật của
  pipeline; engine không tự tính lại từ nguồn khác (R5.5).
- Decoupled/injectable: engine nhận vào một ``pipeline`` (đối tượng có
  ``chat_completion``) HOẶC một callable chạy một request và trả ``(response,
  trace)``; một ``TraceStore`` để đọc Decision_Trace theo ``request_id``; và một
  ``QualityScorer`` tùy chọn.
- Thất bại/timeout: nếu một chế độ không có lần chạy nào thành công (mọi lần đều
  lỗi hoặc quá ``timeout_s``), chế độ đó được đánh dấu ``failed`` kèm
  ``failure_reason`` và Quality_Score bị bỏ (R5.6).

Nguồn ``prompt_tokens``: DecisionTrace.summary KHÔNG mang ``prompt_tokens``, nên
engine lấy giá trị này theo thứ tự ưu tiên (đều là dữ liệu thật, không bịa):
1. Một trường ``prompt_tokens`` trong ``metrics`` của bất kỳ stage nào của trace.
2. Số token của Prompt_Compressor (``tokens_after`` khi > 0, ngược lại
   ``tokens_before``) — đại diện cho lượng token prompt thực gửi đi.
3. ``usage.prompt_tokens`` trong response thật của Provider.
Nếu không nguồn nào có, đóng góp prompt_tokens của lần chạy đó bị bỏ qua (conservative).
"""

from __future__ import annotations

import asyncio
import copy
import logging
import math
import uuid
from dataclasses import dataclass, field
from typing import Any

from app.console.models import (
    ComparisonResult,
    DecisionTrace,
    ModeMetrics,
    RequestOverrides,
)
from app.console.quality import QualityScorer
from app.console.trace import TraceStore

__all__ = [
    "ComparisonEngine",
    "ComparisonResult",
    "ModeMetrics",
    "RequestOverrides",
    "percentile",
]

logger = logging.getLogger(__name__)

# Các trường metric số học dùng để tính delta = optimized - baseline (R5.3).
_DELTA_FIELDS = (
    "latency_p50_ms",
    "latency_p95_ms",
    "prompt_tokens",
    "estimated_cost_usd",
    "provider_calls",
    "success_rate_pct",
    "error_429_count",
)


def percentile(values: list[float], pct: float) -> float:
    """Tính phân vị (percentile) theo phương pháp nearest-rank.

    Trả về ``0.0`` cho danh sách rỗng. Với danh sách khác rỗng, chọn phần tử ở
    hạng ``ceil(pct/100 * n)`` (kẹp trong ``[1, n]``) sau khi sắp tăng dần.

    Args:
        values: Danh sách giá trị số thực (ví dụ các latency theo từng lần chạy).
        pct: Phân vị cần tính trong khoảng [0, 100] (ví dụ 50, 95).

    Returns:
        Giá trị phân vị dạng float; ``0.0`` nếu ``values`` rỗng.
    """
    if not values:
        return 0.0
    ordered = sorted(float(v) for v in values)
    n = len(ordered)
    if n == 1:
        return ordered[0]
    rank = math.ceil((pct / 100.0) * n)
    idx = min(max(rank, 1), n) - 1
    return ordered[idx]


@dataclass
class _RunOutcome:
    """Kết quả của MỘT lần chạy request (một iteration của một chế độ)."""

    success: bool
    response: Any = None
    trace: DecisionTrace | None = None
    is_429: bool = False
    failure_reason: str | None = None


@dataclass
class _ModeAggregate:
    """Kết quả tổng hợp của một chế độ: metrics + câu trả lời đại diện."""

    metrics: ModeMetrics
    representative_answer: str | None = None
    outcomes: list[_RunOutcome] = field(default_factory=list)


class ComparisonEngine:
    """Điều phối Comparison_Run và tính các delta metric (R5, R12).

    Args:
        pipeline: Nguồn thực thi một request. Chấp nhận một trong hai dạng:
            * Đối tượng có coroutine ``chat_completion(body, tenant, request_id,
              overrides=..., mode=...)`` (ví dụ ``CloakGatePipeline``). Sau mỗi
              lần chạy thành công, engine đọc Decision_Trace từ ``trace_store``.
            * Một callable bất đồng bộ
              ``async fn(body, tenant, request_id, overrides, mode) ->
              (response, trace | None)``. Nếu trả về ``trace`` là None, engine
              đọc bù từ ``trace_store``.
        trace_store: ``TraceStore`` để đọc Decision_Trace thật theo ``request_id``.
        quality_scorer: ``QualityScorer`` tùy chọn để tính Quality_Score khi cả
            hai chế độ thành công. Nếu None thì ``quality_score`` luôn là None.
        trace_read_attempts: Số lần thử đọc trace sau một lần chạy thành công
            (finalize trace của pipeline có thể chạy bất đồng bộ, chưa kịp lưu).
        trace_read_delay_s: Khoảng chờ giữa các lần thử đọc trace (giây).
    """

    def __init__(
        self,
        pipeline: Any,
        trace_store: TraceStore,
        quality_scorer: QualityScorer | None = None,
        *,
        trace_read_attempts: int = 5,
        trace_read_delay_s: float = 0.02,
    ) -> None:
        self._pipeline = pipeline
        self._trace_store = trace_store
        self._quality_scorer = quality_scorer
        self._uses_pipeline_object = hasattr(pipeline, "chat_completion")
        self._trace_read_attempts = max(1, int(trace_read_attempts))
        self._trace_read_delay_s = max(0.0, float(trace_read_delay_s))

    # ------------------------------------------------------------------
    # API công khai
    # ------------------------------------------------------------------

    async def run(
        self,
        request_body: dict,
        tenant: Any,
        iterations: int = 1,
        timeout_s: int = 60,
    ) -> ComparisonResult:
        """Chạy Comparison_Run và trả về ``ComparisonResult`` (R5).

        Thực thi ``request_body`` đúng ``iterations`` lần ở Baseline_Mode và
        đúng ``iterations`` lần ở Optimized_Mode; mỗi lần chạy bị giới hạn bởi
        ``timeout_s`` (asyncio timeout). Tổng hợp metrics per-mode từ Decision_Trace
        thật, tính ``delta = optimized - baseline``, và đính Quality_Score khi cả
        hai chế độ thành công.

        Args:
            request_body: Body request tương thích OpenAI (sẽ được sao chép cho
                mỗi lần chạy để tránh tác dụng phụ chéo).
            tenant: ``Tenant`` (cần ``tenant_id`` để đọc trace đúng phạm vi).
            iterations: Số lần lặp R cho MỖI chế độ; số nguyên dương, mặc định 1.
            timeout_s: Thời gian chờ (giây) cho mỗi lần chạy; mặc định 60.

        Returns:
            ``ComparisonResult`` gồm metrics baseline/optimized, delta, và
            quality_score (None nếu một chế độ thất bại hoặc không tính được).

        Raises:
            ValueError: Nếu ``iterations`` không phải số nguyên dương.
        """
        r = self._validate_iterations(iterations)

        baseline = await self._run_mode(
            request_body,
            tenant,
            iterations=r,
            timeout_s=timeout_s,
            overrides=RequestOverrides.baseline(),
            mode="baseline",
        )
        optimized = await self._run_mode(
            request_body,
            tenant,
            iterations=r,
            timeout_s=timeout_s,
            overrides=None,
            mode="optimized",
        )

        delta = self._compute_delta(baseline.metrics, optimized.metrics)
        quality_score = self._compute_quality(baseline, optimized)

        return ComparisonResult(
            baseline=baseline.metrics,
            optimized=optimized.metrics,
            delta=delta,
            quality_score=quality_score,
        )

    # ------------------------------------------------------------------
    # Thực thi từng chế độ
    # ------------------------------------------------------------------

    async def _run_mode(
        self,
        request_body: dict,
        tenant: Any,
        *,
        iterations: int,
        timeout_s: int,
        overrides: RequestOverrides | None,
        mode: str,
    ) -> _ModeAggregate:
        """Chạy một chế độ ``iterations`` lần rồi tổng hợp thành ``_ModeAggregate``."""
        outcomes: list[_RunOutcome] = []
        for _ in range(iterations):
            outcome = await self._run_single(
                request_body, tenant, overrides=overrides, mode=mode, timeout_s=timeout_s
            )
            outcomes.append(outcome)
        return self._aggregate(outcomes)

    async def _run_single(
        self,
        request_body: dict,
        tenant: Any,
        *,
        overrides: RequestOverrides | None,
        mode: str,
        timeout_s: int,
    ) -> _RunOutcome:
        """Chạy MỘT lần request dưới asyncio timeout và thu thập kết quả thật."""
        request_id = uuid.uuid4().hex
        body = copy.deepcopy(request_body)
        try:
            async with asyncio.timeout(timeout_s):
                response, trace = await self._invoke(
                    body, tenant, request_id, overrides, mode
                )
        except asyncio.TimeoutError:
            return _RunOutcome(success=False, failure_reason="timeout", is_429=False)
        except Exception as exc:  # noqa: BLE001 - mọi lỗi chế độ đều là failure (R5.6)
            return _RunOutcome(
                success=False,
                failure_reason=self._failure_reason(exc),
                is_429=self._is_429(exc),
            )

        # Đọc bù Decision_Trace thật nếu callable/pipeline chưa cấp trực tiếp.
        if trace is None:
            trace = await self._read_trace(request_id, tenant)

        return _RunOutcome(success=True, response=response, trace=trace, is_429=False)

    async def _invoke(
        self,
        body: dict,
        tenant: Any,
        request_id: str,
        overrides: RequestOverrides | None,
        mode: str,
    ) -> tuple[Any, DecisionTrace | None]:
        """Gọi pipeline/callable và chuẩn hóa kết quả về ``(response, trace|None)``."""
        if self._uses_pipeline_object:
            response = await self._pipeline.chat_completion(
                body, tenant, request_id, overrides=overrides, mode=mode
            )
            return response, None

        result = await self._pipeline(body, tenant, request_id, overrides, mode)
        if isinstance(result, tuple) and len(result) == 2:
            return result[0], result[1]
        return result, None

    async def _read_trace(
        self, request_id: str, tenant: Any
    ) -> DecisionTrace | None:
        """Đọc Decision_Trace thật từ Trace_Store, có thử lại ngắn.

        Pipeline thật lên lịch ``finalize`` trace bất đồng bộ, nên trace có thể
        chưa xuất hiện ngay. Thử vài lần cách nhau ``trace_read_delay_s``; nếu vẫn
        không có, trả None và lần chạy được xử lý conservative (bỏ đóng góp
        latency/cost/provider_calls của nó).
        """
        tenant_id = self._tenant_id(tenant)
        for attempt in range(self._trace_read_attempts):
            try:
                trace = await self._trace_store.get(request_id, tenant_id)
            except Exception:  # noqa: BLE001 - lỗi đọc trace không được làm hỏng run
                logger.debug("Đọc trace thất bại cho %s", request_id, exc_info=True)
                trace = None
            if trace is not None:
                return trace
            if attempt < self._trace_read_attempts - 1 and self._trace_read_delay_s > 0:
                await asyncio.sleep(self._trace_read_delay_s)
        return None

    # ------------------------------------------------------------------
    # Tổng hợp metrics
    # ------------------------------------------------------------------

    def _aggregate(self, outcomes: list[_RunOutcome]) -> _ModeAggregate:
        """Tổng hợp danh sách kết quả lần chạy thành ``ModeMetrics`` (R5.2)."""
        total = len(outcomes)
        successes = [o for o in outcomes if o.success]
        error_429 = sum(1 for o in outcomes if o.is_429)

        # Chế độ thất bại: không có lần chạy nào thành công (R5.6).
        if not successes:
            reason = self._first_failure_reason(outcomes)
            metrics = ModeMetrics(
                latency_p50_ms=0.0,
                latency_p95_ms=0.0,
                prompt_tokens=0,
                estimated_cost_usd=0.0,
                provider_calls=0,
                success_rate_pct=0.0,
                error_429_count=error_429,
                failed=True,
                failure_reason=reason,
            )
            return _ModeAggregate(metrics=metrics, representative_answer=None, outcomes=outcomes)

        latencies: list[float] = []
        cost_sum = 0.0
        calls_sum = 0
        prompt_token_samples: list[int] = []
        for o in successes:
            if o.trace is not None:
                latencies.append(float(o.trace.summary.latency_ms))
                cost_sum += float(o.trace.summary.estimated_cost_usd)
                calls_sum += int(o.trace.summary.provider_calls)
            pt = self._extract_prompt_tokens(o.trace, o.response)
            if pt is not None:
                prompt_token_samples.append(pt)

        # prompt_tokens: dùng giá trị đại diện (trung bình) qua các lần chạy thành công.
        if prompt_token_samples:
            prompt_tokens = int(round(sum(prompt_token_samples) / len(prompt_token_samples)))
        else:
            prompt_tokens = 0

        success_rate = (len(successes) / total) * 100.0 if total else 0.0

        metrics = ModeMetrics(
            latency_p50_ms=percentile(latencies, 50),
            latency_p95_ms=percentile(latencies, 95),
            prompt_tokens=prompt_tokens,
            estimated_cost_usd=cost_sum,
            provider_calls=calls_sum,
            success_rate_pct=success_rate,
            error_429_count=error_429,
        )
        answer = self._extract_answer(successes[0].response)
        return _ModeAggregate(metrics=metrics, representative_answer=answer, outcomes=outcomes)

    def _compute_delta(
        self, baseline: ModeMetrics, optimized: ModeMetrics
    ) -> dict[str, float]:
        """Tính ``delta[m] = optimized[m] - baseline[m]`` cho từng metric (R5.3)."""
        return {
            field_name: getattr(optimized, field_name) - getattr(baseline, field_name)
            for field_name in _DELTA_FIELDS
        }

    def _compute_quality(
        self, baseline: _ModeAggregate, optimized: _ModeAggregate
    ) -> float | None:
        """Tính Quality_Score khi cả hai chế độ thành công; ngược lại None (R5.4, R5.6)."""
        if self._quality_scorer is None:
            return None
        if baseline.metrics.failed or optimized.metrics.failed:
            return None
        baseline_answer = baseline.representative_answer or ""
        optimized_answer = optimized.representative_answer or ""
        try:
            return self._quality_scorer.score_cosine(baseline_answer, optimized_answer)
        except Exception:  # noqa: BLE001 - lỗi chấm điểm không làm hỏng Comparison_Run
            logger.debug("Tính Quality_Score thất bại", exc_info=True)
            return None

    # ------------------------------------------------------------------
    # Trích xuất dữ liệu thật
    # ------------------------------------------------------------------

    @staticmethod
    def _extract_prompt_tokens(
        trace: DecisionTrace | None, response: Any
    ) -> int | None:
        """Lấy ``prompt_tokens`` thật theo thứ tự ưu tiên (trace -> response)."""
        if trace is not None:
            # (1) Trường prompt_tokens rõ ràng trong metrics của bất kỳ stage nào.
            for stage in trace.stages:
                metrics = stage.metrics or {}
                if "prompt_tokens" in metrics:
                    try:
                        return int(metrics["prompt_tokens"])
                    except (TypeError, ValueError):
                        pass
            # (2) Token của Prompt_Compressor (đại diện lượng prompt gửi đi).
            for stage in trace.stages:
                if stage.stage == "prompt_compressor":
                    metrics = stage.metrics or {}
                    after = metrics.get("tokens_after")
                    before = metrics.get("tokens_before")
                    try:
                        if after is not None and int(after) > 0:
                            return int(after)
                        if before is not None:
                            return int(before)
                    except (TypeError, ValueError):
                        pass
        # (3) usage.prompt_tokens trong response thật.
        return ComparisonEngine._usage_prompt_tokens(response)

    @staticmethod
    def _usage_prompt_tokens(response: Any) -> int | None:
        """Đọc ``usage.prompt_tokens`` từ response dict thật, hoặc None."""
        if isinstance(response, dict):
            usage = response.get("usage")
            if isinstance(usage, dict) and "prompt_tokens" in usage:
                try:
                    return int(usage["prompt_tokens"])
                except (TypeError, ValueError):
                    return None
        return None

    @staticmethod
    def _extract_answer(response: Any) -> str:
        """Trích câu trả lời văn bản đại diện từ response (định dạng OpenAI)."""
        if isinstance(response, dict):
            choices = response.get("choices")
            if isinstance(choices, list) and choices:
                first = choices[0]
                if isinstance(first, dict):
                    message = first.get("message")
                    if isinstance(message, dict):
                        content = message.get("content")
                        if isinstance(content, str):
                            return content
                    text = first.get("text")
                    if isinstance(text, str):
                        return text
        return ""

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _validate_iterations(iterations: int) -> int:
        """Xác thực ``iterations`` là số nguyên dương (R5.1)."""
        if isinstance(iterations, bool) or not isinstance(iterations, int):
            raise ValueError("iterations must be a positive integer")
        if iterations < 1:
            raise ValueError("iterations must be a positive integer")
        return iterations

    @staticmethod
    def _tenant_id(tenant: Any) -> str:
        """Lấy ``tenant_id`` từ đối tượng Tenant (hoặc chuỗi trực tiếp)."""
        if isinstance(tenant, str):
            return tenant
        return getattr(tenant, "tenant_id", "")

    @staticmethod
    def _is_429(exc: Exception) -> bool:
        """Phát hiện lỗi rate-limit 429 (status_code == 429 hoặc RateLimitError)."""
        status_code = getattr(exc, "status_code", None)
        if status_code == 429:
            return True
        return "RateLimitError" in type(exc).__name__

    @staticmethod
    def _failure_reason(exc: Exception) -> str:
        """Sinh ``failure_reason`` gọn từ exception."""
        text = str(exc).strip()
        return text if text else type(exc).__name__

    @staticmethod
    def _first_failure_reason(outcomes: list[_RunOutcome]) -> str:
        """Lấy lý do thất bại đầu tiên (để báo cáo cho chế độ failed)."""
        for o in outcomes:
            if not o.success and o.failure_reason:
                return o.failure_reason
        return "all runs failed"
