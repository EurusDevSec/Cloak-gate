"""Comparison_Engine và Mode_Resolver (R4, R5, R12).

Module này sẽ hiện thực phân giải chế độ (baseline/optimized) và điều phối
Comparison_Run: chạy request R lần mỗi chế độ, đọc số liệu từ Decision_Trace
thật, tính delta = optimized - baseline, đính kèm Quality_Score. Hiện là stub —
logic được bổ sung ở các task sau.
"""

from __future__ import annotations

from app.console.models import ComparisonResult, ModeMetrics, RequestOverrides

__all__ = ["ComparisonResult", "ModeMetrics", "RequestOverrides"]
