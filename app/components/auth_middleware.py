"""Auth_Middleware và Tenant context (R2).

Thành phần này xác thực Virtual_Key gửi qua header ``Authorization: Bearer <token>``
và gắn Tenant tương ứng vào ngữ cảnh xử lý request. Nó chạy TRƯỚC mọi logic nghiệp
vụ trên các route ``/v1/*`` để không tiêu tốn tài nguyên cho request chưa xác thực.

Bám sát phần "Auth_Middleware (R2)" của design.md:

  - ``parse_bearer_token`` xử lý đúng các trường hợp biên: header thiếu/rỗng, sai
    scheme, chỉ có ``Bearer`` không token, token rỗng sau tiền tố.
  - ``authenticate`` phân loại kết quả thành ``AuthResult``:
      * INVALID_MISSING  -> thiếu header / rỗng / sai scheme / token rỗng   (401)
      * INVALID_UNKNOWN  -> token đúng định dạng nhưng không tồn tại        (401)
      * INVALID_INACTIVE -> revoked / disabled / expired (kể cả hết hạn)    (401)
      * OK(tenant, vkey) -> hợp lệ
  - ``check_rate_limit`` kiểm tra hạn mức số request của Virtual_Key trong một cửa
    sổ thời gian cấu hình; trả True nếu còn trong hạn mức, False nếu đạt/vượt (429).

Virtual_Key được lưu dưới dạng hash (``token_hash``), không lưu plaintext. Khi xác
thực, token nhận từ client được băm bằng cùng thuật toán rồi tra cứu trong kho khóa.
"""

from __future__ import annotations

import contextvars
import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Callable, Mapping

from app.models.core import RateLimitConfig, Tenant, VirtualKey

# ---------------------------------------------------------------------------
# Kết quả xác thực
# ---------------------------------------------------------------------------


class AuthStatus(str, Enum):
    """Phân loại kết quả xác thực (R2.1, R2.2, R2.3, R2.5)."""

    OK = "ok"
    INVALID_MISSING = "invalid_missing"      # thiếu header / rỗng / sai scheme / token rỗng
    INVALID_UNKNOWN = "invalid_unknown"      # token đúng định dạng nhưng không tồn tại
    INVALID_INACTIVE = "invalid_inactive"    # revoked / disabled / expired


@dataclass
class AuthResult:
    """Kết quả xác thực một request.

    Với ``status == OK`` thì ``tenant`` và ``virtual_key`` được điền; các trạng thái
    còn lại đều dẫn tới HTTP 401 và request KHÔNG được chuyển tiếp tới Provider.
    """

    status: AuthStatus
    tenant: Tenant | None = None
    virtual_key: VirtualKey | None = None

    @property
    def is_ok(self) -> bool:
        return self.status is AuthStatus.OK


# ---------------------------------------------------------------------------
# Tenant context (R2.5)
# ---------------------------------------------------------------------------

# ContextVar giữ Tenant hiện hành trong suốt quá trình xử lý một request. Dùng
# contextvars để an toàn với xử lý bất đồng bộ (async) của FastAPI: mỗi request
# chạy trong context riêng, không rò rỉ Tenant giữa các request.
_current_tenant: contextvars.ContextVar[Tenant | None] = contextvars.ContextVar(
    "cloak_gate_current_tenant", default=None
)


def set_current_tenant(tenant: Tenant | None) -> contextvars.Token:
    """Gắn Tenant vào ngữ cảnh hiện hành, trả về token để khôi phục sau."""
    return _current_tenant.set(tenant)


def get_current_tenant() -> Tenant | None:
    """Lấy Tenant của request hiện hành (None nếu chưa gắn)."""
    return _current_tenant.get()


def reset_current_tenant(token: contextvars.Token) -> None:
    """Khôi phục giá trị Tenant trước đó bằng token trả về từ ``set_current_tenant``."""
    _current_tenant.reset(token)


class _TenantScope:
    """Context manager gắn Tenant trong phạm vi ``with`` và tự khôi phục khi thoát."""

    __slots__ = ("_tenant", "_token")

    def __init__(self, tenant: Tenant | None) -> None:
        self._tenant = tenant
        self._token: contextvars.Token | None = None

    def __enter__(self) -> Tenant | None:
        self._token = set_current_tenant(self._tenant)
        return self._tenant

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._token is not None:
            reset_current_tenant(self._token)
            self._token = None


