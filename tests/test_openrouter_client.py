from types import SimpleNamespace
from unittest.mock import MagicMock, patch
import pytest

from alma_lessons.api.deps import get_llm_client
from alma_lessons.config import config
from alma_lessons.llm.openrouter_client import OpenRouterLLMClient


class _FakeStatusError(Exception):
    def __init__(self, status_code: int, message: str = "error"):
        super().__init__(message)
        self.status_code = status_code


def _make_completion(content: str, prompt_tokens: int = 10, completion_tokens: int = 20):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
        usage=SimpleNamespace(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens),
    )


@patch("alma_lessons.llm.openrouter_client.OpenAI")
def test_openrouter_client_init_uses_free_default_and_strips_key(mock_openai):
    client = OpenRouterLLMClient(api_key='  "or-test-key"  ')
    assert client.default_model.endswith(":free")
    assert client.default_model == config.default_openrouter_model
    mock_openai.assert_called_once()
    call_kwargs = mock_openai.call_args.kwargs
    assert call_kwargs["api_key"] == "or-test-key"
    assert call_kwargs["base_url"] == "https://openrouter.ai/api/v1"


@patch("alma_lessons.llm.openrouter_client.OpenAI")
def test_openrouter_client_generate_json(mock_openai):
    mock_sdk = MagicMock()
    mock_sdk.chat.completions.create.return_value = _make_completion(
        '```json\n{"result": "ok", "count": 3}\n```',
        prompt_tokens=15,
        completion_tokens=25,
    )
    mock_openai.return_value = mock_sdk

    client = OpenRouterLLMClient(api_key="test_key")
    resp = client.generate(prompt="Give me JSON", json_mode=True)

    assert resp.parsed_json == {"result": "ok", "count": 3}
    assert resp.prompt_tokens == 15
    assert resp.completion_tokens == 25
    assert resp.model_name == client.default_model


@patch("alma_lessons.llm.openrouter_client.OpenAI")
def test_openrouter_retries_without_response_format_on_400(mock_openai):
    mock_sdk = MagicMock()
    mock_sdk.chat.completions.create.side_effect = [
        _FakeStatusError(400, "response_format json_object unsupported"),
        _make_completion('{"status": "recovered"}'),
    ]
    mock_openai.return_value = mock_sdk

    client = OpenRouterLLMClient(api_key="test_key", default_model="google/gemma-4-31b-it:free")
    resp = client.generate(prompt="Give JSON", json_mode=True)

    assert resp.parsed_json == {"status": "recovered"}
    assert resp.model_name == "google/gemma-4-31b-it:free"
    assert mock_sdk.chat.completions.create.call_count == 2
    first_call_kwargs = mock_sdk.chat.completions.create.call_args_list[0].kwargs
    second_call_kwargs = mock_sdk.chat.completions.create.call_args_list[1].kwargs
    assert first_call_kwargs["response_format"] == {"type": "json_object"}
    assert "response_format" not in second_call_kwargs


@pytest.mark.parametrize("status_code", [402, 429, 503])
@patch("alma_lessons.llm.openrouter_client.time.sleep")
@patch("alma_lessons.llm.openrouter_client.OpenAI")
def test_openrouter_falls_back_to_next_model_on_error(mock_openai, mock_sleep, status_code):
    mock_sdk = MagicMock()

    def side_effect(**kwargs):
        if kwargs["model"] == "primary/model:free":
            raise _FakeStatusError(status_code, f"HTTP {status_code}")
        return _make_completion('{"fallback": true}')

    mock_sdk.chat.completions.create.side_effect = side_effect
    mock_openai.return_value = mock_sdk

    client = OpenRouterLLMClient(
        api_key="test_key",
        default_model="primary/model:free",
        fallback_models=["backup/model:free"],
    )
    resp = client.generate(prompt="Give JSON", json_mode=True)

    assert resp.parsed_json == {"fallback": True}
    assert resp.model_name == "backup/model:free"


@patch("alma_lessons.llm.openrouter_client.OpenAI")
def test_openrouter_normalizes_bare_model_id_and_deps_sanitizes(mock_openai):
    mock_sdk = MagicMock()
    mock_sdk.chat.completions.create.return_value = _make_completion('{"ok": true}')
    mock_openai.return_value = mock_sdk

    client = OpenRouterLLMClient(
        api_key="test_key",
        default_model="google/gemma-4-31b-it:free",
        fallback_models=[],
    )
    resp = client.generate(prompt="Hi", model="gemini-3.5-flash-lite", json_mode=True)
    assert resp.model_name == "google/gemma-4-31b-it:free"
    assert mock_sdk.chat.completions.create.call_args.kwargs["model"] == "google/gemma-4-31b-it:free"

    resolved = get_llm_client(provider="openrouter", model="gemini-3.5-flash-lite")
    assert isinstance(resolved, OpenRouterLLMClient)
    assert resolved.default_model == config.default_openrouter_model


@patch("alma_lessons.llm.openrouter_client.time.sleep")
@patch("alma_lessons.llm.openrouter_client.OpenAI")
def test_openrouter_raises_when_all_models_fail(mock_openai, mock_sleep):
    mock_sdk = MagicMock()
    mock_sdk.chat.completions.create.side_effect = _FakeStatusError(503, "all down")
    mock_openai.return_value = mock_sdk

    client = OpenRouterLLMClient(
        api_key="test_key",
        default_model="m1/a:free",
        fallback_models=["m2/b:free"],
    )
    with pytest.raises(ValueError, match="OpenRouter API failed across models"):
        client.generate(prompt="Hi", json_mode=True)
