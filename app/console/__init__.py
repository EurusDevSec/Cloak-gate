"""Console_Backend cho Cloak Gate.

Gói này bổ sung các endpoint FastAPI và thành phần biến middleware Cloak Gate
từ "hộp đen" thành "hộp kính" (glassbox): ghi Decision_Trace theo từng request,
phơi bày trace qua API, điều phối Baseline_Mode / Comparison_Run / Stress_Test,
tính Quality_Score và quản lý Provider/Provider_Key qua Settings.

Xem `.kiro/specs/cloak-gate-console/design.md` để biết kiến trúc tổng thể.

Module `models` chứa các dataclass lõi được tái xuất tại đây cho tiện dùng.
Các module khác (trace, settings, comparison, stress, quality, savings, api)
hiện thực logic tương ứng ở các task sau.
"""

from __future__ import annotations

from app.console.models import (
    ComparisonResult,
    DecisionTrace,
    MaskedKeyView,
    ModeMetrics,
    ProviderKeyEntry,
    ProviderProfile,
    ProviderProfileView,
    RequestOverrides,
    SavingsBySource,
    SavingsSummary,
    StageName,
    StageRecord,
    StressModeSummary,
    StressTestReport,
    TraceSummary,
)

__all__ = [
    "ComparisonResult",
    "DecisionTrace",
    "MaskedKeyView",
    "ModeMetrics",
    "ProviderKeyEntry",
    "ProviderProfile",
    "ProviderProfileView",
    "RequestOverrides",
    "SavingsBySource",
    "SavingsSummary",
    "StageName",
    "StageRecord",
    "StressModeSummary",
    "StressTestReport",
    "TraceSummary",
]
