"""RAG_Plugin — nạp (ingest) tài liệu và tích hợp Vector_DB Qdrant (R10).

Task 9.1 triển khai phần ``ingest`` của RAG_Plugin:

- Validate định dạng (PDF/DOCX/TXT/Markdown) và kích thước (<= 50 MB); tài liệu
  không hợp lệ bị TỪ CHỐI kèm đối tượng lỗi định dạng OpenAI và KHÔNG lưu bất kỳ
  vector nào (R10.6).
- Chia tài liệu thành các đoạn (chunk) mặc định 512 token với phần chồng lấp 64
  token, tạo vector nhúng CỤC BỘ bằng ``Embedding_Engine``, và lưu vào Vector_DB
  (Qdrant) trong phạm vi Tenant tương ứng (R10.1).
- Nếu việc tạo vector nhúng thất bại cho một tài liệu, HỦY toàn bộ quá trình nạp
  của tài liệu đó và KHÔNG lưu đoạn nào — tính nguyên tử (atomic) (R10.7).

Ghi chú thiết kế:

- **Ước lượng token (đơn giản, có chủ đích):** module dùng phép xấp xỉ token
  theo *từ* phân tách bằng khoảng trắng (whitespace-delimited word). Mỗi "token"
  tương ứng một từ sau ``str.split()``. Đây là xấp xỉ nhẹ, không phụ thuộc
  tokenizer ngoài, đủ để tuân thủ ràng buộc kích thước 512 và overlap 64 của
  requirement mà vẫn giữ chi phí bằng 0 và tính xác định.
- **Qdrant client tiêm được / mockable:** RAG_Plugin không phụ thuộc trực tiếp
  vào ``qdrant-client``. Nó làm việc qua giao diện tối thiểu ``VectorStore``
  (Protocol). Adapter thật ``QdrantVectorStore`` bao bọc ``qdrant-client`` với
  import được BẢO VỆ (guarded) nên module này luôn import sạch kể cả khi gói
  chưa được cài trong môi trường (ví dụ môi trường test).
- **Tính nguyên tử:** toàn bộ chunk được nhúng vào bộ nhớ TRƯỚC; chỉ khi tất cả
  embedding thành công mới thực hiện MỘT lần ``upsert`` theo lô. Nhờ vậy lỗi
  embedding không để lại vector nào trong Qdrant (R10.7).
"""

from __future__ import annotations

import logging
import os
import uuid
from dataclasses import dataclass, field
from typing import Callable, Protocol, runtime_checkable

from app.components.embedding_engine import EmbeddingEngine
from app.components.error_mapper import ErrorMapper

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Hằng số cấu hình theo requirement (R10.1, R10.6)
# ---------------------------------------------------------------------------

# Các định dạng tài liệu được hỗ trợ (R10.6). So khớp theo phần mở rộng tên tệp,
# không phân biệt hoa/thường.
SUPPORTED_EXTENSIONS: frozenset[str] = frozenset({".pdf", ".docx", ".txt", ".md"})

# Kích thước tối đa cho phép: 50 MB (R10.6).
MAX_DOCUMENT_SIZE_BYTES: int = 50 * 1024 * 1024

# Kích thước chunk và phần chồng lấp mặc định, tính theo "token" xấp xỉ (R10.1).
DEFAULT_CHUNK_SIZE_TOKENS: int = 512
DEFAULT_CHUNK_OVERLAP_TOKENS: int = 64

# Tiền tố tên collection Qdrant để cô lập theo Tenant (R10.1).
DEFAULT_COLLECTION_PREFIX: str = "tenant_"

# Số đoạn ứng viên tối đa truy xuất từ Vector_DB cho một truy vấn RAG (R10.2).
MAX_RETRIEVE_CANDIDATES: int = 20

# Số đoạn hàng đầu mặc định mà Re_Ranker chọn để chèn vào ngữ cảnh (R10.3).
DEFAULT_TOP_K: int = 3

# Model Re_Ranker mặc định: bge-reranker-base chạy cục bộ qua ONNX Runtime (R10.3).
DEFAULT_RERANKER_MODEL_NAME: str = "BAAI/bge-reranker-base"


