"""Savings_Aggregator (R13, R14).

Module này tổng hợp lượng token/chi phí tiết kiệm theo một khoảng thời gian từ
các ``DecisionTrace`` THẬT (không bịa số liệu), phân tách theo nguồn:

- ``"cache hit"`` — lấy từ metric ``tokens_saved`` của giai đoạn ``semantic_cache``
  (chỉ có khi cache "hit"), khớp nguồn tiết kiệm mà Observability_Service phát ra.
- ``"nén prompt"`` — suy ra từ ``tokens_before - tokens_after`` của giai đoạn
  ``prompt_compressor`` khi nén thực sự áp dụng và tiết kiệm dương.

Nguyên tắc trung thực (glassbox):

- Chỉ cộng dồn giá trị tiết kiệm THẬT từ trace nằm trong cửa sổ ``[start, end]``.
- Một nguồn không tạo tiết kiệm trong cửa sổ (nhưng có trace) -> phát một
  ``SavingsBySource`` với ``tokens_saved == 0``, ``cost_saved_usd == 0.0`` kèm
  ``not_applicable_reason`` không rỗng (R13.4, R14.4).
- Không có trace/dữ liệu thật trong cửa sổ -> trả về ``SavingsSummary`` rỗng
  (empty state), KHÔNG bịa số (R13.5, R13.6).
- Đính kèm ``source_request_ids`` truy vết về các trace thật đã đóng góp lợi ích
  (R14.5).

Chi phí (``cost_saved_usd``) chỉ được suy ra khi có ``cost_per_token`` thật được
tiêm vào; nếu không có nguồn chi phí đáng tin cậy thì để 0.0 (không bịa).
Quality_Score tổng hợp mặc định ``None``; sẽ được tiêm vào ở tầng view-model
(task 12.5) khi tích hợp Quality_Scorer.
"""

from __future__ import annotations

from datetime import datetime
from typing import Callable, Iterable, Literal

from app.console.models import DecisionTrace, SavingsBySource, SavingsSummary

__all__ = ["SavingsAggregator", "SavingsBySource", "SavingsSummary"]

# Nhãn nguồn (khớp Literal của SavingsBySource) và giai đoạn pipeline tương ứng.
_SOURCE_CACHE: Literal["cache hit"] = "cache hit"
_SOURCE_COMPRESS: Literal["nén prompt"] = "nén prompt"

_STAGE_CACHE = "semantic_cache"
_STAGE_COMPRESS = "prompt_compressor"

# Bộ ước tính chi phí tùy chọn: nhận (nhãn nguồn, tokens_saved) -> USD tiết kiệm.
CostEstimator = Callable[[str, int], float]


