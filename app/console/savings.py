"""Savings_Aggregator (R13).

Module này sẽ hiện thực tổng hợp token/chi phí tiết kiệm theo khoảng thời gian
từ Decision_Trace thật và metric Observability_Service, phân tách theo nguồn
(cache hit / nén prompt) kèm Quality_Score tổng hợp. Hiện là stub — logic được
bổ sung ở các task sau.
"""

from __future__ import annotations

from app.console.models import SavingsBySource, SavingsSummary

__all__ = ["SavingsBySource", "SavingsSummary"]