# ---------------------------------------------------------------------------
# Kiểu dữ liệu công khai
# ---------------------------------------------------------------------------


@dataclass
class Document:
    """Tài liệu đầu vào cho quá trình ingest.

    Attributes:
        filename: Tên tệp gốc, dùng để suy ra định dạng qua phần mở rộng (R10.6).
        content: Nội dung văn bản (đã trích xuất) của tài liệu, dùng để chunk hóa.
        size_bytes: Kích thước tài liệu tính bằng byte. Nếu để ``None``, kích
            thước được suy ra từ độ dài UTF-8 của ``content``.
    """

    filename: str
    content: str
    size_bytes: int | None = None

    def resolved_size_bytes(self) -> int:
        """Trả về kích thước byte hiệu dụng (dùng ``content`` nếu không khai báo)."""
        if self.size_bytes is not None:
            return self.size_bytes
        return len(self.content.encode("utf-8"))


@dataclass
class VectorPoint:
    """Một điểm vector chuẩn bị ghi vào Vector_DB.

    Không phụ thuộc kiểu của ``qdrant-client`` để RAG_Plugin luôn mockable.
    """

    id: str
    vector: list[float]
    payload: dict


@dataclass
class IngestResult:
    """Kết quả của một lần ingest.

    Attributes:
        success: True nếu nạp thành công (đã lưu vector hoặc tài liệu rỗng hợp lệ).
        chunk_count: Số chunk đã tạo và lưu.
        collection: Tên collection Qdrant đã ghi (phạm vi Tenant), nếu có.
        error: Đối tượng lỗi định dạng OpenAI khi thất bại; ``None`` khi thành công.
        http_status: Mã HTTP tương ứng với ``error`` (nếu có).
    """

    success: bool
    chunk_count: int = 0
    collection: str | None = None
    error: dict | None = None
    http_status: int | None = None


@dataclass
class SearchHit:
    """Một đoạn ứng viên trả về từ Vector_DB khi truy xuất (R10.2).

    Không phụ thuộc kiểu của ``qdrant-client`` để RAG_Plugin luôn mockable.

    Attributes:
        id: Định danh điểm vector trong Qdrant.
        score: Điểm tương đồng vector do Qdrant trả về (chưa qua Re_Ranker).
        payload: Payload đã lưu kèm điểm (chứa ``tenant_id``, ``text``, ...).
    """

    id: str
    score: float
    payload: dict

    @property
    def text(self) -> str:
        """Nội dung văn bản của đoạn (lấy từ payload; rỗng nếu không có)."""
        value = self.payload.get("text", "") if isinstance(self.payload, dict) else ""
        return value if isinstance(value, str) else str(value)


@dataclass
class RetrievedChunk:
    """Một đoạn đã được Re_Ranker chọn để chèn vào ngữ cảnh (R10.3, R10.4).

    Attributes:
        text: Nội dung văn bản của đoạn được chèn vào ngữ cảnh.
        rerank_score: Điểm do Re_Ranker (bge-reranker-base) chấm lại cục bộ.
        payload: Payload gốc của đoạn (tenant_id, filename, chunk_index, ...).
    """

    text: str
    rerank_score: float
    payload: dict = field(default_factory=dict)


@dataclass
class RetrieveResult:
    """Kết quả của một lần truy xuất RAG (R10.2–R10.5).

    Attributes:
        success: True nếu truy xuất thành công (kể cả khi không có ứng viên nào).
        chunks: Các đoạn được Re_Ranker chọn và chèn vào ngữ cảnh (R10.4). Trống
            khi Qdrant lỗi hoặc không có ứng viên phù hợp.
        collection: Tên collection Qdrant đã truy vấn (phạm vi Tenant), nếu có.
        candidate_count: Số đoạn ứng viên truy xuất được trước khi Re_Ranker chọn.
        error: Đối tượng lỗi định dạng OpenAI khi thất bại; ``None`` khi thành công.
        http_status: Mã HTTP tương ứng với ``error`` (nếu có).
    """

    success: bool
    chunks: list[RetrievedChunk] = field(default_factory=list)
    collection: str | None = None
    candidate_count: int = 0
    error: dict | None = None
    http_status: int | None = None

    @property
    def context_texts(self) -> list[str]:
        """Danh sách văn bản các đoạn được chèn vào ngữ cảnh (tiện cho model chính)."""
        return [chunk.text for chunk in self.chunks]


