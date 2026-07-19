"""Router nhận biết rate limit và fallback động (R3, R4).

Thành phần này là bước cuối của pipeline trước khi gọi Provider. Nó duy trì cho
từng Provider_Key một trạng thái hạn mức khả dụng ước lượng (``ProviderKeyState``)
gồm số request còn lại và số token còn lại, dùng để chọn key phù hợp và kích hoạt
fallback khi cần.

Task 13.1 (module này ở thời điểm hiện tại) triển khai phần **theo dõi trạng thái
rate limit** bám sát phần "Router (R3, R4)" của design.md:

  - ``on_response_headers`` — cập nhật ``remaining_requests`` / ``remaining_tokens``
    từ header ``x-ratelimit-remaining-requests`` / ``x-ratelimit-remaining-tokens``
    ngay khi nhận response (trong <= 1s) (R3.2).
  - ``on_request_sent`` — giảm ``remaining_requests`` đi 1, không cho phép nhỏ hơn 0
    (R3.3).
  - ``on_rate_limited`` — đưa Provider_Key vào cooldown và đặt ``remaining_requests``
    về 0 khi nhận lỗi 429 (R3.6, R3.7).

Trạng thái khởi tạo bằng đúng hạn mức cấu hình của Provider_Key khi Router chưa
nhận được bất kỳ header hạn mức nào (R3.1).

Phương thức ``select_key`` (task 13.2) chọn Provider_Key khả dụng, và
``execute_with_fallback`` (task 13.3) thực thi fallback động giữa các Provider
theo Requirement 4:

  - Thử tuần tự các mục fallback theo ĐÚNG thứ tự khai báo (R4.4).
  - Retry khi gặp 429 / 5xx / timeout(30s) / lỗi mạng (R4.2, R4.3).
  - Dừng ngay khi một mục trả về 2xx (R4.4).
  - Giới hạn tổng số lần thử theo ``max_fallback_retries`` trong [1..10], mặc
    định 3 (R4.6).
  - Cạn danh sách fallback mà không thành công -> HTTP 502 mô tả mọi provider đã
    thất bại (R4.5).
  - Không có fallback (chain rỗng/None) -> trả lỗi gốc từ Provider đầu tiên mà
    KHÔNG retry (R4.7).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Iterable, Mapping, Sequence

import httpx

from app.components.error_mapper import ErrorMapper
from app.models.core import (
    Config,
    FallbackEntry,
    ProviderConfig,
    ProviderKeyConfig,
    ProviderKeyState,
)


class NoKeysAvailableError(Exception):
    """Nâng lên khi không có Provider_Key nào khả dụng cho model yêu cầu."""
    pass


class AllProvidersFailedError(Exception):
    """Nâng lên khi mọi mục trong fallback chain đều thất bại."""
    def __init__(self, message: str, errors: list[str]) -> None:
        super().__init__(message)
        self.errors = errors


# Tên header hạn mức do Provider trả về (so khớp không phân biệt hoa/thường).
_HDR_REMAINING_REQUESTS = "x-ratelimit-remaining-requests"
_HDR_REMAINING_TOKENS = "x-ratelimit-remaining-tokens"

# Thời gian chờ tối đa cho mỗi lần gọi Provider trước khi coi là timeout (R4.3).
DEFAULT_ATTEMPT_TIMEOUT_S = 30.0

# Giới hạn số lần thử fallback mặc định và biên hợp lệ (R4.6).
DEFAULT_MAX_FALLBACK_RETRIES = 3
MIN_FALLBACK_RETRIES = 1
MAX_FALLBACK_RETRIES = 10


def _parse_non_negative_int(raw: object) -> int | None:
    """Phân tích giá trị header thành số nguyên không âm.

    Trả về số nguyên >= 0 nếu ``raw`` biểu diễn một số nguyên không âm hợp lệ;
    trả về ``None`` cho mọi giá trị không hợp lệ (None, rỗng, không phải số, âm).
    Các giá trị không hợp lệ sẽ bị bỏ qua để không làm hỏng trạng thái ước lượng.
    """
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        value = int(text)
    except (TypeError, ValueError):
        return None
    if value < 0:
        return None
    return value


class Router:
    """Định tuyến request tới Provider_Key theo trạng thái rate limit (R3, R4).

    Router giữ một registry ánh xạ ``key_id -> ProviderKeyState``. Trạng thái được
    khởi tạo bằng hạn mức cấu hình (R3.1) và được cập nhật động theo header hạn mức
    của Provider (R3.2), theo số request đã gửi (R3.3), và theo lỗi 429 (R3.6, R3.7).

    Tham số:
      - ``states``: danh sách hoặc mapping ``ProviderKeyState`` khởi tạo (tùy chọn).
      - ``default_cooldown_s``: thời lượng cooldown mặc định khi gặp 429 (giây).
    """

    def __init__(
        self,
        states: Iterable[ProviderKeyState] | Mapping[str, ProviderKeyState] | None = None,
        *,
        default_cooldown_s: int = 60,
    ) -> None:
        self._states: dict[str, ProviderKeyState] = {}
        self._default_cooldown_s = default_cooldown_s

        if states is not None:
            if isinstance(states, Mapping):
                iterable: Iterable[ProviderKeyState] = states.values()
            else:
                iterable = states
            for state in iterable:
                self.register_state(state)

    # -- Khởi tạo trạng thái -----------------------------------------------------

    @classmethod
    def from_config(cls, config: Config) -> "Router":
        """Dựng Router với trạng thái khởi tạo từ ``Config`` (R3.1).

        Mỗi ``ProviderKeyConfig`` trong cấu hình sinh ra một ``ProviderKeyState`` với
        ``remaining_requests`` = ``max_requests`` và ``remaining_tokens`` = ``max_tokens``
        cấu hình. Thời lượng cooldown mặc định lấy từ ``config.provider_cooldown_s``.
        """
        router = cls(default_cooldown_s=config.provider_cooldown_s)
        for provider in config.providers:
            for key_cfg in provider.keys:
                router.register_key_config(key_cfg, provider=provider)
        return router

    def register_key_config(
        self,
        key_cfg: ProviderKeyConfig,
        *,
        provider: ProviderConfig | None = None,
    ) -> ProviderKeyState:
        """Tạo và đăng ký trạng thái khởi tạo cho một Provider_Key từ cấu hình (R3.1).

        Trạng thái khởi tạo bằng đúng hạn mức cấu hình: ``remaining_requests`` bằng
        ``max_requests`` và ``remaining_tokens`` bằng ``max_tokens``. Đây là giá trị
        được dùng khi Router chưa nhận được bất kỳ header hạn mức nào cho key này.
        """
        provider_name = key_cfg.provider or (provider.name if provider else "")
        state = ProviderKeyState(
            key_id=key_cfg.key_id,
            provider=provider_name,
            registration_order=key_cfg.registration_order,
            models=list(key_cfg.models),
            remaining_requests=key_cfg.max_requests,
            remaining_tokens=key_cfg.max_tokens,
            cooldown_until=None,
        )
        self.register_state(state)
        return state

    def register_state(self, state: ProviderKeyState) -> None:
        """Thêm/cập nhật trạng thái của một Provider_Key vào registry (khóa theo key_id)."""
        self._states[state.key_id] = state

    def get_state(self, key_id: str) -> ProviderKeyState | None:
        """Lấy trạng thái hiện hành của một Provider_Key (None nếu chưa đăng ký)."""
        return self._states.get(key_id)

    @property
    def states(self) -> dict[str, ProviderKeyState]:
        """Registry trạng thái Provider_Key (khóa theo ``key_id``)."""
        return self._states

    # -- Cập nhật trạng thái rate limit (R3.2, R3.3, R3.6, R3.7) -----------------

    def on_response_headers(
        self,
        key_id: str,
        headers: Mapping[str, object] | None,
        now: datetime | None = None,
    ) -> None:
        """Cập nhật hạn mức khả dụng ước lượng từ header response (R3.2).

        Đọc ``x-ratelimit-remaining-requests`` và ``x-ratelimit-remaining-tokens``
        (so khớp tên header không phân biệt hoa/thường) và đặt lại trạng thái tương
        ứng bằng đúng giá trị số nguyên không âm đọc được. Cập nhật được áp dụng ngay
        (đồng bộ, trong <= 1s kể từ khi nhận response).

        Header không hợp lệ hoặc vắng mặt sẽ bị bỏ qua và không làm thay đổi trạng
        thái tương ứng. ``now`` được nhận để đồng nhất chữ ký với các hook khác và
        phục vụ mở rộng sau này.
        """
        state = self._states.get(key_id)
        if state is None or not headers:
            return

        # Chuẩn hóa khóa header về chữ thường để so khớp không phân biệt hoa/thường.
        normalized = {str(k).lower(): v for k, v in headers.items()}

        remaining_requests = _parse_non_negative_int(
            normalized.get(_HDR_REMAINING_REQUESTS)
        )
        if remaining_requests is not None:
            state.remaining_requests = remaining_requests

        remaining_tokens = _parse_non_negative_int(
            normalized.get(_HDR_REMAINING_TOKENS)
        )
        if remaining_tokens is not None:
            state.remaining_tokens = remaining_tokens

    def on_request_sent(self, key_id: str) -> None:
        """Giảm số request còn lại ước lượng đi 1 khi gửi request qua key (R3.3).

        Không cho phép ``remaining_requests`` nhỏ hơn 0. Dùng khi response chưa trả
        header hạn mức cập nhật để giữ ước lượng sát thực tế.
        """
        state = self._states.get(key_id)
        if state is None:
            return
        if state.remaining_requests > 0:
            state.remaining_requests -= 1

    def on_rate_limited(
        self,
        key_id: str,
        now: datetime | None = None,
        cooldown_s: int | None = None,
    ) -> None:
        """Đưa Provider_Key vào cooldown và đặt hạn mức về 0 khi nhận 429 (R3.6, R3.7).

        Đặt ``cooldown_until`` = ``now`` + ``cooldown_s`` (mặc định lấy từ cấu hình,
        thường 60 giây) và ``remaining_requests`` về 0. Trong khi còn cooldown, key
        bị loại khỏi tập ứng viên chọn lựa (thông qua ``ProviderKeyState.is_available``).
        """
        state = self._states.get(key_id)
        if state is None:
            return
        if now is None:
            now = datetime.now(timezone.utc)
        if cooldown_s is None:
            cooldown_s = self._default_cooldown_s

        state.cooldown_until = now + timedelta(seconds=cooldown_s)
        state.remaining_requests = 0

    # -- Chọn Provider_Key (R3.4, R3.5) -----------------------------------------

    def select_key(
        self,
        model: str,
        candidates: Iterable[ProviderKeyState] | None = None,
        now: datetime | None = None,
    ) -> ProviderKeyState | None:
        """Chọn Provider_Key khả dụng có hạn mức cao nhất cho ``model`` (R3.4, R3.5).

        Quy trình chọn:
          1. Lọc bỏ mọi key đang cooldown hoặc có ``remaining_requests == 0``, đồng
             thời chỉ giữ các key ánh xạ tới ``model`` được yêu cầu — dùng
             ``ProviderKeyState.is_available(model, now)`` (R3.4).
          2. Trong số ứng viên còn lại, chọn key có hạn mức khả dụng ước lượng cao
             nhất theo ``available_score()`` (tiêu chí chính ``remaining_requests``,
             phụ ``remaining_tokens``) (R3.4).
          3. Nếu nhiều key cùng điểm cao nhất, tie-break bằng ``registration_order``
             nhỏ nhất để bảo đảm lựa chọn xác định (R3.4).
          4. Nếu không còn ứng viên nào khả dụng, trả về ``None`` để kích hoạt quy
             trình fallback định nghĩa ở Requirement 4 (R3.5).

        Tham số:
          - ``model``: tên model được yêu cầu.
          - ``candidates``: tập ``ProviderKeyState`` để xét; nếu ``None`` dùng toàn
            bộ registry trạng thái của Router.
          - ``now``: mốc thời gian để đánh giá cooldown; mặc định thời điểm hiện tại
            (UTC).
        """
        if now is None:
            now = datetime.now(timezone.utc)

        if candidates is None:
            candidates = self._states.values()

        available = [
            state for state in candidates if state.is_available(model, now)
        ]
        if not available:
            # Không còn ứng viên khả dụng -> kích hoạt fallback (R3.5).
            return None

        # Điểm cao nhất trước, tie-break bằng registration_order nhỏ nhất (R3.4).
        return max(
            available,
            key=lambda state: (state.available_score(), -state.registration_order),
        )

    async def execute_with_fallback(
        self,
        requested_model: str,
        fallback_chain: list[FallbackEntry] | None,
        api_call_func: Callable[[ProviderKeyState, str], Awaitable[Any]],
        max_fallback_retries: int | None = None,
        now: datetime | None = None,
    ) -> Any:
        """Thực thi fallback động giữa các Provider (R4).

        Quy trình xử lý:
          1. Thử gọi API với model gốc (`requested_model`) bằng Provider_Key tốt
             nhất được chọn qua `select_key(requested_model)`.
          2. Nếu cuộc gọi thành công (HTTP 2xx) -> trả kết quả.
          3. Nếu cuộc gọi lỗi (429/5xx/timeout/network error) HOẶC không có key nào
             khả dụng cho model gốc, Router sẽ bắt đầu thử danh sách fallback.
          4. Thử tuần tự các mục trong `fallback_chain` theo đúng thứ tự khai báo.
          5. Với mỗi mục fallback, chọn Provider_Key khả dụng cho provider và model
             tương ứng, sau đó thực hiện gọi API.
          6. Dừng ngay khi một cuộc gọi thành công (HTTP 2xx).
          7. Giới hạn tổng số lần thử fallback theo `max_fallback_retries` cấu hình
             (1..10, mặc định 3).
          8. Nếu cạn danh sách fallback hoặc đạt giới hạn số lần thử fallback mà
             vẫn thất bại -> Nâng lỗi AllProvidersFailedError.
          9. Nếu không có cấu hình fallback (chain rỗng/None) -> Nâng lỗi gốc từ
             Provider đầu tiên mà không thử lại.
        """
        if now is None:
            now = datetime.now(timezone.utc)

        if max_fallback_retries is None:
            max_fallback_retries = DEFAULT_MAX_FALLBACK_RETRIES
        max_fallback_retries = max(
            MIN_FALLBACK_RETRIES, min(max_fallback_retries, MAX_FALLBACK_RETRIES)
        )

        primary_state = self.select_key(requested_model, now=now)
        primary_failed = False
        primary_exc = None

        if primary_state is not None:
            self.on_request_sent(primary_state.key_id)
            try:
                result = await asyncio.wait_for(
                    api_call_func(primary_state, requested_model),
                    timeout=DEFAULT_ATTEMPT_TIMEOUT_S,
                )
                return result
            except Exception as exc:
                primary_failed = True
                primary_exc = exc
                self._check_and_handle_429(primary_state.key_id, exc, now=now)
                if not self._is_retryable_exception(exc):
                    raise exc
        else:
            primary_failed = True
            primary_exc = NoKeysAvailableError(
                f"No available keys for model '{requested_model}'"
            )

        if not fallback_chain:
            raise primary_exc

        fallback_attempts = 0
        fallback_errors = []
        if primary_state:
            fallback_errors.append(
                f"Primary provider '{primary_state.provider}' (model '{requested_model}') failed: {primary_exc}"
            )
        else:
            fallback_errors.append(str(primary_exc))

        for entry in fallback_chain:
            if fallback_attempts >= max_fallback_retries:
                break

            candidates = [
                s for s in self._states.values() if s.provider == entry.provider
            ]
            state = self.select_key(entry.model, candidates=candidates, now=now)
            if state is None:
                continue

            fallback_attempts += 1
            self.on_request_sent(state.key_id)
            try:
                result = await asyncio.wait_for(
                    api_call_func(state, entry.model),
                    timeout=DEFAULT_ATTEMPT_TIMEOUT_S,
                )
                return result
            except Exception as exc:
                self._check_and_handle_429(state.key_id, exc, now=now)
                fallback_errors.append(
                    f"Fallback attempt {fallback_attempts} on '{state.provider}' (model '{entry.model}') failed: {exc}"
                )
                if not self._is_retryable_exception(exc):
                    raise exc

        raise AllProvidersFailedError(
            f"All fallback providers failed or max retries ({max_fallback_retries}) reached.",
            fallback_errors,
        )

    def _check_and_handle_429(
        self,
        key_id: str,
        exc: Exception,
        now: datetime | None = None,
    ) -> bool:
        """Kiểm tra nếu lỗi là 429 và đưa key vào cooldown (R3.6)."""
        status_code = None
        if hasattr(exc, "status_code") and isinstance(exc.status_code, int):
            status_code = exc.status_code
        elif hasattr(exc, "response") and exc.response is not None:
            response = exc.response
            if hasattr(response, "status_code") and isinstance(response.status_code, int):
                status_code = response.status_code

        if status_code == 429 or "RateLimitError" in type(exc).__name__:
            self.on_rate_limited(key_id, now=now)
            return True
        return False

    def _is_retryable_exception(self, exc: Exception) -> bool:
        """Kiểm tra xem ngoại lệ có thể retry/fallback hay không (R4.2, R4.3)."""
        if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
            return True

        exc_name = type(exc).__name__
        if "Timeout" in exc_name or "Connection" in exc_name or "APIConnectionError" in exc_name:
            return True

        status_code = None
        if hasattr(exc, "status_code") and isinstance(exc.status_code, int):
            status_code = exc.status_code
        elif hasattr(exc, "response") and exc.response is not None:
            response = exc.response
            if hasattr(response, "status_code") and isinstance(response.status_code, int):
                status_code = response.status_code

        if status_code is not None:
            return status_code == 429 or (500 <= status_code < 600)

        import httpx
        if isinstance(exc, httpx.RequestError):
            return True

        if isinstance(exc, (ConnectionError, OSError)):
            return True

        return False

