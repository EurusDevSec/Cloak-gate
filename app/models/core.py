"""Core data models for Cloak Gate.

Các dataclass lõi được định nghĩa bám sát phần "Data Models" của design.md.
Chúng biểu diễn các cấu trúc dữ liệu bất biến/nhẹ dùng xuyên suốt pipeline:
xác thực (R2), định tuyến rate-limit (R3), fallback (R4), cache ngữ nghĩa (R7),
quản trị ngữ cảnh (R9), cấu hình (R13) và định dạng lỗi OpenAI (R15).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

# ---------------------------------------------------------------------------
# Supporting configuration types
# ---------------------------------------------------------------------------


@dataclass
class RateLimitConfig:
    """Hạn mức số request cho một Virtual_Key trong một cửa sổ thời gian (R2.6)."""

    max_requests: int          # số request tối đa cho phép trong cửa sổ
    window_seconds: int        # độ dài cửa sổ thời gian tính bằng giây


@dataclass
class ProviderKeyConfig:
    """Cấu hình khai báo cho một Provider_Key (R13.1, R13.2).

    Giá trị bí mật (`api_key`) được nạp từ biến môi trường / tệp bí mật ở
    Config_Loader, KHÔNG nhúng trực tiếp trong mã nguồn. Trường ở đây giữ
    tham chiếu tên biến môi trường để tra cứu.
    """

    key_id: str
    provider: str
    api_key_env: str                       # tên biến môi trường chứa Provider_Key
    models: list[str] = field(default_factory=list)
    max_requests: int = 0                  # hạn mức request khởi tạo (>= 0)
    max_tokens: int = 0                    # hạn mức token khởi tạo (>= 0)
    registration_order: int = 0            # thứ tự đăng ký, dùng tie-break (R3.4)


@dataclass
class ProviderConfig:
    """Cấu hình một Provider và các Provider_Key của nó (R13.1)."""

    name: str
    base_url: str | None = None
    keys: list[ProviderKeyConfig] = field(default_factory=list)


# ---------------------------------------------------------------------------
# VirtualKey & Tenant (R2)
# ---------------------------------------------------------------------------


@dataclass
class VirtualKey:
    """Khóa xác thực do Cloak Gate cấp cho client (R2)."""

    token_hash: str            # lưu dạng hash, không lưu plaintext
    tenant_id: str
    status: Literal["active", "revoked", "disabled", "expired"]
    expires_at: datetime | None = None
    rate_limit: RateLimitConfig | None = None   # hạn mức request/cửa sổ thời gian


@dataclass
class Tenant:
    """Đơn vị cô lập dữ liệu, ánh xạ tới Virtual_Key (R2.5)."""

    tenant_id: str
    display_name: str


# ---------------------------------------------------------------------------
# ProviderKeyState (R3)
# ---------------------------------------------------------------------------


@dataclass
class ProviderKeyState:
    """Trạng thái hạn mức khả dụng ước lượng của một Provider_Key (R3)."""

    key_id: str
    provider: str
    registration_order: int          # dùng tie-break (R3.4)
    models: list[str]                # model ánh xạ tới key
    remaining_requests: int          # >= 0, khởi tạo = hạn mức cấu hình
    remaining_tokens: int            # >= 0, khởi tạo = hạn mức cấu hình
    cooldown_until: datetime | None = None  # None nếu không cooldown

    def is_available(self, model: str, now: datetime) -> bool:
        return (
            model in self.models
            and (self.cooldown_until is None or now >= self.cooldown_until)
            and self.remaining_requests > 0
        )

    def available_score(self) -> tuple[int, int]:
        # Tiêu chí chính: remaining_requests; phụ: remaining_tokens
        return (self.remaining_requests, self.remaining_tokens)


# ---------------------------------------------------------------------------
# FallbackEntry, ModelRoute & Config (R4, R13)
# ---------------------------------------------------------------------------


@dataclass
class FallbackEntry:
    """Một cặp (Provider, model) thay thế trong danh sách fallback (R4.1)."""

    provider: str
    model: str


@dataclass
class ModelRoute:
    """Ánh xạ một model yêu cầu tới danh sách fallback có thứ tự (R4.1)."""

    requested_model: str
    fallback_chain: list[FallbackEntry] = field(default_factory=list)  # <= 10 mục, có thứ tự


@dataclass
class Config:
    """Cấu hình hệ thống nạp từ Config_File (R13.1)."""

    providers: list[ProviderConfig] = field(default_factory=list)
    model_routes: dict[str, ModelRoute] = field(default_factory=dict)
    cache_threshold: float = 0.92          # [0.0, 1.0]
    cache_ttl_s: int = 3600                # > 0
    compression_min_ratio: float = 0.5     # ngưỡng an toàn nén
    context_token_threshold: int = 2000    # [500, 32000]
    context_k_recent: int = 6              # [1, 50]
    summary_timeout_s: int = 10            # [1, 60]
    max_fallback_retries: int = 3          # [1, 10]
    provider_cooldown_s: int = 60


# ---------------------------------------------------------------------------
# CacheEntry (R7)
# ---------------------------------------------------------------------------


@dataclass
class CacheEntry:
    """Một mục trong Semantic_Cache, phạm vi theo Tenant (R7)."""

    tenant_id: str
    embedding: list[float]
    prompt: str
    response: dict
    created_at: datetime
    ttl_s: int

    def is_expired(self, now: datetime) -> bool:
        return (now - self.created_at).total_seconds() >= self.ttl_s


# ---------------------------------------------------------------------------
# Message & ConversationContext (R9)
# ---------------------------------------------------------------------------


@dataclass
class Message:
    """Một tin nhắn trong lịch sử hội thoại (R9)."""

    role: Literal["system", "user", "assistant"]
    content: str
    token_count: int


@dataclass
class ConversationContext:
    """Ngữ cảnh hội thoại của một phiên, gồm tóm tắt và các tin nhắn (R9)."""

    session_id: str
    summary: str | None
    messages: list[Message] = field(default_factory=list)


# ---------------------------------------------------------------------------
# OpenAIError (R15)
# ---------------------------------------------------------------------------


@dataclass
class OpenAIError:
    """Đối tượng lỗi tương thích định dạng OpenAI (R15).

    Được bao bọc thành: ``{"error": {message, type, param, code}}``.
    """

    message: str
    type: str
    param: str | None = None
    code: str | None = None

    def to_dict(self) -> dict:
        """Trả về payload lỗi theo định dạng OpenAI (bao bọc trong khóa ``error``)."""
        return {
            "error": {
                "message": self.message,
                "type": self.type,
                "param": self.param,
                "code": self.code,
            }
        }