# ---------------------------------------------------------------------------
# Giao diện Vector_DB (tiêm được / mockable)
# ---------------------------------------------------------------------------


@runtime_checkable
class VectorStore(Protocol):
    """Giao diện tối thiểu tới Vector_DB mà RAG_Plugin cần cho ingest.

    Được thiết kế nhỏ gọn để dễ mock trong test và tách RAG_Plugin khỏi phụ
    thuộc trực tiếp vào ``qdrant-client``.
    """

    def ensure_collection(self, collection: str, vector_size: int) -> None:
        """Đảm bảo collection tồn tại với kích thước vector cho trước."""
        ...

    def upsert(self, collection: str, points: list[VectorPoint]) -> None:
        """Ghi (upsert) một lô điểm vector vào collection theo một thao tác."""
        ...

    def search(
        self,
        collection: str,
        query_vector: list[float],
        limit: int,
        tenant_id: str | None = None,
    ) -> list[SearchHit]:
        """Truy xuất tối đa ``limit`` đoạn ứng viên gần nhất trong ``collection``.

        Nếu ``tenant_id`` được cung cấp, kết quả PHẢI được giới hạn trong phạm vi
        Tenant đó (R10.2). Nâng ngoại lệ nếu Vector_DB không truy cập được để
        RAG_Plugin chuyển thành lỗi OpenAI (R10.5).
        """
        ...


class QdrantVectorStore:
    """Adapter bao bọc ``qdrant-client`` thật (import được BẢO VỆ).

    Import ``qdrant_client`` chỉ xảy ra khi khởi tạo adapter, và được bao trong
    ``try/except`` để module ``rag_plugin`` luôn import sạch ngay cả khi gói chưa
    được cài trong môi trường.
    """

    def __init__(self, client: object | None = None, distance: str = "Cosine") -> None:
        if client is None:
            client = self._create_default_client()
        self._client = client
        self._distance_name = distance

    @staticmethod
    def _create_default_client() -> object:  # pragma: no cover - phụ thuộc môi trường
        try:
            from qdrant_client import QdrantClient  # type: ignore import-not-found
        except ImportError as exc:
            raise RuntimeError(
                "qdrant-client chưa được cài đặt. Cài 'qdrant-client' để dùng "
                "QdrantVectorStore, hoặc tiêm một VectorStore khi khởi tạo RAGPlugin."
            ) from exc
        return QdrantClient(location=":memory:")

    def ensure_collection(self, collection: str, vector_size: int) -> None:  # pragma: no cover - phụ thuộc môi trường
        from qdrant_client.models import Distance, VectorParams  # type: ignore import-not-found

        exists = False
        try:
            exists = bool(self._client.collection_exists(collection))  # type: ignore[attr-defined]
        except AttributeError:
            # Phiên bản cũ không có collection_exists: thử get_collections.
            try:
                names = {c.name for c in self._client.get_collections().collections}  # type: ignore[attr-defined]
                exists = collection in names
            except Exception:
                exists = False

        if not exists:
            distance = getattr(Distance, self._distance_name.upper(), Distance.COSINE)
            self._client.create_collection(  # type: ignore[attr-defined]
                collection_name=collection,
                vectors_config=VectorParams(size=vector_size, distance=distance),
            )

    def upsert(self, collection: str, points: list[VectorPoint]) -> None:  # pragma: no cover - phụ thuộc môi trường
        from qdrant_client.models import PointStruct  # type: ignore import-not-found

        qdrant_points = [
            PointStruct(id=p.id, vector=p.vector, payload=p.payload) for p in points
        ]
        self._client.upsert(collection_name=collection, points=qdrant_points)  # type: ignore[attr-defined]

    def search(  # pragma: no cover - phụ thuộc môi trường
        self,
        collection: str,
        query_vector: list[float],
        limit: int,
        tenant_id: str | None = None,
    ) -> list[SearchHit]:
        from qdrant_client.models import (  # type: ignore import-not-found
            FieldCondition,
            Filter,
            MatchValue,
        )

        query_filter = None
        if tenant_id is not None:
            # Giới hạn kết quả trong phạm vi Tenant (phòng vệ theo chiều sâu bên
            # cạnh việc cô lập theo collection) — R10.2.
            query_filter = Filter(
                must=[
                    FieldCondition(
                        key="tenant_id", match=MatchValue(value=tenant_id)
                    )
                ]
            )

        hits = self._client.search(  # type: ignore[attr-defined]
            collection_name=collection,
            query_vector=query_vector,
            limit=limit,
            query_filter=query_filter,
            with_payload=True,
        )

        results: list[SearchHit] = []
        for hit in hits:
            payload = getattr(hit, "payload", None) or {}
            results.append(
                SearchHit(
                    id=str(getattr(hit, "id", "")),
                    score=float(getattr(hit, "score", 0.0) or 0.0),
                    payload=dict(payload),
                )
            )
        return results