def tenant_context(tenant: Tenant | None) -> _TenantScope:
    """Trả về context manager để gắn Tenant trong phạm vi giới hạn.

    Ví dụ::

        with tenant_context(result.tenant):
            ...  # xử lý request; get_current_tenant() trả về đúng Tenant
    """
    return _TenantScope(tenant)


# ---------------------------------------------------------------------------
# Tiện ích nội bộ
# ---------------------------------------------------------------------------

_BEARER_PREFIX = "bearer"


def hash_token(token: str) -> str:
    """Băm plaintext Virtual_Key thành ``token_hash`` (SHA-256 hex).

    Dùng thuật toán xác định để token client cung cấp có thể so khớp với giá trị
    ``token_hash`` đã lưu mà không cần giữ plaintext.
    """
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _is_expired(expires_at: datetime | None, now: datetime) -> bool:
    """So sánh hạn dùng an toàn với cả datetime có/không có thông tin múi giờ."""
    if expires_at is None:
        return False
    # Chuẩn hóa để tránh lỗi so sánh giữa aware và naive datetime.
    if expires_at.tzinfo is None and now.tzinfo is not None:
        now = now.replace(tzinfo=None)
    elif expires_at.tzinfo is not None and now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now >= expires_at


# ---------------------------------------------------------------------------
# Auth_Middleware
# ---------------------------------------------------------------------------


