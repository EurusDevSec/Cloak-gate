"""Unit tests for Router.execute_with_fallback (Task 13.3, R4)."""

import pytest
import asyncio
from datetime import datetime, timezone
from app.components.router import Router, NoKeysAvailableError, AllProvidersFailedError
from app.models.core import Config, FallbackEntry, ProviderConfig, ProviderKeyConfig, ProviderKeyState


@pytest.fixture
def sample_config() -> Config:
    return Config(
        providers=[
            ProviderConfig(
                name="openai",
                base_url="https://api.openai.com/v1",
                keys=[
                    ProviderKeyConfig(
                        key_id="sk-openai-1",
                        provider="openai",
                        api_key_env="OPENAI_API_KEY",
                        models=["gpt-4"],
                        max_requests=10,
                        max_tokens=1000,
                    )
                ]
            ),
            ProviderConfig(
                name="anthropic",
                base_url="https://api.anthropic.com/v1",
                keys=[
                    ProviderKeyConfig(
                        key_id="sk-anthropic-1",
                        provider="anthropic",
                        api_key_env="ANTHROPIC_API_KEY",
                        models=["claude-3-opus"],
                        max_requests=5,
                        max_tokens=500,
                    )
                ]
            ),
            ProviderConfig(
                name="cohere",
                base_url="https://api.cohere.ai/v1",
                keys=[
                    ProviderKeyConfig(
                        key_id="sk-cohere-1",
                        provider="cohere",
                        api_key_env="COHERE_API_KEY",
                        models=["command-r"],
                        max_requests=3,
                        max_tokens=300,
                    )
                ]
            )
        ],
        model_routes={},
        cache_threshold=0.8,
        cache_ttl_s=3600,
        compression_min_ratio=0.5,
        context_token_threshold=2000,
        context_k_recent=5,
        summary_timeout_s=5,
        max_fallback_retries=3,
    )


@pytest.mark.asyncio
async def test_successful_primary_call(sample_config: Config) -> None:
    router = Router.from_config(sample_config)

    async def mock_api_call(state: ProviderKeyState, model: str) -> dict:
        return {"model": model, "provider": state.provider, "key_id": state.key_id}

    res = await router.execute_with_fallback(
        requested_model="gpt-4",
        fallback_chain=[
            FallbackEntry(provider="anthropic", model="claude-3-opus"),
            FallbackEntry(provider="cohere", model="command-r")
        ],
        api_call_func=mock_api_call
    )

    assert res["model"] == "gpt-4"
    assert res["provider"] == "openai"
    assert res["key_id"] == "sk-openai-1"


@pytest.mark.asyncio
async def test_fallback_on_primary_failure(sample_config: Config) -> None:
    router = Router.from_config(sample_config)

    call_count = 0

    async def mock_api_call(state: ProviderKeyState, model: str) -> dict:
        nonlocal call_count
        call_count += 1
        if state.provider == "openai":
            raise ConnectionError("Connection Timeout")
        return {"model": model, "provider": state.provider, "key_id": state.key_id}

    res = await router.execute_with_fallback(
        requested_model="gpt-4",
        fallback_chain=[
            FallbackEntry(provider="anthropic", model="claude-3-opus"),
            FallbackEntry(provider="cohere", model="command-r")
        ],
        api_call_func=mock_api_call
    )

    assert res["model"] == "claude-3-opus"
    assert res["provider"] == "anthropic"
    assert res["key_id"] == "sk-anthropic-1"
    assert call_count == 2


@pytest.mark.asyncio
async def test_no_fallback_on_non_retryable_failure(sample_config: Config) -> None:
    router = Router.from_config(sample_config)

    class NonRetryableError(Exception):
        status_code = 400

    call_count = 0

    async def mock_api_call(state: ProviderKeyState, model: str) -> dict:
        nonlocal call_count
        call_count += 1
        raise NonRetryableError("Bad Request")

    with pytest.raises(NonRetryableError):
        await router.execute_with_fallback(
            requested_model="gpt-4",
            fallback_chain=[
                FallbackEntry(provider="anthropic", model="claude-3-opus")
            ],
            api_call_func=mock_api_call
        )
    assert call_count == 1


@pytest.mark.asyncio
async def test_all_providers_failed(sample_config: Config) -> None:
    router = Router.from_config(sample_config)

    async def mock_api_call(state: ProviderKeyState, model: str) -> dict:
        raise ConnectionError("Server Down")

    with pytest.raises(AllProvidersFailedError) as exc_info:
        await router.execute_with_fallback(
            requested_model="gpt-4",
            fallback_chain=[
                FallbackEntry(provider="anthropic", model="claude-3-opus"),
                FallbackEntry(provider="cohere", model="command-r")
            ],
            api_call_func=mock_api_call
        )
    assert "All fallback providers failed" in str(exc_info.value)
    assert len(exc_info.value.errors) == 3


@pytest.mark.asyncio
async def test_rate_limited_cooldown(sample_config: Config) -> None:
    router = Router.from_config(sample_config)

    class RateLimitError(Exception):
        status_code = 429

    async def mock_api_call(state: ProviderKeyState, model: str) -> dict:
        if state.provider == "openai":
            raise RateLimitError("Too Many Requests")
        return {"model": model, "provider": state.provider}

    res = await router.execute_with_fallback(
        requested_model="gpt-4",
        fallback_chain=[
            FallbackEntry(provider="anthropic", model="claude-3-opus")
        ],
        api_call_func=mock_api_call
    )

    assert res["model"] == "claude-3-opus"
    # Verify primary key is in cooldown
    key_state = router._states["sk-openai-1"]
    assert key_state.remaining_requests == 0
    assert key_state.cooldown_until is not None


@pytest.mark.asyncio
async def test_no_fallback_chain_raises_original_error(sample_config: Config) -> None:
    router = Router.from_config(sample_config)

    async def mock_api_call(state: ProviderKeyState, model: str) -> dict:
        raise ValueError("Original Connection Error")

    with pytest.raises(ValueError, match="Original Connection Error"):
        await router.execute_with_fallback(
            requested_model="gpt-4",
            fallback_chain=[],
            api_call_func=mock_api_call
        )