# ---------------------------------------------------------------------------
# Re_Ranker (tiêm được / mockable)
# ---------------------------------------------------------------------------


@runtime_checkable
class Reranker(Protocol):
    """Giao diện tối thiểu của Re_Ranker mà RAG_Plugin cần (R10.3).

    Chấm điểm lại một tập đoạn văn theo mức độ liên quan với ``query`` và trả về
    danh sách điểm số song song với ``passages`` (cùng thứ tự, cùng độ dài).
    Điểm cao hơn nghĩa là liên quan hơn.
    """

    def score(self, query: str, passages: list[str]) -> list[float]:  # pragma: no cover - protocol
        ...


class ONNXReranker:
    """Re_Ranker mặc định dùng bge-reranker-base chạy cục bộ qua ONNX Runtime (R10.3).

    Thiết kế theo cùng nguyên tắc với ``Embedding_Engine``:

    - Import ``transformers`` / ``optimum.onnxruntime`` được thực hiện LAZY (chỉ
      khi cần nạp model) và được BẢO VỆ trong ``try/except`` để module
      ``rag_plugin`` luôn import sạch ngay cả khi các gói này chưa được cài trong
      môi trường (ví dụ môi trường test).
    - Bộ nạp model (``model_loader``) có thể tiêm vào (injectable) và MOCKABLE.
    - Model được nạp lười (lazy) một lần rồi tái sử dụng cho các lần gọi sau.
    - Suy luận chạy hoàn toàn cục bộ trên CPU, KHÔNG gọi mạng ngoài.
    """

    def __init__(
        self,
        model_loader: Callable[[], "_RerankerModel"] | None = None,
        model_name: str = DEFAULT_RERANKER_MODEL_NAME,
    ) -> None:
        self._model_name = model_name
        self._model_loader = model_loader or _default_reranker_loader(model_name)
        self._model: "_RerankerModel | None" = None

    def _get_model(self) -> "_RerankerModel":
        if self._model is None:
            self._model = self._model_loader()
        return self._model

    def score(self, query: str, passages: list[str]) -> list[float]:
        """Chấm điểm liên quan cho từng đoạn trong ``passages`` so với ``query``."""
        if not passages:
            return []
        model = self._get_model()
        return model.compute_score(query, passages)


@runtime_checkable
class _RerankerModel(Protocol):
    """Giao diện tối thiểu của model rerank đã nạp (khớp cross-encoder ONNX)."""

    def compute_score(self, query: str, passages: list[str]) -> list[float]:  # pragma: no cover - protocol
        ...


