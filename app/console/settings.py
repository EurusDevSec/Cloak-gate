"""Settings_Service và Secret_Store (R8, R9).

Module này sẽ hiện thực quản lý Provider_Profile và Provider_Key: kiểm tra
trường bắt buộc, mã hóa key at rest, trả về dạng che `••••abcd`, và reload
Router sau khi lưu. Hiện là stub — logic được bổ sung ở các task sau.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import MutableMapping

from cryptography.fernet import Fernet

from app.console.models import (
    MaskedKeyView,
    ProviderKeyEntry,
    ProviderProfile,
    ProviderProfileView,
)

__all__ = [
    "MaskedKeyView",
    "ProviderKeyEntry",
    "ProviderProfile",
    "ProviderProfileView",
    "SecretStore",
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
