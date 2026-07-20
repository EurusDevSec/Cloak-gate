"""Applicability_Evaluator cho Cloak Gate Console (R14).

Trả lời câu hỏi "kỹ thuật này có áp dụng cho request không?" một cách trung
thực (glassbox). Theo thiết kế của Cloak_Gate (cloak-gate R7.6, R5.3), với các
workload sinh nội dung sáng tạo (`temperature` > 0) thì Semantic_Cache và
Request_Collapser bị bỏ qua vì kết quả không xác định (non-deterministic).

Nguyên tắc (R14.1, R14.2):

- Quyết định khả năng áp dụng của Semantic_Cache và Request_Collapser CHỈ dựa
  trên `temperature`.
- `temperature` > 0  -> KHÔNG áp dụng, kèm reason "kết quả không xác định".
- `temperature` == 0 -> áp dụng, bất kể các nguồn không xác định khác.

Module thuần (pure), không phụ thuộc bên ngoài, bám sát style dataclass trong
`app/console/models.py`.
"""

from __future__ import annotations

from dataclasses import dataclass

# Lý do chuẩn khi kỹ thuật không áp dụng do temperature > 0 (R14.1).
_NON_DETERMINISTIC_REASON = (
    "kết quả không xác định (temperature > 0) nên Semantic_Cache và "
    "Request_Collapser bị bỏ qua theo thiết kế"
)


@dataclass
class Applicability:
    """Kết luận khả năng áp dụng của một kỹ thuật tối ưu (R14).

    `reason` chỉ được đặt khi `applicable` là False, giải thích vì sao kỹ thuật
    bị bỏ qua để Console trình bày trung thực.
    """

    applicable: bool
    reason: str | None = None


class ApplicabilityEvaluator:
    """Đánh giá khả năng áp dụng của các kỹ thuật tối ưu (R14)."""

    def cache_applicable(self, temperature: float) -> Applicability:
        """Khả năng áp dụng của Semantic_Cache và Request_Collapser.

        CHỈ dựa trên `temperature` (R14.2):

        - `temperature` > 0  -> không áp dụng, kèm reason "kết quả không xác định".
        - `temperature` == 0 -> áp dụng (reason = None), bất kể các nguồn không
          xác định khác.

        `temperature` có thể là ``int`` hoặc ``float``; chỉ giá trị lớn hơn 0 mới
        tắt kỹ thuật, còn đúng 0 (hoặc 0.0) thì bật.
        """
        if temperature > 0:
            return Applicability(applicable=False, reason=_NON_DETERMINISTIC_REASON)
        return Applicability(applicable=True, reason=None)
