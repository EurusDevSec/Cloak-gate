"""Config_Loader và Secret_Manager cho Cloak Gate (R13).

Thành phần này nạp Config_File (YAML hoặc JSON), dựng đối tượng ``Config`` lõi
(danh sách Provider/Provider_Key, ánh xạ model, ngưỡng cache/nén/context) và
phân giải giá trị Provider_Key từ biến môi trường / tệp bí mật thông qua
``SecretManager``.

Nguyên tắc an toàn (R13.2, R13.3, R13.4):
- Provider_Key KHÔNG bao giờ được nhúng trong Config_File hay mã nguồn: chỉ khai
  báo tên biến môi trường (``api_key_env``); giá trị bí mật lấy từ ``env``.
- Khởi động fail-fast: thiếu trường bắt buộc / sai định dạng / thiếu key làm dừng
  quá trình nạp bằng ``ConfigError``.
- Thông điệp lỗi và log CHỈ nêu tên trường / tên biến môi trường, TUYỆT ĐỐI
  không in ra giá trị bí mật.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Mapping

from app.models.core import (
    Config,
    FallbackEntry,
    ModelRoute,
    ProviderConfig,
    ProviderKeyConfig,
)

logger = logging.getLogger("cloak_gate.config")

# Số mục fallback tối đa cho mỗi model (R4.1).
_MAX_FALLBACK_ENTRIES = 10


class ConfigError(Exception):
    """Lỗi cấu hình gây fail-fast khi khởi động (R13.3, R13.4).

    Thông điệp lỗi chỉ chứa tên trường / tên biến môi trường, không chứa giá trị
    bí mật.
    """


class SecretManager:
    """Quản lý giá trị bí mật Provider_Key được phân giải từ env / tệp bí mật.

    ``SecretManager`` giữ ánh xạ ``key_id -> giá trị Provider_Key`` sau khi phân
    giải. Nó không bao giờ ghi log hay hiển thị giá trị bí mật (``repr`` được
    che giấu để tránh rò rỉ ngẫu nhiên qua log/stack trace) (R2.4, R13.4).
    """

    def __init__(self) -> None:
        self._secrets: dict[str, str] = {}
        # Ánh xạ phụ: tên biến môi trường -> key_id (phục vụ tra cứu/che giấu).
        self._env_to_key: dict[str, str] = {}

    def resolve(self, key_id: str, env_name: str, env: Mapping[str, str]) -> str:
        """Phân giải giá trị bí mật cho ``key_id`` từ biến môi trường ``env_name``.

        Fail-fast nếu biến môi trường thiếu hoặc rỗng, chỉ nêu tên biến (R13.4).
        """
        value = env.get(env_name)
        if value is None or value == "":
            raise ConfigError(
                f"Thiếu giá trị Provider_Key: biến môi trường '{env_name}' "
                f"(tham chiếu bởi Provider_Key '{key_id}') không được đặt hoặc rỗng"
            )
        self._secrets[key_id] = value
        self._env_to_key[env_name] = key_id
        return value

    def get(self, key_id: str) -> str:
        """Trả về giá trị Provider_Key theo ``key_id``.

        Nâng ``KeyError`` nếu chưa phân giải (chỉ nêu key_id, không nêu giá trị).
        """
        if key_id not in self._secrets:
            raise KeyError(f"Provider_Key '{key_id}' chưa được phân giải")
        return self._secrets[key_id]

    def has(self, key_id: str) -> bool:
        """True nếu đã phân giải bí mật cho ``key_id``."""
        return key_id in self._secrets

    @property
    def key_ids(self) -> list[str]:
        """Danh sách key_id đã phân giải (không lộ giá trị)."""
        return list(self._secrets.keys())

    def __repr__(self) -> str:  # pragma: no cover - chỉ che giấu đầu ra
        # Không bao giờ in giá trị bí mật; chỉ hiển thị số lượng key đã phân giải.
        return f"SecretManager(resolved_keys={len(self._secrets)})"

    __str__ = __repr__


# ---------------------------------------------------------------------------
# Trợ giúp phân tích tệp cấu hình
# ---------------------------------------------------------------------------


def _parse_config_file(path: str) -> dict[str, Any]:
    """Đọc và phân tích Config_File theo phần mở rộng (YAML hoặc JSON).

    Fail-fast nếu tệp không tồn tại, không đọc được, hoặc không phân tích được
    thành một ánh xạ (mapping) hợp lệ (R13.3).
    """
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = fh.read()
    except FileNotFoundError as exc:
        raise ConfigError(f"Không tìm thấy Config_File: '{path}'") from exc
    except OSError as exc:
        raise ConfigError(f"Không đọc được Config_File: '{path}'") from exc

    lowered = path.lower()
    data: Any
    try:
        if lowered.endswith((".yaml", ".yml")):
            import yaml  # phụ thuộc tùy chọn, chỉ nạp khi cần

            data = yaml.safe_load(raw)
        elif lowered.endswith(".json"):
            data = json.loads(raw)
        else:
            # Thử YAML trước (YAML là siêu tập của JSON), sau đó JSON.
            try:
                import yaml

                data = yaml.safe_load(raw)
            except Exception:
                data = json.loads(raw)
    except ImportError as exc:
        raise ConfigError(
            "Cần thư viện PyYAML để nạp Config_File định dạng YAML"
        ) from exc
    except Exception as exc:  # lỗi cú pháp YAML/JSON
        raise ConfigError(
            f"Config_File '{path}' sai định dạng: không phân tích được nội dung"
        ) from exc

    if data is None:
        raise ConfigError(f"Config_File '{path}' rỗng")
    if not isinstance(data, dict):
        raise ConfigError(
            f"Config_File '{path}' sai định dạng: cấp cao nhất phải là một ánh xạ"
        )
    return data


def _require(mapping: Mapping[str, Any], field: str, ctx: str) -> Any:
    """Lấy trường bắt buộc; fail-fast nếu thiếu (chỉ nêu tên trường)."""
    if field not in mapping or mapping[field] is None:
        raise ConfigError(f"Thiếu trường bắt buộc '{field}' trong {ctx}")
    return mapping[field]


def _check_type(value: Any, expected: type | tuple[type, ...], field: str, ctx: str) -> Any:
    """Kiểm tra kiểu dữ liệu của một trường; fail-fast nếu sai kiểu."""
    # bool là con của int trong Python: loại trừ tường minh khi mong đợi int.
    if expected in (int, float) or (isinstance(expected, tuple) and int in expected):
        if isinstance(value, bool):
            raise ConfigError(
                f"Trường '{field}' trong {ctx} sai kiểu: mong đợi số, nhận boolean"
            )
    if not isinstance(value, expected):
        exp_name = (
            expected.__name__
            if isinstance(expected, type)
            else "/".join(t.__name__ for t in expected)
        )
        raise ConfigError(
            f"Trường '{field}' trong {ctx} sai kiểu: mong đợi {exp_name}"
        )
    return value


def _check_range(
    value: float,
    field: str,
    ctx: str,
    *,
    lo: float | None = None,
    hi: float | None = None,
) -> None:
    """Kiểm tra giá trị số nằm trong khoảng cho phép; fail-fast nếu vượt."""
    if lo is not None and value < lo:
        raise ConfigError(f"Trường '{field}' trong {ctx} nhỏ hơn giá trị nhỏ nhất {lo}")
    if hi is not None and value > hi:
        raise ConfigError(f"Trường '{field}' trong {ctx} lớn hơn giá trị lớn nhất {hi}")


class ConfigLoader:
    """Nạp Config_File và phân giải Provider_Key qua ``SecretManager`` (R13).

    Sau khi gọi :meth:`load`, ``SecretManager`` đã phân giải có thể truy cập qua
    thuộc tính ``secret_manager`` để các thành phần khác (ví dụ Router) lấy giá
    trị Provider_Key theo ``key_id`` mà không nhúng bí mật trong cấu hình.
    """

    def __init__(self) -> None:
        self.secret_manager: SecretManager = SecretManager()

    def load(self, path: str, env: Mapping[str, str]) -> Config:
        """Nạp cấu hình từ ``path`` và phân giải bí mật từ ``env``.

        Trả về ``Config`` đã kiểm chứng. Fail-fast (nâng ``ConfigError``) khi
        thiếu trường bắt buộc, sai định dạng/kiểu, giá trị vượt khoảng, hoặc
        thiếu giá trị Provider_Key. Log/lỗi chỉ nêu tên trường, không in bí mật.
        """
        data = _parse_config_file(path)
        secret_manager = SecretManager()

        providers = self._build_providers(data, env, secret_manager)
        model_routes = self._build_model_routes(data)
        config = self._build_config(data, providers, model_routes)

        # Chỉ gán khi toàn bộ nạp thành công (trạng thái nhất quán fail-fast).
        self.secret_manager = secret_manager
        logger.info(
            "Đã nạp Config_File thành công: %d provider, %d model route, %d Provider_Key",
            len(providers),
            len(model_routes),
            len(secret_manager.key_ids),
        )
        return config

    # ------------------------------------------------------------------
    # Provider & Provider_Key
    # ------------------------------------------------------------------

    def _build_providers(
        self,
        data: Mapping[str, Any],
        env: Mapping[str, str],
        secret_manager: SecretManager,
    ) -> list[ProviderConfig]:
        raw_providers = _require(data, "providers", "cấu hình gốc")
        _check_type(raw_providers, list, "providers", "cấu hình gốc")
        if not raw_providers:
            raise ConfigError("Trường 'providers' phải khai báo ít nhất một Provider")

        providers: list[ProviderConfig] = []
        seen_key_ids: set[str] = set()
        registration_counter = 0

        for idx, raw_provider in enumerate(raw_providers):
            ctx = f"providers[{idx}]"
            _check_type(raw_provider, dict, "provider", ctx)
            name = _require(raw_provider, "name", ctx)
            _check_type(name, str, "name", ctx)

            base_url = raw_provider.get("base_url")
            if base_url is not None:
                _check_type(base_url, str, "base_url", ctx)

            raw_keys = _require(raw_provider, "keys", ctx)
            _check_type(raw_keys, list, "keys", ctx)
            if not raw_keys:
                raise ConfigError(
                    f"Provider '{name}' ({ctx}) phải khai báo ít nhất một Provider_Key"
                )

            keys: list[ProviderKeyConfig] = []
            for kidx, raw_key in enumerate(raw_keys):
                kctx = f"{ctx}.keys[{kidx}]"
                _check_type(raw_key, dict, "key", kctx)

                key_id = _require(raw_key, "key_id", kctx)
                _check_type(key_id, str, "key_id", kctx)
                if key_id in seen_key_ids:
                    raise ConfigError(f"Trùng key_id '{key_id}' trong {kctx}")
                seen_key_ids.add(key_id)

                api_key_env = _require(raw_key, "api_key_env", kctx)
                _check_type(api_key_env, str, "api_key_env", kctx)

                models = raw_key.get("models", [])
                _check_type(models, list, "models", kctx)
                for midx, model in enumerate(models):
                    _check_type(model, str, f"models[{midx}]", kctx)

                max_requests = raw_key.get("max_requests", 0)
                _check_type(max_requests, int, "max_requests", kctx)
                _check_range(max_requests, "max_requests", kctx, lo=0)

                max_tokens = raw_key.get("max_tokens", 0)
                _check_type(max_tokens, int, "max_tokens", kctx)
                _check_range(max_tokens, "max_tokens", kctx, lo=0)

                if "registration_order" in raw_key and raw_key["registration_order"] is not None:
                    registration_order = raw_key["registration_order"]
                    _check_type(registration_order, int, "registration_order", kctx)
                    _check_range(registration_order, "registration_order", kctx, lo=0)
                else:
                    registration_order = registration_counter
                registration_counter += 1

                # Phân giải bí mật từ env — fail-fast nếu thiếu (R13.2, R13.4).
                secret_manager.resolve(key_id, api_key_env, env)

                keys.append(
                    ProviderKeyConfig(
                        key_id=key_id,
                        provider=raw_key.get("provider", name),
                        api_key_env=api_key_env,
                        models=list(models),
                        max_requests=max_requests,
                        max_tokens=max_tokens,
                        registration_order=registration_order,
                    )
                )

            providers.append(ProviderConfig(name=name, base_url=base_url, keys=keys))

        return providers

    # ------------------------------------------------------------------
    # Model routes / fallback
    # ------------------------------------------------------------------

    def _build_model_routes(self, data: Mapping[str, Any]) -> dict[str, ModelRoute]:
        raw_routes = data.get("model_routes", {})
        if raw_routes is None:
            return {}
        _check_type(raw_routes, dict, "model_routes", "cấu hình gốc")

        routes: dict[str, ModelRoute] = {}
        for model_name, raw_route in raw_routes.items():
            ctx = f"model_routes['{model_name}']"
            _check_type(raw_route, dict, "model_route", ctx)

            raw_chain = raw_route.get("fallback_chain", [])
            _check_type(raw_chain, list, "fallback_chain", ctx)
            if len(raw_chain) > _MAX_FALLBACK_ENTRIES:
                raise ConfigError(
                    f"Trường 'fallback_chain' trong {ctx} vượt quá "
                    f"{_MAX_FALLBACK_ENTRIES} mục cho phép"
                )

            chain: list[FallbackEntry] = []
            for eidx, raw_entry in enumerate(raw_chain):
                ectx = f"{ctx}.fallback_chain[{eidx}]"
                _check_type(raw_entry, dict, "fallback_entry", ectx)
                provider = _require(raw_entry, "provider", ectx)
                _check_type(provider, str, "provider", ectx)
                model = _require(raw_entry, "model", ectx)
                _check_type(model, str, "model", ectx)
                chain.append(FallbackEntry(provider=provider, model=model))

            routes[model_name] = ModelRoute(
                requested_model=model_name, fallback_chain=chain
            )

        return routes

    # ------------------------------------------------------------------
    # Ngưỡng cache / nén / context
    # ------------------------------------------------------------------

    def _build_config(
        self,
        data: Mapping[str, Any],
        providers: list[ProviderConfig],
        model_routes: dict[str, ModelRoute],
    ) -> Config:
        ctx = "cấu hình gốc"
        defaults = Config()  # nguồn giá trị mặc định

        cache_threshold = data.get("cache_threshold", defaults.cache_threshold)
        _check_type(cache_threshold, (int, float), "cache_threshold", ctx)
        _check_range(cache_threshold, "cache_threshold", ctx, lo=0.0, hi=1.0)

        cache_ttl_s = data.get("cache_ttl_s", defaults.cache_ttl_s)
        _check_type(cache_ttl_s, int, "cache_ttl_s", ctx)
        _check_range(cache_ttl_s, "cache_ttl_s", ctx, lo=1)

        compression_min_ratio = data.get(
            "compression_min_ratio", defaults.compression_min_ratio
        )
        _check_type(compression_min_ratio, (int, float), "compression_min_ratio", ctx)
        _check_range(compression_min_ratio, "compression_min_ratio", ctx, lo=0.0, hi=1.0)

        context_token_threshold = data.get(
            "context_token_threshold", defaults.context_token_threshold
        )
        _check_type(context_token_threshold, int, "context_token_threshold", ctx)
        _check_range(context_token_threshold, "context_token_threshold", ctx, lo=500, hi=32000)

        context_k_recent = data.get("context_k_recent", defaults.context_k_recent)
        _check_type(context_k_recent, int, "context_k_recent", ctx)
        _check_range(context_k_recent, "context_k_recent", ctx, lo=1, hi=50)

        summary_timeout_s = data.get("summary_timeout_s", defaults.summary_timeout_s)
        _check_type(summary_timeout_s, int, "summary_timeout_s", ctx)
        _check_range(summary_timeout_s, "summary_timeout_s", ctx, lo=1, hi=60)

        max_fallback_retries = data.get(
            "max_fallback_retries", defaults.max_fallback_retries
        )
        _check_type(max_fallback_retries, int, "max_fallback_retries", ctx)
        _check_range(max_fallback_retries, "max_fallback_retries", ctx, lo=1, hi=10)

        provider_cooldown_s = data.get(
            "provider_cooldown_s", defaults.provider_cooldown_s
        )
        _check_type(provider_cooldown_s, int, "provider_cooldown_s", ctx)
        _check_range(provider_cooldown_s, "provider_cooldown_s", ctx, lo=1)

        return Config(
            providers=providers,
            model_routes=model_routes,
            cache_threshold=float(cache_threshold),
            cache_ttl_s=cache_ttl_s,
            compression_min_ratio=float(compression_min_ratio),
            context_token_threshold=context_token_threshold,
            context_k_recent=context_k_recent,
            summary_timeout_s=summary_timeout_s,
            max_fallback_retries=max_fallback_retries,
            provider_cooldown_s=provider_cooldown_s,
        )
