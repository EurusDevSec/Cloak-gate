"""Quality_Scorer và Applicability_Evaluator (R5, R6, R14).

Module này hiện thực tính Quality_Score chuẩn hóa [0.0, 1.0]:

- ``score_cosine`` — dùng Embedding_Engine cục bộ (FastEmbed, CPU) để nhúng cả
  hai câu trả lời rồi ánh xạ Cosine_Similarity từ ``[-1, 1]`` về ``[0, 1]`` qua
  ``(c + 1) / 2`` (R6.3).
- ``score_llm_judge`` — gửi cả hai câu trả lời tới một model chấm điểm được
  cấu hình (tiêm vào) và chuẩn hóa điểm trả về về ``[0.0, 1.0]`` (R6.4).

Cả hai phương thức LUÔN trả về ``None`` hoặc một ``float`` trong ``[0.0, 1.0]``.
Trả về ``None`` khi không tính được (thiếu dữ liệu / input rỗng / lỗi nhúng /
lỗi gọi model) để Console hiển thị chỉ báo "chưa có điểm chất lượng" (R6.5).
"""

from __future__ import annotations

import math
from typing import Awaitable, Callable, Protocol, runtime_checkable

__all__ = ["QualityScorer", "JudgeCaller"]


@runtime_checkable
class _Embedder(Protocol):
    """Giao diện tối thiểu cần cho việc chấm điểm cosine (khớp EmbeddingEngine)."""

    def embed(self, text: str) -> list[float]:  # pragma: no cover - protocol
        ...


# Bộ gọi model chấm điểm LLM-judge: nhận hai câu trả lời, trả điểm số THÔ (raw)
# hoặc None nếu không chấm được. Bất đồng bộ để có thể gọi Provider qua mạng.
JudgeCaller = Callable[[str, str], Awaitable[float | None]]


def _clamp01(value: float) -> float:
    """Kẹp giá trị về đoạn [0.0, 1.0]."""
    if value < 0.0:
        return 0.0
    if value > 1.0:
        return 1.0
    return value


class QualityScorer:
    """Tính Quality_Score chuẩn hóa [0.0, 1.0] (R5, R6).

    Args:
        embedding_engine: Embedding_Engine cục bộ dùng cho ``score_cosine``. Tiêm
            vào để dễ kiểm thử. Nếu ``None`` thì ``score_cosine`` luôn trả None.
        judge_caller: Bộ gọi model chấm điểm bất đồng bộ dùng cho
            ``score_llm_judge``. Trả về điểm THÔ (raw) trong khoảng
            ``[0, judge_scale]`` hoặc None. Nếu ``None`` thì ``score_llm_judge``
            luôn trả None.
        judge_scale: Thang điểm tối đa của model chấm điểm (ví dụ 1.0, 5.0, 10.0)
            dùng để chuẩn hóa điểm thô về [0.0, 1.0]. Mặc định 1.0.
    """

    def __init__(
        self,
        embedding_engine: _Embedder | None = None,
        judge_caller: JudgeCaller | None = None,
        judge_scale: float = 1.0,
    ) -> None:
        self._embedding_engine = embedding_engine
        self._judge_caller = judge_caller
        # Thang điểm phải là số dương hữu hạn; nếu không hợp lệ, quay về 1.0.
        if isinstance(judge_scale, (int, float)) and math.isfinite(judge_scale) and judge_scale > 0:
            self._judge_scale = float(judge_scale)
        else:
            self._judge_scale = 1.0

    def score_cosine(
        self, baseline_answer: str, optimized_answer: str
    ) -> float | None:
        """Nhúng cả hai câu trả lời bằng Embedding_Engine cục bộ và trả cosine
        đã ánh xạ về [0.0, 1.0] (R6.2, R6.3).

        Trả về ``None`` khi không tính được: thiếu Embedding_Engine, input không
        phải chuỗi hoặc rỗng/chỉ khoảng trắng, lỗi nhúng, vector rỗng/lệch chiều,
        hoặc chuẩ(norm) bằng 0 (R6.5).
        """
        if self._embedding_engine is None:
            return None
        if not isinstance(baseline_answer, str) or not isinstance(optimized_answer, str):
            return None
        if not baseline_answer.strip() or not optimized_answer.strip():
            return None

        try:
            vec_a = self._embedding_engine.embed(baseline_answer)
            vec_b = self._embedding_engine.embed(optimized_answer)
        except Exception:
            # Lỗi nhúng (model chưa cài, lỗi runtime, ...) -> không tính được.
            return None

        cosine = self._cosine_similarity(vec_a, vec_b)
        if cosine is None:
            return None

        # Ánh xạ [-1, 1] -> [0, 1] rồi kẹp phòng thủ (R6.3).
        return _clamp01((cosine + 1.0) / 2.0)

    async def score_llm_judge(
        self, baseline_answer: str, optimized_answer: str
    ) -> float | None:
        """Gửi hai câu trả lời tới model chấm điểm cấu hình và chuẩn hóa điểm về
        [0.0, 1.0] (R6.4).

        Trả về ``None`` khi không tính được: thiếu ``judge_caller``, input không
        hợp lệ/rỗng, model trả None, giá trị không phải số hữu hạn, hoặc gọi lỗi.
        """
        if self._judge_caller is None:
            return None
        if not isinstance(baseline_answer, str) or not isinstance(optimized_answer, str):
            return None
        if not baseline_answer.strip() or not optimized_answer.strip():
            return None

        try:
            raw = await self._judge_caller(baseline_answer, optimized_answer)
        except Exception:
            return None

        if raw is None or not isinstance(raw, (int, float)):
            return None
        raw = float(raw)
        if not math.isfinite(raw):
            return None

        # Chuẩn hóa điểm thô [0, judge_scale] -> [0, 1] rồi kẹp phòng thủ.
        return _clamp01(raw / self._judge_scale)

    @staticmethod
    def _cosine_similarity(
        vec_a: list[float], vec_b: list[float]
    ) -> float | None:
        """Tính Cosine_Similarity trong [-1, 1], hoặc None nếu không hợp lệ."""
        if not vec_a or not vec_b or len(vec_a) != len(vec_b):
            return None

        try:
            dot = sum(float(x) * float(y) for x, y in zip(vec_a, vec_b))
            norm_a = math.sqrt(sum(float(x) * float(x) for x in vec_a))
            norm_b = math.sqrt(sum(float(y) * float(y) for y in vec_b))
        except (TypeError, ValueError):
            return None

        if norm_a == 0.0 or norm_b == 0.0:
            return None

        cosine = dot / (norm_a * norm_b)
        if not math.isfinite(cosine):
            return None

        # Kẹp về [-1, 1] phòng sai số dấu phẩy động.
        if cosine < -1.0:
            return -1.0
        if cosine > 1.0:
            return 1.0
        return cosine
