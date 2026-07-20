"""Mode_Resolver cho Cloak Gate Console (R4).

Baseline_Mode được kích hoạt theo TỪNG request qua header ``X-Cloak-Mode: baseline``
hoặc cờ ``cloak_baseline: true`` trong body. ``ModeResolver.resolve`` phân giải cặp
(headers, body) thành chế độ (``baseline``|``optimized``) và một ``RequestOverrides``
phạm vi-request tương ứng:

- ``baseline``  -> ``RequestOverrides.baseline()`` (tắt cả năm tối ưu).
- ``optimized`` -> ``RequestOverrides()`` (mọi cờ False, dùng Config hiện hành).

``RequestOverrides`` được định nghĩa sẵn trong ``app.console.models`` và được tái sử
dụng ở đây (không định nghĩa lại).
"""

from __future__ import annotations

from typing import Literal, Mapping

from app.console.models import RequestOverrides

# Tên header (so khớp không phân biệt hoa/thường theo chuẩn HTTP) và giá trị kích
# hoạt Baseline_Mode.
_MODE_HEADER = "x-cloak-mode"
_BASELINE_VALUE = "baseline"
# Cờ trong body request bật Baseline_Mode.
_BASELINE_BODY_FLAG = "cloak_baseline"


class ModeResolver:
    """Phân giải chế độ xử lý (baseline/optimized) cho một request (R4.5)."""

    def resolve(
        self, headers: Mapping[str, str], body: dict
    ) -> tuple[Literal["baseline", "optimized"], RequestOverrides]:
        """Trả về ``(mode, overrides)`` cho request.

        Baseline khi header ``X-Cloak-Mode == "baseline"`` (tên header so khớp
        không phân biệt hoa/thường theo chuẩn HTTP; giá trị so khớp sau khi
        ``strip`` + ``lower``) HOẶC khi ``body["cloak_baseline"] is True``.
        Ngược lại trả về ``optimized`` với ``RequestOverrides`` rỗng.

        Args:
            headers: Ánh xạ header của request (tên header case-insensitive).
            body: Body request đã giải mã dạng dict.

        Returns:
            Cặp ``(mode, overrides)``: mode là ``"baseline"`` hoặc
            ``"optimized"``; overrides là ``RequestOverrides.baseline()`` cho
            baseline hoặc ``RequestOverrides()`` cho optimized.
        """
        if self._is_baseline(headers, body):
            return "baseline", RequestOverrides.baseline()
        return "optimized", RequestOverrides()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _is_baseline(self, headers: Mapping[str, str], body: dict) -> bool:
        """True nếu request chỉ định Baseline_Mode qua header hoặc body flag."""
        return self._header_requests_baseline(headers) or self._body_requests_baseline(body)

    @staticmethod
    def _header_requests_baseline(headers: Mapping[str, str]) -> bool:
        """Kiểm header ``X-Cloak-Mode`` (case-insensitive) có bằng ``baseline``."""
        if not headers:
            return False
        for name, value in headers.items():
            if name is None or value is None:
                continue
            if name.lower() == _MODE_HEADER and value.strip().lower() == _BASELINE_VALUE:
                return True
        return False

    @staticmethod
    def _body_requests_baseline(body: dict) -> bool:
        """Kiểm cờ ``cloak_baseline`` trong body có đúng bằng ``True``."""
        if not isinstance(body, dict):
            return False
        return body.get(_BASELINE_BODY_FLAG) is True
