"""Core data models cho Cloak Gate.

Tái xuất (re-export) toàn bộ dataclass lõi để import gọn:

    from app.models import VirtualKey, Tenant, Config
"""

from app.models.core import (
    CacheEntry,
    Config,
    ConversationContext,
    FallbackEntry,
    Message,
    ModelRoute,
    OpenAIError,
    ProviderConfig,
    ProviderKeyConfig,
    ProviderKeyState,
    RateLimitConfig,
    Tenant,
    VirtualKey,
)

__all__ = [
    "CacheEntry",
    "Config",
    "ConversationContext",
    "FallbackEntry",
    "Message",
    "ModelRoute",
    "OpenAIError",
    "ProviderConfig",
    "ProviderKeyConfig",
    "ProviderKeyState",
    "RateLimitConfig",
    "Tenant",
    "VirtualKey",
]
