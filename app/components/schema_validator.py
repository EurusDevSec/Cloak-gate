"""Schema_Validator — kiểm tra schema request theo đặc tả OpenAI (R1).

Thành phần này chạy sau Auth_Middleware và trước khi request đi vào pipeline
nghiệp vụ. Nó bảo đảm:

- Body phân tích được thành JSON hợp lệ; nếu không -> HTTP 400 (R1.6). Việc phân
  tích JSON được xử lý ở tầng gateway (đọc body thô), còn module này kiểm tra
  cấu trúc của đối tượng đã phân tích.
- Body là JSON hợp lệ nhưng thiếu trường bắt buộc hoặc sai kiểu dữ liệu theo đặc
  tả OpenAI -> HTTP 400 và KHÔNG chuyển tiếp tới Provider (R1.7).

Module cố ý không phụ thuộc FastAPI/pydantic để có thể kiểm thử độc lập và tái sử
dụng. Nó chỉ nâng ``SchemaValidationError`` với thông điệp và ``param`` mô tả
trường vi phạm; tầng gateway sẽ ánh xạ lỗi này thành đối tượng lỗi OpenAI qua
Error_Mapper.
"""

from __future__ import annotations

from typing import Any

# Các vai trò message hợp lệ theo đặc tả OpenAI Chat Completions.
_VALID_ROLES: frozenset[str] = frozenset(
    {"system", "user", "assistant", "tool", "function", "developer"}
)


