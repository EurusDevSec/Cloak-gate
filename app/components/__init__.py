"""Các thành phần (component) của pipeline Cloak Gate.

Mỗi thành phần trong pipeline (Auth_Middleware, Router, Request_Collapser,
Semantic_Cache, Prompt_Compressor, Context_Worker, RAG_Plugin, Error_Mapper, ...)
sẽ được triển khai trong package này ở các task tiếp theo.
"""

from app.components.alerting_service import (
    Alert,
    AlertDecision,
    AlertingService,
    ErrorWindow,
    HttpxWebhookSender,
    SendResult,
    WebhookSender,
)
from app.components.auth_middleware import (
    AuthMiddleware,
    AuthResult,
    AuthStatus,
    get_current_tenant,
    hash_token,
    reset_current_tenant,
    set_current_tenant,
    tenant_context,
)
from app.components.config_loader import ConfigError, ConfigLoader, SecretManager
from app.components.error_mapper import ErrorMapper
from app.components.schema_validator import SchemaValidationError, SchemaValidator
from app.components.rag_plugin import (
    Document,
    DocumentValidationError,
    IngestResult,
    QdrantVectorStore,
    RAGPlugin,
    VectorPoint,
    VectorStore,
)
from app.components.embedding_engine import EmbeddingEngine
from app.components.observability_service import ObservabilityService
from app.components.request_collapser import (
    CollapseTimeoutError,
    RequestCollapser,
)
from app.components.semantic_cache import (
    CacheResult,
    SemanticCache,
    cosine_similarity,
)

__all__ = [
    "Alert",
    "AlertDecision",
    "AlertingService",
    "AuthMiddleware",
    "AuthResult",
    "AuthStatus",
    "CacheResult",
    "ErrorWindow",
    "HttpxWebhookSender",
    "SendResult",
    "WebhookSender",
    "CollapseTimeoutError",
    "ConfigError",
    "ConfigLoader",
    "ErrorMapper",
    "ObservabilityService",
    "SchemaValidationError",
    "SchemaValidator",
    "Document",
    "DocumentValidationError",
    "EmbeddingEngine",
    "IngestResult",
    "ObservabilityService",
    "QdrantVectorStore",
    "RAGPlugin",
    "RequestCollapser",
    "SecretManager",
    "SemanticCache",
    "VectorPoint",
    "VectorStore",
    "cosine_similarity",
    "get_current_tenant",
    "hash_token",
    "reset_current_tenant",
    "set_current_tenant",
    "tenant_context",
]
