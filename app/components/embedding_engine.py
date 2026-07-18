"""Embedding_Engine (R7.1).

Thành phần tạo vector nhúng cho prompt CỤC BỘ trên CPU bằng FastEmbed
(model mặc định ``sentence-transformers/all-MiniLM-L6-v2``), KHÔNG gọi bất kỳ
Provider hoặc dịch vụ mạng bên ngoài nào ở thời điểm suy luận (R7.1).

Thiết kế:
- Import ``fastembed`` được thực hiện LAZY (chỉ khi cần nạp model) và được bao
  bọc trong ``try/except`` để module vẫn import sạch ngay cả khi gói chưa được
  cài trong môi trường (ví dụ môi trường test).
- Bộ nạp model (``model_loader``) có thể tiêm vào (injectable) và MOCKABLE, nên
  test có thể xác nhận ``embed`` không phát sinh network call mà không cần cài
  FastEmbed thật.
- Model được nạp lười (lazy) một lần rồi tái sử dụng cho các lần gọi sau.
"""

from __future__ import annotations

from typing import Callable, Iterable, Iterator, Protocol, runtime_checkable

# Model FastEmbed mặc định: chạy cục bộ trên CPU (R7.1, Tech Stack v2.0).
DEFAULT_MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"


@runtime_checkable
class EmbeddingModel(Protocol):
    """Giao diện tối thiểu của một model nhúng cục bộ (khớp FastEmbed).

    FastEmbed ``TextEmbedding`` cung cấp ``embed(texts) -> Iterator[np.ndarray]``.
    Chỉ cần đúng chữ ký này nên rất dễ mock trong test.
    """

    def embed(self, texts: Iterable[str]) -> Iterator[object]:  # pragma: no cover - protocol
        ...


# Kiểu của một bộ nạp model: gọi không tham số, trả về một EmbeddingModel.
ModelLoader = Callable[[], EmbeddingModel]


def _default_model_loader(model_name: str = DEFAULT_MODEL_NAME) -> ModelLoader:
    """Tạo bộ nạp mặc định dùng FastEmbed, import LAZY để module import sạch.

    Việc import ``fastembed`` chỉ xảy ra khi bộ nạp thực sự được gọi (lần đầu
    ``embed`` cần model). Nếu gói chưa được cài, ném ``RuntimeError`` với thông
    điệp rõ ràng thay vì làm hỏng quá trình import module.
    """

    def _loader() -> EmbeddingModel:
        try:
            from fastembed import TextEmbedding  # type: ignore import-not-found
        except ImportError as exc:  # pragma: no cover - phụ thuộc môi trường
            raise RuntimeError(
                "FastEmbed chưa được cài đặt. Cài 'fastembed' để dùng "
                "Embedding_Engine, hoặc tiêm 'model_loader' khi khởi tạo."
            ) from exc

        # TextEmbedding chạy cục bộ trên CPU; không gọi Provider/LLM qua mạng.
        return TextEmbedding(model_name=model_name)

    return _loader


class EmbeddingEngine:
    """Tạo vector nhúng cho prompt cục bộ trên CPU (R7.1).

    Args:
        model_loader: Bộ nạp model tùy chọn. Mặc định dùng FastEmbed. Có thể
            tiêm một bộ nạp giả trong test để xác nhận không có network call.
        model_name: Tên model FastEmbed dùng cho bộ nạp mặc định.
    """

    def __init__(
        self,
        model_loader: ModelLoader | None = None,
        model_name: str = DEFAULT_MODEL_NAME,
    ) -> None:
        self._model_name = model_name
        self._model_loader: ModelLoader = model_loader or _default_model_loader(model_name)
        self._model: EmbeddingModel | None = None

    def _get_model(self) -> EmbeddingModel:
        """Nạp model lười một lần rồi tái sử dụng cho các lần gọi sau."""
        if self._model is None:
            self._model = self._model_loader()
        return self._model

    def embed(self, text: str) -> list[float]:
        """Trả về vector nhúng của ``text`` dưới dạng ``list[float]`` (R7.1).

        Suy luận chạy hoàn toàn cục bộ trên CPU và KHÔNG gọi mạng ngoài.

        Raises:
            TypeError: nếu ``text`` không phải chuỗi.
        """
        if not isinstance(text, str):
            raise TypeError(f"text phải là str, nhận {type(text).__name__}")

        model = self._get_model()

        # FastEmbed.embed nhận một iterable văn bản và trả iterator vector.
        vectors = list(model.embed([text]))
        if not vectors:
            return []

        return self._to_float_list(vectors[0])

    @staticmethod
    def _to_float_list(vector: object) -> list[float]:
        """Chuẩn hóa vector (numpy array / list / tuple) thành ``list[float]``."""
        # numpy.ndarray hỗ trợ .tolist(); dùng nếu có để tránh phụ thuộc numpy.
        tolist = getattr(vector, "tolist", None)
        if callable(tolist):
            return [float(x) for x in tolist()]
        return [float(x) for x in vector]  # type: ignore[union-attr]
