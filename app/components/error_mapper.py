"""Error_Mapper — chuẩn hóa mọi lỗi về định dạng lỗi OpenAI (R15).

Thành phần dùng chung, được gọi xuyên suốt pipeline để bao bọc mọi lỗi
(nội bộ, xác thực, schema, model không hỗ trợ, upstream Provider, ...) thành
đối tượng lỗi tương thích OpenAI:

    {"error": {"message", "type", "param", "code"}}

Bảo đảm cốt lõi:
- HTTP status luôn khớp với loại lỗi được mô tả (R15.1, R15.2).
- Đính kèm ``request_id`` để phục vụ truy vết (R15.6).
- KHÔNG BAO GIỜ để lộ Provider_Key, stack trace, hay thông tin cấu hình nội bộ
  trong nội dung phản hồi (R15.4, R15.5).
"""

from __future__ import annotations

from typing import Iterable

from app.models.core import OpenAIError

# Giá trị thay thế khi che (redact) thông tin nhạy cảm.
REDACTED = "[REDACTED]"

# Thông điệp an toàn cho lỗi nội bộ không xử lý tường minh (R15.4).
# Tuyệt đối không chứa chi tiết ngoại lệ / stack trace / cấu hình.
SAFE_INTERNAL_MESSAGE = "An internal server error occurred. Please try again later."


class ErrorMapper:
    """Ánh xạ và bao bọc lỗi về định dạng OpenAI, an toàn theo mặc định."""

    # Loại lỗi OpenAI chuẩn ứng với từng HTTP status (dùng khi caller không
    # cung cấp ``error_type`` hoặc để suy ra status khi thiếu). (R15.2)
    _TYPE_BY_STATUS: dict[int, str] = {
        400: "invalid_request_error",
        401: "authentication_error",
        403: "permission_error",
        404: "not_found_error",
        409: "invalid_request_error",
        422: "invalid_request_error",
        429: "rate_limit_error",
        500: "api_error",
        502: "api_error",
        503: "api_error",
        504: "api_error",
    }

    # HTTP status chuẩn ứng với từng loại lỗi OpenAI (dùng khi caller không
    # cung cấp ``http_status`` nhưng có ``error_type``). (R15.2)
    _STATUS_BY_TYPE: dict[str, int] = {
        "invalid_request_error": 400,
        "authentication_error": 401,
        "permission_error": 403,
        "not_found_error": 404,
        "rate_limit_error": 429,
        "api_error": 500,
    }

    # Trạng thái mặc định khi không suy luận được gì.
    _DEFAULT_STATUS = 500
    _DEFAULT_TYPE = "api_error"

    def to_openai_error(
        self,
        message: str,
        error_type: str | None = None,
        http_status: int | None = None,
        param: str | None = None,
        code: str | None = None,
        request_id: str = "",
        secrets: Iterable[str] | None = None,
    ) -> tuple[int, dict]:
        """Bao bọc một lỗi thành đối tượng lỗi OpenAI.

        Trả về ``(http_status, payload)`` với ``payload`` có dạng::

            {"error": {"message", "type", "param", "code"}, "request_id": ...}

        - ``http_status`` được đảm bảo khớp với ``error_type`` (R15.1, R15.2).
        - ``request_id`` được đính kèm để truy vết (R15.6). Nếu rỗng thì không thêm.
        - ``secrets`` là tập giá trị nhạy cảm (ví dụ Provider_Key) cần che khỏi
          ``message`` trước khi trả về (R15.4, R15.5).

        Quy tắc suy luận status/type:
        - Có cả status và type: giữ nguyên status do caller cung cấp (ví dụ để
          bảo toàn status upstream ở R15.5), nhưng chuẩn hóa type rỗng.
        - Chỉ có status: suy ra type chuẩn từ status.
        - Chỉ có type: suy ra status chuẩn từ type.
        - Không có cả hai: dùng mặc định 500 / api_error.
        """
        resolved_status, resolved_type = self._resolve_status_and_type(
            http_status, error_type
        )

        safe_message = self._redact(message, secrets)

        error = OpenAIError(
            message=safe_message,
            type=resolved_type,
            param=param,
            code=code,
        )
        payload = error.to_dict()
        if request_id:
            # Đính kèm request_id ở cấp cao nhất để phục vụ truy vết (R15.6).
            payload["request_id"] = request_id
        return resolved_status, payload

    def from_upstream_error(
        self,
        upstream_status: int,
        message: str,
        request_id: str = "",
        error_type: str | None = None,
        code: str | None = None,
        secrets: Iterable[str] | None = None,
    ) -> tuple[int, dict]:
        """Ánh xạ lỗi từ Provider phía trên (upstream) sang định dạng OpenAI (R15.5).

        GIỮ NGUYÊN ``upstream_status`` mà Provider trả về và che mọi Provider_Key
        trong ``message`` trước khi trả về cho client.
        """
        return self.to_openai_error(
            message=message,
            error_type=error_type,
            http_status=upstream_status,
            code=code,
            request_id=request_id,
            secrets=secrets,
        )

    def from_internal_error(
        self,
        request_id: str = "",
        code: str | None = None,
    ) -> tuple[int, dict]:
        """Tạo lỗi nội bộ HTTP 500 an toàn (R15.4).

        Luôn dùng thông điệp cố định, KHÔNG chứa chi tiết ngoại lệ, stack trace
        hay cấu hình nội bộ. Không nhận vào bất kỳ chuỗi lỗi thô nào để loại trừ
        khả năng rò rỉ thông tin nhạy cảm.
        """
        return self.to_openai_error(
            message=SAFE_INTERNAL_MESSAGE,
            error_type="api_error",
            http_status=500,
            code=code,
            request_id=request_id,
        )

    def from_model_not_found(
        self,
        model: str,
        request_id: str = "",
    ) -> tuple[int, dict]:
        """Tạo lỗi model không được hỗ trợ HTTP 404 (R15.3)."""
        return self.to_openai_error(
            message=f"The model '{model}' does not exist or is not supported.",
            error_type="not_found_error",
            http_status=404,
            param="model",
            code="model_not_found",
            request_id=request_id,
        )

    # ------------------------------------------------------------------
    # Nội bộ
    # ------------------------------------------------------------------

    def _resolve_status_and_type(
        self, http_status: int | None, error_type: str | None
    ) -> tuple[int, str]:
        """Suy luận cặp (status, type) nhất quán để status khớp loại lỗi (R15.2)."""
        norm_type = error_type.strip() if isinstance(error_type, str) else None
        norm_type = norm_type or None

        if http_status is not None:
            status = int(http_status)
            resolved_type = norm_type or self._TYPE_BY_STATUS.get(
                status, self._DEFAULT_TYPE
            )
            return status, resolved_type

        if norm_type is not None:
            status = self._STATUS_BY_TYPE.get(norm_type, self._DEFAULT_STATUS)
            return status, norm_type

        return self._DEFAULT_STATUS, self._DEFAULT_TYPE

    @staticmethod
    def _redact(message: str, secrets: Iterable[str] | None) -> str:
        """Che mọi giá trị bí mật (Provider_Key, ...) khỏi thông điệp (R15.4, R15.5).

        Không thay đổi thông điệp nếu không có bí mật hoặc bí mật không xuất hiện.
        Bí mật rỗng được bỏ qua để tránh chèn ``[REDACTED]`` vô nghĩa.
        """
        text = message if isinstance(message, str) else str(message)
        if not secrets:
            return text
        for secret in secrets:
            if secret:
                text = text.replace(secret, REDACTED)
        return text