def _default_reranker_loader(
    model_name: str = DEFAULT_RERANKER_MODEL_NAME,
) -> Callable[[], _RerankerModel]:
    """Tạo bộ nạp mặc định cho bge-reranker-base qua ONNX, import LAZY và BẢO VỆ."""

    def _loader() -> _RerankerModel:  # pragma: no cover - phụ thuộc môi trường
        try:
            from optimum.onnxruntime import (  # type: ignore import-not-found
                ORTModelForSequenceClassification,
            )
            from transformers import AutoTokenizer  # type: ignore import-not-found
        except ImportError as exc:
            raise RuntimeError(
                "Re_Ranker cần 'optimum[onnxruntime]' và 'transformers' để nạp "
                "bge-reranker-base qua ONNX. Cài các gói này, hoặc tiêm một "
                "Reranker khi khởi tạo RAGPlugin."
            ) from exc

        tokenizer = AutoTokenizer.from_pretrained(model_name)
        model = ORTModelForSequenceClassification.from_pretrained(
            model_name, export=True
        )

        class _ONNXCrossEncoder:
            def compute_score(self, query: str, passages: list[str]) -> list[float]:
                pairs = [[query, passage] for passage in passages]
                inputs = tokenizer(
                    pairs,
                    padding=True,
                    truncation=True,
                    return_tensors="np",
                )
                outputs = model(**inputs)
                logits = outputs.logits
                # bge-reranker-base cho một logit relevance trên mỗi cặp.
                scores = [float(row[0]) for row in logits.tolist()]
                return scores

        return _ONNXCrossEncoder()

    return _loader


# ---------------------------------------------------------------------------
# RAG_Plugin
# ---------------------------------------------------------------------------


class DocumentValidationError(Exception):
    """Tài liệu không hợp lệ (sai định dạng hoặc vượt kích thước) — R10.6."""


