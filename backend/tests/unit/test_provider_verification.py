import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import pytest
from unittest.mock import patch, AsyncMock
import router
from router import get_verified_providers, set_provider_verified, validate_provider_key

@pytest.fixture(autouse=True)
def _clear_verified_state():
    router._provider_verification_state.clear()
    yield
    router._provider_verification_state.clear()

def test_never_checked_key_still_counts_as_available(monkeypatch):
    """A key present in the env but never run through validate_provider_key (e.g.
    set directly in .env, bypassing the dashboard) shouldn't be penalized --
    matches the old presence-only behavior for that provider."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-set-via-dotenv")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    result = get_verified_providers()
    assert "heavy-openai" in result

def test_explicitly_failed_key_is_excluded_even_when_its_the_only_one(monkeypatch):
    """The actual bug being fixed: a single fake/placeholder key with nothing
    else configured must NOT become the cost baseline just because it's the
    only provider present."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-fake-placeholder")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    set_provider_verified("anthropic", False)
    result = get_verified_providers()
    assert "heavy-anthropic" not in result
    assert "fast-anthropic" not in result
    assert result == ["heavy-groq"]  # last-resort default, not Opus

def test_verified_provider_is_included(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-real")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    set_provider_verified("anthropic", True)
    result = get_verified_providers()
    assert "heavy-anthropic" in result
    assert "fast-anthropic" in result

def test_mixed_verified_and_failed_providers(monkeypatch):
    """A verified cheap provider plus an explicitly-failed expensive one: the
    failed one must not leak into the baseline even though it's present."""
    monkeypatch.setenv("GROQ_API_KEY", "gsk-real")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-fake")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    set_provider_verified("groq", True)
    set_provider_verified("anthropic", False)
    result = get_verified_providers()
    assert "heavy-groq" in result
    assert "heavy-anthropic" not in result

def test_set_provider_verified_toggles(monkeypatch):
    # Groq is present throughout; Gemini is verified so it stays in the result
    # regardless of Groq's state, letting us observe Groq's exclusion directly
    # instead of via the ["heavy-groq"] last-resort default (same string as
    # the alias itself, which would make the assertion ambiguous).
    monkeypatch.setenv("GROQ_API_KEY", "gsk-fake")
    monkeypatch.setenv("GEMINI_API_KEY", "gm-real")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    set_provider_verified("gemini", True)
    set_provider_verified("groq", True)
    assert "heavy-groq" in get_verified_providers()
    set_provider_verified("groq", False)
    result = get_verified_providers()
    assert "heavy-groq" not in result
    assert "heavy-gemini" in result

@pytest.mark.asyncio
async def test_validate_provider_key_success():
    with patch("litellm.acompletion", new_callable=AsyncMock) as mock_call:
        mock_call.return_value = object()
        verified, message = await validate_provider_key("openai", "sk-real")
        assert verified is True
        mock_call.assert_awaited_once()

@pytest.mark.asyncio
async def test_validate_provider_key_authentication_error():
    import litellm
    with patch("litellm.acompletion", new_callable=AsyncMock) as mock_call:
        mock_call.side_effect = litellm.AuthenticationError(
            message="invalid key", llm_provider="openai", model="gpt-4o-mini"
        )
        verified, message = await validate_provider_key("openai", "sk-fake")
        assert verified is False
        assert "invalid" in message.lower() or "authentication" in message.lower()

@pytest.mark.asyncio
async def test_validate_provider_key_rate_limit_counts_as_verified():
    import litellm
    with patch("litellm.acompletion", new_callable=AsyncMock) as mock_call:
        mock_call.side_effect = litellm.RateLimitError(
            message="rate limited", llm_provider="openai", model="gpt-4o-mini"
        )
        verified, message = await validate_provider_key("openai", "sk-real-but-limited")
        assert verified is True

@pytest.mark.asyncio
async def test_validate_provider_key_unknown_provider():
    verified, message = await validate_provider_key("not-a-real-provider", "whatever")
    assert verified is False