class AuthMiddleware:
    """Xác thực Virtual_Key và gắn Tenant (R2).

    Tham số:
      - ``virtual_keys``: ánh xạ ``token_hash -> VirtualKey``. Đây là kho khóa được
        nạp từ cấu hình (Config_Loader ở task 2.x). Khóa của mapping là ``token_hash``
        chứ không phải plaintext.
      - ``tenants``: ánh xạ ``tenant_id -> Tenant`` để phân giải Tenant. Nếu không
        cung cấp hoặc thiếu tenant tương ứng, một Tenant tối thiểu sẽ được dựng từ
        ``tenant_id``.
      - ``hasher``: hàm băm token (mặc định SHA-256 hex) — có thể thay để kiểm thử.
    """

    def __init__(
        self,
        virtual_keys: Mapping[str, VirtualKey] | None = None,
        tenants: Mapping[str, Tenant] | None = None,
        *,
        hasher: Callable[[str], str] = hash_token,
    ) -> None:
        self._virtual_keys: dict[str, VirtualKey] = dict(virtual_keys or {})
        self._tenants: dict[str, Tenant] = dict(tenants or {})
        self._hasher = hasher
        # Bộ đếm cửa sổ cố định cho rate limit: token_hash -> (window_start, count).
        self._rate_windows: dict[str, tuple[datetime, int]] = {}

    # -- Quản lý kho khóa/tenant -------------------------------------------------

    def register_virtual_key(self, vkey: VirtualKey) -> None:
        """Thêm/cập nhật một Virtual_Key vào kho (khóa theo ``token_hash``)."""
        self._virtual_keys[vkey.token_hash] = vkey

    def register_tenant(self, tenant: Tenant) -> None:
        """Thêm/cập nhật một Tenant vào bảng phân giải."""
        self._tenants[tenant.tenant_id] = tenant

    # -- Parser Bearer token -----------------------------------------------------

    @staticmethod
    def parse_bearer_token(authorization_header: str | None) -> str | None:
        """Trích token từ header ``Authorization``.

        Trả về token (chuỗi không rỗng) nếu header tuân đúng scheme ``Bearer <token>``;
        trả về ``None`` cho mọi trường hợp biên không hợp lệ:
          - header là ``None`` (thiếu header)
          - header rỗng hoặc chỉ gồm khoảng trắng
          - không đúng scheme ``Bearer`` (thiếu tiền tố / sai scheme)
          - chỉ có ``Bearer`` mà không có token, hoặc token rỗng sau tiền tố

        Scheme được so khớp không phân biệt hoa/thường theo thông lệ HTTP.
        """
        if authorization_header is None:
            return None

        stripped = authorization_header.strip()
        if not stripped:
            return None

        # Tách scheme và phần còn lại theo khoảng trắng đầu tiên.
        parts = stripped.split(None, 1)
        if len(parts) != 2:
            # Chỉ có một token duy nhất (ví dụ "Bearer" hoặc chỉ có key trần) -> không hợp lệ.
            return None

        scheme, token = parts
        if scheme.lower() != _BEARER_PREFIX:
            return None

        token = token.strip()
        if not token:
            return None

        return token

    # -- Xác thực ----------------------------------------------------------------

    def authenticate(
        self,
        authorization_header: str | None,
        now: datetime | None = None,
    ) -> AuthResult:
        """Xác thực header ``Authorization`` và phân loại ``AuthResult`` (R2.1–2.3, 2.5).

        ``now`` dùng để kiểm tra hạn dùng (mặc định thời điểm hiện tại UTC).
        """
        if now is None:
            now = datetime.now(timezone.utc)

        token = self.parse_bearer_token(authorization_header)
        if token is None:
            # Thiếu header / rỗng / sai scheme / token rỗng (R2.1).
            return AuthResult(status=AuthStatus.INVALID_MISSING)

        token_hash = self._hasher(token)
        vkey = self._virtual_keys.get(token_hash)
        if vkey is None:
            # Token đúng định dạng nhưng không tồn tại trong cấu hình (R2.2).
            return AuthResult(status=AuthStatus.INVALID_UNKNOWN)

        # Trạng thái bất hoạt: revoked / disabled / expired, hoặc đã quá hạn dùng (R2.3).
        if vkey.status != "active" or _is_expired(vkey.expires_at, now):
            return AuthResult(status=AuthStatus.INVALID_INACTIVE, virtual_key=vkey)

        tenant = self._resolve_tenant(vkey.tenant_id)
        return AuthResult(status=AuthStatus.OK, tenant=tenant, virtual_key=vkey)

    def _resolve_tenant(self, tenant_id: str) -> Tenant:
        """Phân giải Tenant từ ``tenant_id``; dựng Tenant tối thiểu nếu chưa khai báo."""
        tenant = self._tenants.get(tenant_id)
        if tenant is None:
            tenant = Tenant(tenant_id=tenant_id, display_name=tenant_id)
        return tenant

    # -- Rate limit --------------------------------------------------------------

    def check_rate_limit(self, vkey: VirtualKey, now: datetime | None = None) -> bool:
        """Kiểm tra hạn mức số request của Virtual_Key trong cửa sổ hiện tại (R2.6).

        Dùng thuật toán cửa sổ cố định (fixed window): mỗi Virtual_Key có một cửa
        sổ dài ``window_seconds``; khi cửa sổ hết hạn, bộ đếm được đặt lại.

        Trả về:
          - ``True``  nếu request nằm trong hạn mức (đã được ghi nhận vào bộ đếm).
          - ``False`` nếu số request đã xử lý đạt/vượt hạn mức -> phải trả 429; khi
            đó request bị từ chối KHÔNG được tính vào bộ đếm.

        Nếu Virtual_Key không cấu hình hạn mức (``rate_limit is None``) hoặc hạn mức
        không hợp lệ (``max_requests <= 0`` hay ``window_seconds <= 0``), coi như
        không giới hạn và luôn trả ``True``.
        """
        if now is None:
            now = datetime.now(timezone.utc)

        limit: RateLimitConfig | None = vkey.rate_limit
        if limit is None or limit.max_requests <= 0 or limit.window_seconds <= 0:
            return True

        identity = vkey.token_hash
        window = self._rate_windows.get(identity)

        if window is None:
            # Cửa sổ đầu tiên cho Virtual_Key này.
            self._rate_windows[identity] = (now, 1)
            return True

        window_start, count = window
        elapsed = (now - window_start).total_seconds()

        if elapsed >= limit.window_seconds:
            # Cửa sổ cũ đã hết hạn -> mở cửa sổ mới, tính request này là đầu tiên.
            self._rate_windows[identity] = (now, 1)
            return True

        if count >= limit.max_requests:
            # Đạt/vượt hạn mức trong cửa sổ hiện tại -> từ chối, không tăng bộ đếm.
            return False

        # Còn trong hạn mức -> ghi nhận request và cho phép.
        self._rate_windows[identity] = (window_start, count + 1)
        return True