class RAGPlugin:
    """Nạp tài liệu vào Vector_DB Qdrant theo phạm vi Tenant (R10.1, R10.6, R10.7)."""

    def __init__(
        self,
        vector_store: VectorStore,
        embedding_engine: EmbeddingEngine | None = None,
        error_mapper: ErrorMapper | None = None,
        reranker: Reranker | None = None,
        *,
        chunk_size: int = DEFAULT_CHUNK_SIZE_TOKENS,
        chunk_overlap: int = DEFAULT_CHUNK_OVERLAP_TOKENS,
        collection_prefix: str = DEFAULT_COLLECTION_PREFIX,
        max_candidates: int = MAX_RETRIEVE_CANDIDATES,
        default_top_k: int = DEFAULT_TOP_K,
    ) -> None:
        if chunk_size <= 0:
            raise ValueError("chunk_size phải là số dương")
        if not 0 <= chunk_overlap < chunk_size:
            raise ValueError("chunk_overlap phải nằm trong [0, chunk_size)")
        if max_candidates <= 0:
            raise ValueError("max_candidates phải là số dương")
        if default_top_k <= 0:
            raise ValueError("default_top_k phải là số dương")

        self._vector_store = vector_store
        self._embedding_engine = embedding_engine or EmbeddingEngine()
        self._error_mapper = error_mapper or ErrorMapper()
        # Re_Ranker được nạp lười; bge-reranker-base qua ONNX chỉ nạp khi cần.
        self._reranker: Reranker = reranker or ONNXReranker()
        self._chunk_size = chunk_size
        self._chunk_overlap = chunk_overlap
        self._collection_prefix = collection_prefix
        self._max_candidates = max_candidates
        self._default_top_k = default_top_k

    # ------------------------------------------------------------------
    # API công khai
    # ------------------------------------------------------------------

    async def ingest(self, tenant_id: str, document: Document) -> IngestResult:
        """Nạp một tài liệu vào Vector_DB trong phạm vi ``tenant_id``.

        Luồng xử lý:
          1. Validate định dạng + kích thước; không hợp lệ -> lỗi OpenAI, không
             lưu vector nào (R10.6).
          2. Chunk hóa 512 token, overlap 64 (R10.1).
          3. Nhúng TẤT CẢ chunk cục bộ trước; lỗi embed -> hủy toàn bộ, không lưu
             vector nào (R10.7).
          4. Lưu toàn bộ điểm vào Qdrant theo Tenant trong một thao tác upsert.
        """
        # (1) Validate — R10.6. Từ chối và KHÔNG lưu gì.
        try:
            self._validate(document)
        except DocumentValidationError as exc:
            status, payload = self._error_mapper.to_openai_error(
                message=str(exc),
                error_type="invalid_request_error",
                http_status=400,
                param="file",
                code="invalid_document",
            )
            return IngestResult(success=False, error=payload, http_status=status)

        # (2) Chunk hóa — R10.1.
        chunks = self._chunk_text(document.content)
        if not chunks:
            # Tài liệu hợp lệ nhưng rỗng: không có đoạn nào để lưu.
            collection = self._collection_name(tenant_id)
            return IngestResult(success=True, chunk_count=0, collection=collection)

        # (3) Nhúng TẤT CẢ chunk trước (nguyên tử) — R10.7.
        try:
            points = self._embed_chunks(tenant_id, document, chunks)
        except Exception as exc:  # lỗi tạo vector nhúng -> hủy toàn bộ ingest
            logger.warning(
                "Embed thất bại khi ingest tài liệu '%s' (tenant=%s): %s",
                document.filename,
                tenant_id,
                exc,
            )
            status, payload = self._error_mapper.to_openai_error(
                message="Không thể tạo vector nhúng cho tài liệu.",
                error_type="api_error",
                http_status=500,
                code="embedding_failed",
            )
            return IngestResult(success=False, error=payload, http_status=status)

        # (4) Lưu Qdrant theo Tenant — một thao tác upsert theo lô (R10.1).
        collection = self._collection_name(tenant_id)
        vector_size = len(points[0].vector)
        self._vector_store.ensure_collection(collection, vector_size)
        self._vector_store.upsert(collection, points)

        return IngestResult(
            success=True,
            chunk_count=len(points),
            collection=collection,
        )

    async def retrieve(
        self, tenant_id: str, query: str, top_k: int | None = None
    ) -> RetrieveResult:
        """Truy xuất và chấm điểm lại các đoạn liên quan tới ``query`` (R10.2–R10.5).

        Luồng xử lý:
          1. Nhúng truy vấn cục bộ bằng ``Embedding_Engine`` (không gọi mạng).
          2. Truy xuất tối đa 20 đoạn ứng viên từ Qdrant CHỈ trong phạm vi
             ``tenant_id`` (R10.2). Nếu Qdrant không truy cập được -> trả về lỗi
             định dạng OpenAI và KHÔNG chèn đoạn nào (R10.5).
          3. Re_Ranker (bge-reranker-base qua ONNX) chấm điểm lại cục bộ và chọn
             tối đa ``top_k`` đoạn điểm cao nhất, mặc định 3 (R10.3).
          4. Trả về các đoạn được chọn để chèn vào ngữ cảnh model chính (R10.4).

        Args:
            tenant_id: Định danh Tenant; phạm vi truy xuất bị giới hạn theo đây.
            query: Truy vấn văn bản của người dùng.
            top_k: Số đoạn hàng đầu cần chọn; mặc định ``default_top_k`` (3).
        """
        effective_top_k = self._default_top_k if top_k is None else int(top_k)
        if effective_top_k <= 0:
            raise ValueError("top_k phải là số dương")

        collection = self._collection_name(tenant_id)

        # (1) Nhúng truy vấn cục bộ.
        query_vector = self._embedding_engine.embed(query)

        # (2) Truy xuất <= 20 ứng viên trong phạm vi Tenant (R10.2).
        #     Lỗi Qdrant (không truy cập được) -> lỗi OpenAI, không chèn đoạn nào (R10.5).
        try:
            candidates = self._vector_store.search(
                collection,
                query_vector,
                self._max_candidates,
                tenant_id,
            )
        except Exception as exc:
            logger.warning(
                "Truy xuất Qdrant thất bại (tenant=%s, collection=%s): %s",
                tenant_id,
                collection,
                exc,
            )
            status, payload = self._error_mapper.to_openai_error(
                message="Không thể truy xuất tài liệu từ Vector_DB.",
                error_type="api_error",
                http_status=503,
                code="vector_db_unavailable",
            )
            return RetrieveResult(
                success=False,
                collection=collection,
                error=payload,
                http_status=status,
            )

        candidate_count = len(candidates)
        if candidate_count == 0:
            # Không có ứng viên nào: truy xuất thành công nhưng không chèn đoạn nào.
            return RetrieveResult(
                success=True,
                collection=collection,
                candidate_count=0,
            )

        # (3) Re_Ranker chấm điểm lại cục bộ và chọn top-k (R10.3).
        selected = self._rerank_top_k(query, candidates, effective_top_k)

        # (4) Trả về các đoạn được chọn để chèn vào ngữ cảnh (R10.4).
        return RetrieveResult(
            success=True,
            chunks=selected,
            collection=collection,
            candidate_count=candidate_count,
        )

    # ------------------------------------------------------------------
    # Nội bộ
    # ------------------------------------------------------------------

    def _rerank_top_k(
        self, query: str, candidates: list[SearchHit], top_k: int
    ) -> list[RetrievedChunk]:
        """Chấm điểm lại ứng viên bằng Re_Ranker và chọn tối đa ``top_k`` đoạn tốt nhất.

        Các đoạn được sắp xếp giảm dần theo điểm Re_Ranker; chỉ giữ lại tối đa
        ``top_k`` đoạn điểm cao nhất (R10.3).
        """
        passages = [hit.text for hit in candidates]
        scores = self._reranker.score(query, passages)

        if len(scores) != len(candidates):
            raise ValueError(
                "Re_Ranker trả về số điểm không khớp số đoạn ứng viên "
                f"({len(scores)} != {len(candidates)})."
            )

        ranked = sorted(
            zip(candidates, scores),
            key=lambda pair: pair[1],
            reverse=True,
        )

        top = ranked[: max(0, top_k)]
        return [
            RetrievedChunk(
                text=hit.text,
                rerank_score=float(score),
                payload=dict(hit.payload),
            )
            for hit, score in top
        ]

    def _validate(self, document: Document) -> None:
        """Kiểm tra định dạng và kích thước tài liệu (R10.6).

        Nâng ``DocumentValidationError`` nếu không hợp lệ.
        """
        if not isinstance(document, Document):
            raise DocumentValidationError("Tài liệu không hợp lệ.")

        filename = document.filename or ""
        ext = os.path.splitext(filename)[1].lower()
        if ext not in SUPPORTED_EXTENSIONS:
            supported = ", ".join(sorted(SUPPORTED_EXTENSIONS))
            raise DocumentValidationError(
                f"Định dạng tài liệu không được hỗ trợ: '{ext or filename}'. "
                f"Chỉ hỗ trợ: {supported}."
            )

        size = document.resolved_size_bytes()
        if size < 0:
            raise DocumentValidationError("Kích thước tài liệu không hợp lệ.")
        if size > MAX_DOCUMENT_SIZE_BYTES:
            raise DocumentValidationError(
                f"Kích thước tài liệu ({size} byte) vượt giới hạn "
                f"{MAX_DOCUMENT_SIZE_BYTES} byte (50 MB)."
            )

    def _chunk_text(self, text: str) -> list[str]:
        """Chia văn bản thành các chunk theo token xấp xỉ (từ) với overlap.

        Ước lượng token: mỗi từ phân tách bằng khoảng trắng là một "token". Mỗi
        chunk chứa tối đa ``chunk_size`` token và chồng lấp ``chunk_overlap`` token
        với chunk kế tiếp (R10.1).
        """
        words = text.split()
        if not words:
            return []

        step = self._chunk_size - self._chunk_overlap
        chunks: list[str] = []
        i = 0
        n = len(words)
        while i < n:
            chunk_words = words[i : i + self._chunk_size]
            chunks.append(" ".join(chunk_words))
            if i + self._chunk_size >= n:
                break
            i += step
        return chunks

    def _embed_chunks(
        self, tenant_id: str, document: Document, chunks: list[str]
    ) -> list[VectorPoint]:
        """Nhúng toàn bộ chunk và dựng danh sách ``VectorPoint`` (R10.1, R10.7).

        Bất kỳ ngoại lệ nào từ ``Embedding_Engine`` sẽ lan lên để ``ingest`` hủy
        toàn bộ quá trình nạp mà không lưu vector nào (nguyên tử).
        """
        points: list[VectorPoint] = []
        for index, chunk in enumerate(chunks):
            vector = self._embedding_engine.embed(chunk)
            points.append(
                VectorPoint(
                    id=str(uuid.uuid4()),
                    vector=vector,
                    payload={
                        "tenant_id": tenant_id,
                        "filename": document.filename,
                        "chunk_index": index,
                        "text": chunk,
                    },
                )
            )
        return points

    def _collection_name(self, tenant_id: str) -> str:
        """Tên collection Qdrant cô lập theo Tenant (R10.1)."""
        return f"{self._collection_prefix}{tenant_id}"