def _as_int(value: object) -> int | None:
    """Ép ``value`` về ``int`` không âm nếu là số hợp lệ, ngược lại ``None``.

    Bool bị loại (``True/False`` không phải số liệu token hợp lệ).
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        # Chỉ chấp nhận số thực hữu hạn; chuyển sang int (làm tròn xuống).
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return int(value)
    return None


class SavingsAggregator:
    """Tổng hợp tiết kiệm token/chi phí từ Decision_Trace thật (R13, R14).

    Args:
        cost_per_token: Chi phí USD cho mỗi token tiết kiệm. Nếu ``None`` (mặc
            định) hoặc không hợp lệ, ``cost_saved_usd`` để 0.0 (không bịa chi phí).
        cost_estimator: Bộ ước tính chi phí tùy chọn nhận ``(source, tokens_saved)``
            và trả USD. Nếu được cung cấp sẽ ưu tiên hơn ``cost_per_token``.
    """

    def __init__(
        self,
        cost_per_token: float | None = None,
        cost_estimator: CostEstimator | None = None,
    ) -> None:
        self._cost_per_token = self._normalize_cost_per_token(cost_per_token)
        self._cost_estimator = cost_estimator

    @staticmethod
    def _normalize_cost_per_token(value: float | None) -> float | None:
        """Chỉ giữ chi phí/token khi là số thực hữu hạn không âm."""
        if isinstance(value, bool) or value is None:
            return None
        if isinstance(value, (int, float)):
            fval = float(value)
            if fval != fval or fval in (float("inf"), float("-inf")):
                return None
            if fval < 0.0:
                return None
            return fval
        return None

    def aggregate(
        self,
        traces: Iterable[DecisionTrace],
        window_start: datetime,
        window_end: datetime,
        *,
        cost_per_token: float | None = None,
        cost_estimator: CostEstimator | None = None,
        aggregate_quality_score: float | None = None,
    ) -> SavingsSummary:
        """Tổng hợp tiết kiệm từ ``traces`` trong cửa sổ ``[start, end]``.

        Args:
            traces: Tập ``DecisionTrace`` thật (nguồn dữ liệu duy nhất).
            window_start: Mốc bắt đầu cửa sổ (bao gồm).
            window_end: Mốc kết thúc cửa sổ (bao gồm).
            cost_per_token: Ghi đè chi phí/token cho lần gọi này (tùy chọn).
            cost_estimator: Ghi đè bộ ước tính chi phí cho lần gọi này (tùy chọn).
            aggregate_quality_score: Quality_Score tổng hợp đã tính sẵn (tùy
                chọn). Mặc định ``None`` -> Console hiển thị "chưa có điểm".

        Returns:
            ``SavingsSummary`` phản ánh đúng dữ liệu thật; rỗng nếu không có trace
            nằm trong cửa sổ.
        """
        # Chi phí theo lần gọi ghi đè giá trị cấu hình ở constructor.
        effective_cost_per_token = (
            self._normalize_cost_per_token(cost_per_token)
            if cost_per_token is not None
            else self._cost_per_token
        )
        effective_estimator = cost_estimator or self._cost_estimator

        in_window = self._filter_window(traces, window_start, window_end)

        # R13.5/R13.6: không có dữ liệu thật -> empty state, không bịa số.
        if not in_window:
            return SavingsSummary(
                window_start=window_start,
                window_end=window_end,
                by_source=[],
                total_tokens_saved=0,
                total_cost_saved_usd=0.0,
                aggregate_quality_score=aggregate_quality_score,
                source_request_ids=[],
            )

        cache_tokens, cache_ids, cache_reason = self._collect_cache(in_window)
        compress_tokens, compress_ids, compress_reason = self._collect_compression(
            in_window
        )

        by_source = [
            self._build_source(
                _SOURCE_CACHE,
                cache_tokens,
                cache_reason,
                effective_cost_per_token,
                effective_estimator,
            ),
            self._build_source(
                _SOURCE_COMPRESS,
                compress_tokens,
                compress_reason,
                effective_cost_per_token,
                effective_estimator,
            ),
        ]

        total_tokens_saved = sum(s.tokens_saved for s in by_source)
        total_cost_saved_usd = sum(s.cost_saved_usd for s in by_source)

        # R14.5: gom Request_Id của mọi trace đã đóng góp lợi ích, giữ thứ tự,
        # loại trùng.
        source_request_ids: list[str] = []
        seen: set[str] = set()
        for rid in [*cache_ids, *compress_ids]:
            if rid not in seen:
                seen.add(rid)
                source_request_ids.append(rid)

        return SavingsSummary(
            window_start=window_start,
            window_end=window_end,
            by_source=by_source,
            total_tokens_saved=total_tokens_saved,
            total_cost_saved_usd=total_cost_saved_usd,
            aggregate_quality_score=aggregate_quality_score,
            source_request_ids=source_request_ids,
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _filter_window(
        traces: Iterable[DecisionTrace],
        window_start: datetime,
        window_end: datetime,
    ) -> list[DecisionTrace]:
        """Giữ các trace có ``created_at`` nằm trong ``[start, end]`` (bao gồm)."""
        result: list[DecisionTrace] = []
        for trace in traces:
            created = getattr(trace, "created_at", None)
            if not isinstance(created, datetime):
                continue
            if window_start <= created <= window_end:
                result.append(trace)
        return result

    def _collect_cache(
        self, traces: list[DecisionTrace]
    ) -> tuple[int, list[str], str | None]:
        """Cộng dồn ``tokens_saved`` của cache hit; trả (tổng, ids, lý-do-nếu-0)."""
        total = 0
        contributing_ids: list[str] = []
        saw_stage = False
        skip_reasons: list[str] = []

        for trace in traces:
            for stage in getattr(trace, "stages", []) or []:
                if stage.stage != _STAGE_CACHE:
                    continue
                saw_stage = True
                saved = _as_int((stage.metrics or {}).get("tokens_saved"))
                if saved is not None and saved > 0:
                    total += saved
                    contributing_ids.append(trace.request_id)
                elif stage.reason:
                    skip_reasons.append(stage.reason)

        reason = self._not_applicable_reason(
            total, saw_stage, skip_reasons, "cache hit"
        )
        return total, contributing_ids, reason

    def _collect_compression(
        self, traces: list[DecisionTrace]
    ) -> tuple[int, list[str], str | None]:
        """Cộng dồn ``tokens_before - tokens_after`` (khi dương) của nén prompt."""
        total = 0
        contributing_ids: list[str] = []
        saw_stage = False
        skip_reasons: list[str] = []

        for trace in traces:
            for stage in getattr(trace, "stages", []) or []:
                if stage.stage != _STAGE_COMPRESS:
                    continue
                saw_stage = True
                metrics = stage.metrics or {}
                before = _as_int(metrics.get("tokens_before"))
                after = _as_int(metrics.get("tokens_after"))
                saved = None
                if before is not None and after is not None:
                    saved = before - after
                if saved is not None and saved > 0:
                    total += saved
                    contributing_ids.append(trace.request_id)
                elif stage.reason:
                    skip_reasons.append(stage.reason)

        reason = self._not_applicable_reason(
            total, saw_stage, skip_reasons, "nén prompt"
        )
        return total, contributing_ids, reason

    @staticmethod
    def _not_applicable_reason(
        total: int,
        saw_stage: bool,
        skip_reasons: list[str],
        source_label: str,
    ) -> str | None:
        """Tạo ``not_applicable_reason`` khi nguồn không tạo tiết kiệm (R13.4).

        Trả ``None`` khi nguồn CÓ tiết kiệm (>0). Ngược lại tạo lý do bám dữ liệu
        thật: ưu tiên các ``reason`` thật ghi trong stage; nếu không có stage nào
        thì nêu rõ kỹ thuật không được kích hoạt trong cửa sổ.
        """
        if total > 0:
            return None
        if not saw_stage:
            return (
                f"Không có giai đoạn {source_label} trong các trace của "
                "khoảng thời gian được chọn."
            )
        # Có stage nhưng không tiết kiệm: gom lý do thật, loại trùng, giữ thứ tự.
        distinct: list[str] = []
        seen: set[str] = set()
        for r in skip_reasons:
            if r and r not in seen:
                seen.add(r)
                distinct.append(r)
        if distinct:
            return "; ".join(distinct)
        return (
            f"{source_label} không tạo tiết kiệm trong khoảng thời gian được chọn."
        )

    def _build_source(
        self,
        source: Literal["cache hit", "nén prompt"],
        tokens_saved: int,
        not_applicable_reason: str | None,
        cost_per_token: float | None,
        cost_estimator: CostEstimator | None,
    ) -> SavingsBySource:
        """Dựng một ``SavingsBySource``; tính chi phí chỉ khi có nguồn thật."""
        if tokens_saved <= 0:
            return SavingsBySource(
                source=source,
                tokens_saved=0,
                cost_saved_usd=0.0,
                not_applicable_reason=not_applicable_reason,
            )

        cost_saved = self._estimate_cost(
            source, tokens_saved, cost_per_token, cost_estimator
        )
        return SavingsBySource(
            source=source,
            tokens_saved=tokens_saved,
            cost_saved_usd=cost_saved,
            not_applicable_reason=None,
        )

    @staticmethod
    def _estimate_cost(
        source: str,
        tokens_saved: int,
        cost_per_token: float | None,
        cost_estimator: CostEstimator | None,
    ) -> float:
        """Suy ra chi phí tiết kiệm từ nguồn thật; 0.0 nếu không suy ra được."""
        if cost_estimator is not None:
            try:
                value = cost_estimator(source, tokens_saved)
            except Exception:
                return 0.0
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return 0.0
            fval = float(value)
            if fval != fval or fval in (float("inf"), float("-inf")) or fval < 0.0:
                return 0.0
            return fval
        if cost_per_token is not None:
            return tokens_saved * cost_per_token
        return 0.0