class SchemaValidationError(Exception):
    """Lỗi vi phạm schema OpenAI (R1.6, R1.7).

    Mang theo ``param`` để đính kèm vào đối tượng lỗi OpenAI (tên trường vi phạm),
    và ``code`` tùy chọn để phân loại chi tiết.
    """

    def __init__(self, message: str, param: str | None = None, code: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.param = param
        self.code = code


def _is_number(value: Any) -> bool:
    """True nếu là số thực/nguyên nhưng KHÔNG phải boolean (bool là con của int)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_int(value: Any) -> bool:
    """True nếu là số nguyên nhưng KHÔNG phải boolean."""
    return isinstance(value, int) and not isinstance(value, bool)


class SchemaValidator:
    """Kiểm chứng cấu trúc request OpenAI cho các endpoint của API_Gateway (R1)."""

    def validate_chat_completion(self, body: Any) -> None:
        """Kiểm tra body của ``POST /v1/chat/completions`` (R1.1, R1.7).

        Nâng ``SchemaValidationError`` nếu body không phải đối tượng JSON, thiếu
        trường bắt buộc (``model``, ``messages``) hoặc có trường sai kiểu dữ liệu.
        """
        if not isinstance(body, dict):
            raise SchemaValidationError(
                "Request body must be a JSON object.", param=None
            )

        # -- model (bắt buộc, chuỗi không rỗng) --------------------------------
        self._validate_model_field(body)

        # -- messages (bắt buộc, danh sách không rỗng) -------------------------
        if "messages" not in body or body["messages"] is None:
            raise SchemaValidationError(
                "Missing required parameter: 'messages'.",
                param="messages",
                code="missing_required_parameter",
            )
        messages = body["messages"]
        if not isinstance(messages, list):
            raise SchemaValidationError(
                "Invalid type for 'messages': expected an array of message objects.",
                param="messages",
            )
        if len(messages) == 0:
            raise SchemaValidationError(
                "Invalid value for 'messages': must contain at least one message.",
                param="messages",
            )
        for idx, message in enumerate(messages):
            self._validate_message(message, idx)

        # -- Trường tùy chọn: kiểm kiểu khi có mặt -----------------------------
        if "stream" in body and body["stream"] is not None and not isinstance(body["stream"], bool):
            raise SchemaValidationError(
                "Invalid type for 'stream': expected a boolean.", param="stream"
            )
        if "temperature" in body and body["temperature"] is not None and not _is_number(body["temperature"]):
            raise SchemaValidationError(
                "Invalid type for 'temperature': expected a number.", param="temperature"
            )
        if "top_p" in body and body["top_p"] is not None and not _is_number(body["top_p"]):
            raise SchemaValidationError(
                "Invalid type for 'top_p': expected a number.", param="top_p"
            )
        if "n" in body and body["n"] is not None:
            if not _is_int(body["n"]):
                raise SchemaValidationError(
                    "Invalid type for 'n': expected an integer.", param="n"
                )
            if body["n"] < 1:
                raise SchemaValidationError(
                    "Invalid value for 'n': must be greater than or equal to 1.", param="n"
                )
        if "max_tokens" in body and body["max_tokens"] is not None:
            if not _is_int(body["max_tokens"]):
                raise SchemaValidationError(
                    "Invalid type for 'max_tokens': expected an integer.", param="max_tokens"
                )

    def validate_embeddings(self, body: Any) -> None:
        """Kiểm tra body của ``POST /v1/embeddings`` (R1.2, R1.7).

        Yêu cầu ``model`` (chuỗi) và ``input`` (chuỗi không rỗng, hoặc danh sách
        không rỗng gồm chuỗi/số nguyên/mảng số nguyên) theo đặc tả OpenAI.
        """
        if not isinstance(body, dict):
            raise SchemaValidationError(
                "Request body must be a JSON object.", param=None
            )

        self._validate_model_field(body)

        if "input" not in body or body["input"] is None:
            raise SchemaValidationError(
                "Missing required parameter: 'input'.",
                param="input",
                code="missing_required_parameter",
            )
        value = body["input"]
        if isinstance(value, str):
            if value == "":
                raise SchemaValidationError(
                    "Invalid value for 'input': must not be empty.", param="input"
                )
            return
        if isinstance(value, list):
            if len(value) == 0:
                raise SchemaValidationError(
                    "Invalid value for 'input': must not be an empty array.", param="input"
                )
            for idx, item in enumerate(value):
                ok = (
                    isinstance(item, str)
                    or _is_int(item)
                    or (isinstance(item, list) and all(_is_int(sub) for sub in item))
                )
                if not ok:
                    raise SchemaValidationError(
                        "Invalid type for 'input': expected string, array of strings, "
                        "or array of integers.",
                        param=f"input[{idx}]",
                    )
            return
        raise SchemaValidationError(
            "Invalid type for 'input': expected a string or an array.", param="input"
        )

    # ------------------------------------------------------------------
    # Nội bộ
    # ------------------------------------------------------------------

    @staticmethod
    def _validate_model_field(body: dict) -> None:
        if "model" not in body or body["model"] is None:
            raise SchemaValidationError(
                "Missing required parameter: 'model'.",
                param="model",
                code="missing_required_parameter",
            )
        model = body["model"]
        if not isinstance(model, str) or model.strip() == "":
            raise SchemaValidationError(
                "Invalid type for 'model': expected a non-empty string.", param="model"
            )

    @staticmethod
    def _validate_message(message: Any, idx: int) -> None:
        if not isinstance(message, dict):
            raise SchemaValidationError(
                f"Invalid type for 'messages[{idx}]': expected a message object.",
                param=f"messages[{idx}]",
            )
        if "role" not in message or message["role"] is None:
            raise SchemaValidationError(
                f"Missing required parameter: 'messages[{idx}].role'.",
                param=f"messages[{idx}].role",
                code="missing_required_parameter",
            )
        role = message["role"]
        if not isinstance(role, str) or role not in _VALID_ROLES:
            raise SchemaValidationError(
                f"Invalid value for 'messages[{idx}].role': expected one of "
                f"{sorted(_VALID_ROLES)}.",
                param=f"messages[{idx}].role",
            )
        # content bắt buộc có mặt; cho phép chuỗi hoặc mảng (đa phương thức).
        if "content" not in message:
            raise SchemaValidationError(
                f"Missing required parameter: 'messages[{idx}].content'.",
                param=f"messages[{idx}].content",
                code="missing_required_parameter",
            )
        content = message["content"]
        if content is not None and not isinstance(content, (str, list)):
            raise SchemaValidationError(
                f"Invalid type for 'messages[{idx}].content': expected a string or an array.",
                param=f"messages[{idx}].content",
            )
