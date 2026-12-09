from types import SimpleNamespace
from unittest.mock import MagicMock, patch
import pytest

from alma_lessons.api.deps import get_llm_client
from alma_lessons.config import config
from alma_lessons.llm.groq_client import GroqLLMClient


class _FakeStatusError(Exception):
    def __init__(self, status_code: int, message: str = "error"):
        super().__init__(message)
        self.status_code = status_code


def _make_completion(content: str, prompt_tokens: int = 10, completion_tokens: int = 20):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
        usage=SimpleNamespace(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens),
    )


@patch("alma_lessons.llm.groq_client.Groq")
def test_groq_client_init_strips_key_and_sets_default(mock_groq):
    client = GroqLLMClient(api_key='  "gsk-test-key"  ')
    assert client.default_model == "openai/gpt-oss-120b"
    assert client.default_model == config.default_groq_model
    mock_groq.assert_called_once_with(api_key="gsk-test-key")


@patch("alma_lessons.llm.groq_client.Groq")
def test_groq_client_generate_json(mock_groq):
    mock_sdk = MagicMock()
    mock_sdk.chat.completions.create.return_value = _make_completion(
        '```json\n{"result": "ok", "count": 5}\n```',
        prompt_tokens=12,
        completion_tokens=18,
    )
    mock_groq.return_value = mock_sdk

    client = GroqLLMClient(api_key="test_key")
    resp = client.generate(prompt="Give me JSON", json_mode=True)

    assert resp.parsed_json == {"result": "ok", "count": 5}
    assert resp.prompt_tokens == 12
    assert resp.completion_tokens == 18
    assert resp.model_name == client.default_model


@patch("alma_lessons.llm.groq_client.Groq")
def test_groq_retries_without_response_format_on_400(mock_groq):
    mock_sdk = MagicMock()
    mock_sdk.chat.completions.create.side_effect = [
        _FakeStatusError(400, "json_validate_failed"),
        _make_completion('{"status": "recovered"}'),
    ]
    mock_groq.return_value = mock_sdk

    client = GroqLLMClient(api_key="test_key", default_model="openai/gpt-oss-120b")
    resp = client.generate(prompt="Give JSON", json_mode=True)

    assert resp.parsed_json == {"status": "recovered"}
    assert resp.model_name == "openai/gpt-oss-120b"
    assert mock_sdk.chat.completions.create.call_count == 2
    first_kwargs = mock_sdk.chat.completions.create.call_args_list[0].kwargs
    second_kwargs = mock_sdk.chat.completions.create.call_args_list[1].kwargs
    assert first_kwargs["response_format"] == {"type": "json_object"}
    assert "response_format" not in second_kwargs


@pytest.mark.parametrize("status_code", [404, 429, 503])
@patch("alma_lessons.llm.groq_client.time.sleep")
@patch("alma_lessons.llm.groq_client.Groq")
def test_groq_falls_back_to_next_model_on_error(mock_groq, mock_sleep, status_code):
    mock_sdk = MagicMock()

    def side_effect(**kwargs):
        if kwargs["model"] == "openai/gpt-oss-120b":
            raise _FakeStatusError(status_code, f"HTTP {status_code}")
        return _make_completion('{"fallback": true}')

    mock_sdk.chat.completions.create.side_effect = side_effect
    mock_groq.return_value = mock_sdk

    client = GroqLLMClient(
        api_key="test_key",
        default_model="openai/gpt-oss-120b",
        fallback_models=["qwen/qwen3.8-27b", "openai/gpt-oss-20b"],
    )
    resp = client.generate(prompt="Give JSON", json_mode=True)

    assert resp.parsed_json == {"fallback": True}
    assert resp.model_name == "qwen/qwen3.8-27b"


@pytest.mark.parametrize("bad_model", ["gemini-3.5-flash-lite", "google/gemma-4-31b-it:free"])
@patch("alma_lessons.llm.groq_client.Groq")
def test_groq_normalizes_incompatible_model_ids_and_deps_sanitizes(mock_groq, bad_model):
    mock_sdk = MagicMock()
    mock_sdk.chat.completions.create.return_value = _make_completion('{"ok": true}')
    mock_groq.return_value = mock_sdk

    client = GroqLLMClient(
        api_key="test_key",
        default_model="openai/gpt-oss-120b",
        fallback_models=[],
    )
    resp = client.generate(prompt="Hi", model=bad_model, json_mode=True)
    assert resp.model_name == "openai/gpt-oss-120b"
    assert mock_sdk.chat.completions.create.call_args.kwargs["model"] == "openai/gpt-oss-120b"

    resolved = get_llm_client(provider="groq", model=bad_model)
    assert isinstance(resolved, GroqLLMClient)
    assert resolved.default_model == config.default_groq_model


def test_groq_accepts_gpt_oss_models():
    assert GroqLLMClient.is_incompatible_model("openai/gpt-oss-120b") is False
    resolved = get_llm_client(provider="groq", model="openai/gpt-oss-20b")
    assert isinstance(resolved, GroqLLMClient)
    assert resolved.default_model == "openai/gpt-oss-20b"


@patch("alma_lessons.llm.groq_client.time.sleep")
@patch("alma_lessons.llm.groq_client.Groq")
def test_groq_raises_when_all_models_fail(mock_groq, mock_sleep):
    mock_sdk = MagicMock()
    mock_sdk.chat.completions.create.side_effect = _FakeStatusError(429, "rate limited")
    mock_groq.return_value = mock_sdk

    client = GroqLLMClient(
        api_key="test_key",
        default_model="openai/gpt-oss-120b",
        fallback_models=["qwen/qwen3.8-27b", "openai/gpt-oss-20b"],
    )
    with pytest.raises(ValueError, match="Groq API failed across models"):
        client.generate(prompt="Hi", json_mode=True)
