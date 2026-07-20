"""View-model builders cho Console (R6, R11, R13, R14).

Module này chuyển các dataclass dữ liệu thô (``SavingsSummary``, ``DecisionTrace``)
thành các view-model thân thiện với việc render/serialize ở Console, TRONG KHI vẫn
giữ nguyên nguyên tắc glassbox: không bịa số, không ẩn số, không thêm metric không
có nguồn.

Hai builder chính:

- ``build_savings_view`` (R6, R13, R14): mỗi con số tiết kiệm LUÔN đi kèm một chỉ
  báo chất lượng. Khi ``aggregate_quality_score`` là ``None``, chỉ báo là chuỗi
  sentinel :data:`QUALITY_UNAVAILABLE` ("chưa có điểm chất lượng") — KHÔNG ẩn/bỏ
  các con số tiết kiệm (R6.5, R6.6). Giữ nguyên phân tách theo nguồn cùng
  ``not_applicable_reason`` (R13.4) và ``source_request_ids`` để truy vết (R14.5).

- ``build_trace_view`` (R11): liệt kê các giai đoạn THEO ĐÚNG thứ tự pipeline
  (:data:`PIPELINE_ORDER`). Với mỗi stage có trong trace, phơi bày ``status``,
  ``reason`` và ``metrics`` ĐÚNG như đã lưu — không suy diễn/thêm metric (R11.4,
  R11.5). Gắn cờ trực quan ``applied`` vs ``skipped`` suy ra từ ``status`` (R11.2)
  và luôn giữ ``reason`` như đã lưu, kể cả khi dữ liệu mâu thuẫn (R11.3).

Các view-model là dataclass nhẹ, serialization-friendly (chỉ chứa kiểu nguyên thủy,
list, dict) nên có thể chuyển thẳng qua ``dataclasses.asdict`` cho JSON.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from app.console.models import DecisionTrace, SavingsSummary

__all__ = [
    "QUALITY_UNAVAILABLE",
    "PIPELINE_ORDER",
    "SavingsSourceView",
    "SavingsView",
    "TraceStageView",
    "TraceView",
    "build_savings_view",
    "build_trace_view",
]

# Chuỗi sentinel hiển thị khi CHƯA tính được Quality_Score (R6.5).
QUALITY_UNAVAILABLE = "chưa có điểm chất lượng"

# Thứ tự xử lý chuẩn của pipeline (R11.1). Trace view luôn phát stage theo thứ tự
# này; stage lạ (không nằm trong danh sách) được nối phía sau để phòng thủ, không
# bao giờ bị bỏ.
PIPELINE_ORDER: tuple[str, ...] = (
    "request_collapser",
    "semantic_cache",
    "rag_plugin",
    "context_worker",
    "prompt_compressor",
    "router",
)

# Các status được coi là "đã áp dụng" cho cờ trực quan (R11.2). "hit" của cache là
# một dạng applied (kỹ thuật thực sự có tác dụng).
_APPLIED_STATUSES = frozenset({"applied", "hit"})


# ---------------------------------------------------------------------------
# Savings view-models (R6, R13, R14)
# ---------------------------------------------------------------------------


@dataclass
class SavingsSourceView:
    """Một dòng phân tách tiết kiệm theo nguồn cho view (R13.2, R13.4)."""

    source: str
    tokens_saved: int
    cost_saved_usd: float
    applicable: bool                      # True nếu nguồn tạo ra tiết kiệm > 0
    not_applicable_reason: str | None = None


@dataclass
class SavingsView:
    """View-model của Savings_Dashboard: số tiết kiệm LUÔN kèm chỉ báo chất lượng.

    ``quality_display`` không bao giờ rỗng: hoặc là biểu diễn số của
    ``quality_score``, hoặc là sentinel :data:`QUALITY_UNAVAILABLE`. Các con số
    tiết kiệm (``total_tokens_saved``, ``total_cost_saved_usd``) luôn hiện diện kể
    cả khi chưa có điểm chất lượng (R6.5, R6.6).
    """

    window_start: datetime
    window_end: datetime
    total_tokens_saved: int
    total_cost_saved_usd: float
    quality_score: float | None
    quality_display: str
    by_source: list[SavingsSourceView] = field(default_factory=list)
    source_request_ids: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Trace view-models (R11)
# ---------------------------------------------------------------------------


@dataclass
class TraceStageView:
    """Một giai đoạn pipeline cho trace view; metric ĐÚNG như đã lưu (R11.4)."""

    stage: str
    status: str
    applied: bool                         # cờ trực quan applied vs skipped (R11.2)
    reason: str | None
    metrics: dict


@dataclass
class TraceView:
    """View-model của trang Trace: stage theo đúng thứ tự pipeline (R11.1)."""

    request_id: str
    tenant_id: str
    mode: str
    created_at: datetime
    stages: list[TraceStageView] = field(default_factory=list)
    provider_calls: int = 0
    estimated_cost_usd: float = 0.0
    latency_ms: float = 0.0


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------


def _format_quality(score: float | None) -> str:
    """Biểu diễn hiển thị của Quality_Score; sentinel khi ``None`` (R6.5)."""
    if score is None:
        return QUALITY_UNAVAILABLE
    return f"{score:.2f}"


def build_savings_view(summary: SavingsSummary) -> SavingsView:
    """Dựng :class:`SavingsView` từ một :class:`SavingsSummary`.

    Đảm bảo mỗi con số tiết kiệm đi kèm một chỉ báo chất lượng (R6.1, R6.6): nếu
    ``summary.aggregate_quality_score`` là ``None`` thì ``quality_display`` là
    :data:`QUALITY_UNAVAILABLE`, nhưng các con số tiết kiệm vẫn được giữ nguyên,
    không bị ẩn (R6.5). Phân tách theo nguồn giữ nguyên ``tokens_saved``,
    ``cost_saved_usd`` và ``not_applicable_reason`` như đã tổng hợp (R13.4);
    ``source_request_ids`` được giữ để truy vết về trace thật (R14.5).
    """
    by_source = [
        SavingsSourceView(
            source=s.source,
            tokens_saved=s.tokens_saved,
            cost_saved_usd=s.cost_saved_usd,
            applicable=s.tokens_saved > 0,
            not_applicable_reason=s.not_applicable_reason,
        )
        for s in summary.by_source
    ]

    return SavingsView(
        window_start=summary.window_start,
        window_end=summary.window_end,
        total_tokens_saved=summary.total_tokens_saved,
        total_cost_saved_usd=summary.total_cost_saved_usd,
        quality_score=summary.aggregate_quality_score,
        quality_display=_format_quality(summary.aggregate_quality_score),
        by_source=by_source,
        source_request_ids=list(summary.source_request_ids),
    )


def build_trace_view(trace: DecisionTrace) -> TraceView:
    """Dựng :class:`TraceView` từ một :class:`DecisionTrace`.

    Các giai đoạn được phát theo ĐÚNG :data:`PIPELINE_ORDER` (R11.1). Mỗi stage có
    trong trace phơi bày ``status``, ``reason`` và ``metrics`` ĐÚNG như đã lưu —
    không suy diễn thêm metric (R11.4, R11.5). Cờ ``applied`` suy ra từ ``status``
    (R11.2); ``reason`` luôn giữ như đã lưu kể cả khi dữ liệu mâu thuẫn (R11.3).

    Phòng thủ: nếu trace chứa stage không nằm trong danh sách chuẩn, stage đó được
    nối phía sau (không bị bỏ). Nếu cùng một stage xuất hiện nhiều lần, giữ tất cả
    theo thứ tự xuất hiện để không mất dữ liệu đã lưu.
    """
    stages = list(trace.stages or [])

    # Nhóm các stage theo tên để phát theo thứ tự chuẩn; giữ nguyên thứ tự xuất
    # hiện trong từng nhóm (ổn định) để không mất bản ghi trùng tên. Dùng chỉ số
    # để robust với các StageRecord bằng nhau theo giá trị (không mất bản ghi).
    ordered: list[TraceStageView] = []
    consumed: set[int] = set()

    for canonical in PIPELINE_ORDER:
        for idx, record in enumerate(stages):
            if idx not in consumed and record.stage == canonical:
                ordered.append(_stage_view(record))
                consumed.add(idx)

    # Stage lạ (không thuộc PIPELINE_ORDER) nối phía sau theo thứ tự gốc.
    for idx, record in enumerate(stages):
        if idx not in consumed:
            ordered.append(_stage_view(record))
            consumed.add(idx)

    summary = trace.summary
    return TraceView(
        request_id=trace.request_id,
        tenant_id=trace.tenant_id,
        mode=trace.mode,
        created_at=trace.created_at,
        stages=ordered,
        provider_calls=getattr(summary, "provider_calls", 0),
        estimated_cost_usd=getattr(summary, "estimated_cost_usd", 0.0),
        latency_ms=getattr(summary, "latency_ms", 0.0),
    )


def _stage_view(record) -> TraceStageView:
    """Chuyển một ``StageRecord`` thành ``TraceStageView`` giữ nguyên metric."""
    status = record.status
    return TraceStageView(
        stage=record.stage,
        status=status,
        applied=status in _APPLIED_STATUSES,
        reason=record.reason,
        # Sao chép dict metric để view không giữ tham chiếu tới trace gốc, nhưng
        # KHÔNG thêm/bớt khóa nào (R11.5): giá trị đúng bằng những gì đã lưu.
        metrics=dict(record.metrics or {}),
    )
