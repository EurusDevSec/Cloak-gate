"""Core data models cho Cloak Gate Console.

Các dataclass được định nghĩa bám sát phần "Data Models" của
`.kiro/specs/cloak-gate-console/design.md`. Chúng biểu diễn các cấu trúc dữ liệu
nhẹ, bất biến dùng xuyên suốt Console_Backend:

- Decision_Trace (R1, R2, R3): `StageRecord`, `TraceSummary`, `DecisionTrace`.
- Mode override (R4): `RequestOverrides`.
- Provider/Settings (R8, R9): `ProviderKeyEntry`, `ProviderProfile`,
  `MaskedKeyView`, `ProviderProfileView`.
- Comparison & Stress (R5, R7): `ModeMetrics`, `ComparisonResult`,
  `StressModeSummary`, `StressTestReport`.
- Savings (R13): `SavingsBySource`, `SavingsSummary`.

Nguyên tắc: dataclass ở đây chỉ mang dữ liệu; logic lắp ráp/che bí mật/tính toán
được hiện thực ở các module khác (trace.py, settings.py, comparison.py, ...).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

# Tên các giai đoạn pipeline được ghi trong Decision_Trace (theo thứ tự xử lý).
StageName = Literal[
    "request_collapser",
    "semantic_cache",
    "rag_plugin",
    "context_worker",
    "prompt_compressor",
    "router",
]

# ---------------------------------------------------------------------------
# DecisionTrace (R1, R2, R3)
# ---------------------------------------------------------------------------


@dataclass
class StageRecord:
    """Bản ghi trạng thái + số liệu thật cho một giai đoạn pipeline (R1)."""

    stage: StageName
    status: str                                  # "applied"|"skipped"|"hit"|"miss"
    reason: str | None = None                    # lý do khi skipped (R1.12)
    metrics: dict = field(default_factory=dict)  # số liệu thật từng stage


@dataclass
class TraceSummary:
    """Phần tổng hợp của một Decision_Trace (R1.10)."""

    provider_calls: int              # >= 0
    estimated_cost_usd: float        # >= 0.0
    latency_ms: float                # >= 0.0


@dataclass
class DecisionTrace:
    """Bản ghi quyết định có cấu trúc cho một request (R1, R2)."""

    request_id: str
    tenant_id: str
    mode: Literal["baseline", "optimized"]
    created_at: datetime
    stages: list[StageRecord]
    summary: TraceSummary


# ---------------------------------------------------------------------------
# RequestOverrides (R4)
# ---------------------------------------------------------------------------


@dataclass
class RequestOverrides:
    """Override phạm vi-request để tắt tối ưu (R4).

    Ở Optimized_Mode các cờ đều False (dùng Config hiện hành). Ở Baseline_Mode
    tất cả cờ đều True (tắt toàn bộ tối ưu) qua classmethod ``baseline()``.
    """

    disable_cache: bool = False
    disable_collapser: bool = False
    disable_compressor: bool = False
    disable_context: bool = False
    disable_rag: bool = False

    @classmethod
    def baseline(cls) -> "RequestOverrides":
        """Trả về override tắt toàn bộ tối ưu cho Baseline_Mode (R4.1)."""
        return cls(True, True, True, True, True)


# ---------------------------------------------------------------------------
# Provider_Profile (R8)
# ---------------------------------------------------------------------------


@dataclass
class ProviderKeyEntry:
    """Một Provider_Key trong Provider_Profile (R8).

    Giá trị key KHÔNG lưu ở đây; nó nằm riêng trong Secret_Store đã mã hóa (R9).
    """

    key_id: str
    quota: int                       # hạn mức mỗi key, >= 0
    fallback_order: int              # thứ tự fallback trong profile


@dataclass
class ProviderProfile:
    """Bản khai báo một Provider trong Settings (R8)."""

    profile_id: str
    provider_type: str               # gemini | deepseek | qwen | glm | ...
    base_url: str                    # OpenAI-compatible (không validate định dạng - R8.6)
    keys: list[ProviderKeyEntry] = field(default_factory=list)


# ---------------------------------------------------------------------------
# ProviderProfileView (R9)
# ---------------------------------------------------------------------------


@dataclass
class MaskedKeyView:
    """Dạng che của một Provider_Key để trả về client (R9.2)."""

    key_id: str
    masked_value: str                # dạng "••••abcd", tối đa 4 ký tự cuối


@dataclass
class ProviderProfileView:
    """Provider_Profile ở dạng an toàn cho client, key luôn đã che (R9)."""

    profile_id: str
    provider_type: str
    base_url: str
    keys: list[MaskedKeyView] = field(default_factory=list)


# ---------------------------------------------------------------------------
# ComparisonResult & StressTestReport (R5, R7)
# ---------------------------------------------------------------------------


@dataclass
class ModeMetrics:
    """Tập metric tổng hợp cho một chế độ (Baseline/Optimized) (R5.2)."""

    latency_p50_ms: float            # >= 0.0
    latency_p95_ms: float            # >= 0.0
    prompt_tokens: int               # >= 0
    estimated_cost_usd: float        # >= 0.0
    provider_calls: int              # >= 0
    success_rate_pct: float          # [0.0, 100.0]
    error_429_count: int             # >= 0
    failed: bool = False
    failure_reason: str | None = None


@dataclass
class ComparisonResult:
    """Kết quả một Comparison_Run (R5)."""

    baseline: ModeMetrics
    optimized: ModeMetrics
    delta: dict[str, float]          # optimized - baseline theo từng metric
    quality_score: float | None      # [0.0, 1.0], None nếu một chế độ thất bại


@dataclass
class StressModeSummary:
    """Tổng hợp kết quả một chế độ trong Stress_Test (R7.3)."""

    success_rate_pct: float = 0.0    # [0.0, 100.0]
    error_429_count: int = 0         # >= 0
    duration_ms: float = 0.0         # >= 0.0, thời gian hoàn tất
    tokens_saved: int = 0            # >= 0
    estimated_cost_usd: float = 0.0  # >= 0.0
    quality_score: float | None = None  # [0.0, 1.0] tổng hợp, None nếu không tính được


@dataclass
class StressTestReport:
    """Báo cáo tổng thể một Stress_Test (R7)."""

    baseline: StressModeSummary
    optimized: StressModeSummary
    completed: int                   # số request đã hoàn tất
    total: int                       # N
    cancelled: bool = False


# ---------------------------------------------------------------------------
# SavingsSummary (R13)
# ---------------------------------------------------------------------------


@dataclass
class SavingsBySource:
    """Lượng tiết kiệm phân tách theo nguồn (R13.2, R13.4)."""

    source: Literal["cache hit", "nén prompt"]
    tokens_saved: int                # >= 0 (0 kèm reason khi không áp dụng)
    cost_saved_usd: float            # >= 0.0
    not_applicable_reason: str | None = None


@dataclass
class SavingsSummary:
    """Tổng hợp tiết kiệm token/chi phí kèm chỉ báo chất lượng (R13)."""

    window_start: datetime
    window_end: datetime
    by_source: list[SavingsBySource]
    total_tokens_saved: int
    total_cost_saved_usd: float
    aggregate_quality_score: float | None
    source_request_ids: list[str]    # truy vết về trace thật (R14.5)
