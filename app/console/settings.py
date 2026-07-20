"""Settings_Service và Secret_Store (R8, R9).

Module này sẽ hiện thực quản lý Provider_Profile và Provider_Key: kiểm tra
trường bắt buộc, mã hóa key at rest, trả về dạng che `••••abcd`, và reload
Router sau khi lưu. Hiện là stub — logic được bổ sung ở các task sau.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Callable, MutableMapping

from cryptography.fernet import Fernet

from app.console.models import (
    MaskedKeyView,
    ProviderKeyEntry,
    ProviderProfile,
    ProviderProfileView,
)
from app.models.core import ProviderKeyState

if TYPE_CHECKING:  # pragma: no cover - chỉ phục vụ type-checker, tránh phụ thuộc cứng
    from app.components.router import Router

__all__ = [
    "MaskedKeyView",
    "ProviderKeyEntry",
    "ProviderProfile",
    "ProviderProfileView",
    "SecretStore",
    "SaveResult",
    "SettingsService",
]

logger = logging.getLogger("cloak_gate.console.settings")

# Tên biến môi trường chứa khóa mã hóa Fernet (base64 urlsafe 32 byte).
# Khóa mã hóa KHÔNG được nhúng trong mã nguồn (R9.6 / cloak-gate R13.2).
SECRET_STORE_KEY_ENV = "CLOAK_SECRET_STORE_KEY"

# Biến môi trường trỏ tới tệp lưu khóa mã hóa (fallback khi không có env key).
SECRET_STORE_KEY_FILE_ENV = "CLOAK_SECRET_STORE_KEY_FILE"

# Đường dẫn mặc định để sinh/lưu tệp khóa nếu không cấu hình gì khác.
_DEFAULT_KEY_FILE = ".secret_store.key"

# Namespace mặc định cho key khi chưa bật cô lập theo tenant (R9.7).
_DEFAULT_NAMESPACE = "default"


# ---------------------------------------------------------------------------
# Secret_Store (R9)
# ---------------------------------------------------------------------------


class SecretStore:
    """Kho lưu Provider_Key đã mã hóa at rest (R9.1, R9.5, R9.6, R9.7).

    Nguyên tắc bảo mật:

    - **Mã hóa at rest (R9.1):** mọi giá trị Provider_Key được mã hóa bằng
      Fernet (AES-128-CBC + HMAC-SHA256 do ``cryptography`` cung cấp) TRƯỚC khi
      ghi vào storage backend. Giá trị lưu trong backend là ciphertext, không
      bao giờ là plaintext.
    - **Giải mã chỉ trong bộ nhớ server (R9.5):** :meth:`decrypt_in_memory`
      giải mã đúng thời điểm Cloak_Gate cần gọi Provider và trả plaintext cho
      lời gọi tại chỗ; giá trị đầy đủ không được truyền ra ngoài phía server.
    - **Khóa mã hóa KHÔNG nhúng trong mã nguồn (R9.6 / cloak-gate R13.2):**
      khóa Fernet được phân giải theo thứ tự ưu tiên:

        1. Tham số ``encryption_key`` truyền qua constructor (hữu ích cho test
           để round-trip encrypt→decrypt tất định).
        2. Biến môi trường ``CLOAK_SECRET_STORE_KEY``.
        3. Tệp khóa tại ``key_file`` (hoặc biến môi trường
           ``CLOAK_SECRET_STORE_KEY_FILE``, hoặc mặc định ``.secret_store.key``).
           Nếu tệp chưa tồn tại, một khóa mới được sinh và ghi (persist) để
           các lần khởi động sau tái sử dụng.

    - **Sẵn sàng cô lập theo tenant (R9.7):** giá trị được lưu dưới một
      *namespace key* dạng ``"{namespace}/{key_id}"``. Mặc định ``namespace``
      là ``"default"`` cho triển khai self-hosted một người dùng, nhưng cấu
      trúc khóa cho phép truyền ``namespace`` (ví dụ ``tenant_id``) về sau mà
      KHÔNG cần di trú dữ liệu bí mật đã lưu.

    Storage backend được tiêm qua constructor (mặc định là ``dict`` trong bộ
    nhớ). Chỉ cần một đối tượng dạng ``MutableMapping[str, bytes]`` nên có thể
    thay bằng backend tệp/Redis về sau mà không đổi giao diện lớp này.
    """

    def __init__(
        self,
        encryption_key: bytes | str | None = None,
        backend: MutableMapping[str, bytes] | None = None,
        *,
        key_file: str | os.PathLike[str] | None = None,
        env: "os._Environ[str] | dict[str, str] | None" = None,
    ) -> None:
        self._backend: MutableMapping[str, bytes] = backend if backend is not None else {}
        env_map: dict[str, str] = dict(os.environ if env is None else env)
        key_bytes = self._resolve_key(encryption_key, key_file, env_map)
        self._fernet = Fernet(key_bytes)

    # -- Khóa mã hóa -------------------------------------------------------

    @staticmethod
    def generate_key() -> bytes:
        """Sinh một khóa Fernet mới (base64 urlsafe 32 byte)."""
        return Fernet.generate_key()

    def _resolve_key(
        self,
        encryption_key: bytes | str | None,
        key_file: str | os.PathLike[str] | None,
        env: dict[str, str],
    ) -> bytes:
        """Phân giải khóa Fernet theo thứ tự: constructor > env > tệp khóa.

        Không bao giờ ghi log giá trị khóa; chỉ log nguồn khóa được dùng.
        """
        # 1. Khóa truyền tường minh (ưu tiên cao nhất, phục vụ test tất định).
        if encryption_key is not None:
            return encryption_key.encode() if isinstance(encryption_key, str) else encryption_key

        # 2. Biến môi trường.
        env_key = env.get(SECRET_STORE_KEY_ENV)
        if env_key:
            logger.info("SecretStore: dùng khóa mã hóa từ biến môi trường %s", SECRET_STORE_KEY_ENV)
            return env_key.encode()

        # 3. Tệp khóa (sinh + persist nếu chưa có).
        path = Path(key_file or env.get(SECRET_STORE_KEY_FILE_ENV) or _DEFAULT_KEY_FILE)
        if path.exists():
            logger.info("SecretStore: nạp khóa mã hóa từ tệp %s", path)
            return path.read_bytes().strip()

        new_key = self.generate_key()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(new_key)
        # Siết quyền tệp khóa khi hệ điều hành hỗ trợ (bỏ qua trên Windows).
        try:
            os.chmod(path, 0o600)
        except (OSError, NotImplementedError):  # pragma: no cover - phụ thuộc OS
            pass
        logger.info("SecretStore: đã sinh và lưu khóa mã hóa mới tại %s", path)
        return new_key

    # -- Namespace key -----------------------------------------------------

    @staticmethod
    def _storage_key(key_id: str, namespace: str) -> str:
        """Dựng khóa lưu trữ có namespace, sẵn sàng cô lập theo tenant (R9.7)."""
        return f"{namespace}/{key_id}"

    # -- API chính ---------------------------------------------------------

    def encrypt_and_put(self, key_id: str, plaintext: str, *, namespace: str = _DEFAULT_NAMESPACE) -> None:
        """Mã hóa ``plaintext`` rồi lưu at rest dưới ``key_id`` (R9.1).

        Giá trị ghi vào backend là ciphertext Fernet; plaintext không bao giờ
        chạm tới storage. ``namespace`` cho phép cô lập theo tenant về sau
        (R9.7) mà không đổi cấu trúc lưu.
        """
        token = self._fernet.encrypt(plaintext.encode("utf-8"))
        self._backend[self._storage_key(key_id, namespace)] = token

    def decrypt_in_memory(self, key_id: str, *, namespace: str = _DEFAULT_NAMESPACE) -> str:
        """Giải mã và trả về Provider_Key cho lời gọi Provider tại chỗ (R9.5).

        Giá trị plaintext chỉ tồn tại trong bộ nhớ server tại thời điểm gọi.
        Nâng ``KeyError`` nếu ``key_id`` (trong ``namespace``) chưa được lưu.
        """
        storage_key = self._storage_key(key_id, namespace)
        if storage_key not in self._backend:
            raise KeyError(f"Provider_Key '{key_id}' chưa được lưu trong Secret_Store")
        token = self._backend[storage_key]
        return self._fernet.decrypt(token).decode("utf-8")

    def has(self, key_id: str, *, namespace: str = _DEFAULT_NAMESPACE) -> bool:
        """True nếu đã lưu bí mật cho ``key_id`` trong ``namespace``."""
        return self._storage_key(key_id, namespace) in self._backend

    def __repr__(self) -> str:  # pragma: no cover - chỉ che giấu đầu ra
        # Không bao giờ lộ khóa mã hóa hay giá trị bí mật.
        return f"SecretStore(stored_keys={len(self._backend)})"

    __str__ = __repr__


# ---------------------------------------------------------------------------
# Settings_Service (R8, R9)
# ---------------------------------------------------------------------------

# Ký tự che (bullet) dùng thống nhất với quy ước `••••abcd` của Console.
_MASK_PREFIX = "\u2022\u2022\u2022\u2022"  # "••••"

# Các trường bắt buộc của một ProviderProfile (R8.5).
# base_url là bắt buộc PHẢI có mặt nhưng KHÔNG được validate định dạng (R8.6).
_REQUIRED_PROFILE_FIELDS = ("profile_id", "provider_type", "base_url")


def _mask_key_value(plaintext: str | None) -> str:
    """Trả về dạng che `••••abcd` để lộ tối đa 4 ký tự cuối (R9.2).

    Không bao giờ trả về giá trị đầy đủ. Nếu không có plaintext (ví dụ chưa lưu
    được bí mật), chỉ trả về phần bullet.
    """
    if not plaintext:
        return _MASK_PREFIX
    return f"{_MASK_PREFIX}{plaintext[-4:]}"


@dataclass
class SaveResult:
    """Kết quả của một lần lưu Provider_Profile (R8.5).

    - ``ok``: True nếu lưu thành công.
    - ``profile_id``: id profile đã lưu (None khi bị từ chối vì thiếu id).
    - ``error``: thông điệp lỗi tổng quát khi bị từ chối.
    - ``missing_fields``: danh sách tên trường bắt buộc bị thiếu (R8.5).
    """

    ok: bool
    profile_id: str | None = None
    error: str | None = None
    missing_fields: list[str] = field(default_factory=list)


class SettingsService:
    """Quản lý Provider_Profile và Provider_Key nhập qua Console (R8, R9).

    Service ghép nối lỏng lẻo (loose coupling) với phần còn lại của hệ thống qua
    tiêm phụ thuộc ở constructor:

    - ``secret_store``: :class:`SecretStore` để mã hóa at rest các giá trị key
      (R9.1) và giải mã trong bộ nhớ khi cần suy ra phần che (R9.2).
    - ``router``: (tùy chọn) đối tượng ``Router`` để reload trạng thái key mới
      mà không cần khởi động lại (R8.7). Chỉ dùng khi ``reload_callback`` không
      được cung cấp.
    - ``reload_callback``: (tùy chọn) callable nhận ``ProviderProfile`` để reload
      Router theo cách tùy biến; nếu có, nó thay thế cơ chế reload mặc định.
    - ``profile_store``: (tùy chọn) mapping lưu cấu hình profile (kho cấu hình
      của Cloak_Gate); mặc định là ``dict`` trong bộ nhớ.

    Ghi chú về giá trị key (plaintext):

        Dataclass :class:`ProviderProfile` KHÔNG mang giá trị bí mật; mỗi
        :class:`ProviderKeyEntry` chỉ có ``key_id``/``quota``/``fallback_order``.
        Do đó :meth:`save_profile` nhận thêm tham số ``key_values`` ánh xạ
        ``key_id -> plaintext`` để mã hóa qua Secret_Store. Với MVP, service cho
        phép lưu metadata profile và chỉ mã hóa những key_value được cung cấp;
        key không có giá trị đi kèm vẫn được lưu ở phần cấu hình nhưng không có
        bí mật trong Secret_Store.
    """

    def __init__(
        self,
        secret_store: SecretStore,
        router: "Router | None" = None,
        *,
        reload_callback: Callable[[ProviderProfile], None] | None = None,
        profile_store: MutableMapping[str, ProviderProfile] | None = None,
    ) -> None:
        self._secret_store = secret_store
        self._router = router
        self._reload_callback = reload_callback
        self._profiles: MutableMapping[str, ProviderProfile] = (
            profile_store if profile_store is not None else {}
        )

    # -- Lưu profile -------------------------------------------------------

    def save_profile(
        self,
        profile: ProviderProfile,
        key_values: dict[str, str] | None = None,
    ) -> SaveResult:
        """Lưu một Provider_Profile (R8.1, R8.3, R8.4, R8.5, R8.6, R8.7).

        Quy trình:

        1. **Kiểm tra trường bắt buộc TRƯỚC (R8.5):** nếu thiếu ``profile_id``,
           ``provider_type`` hoặc ``base_url`` (rỗng/khoảng trắng), TỪ CHỐI ngay
           và KHÔNG ghi bất kỳ giá trị Provider_Key nào vào Secret_Store. Trả về
           :class:`SaveResult` với ``ok=False`` nêu rõ (các) trường bị thiếu.
        2. **Không validate định dạng ``base_url`` (R8.6):** miễn là ``base_url``
           có mặt, profile vẫn được lưu kể cả khi URL sai định dạng.
        3. **Ghi cấu hình + key mã hóa (R8.4, R9.1):** lưu profile vào kho cấu
           hình và mã hóa mỗi giá trị trong ``key_values`` qua
           ``SecretStore.encrypt_and_put``.
        4. **Reload Router (R8.7):** làm cho Router dùng được key mới mà không
           cần khởi động lại.
        """
        missing = self._missing_required_fields(profile)
        if missing:
            # R8.5: từ chối và KHÔNG ghi bất kỳ key nào.
            return SaveResult(
                ok=False,
                profile_id=(profile.profile_id or None),
                error=(
                    "Provider_Profile thiếu trường bắt buộc: "
                    + ", ".join(missing)
                ),
                missing_fields=missing,
            )

        # base_url có thể sai định dạng nhưng vẫn được lưu (R8.6) — không validate.

        # Ghi cấu hình vào kho cấu hình của Cloak_Gate (R8.4).
        self._profiles[profile.profile_id] = profile

        # Mã hóa at rest các giá trị key được cung cấp (R9.1). Không log plaintext.
        if key_values:
            declared_ids = {entry.key_id for entry in profile.keys}
            for key_id, plaintext in key_values.items():
                if key_id not in declared_ids:
                    # Bỏ qua key_value không khai báo trong profile để tránh
                    # lưu bí mật mồ côi; chỉ log key_id (không log giá trị).
                    logger.warning(
                        "save_profile: bỏ qua key_value cho key_id '%s' không khai "
                        "báo trong profile '%s'",
                        key_id,
                        profile.profile_id,
                    )
                    continue
                self._secret_store.encrypt_and_put(key_id, plaintext)

        # Reload Router để dùng key mới ngay, không cần restart (R8.7).
        self._reload_router(profile)

        logger.info(
            "save_profile: đã lưu Provider_Profile '%s' (provider_type=%s, %d key)",
            profile.profile_id,
            profile.provider_type,
            len(profile.keys),
        )
        return SaveResult(ok=True, profile_id=profile.profile_id)

    def _missing_required_fields(self, profile: ProviderProfile) -> list[str]:
        """Trả về danh sách trường bắt buộc bị thiếu/rỗng (R8.5)."""
        missing: list[str] = []
        for name in _REQUIRED_PROFILE_FIELDS:
            value = getattr(profile, name, None)
            if value is None or (isinstance(value, str) and not value.strip()):
                missing.append(name)
        # keys phải là một danh sách hiện diện (cho phép rỗng cho MVP).
        if profile.keys is None:
            missing.append("keys")
        return missing

    def _reload_router(self, profile: ProviderProfile) -> None:
        """Reload Router để sử dụng các Provider_Key mới (R8.7).

        Ưu tiên ``reload_callback`` nếu được tiêm; ngược lại tự dựng
        ``ProviderKeyState`` từ các entry của profile và ``register_state`` lên
        Router đã tiêm. Lỗi reload được nuốt (log cảnh báo) để không làm hỏng
        dữ liệu đã lưu — profile đã persist thành công.
        """
        try:
            if self._reload_callback is not None:
                self._reload_callback(profile)
                return
            if self._router is None:
                return
            for entry in profile.keys:
                state = ProviderKeyState(
                    key_id=entry.key_id,
                    provider=profile.provider_type,
                    registration_order=entry.fallback_order,
                    models=[],
                    remaining_requests=entry.quota,
                    remaining_tokens=entry.quota,
                    cooldown_until=None,
                )
                self._router.register_state(state)
        except Exception:  # pragma: no cover - reload là best-effort (R8.7)
            logger.warning(
                "save_profile: reload Router cho profile '%s' thất bại; "
                "cấu hình đã được lưu, sẽ áp dụng ở lần khởi tạo Router kế tiếp",
                profile.profile_id,
            )

    # -- Đọc profile (dạng che) -------------------------------------------

    def get_profile_masked(self, profile_id: str) -> ProviderProfileView:
        """Trả về Provider_Profile với mọi key đã che (R9.2, R9.4).

        Mỗi key được che dạng ``••••abcd`` (tối đa 4 ký tự cuối). Giá trị key
        đầy đủ KHÔNG BAO GIỜ được đưa vào view trả về client. Phần che được suy
        ra bằng cách giải mã trong bộ nhớ server (R9.5) rồi chỉ giữ 4 ký tự
        cuối; nếu chưa lưu bí mật cho key, view hiển thị phần bullet.

        Nâng ``KeyError`` nếu ``profile_id`` chưa tồn tại.
        """
        profile = self._profiles.get(profile_id)
        if profile is None:
            raise KeyError(f"Provider_Profile '{profile_id}' không tồn tại")

        masked_keys: list[MaskedKeyView] = []
        for entry in profile.keys:
            plaintext: str | None = None
            try:
                # Giải mã chỉ trong bộ nhớ server để suy ra 4 ký tự cuối (R9.5).
                plaintext = self._secret_store.decrypt_in_memory(entry.key_id)
            except KeyError:
                plaintext = None
            masked_keys.append(
                MaskedKeyView(
                    key_id=entry.key_id,
                    masked_value=_mask_key_value(plaintext),
                )
            )
            # KHÔNG log plaintext (R9.4).

        return ProviderProfileView(
            profile_id=profile.profile_id,
            provider_type=profile.provider_type,
            base_url=profile.base_url,
            keys=masked_keys,
        )
