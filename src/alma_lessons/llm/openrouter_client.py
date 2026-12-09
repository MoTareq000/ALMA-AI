import json
import re
import time
from typing import Optional, Dict, Any, List
from openai import OpenAI
import structlog
from .interface import BaseLLMClient, LLMResponse
from ..config import config

logger = structlog.get_logger(__name__)

_TRANSIENT_STATUS_CODES = {429, 500, 502, 503, 504}
_FALLBACK_STATUS_CODES = {402, 404, 429, 500, 502, 503, 504}


class OpenRouterLLMClient(BaseLLMClient):
    """OpenRouter client adapter with free-model defaults, response_format fallback, and model fallback chain."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        default_model: Optional[str] = None,
        fallback_models: Optional[List[str]] = None,
    ):
        raw_key = api_key if api_key is not None else config.openrouter_api_key
        key = (raw_key or "").strip().strip('"').strip("'")
        self.client = (
            OpenAI(
                base_url="https://openrouter.ai/api/v1",
                api_key=key,
                default_headers={
                    "HTTP-Referer": "https://alma-academy.tech",
                    "X-Title": "ALMA Academy",
                },
            )
            if key
            else None
        )
        self.default_model = (default_model or config.default_openrouter_model).strip()
        if fallback_models is not None:
            self.fallback_models = [m.strip() for m in fallback_models if m and m.strip()]
        else:
            raw_fallbacks = getattr(config, "openrouter_fallback_models", "") or ""
            self.fallback_models = [m.strip() for m in raw_fallbacks.split(",") if m.strip()]

    def _clean_json_text(self, text: str) -> str:
        """Strip markdown code fence blocks if returned by model."""
        text = text.strip()
        fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text, re.IGNORECASE)
        if fence_match:
            return fence_match.group(1).strip()
        return text

    def _normalize_model_id(self, model_id: Optional[str]) -> str:
        """Ensure model ID uses OpenRouter's author/slug format, falling back to default_model if bare."""
        cleaned = (model_id or "").strip()
        if cleaned.startswith("models/"):
            cleaned = cleaned[len("models/"):]
        if not cleaned or "/" not in cleaned:
            if cleaned:
                logger.warning(
                    "openrouter_invalid_model_slug",
                    requested_model=cleaned,
                    fallback_model=self.default_model,
                )
            return self.default_model
        return cleaned

    def _build_candidate_models(self, requested_model: Optional[str]) -> List[str]:
        """Build deduplicated ordered list of candidate models starting with the normalized primary model."""
        primary = self._normalize_model_id(requested_model or self.default_model)
        candidates: List[str] = []
        for m in [primary, *self.fallback_models]:
            normalized = self._normalize_model_id(m)
            if normalized not in candidates:
                candidates.append(normalized)
        return candidates

    def _parse_json_output(self, raw_content: str) -> Any:
        """Parse JSON output with json_repair fallback."""
        cleaned = self._clean_json_text(raw_content)
        try:
            return json.loads(cleaned)
        except Exception:
            try:
                import json_repair

                parsed = json_repair.loads(cleaned)
                if not isinstance(parsed, (dict, list)):
                    raise ValueError(f"json_repair did not return a dict or list: {parsed}")
                return parsed
            except Exception as err:
                raise ValueError(f"Failed to parse OpenRouter output as JSON: {err}\nOutput was:\n{raw_content}")

    def _call_single_model(
        self,
        model_id: str,
        messages: List[Dict[str, str]],
        json_mode: bool,
        temperature: float,
        max_tokens: int,
    ) -> tuple[Any, float]:
        """Call a single OpenRouter model with transient retries and response_format=json_object fallback."""
        max_retries = 2
        use_response_format = json_mode

        for attempt in range(max_retries):
            kwargs: Dict[str, Any] = {
                "model": model_id,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
            }
            if use_response_format:
                kwargs["response_format"] = {"type": "json_object"}

            start_time = time.perf_counter()
            try:
                completion = self.client.chat.completions.create(**kwargs)
                elapsed_ms = (time.perf_counter() - start_time) * 1000.0
                return completion, elapsed_ms
            except Exception as exc:
                status_code = getattr(exc, "status_code", None)
                if status_code == 400 and use_response_format:
                    # Many :free providers reject response_format={"type": "json_object"}; retry once without it.
                    logger.warning(
                        "openrouter_response_format_unsupported",
                        model=model_id,
                        error=str(exc),
                    )
                    use_response_format = False
                    kwargs.pop("response_format", None)
                    start_time = time.perf_counter()
                    completion = self.client.chat.completions.create(**kwargs)
                    elapsed_ms = (time.perf_counter() - start_time) * 1000.0
                    return completion, elapsed_ms

                if status_code in _TRANSIENT_STATUS_CODES and attempt < max_retries - 1:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise

        raise RuntimeError(f"Exhausted retries for OpenRouter model '{model_id}'")

    def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        json_mode: bool = True,
        temperature: float = 0.3,
        model: Optional[str] = None,
        max_tokens: int = 4096,
    ) -> LLMResponse:
        if not self.client:
            raise ValueError("OpenRouter API key is not configured. Set OPENROUTER_API_KEY in your .env file.")

        messages: List[Dict[str, str]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        candidates = self._build_candidate_models(model)
        last_error: Optional[Exception] = None

        for idx, candidate_model in enumerate(candidates):
            has_next = idx < len(candidates) - 1
            try:
                completion, elapsed_ms = self._call_single_model(
                    model_id=candidate_model,
                    messages=messages,
                    json_mode=json_mode,
                    temperature=temperature,
                    max_tokens=max_tokens,
                )
                choices = getattr(completion, "choices", None) or []
                raw_content = (choices[0].message.content or "") if choices else ""
                if not raw_content.strip():
                    raise ValueError(f"OpenRouter model '{candidate_model}' returned empty content.")

                parsed_json = self._parse_json_output(raw_content) if json_mode else None

                usage = getattr(completion, "usage", None)
                prompt_tokens = getattr(usage, "prompt_tokens", 0) if usage else 0
                completion_tokens = getattr(usage, "completion_tokens", 0) if usage else 0

                logger.info(
                    "llm_call_completed",
                    provider="openrouter",
                    model=candidate_model,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=prompt_tokens + completion_tokens,
                    latency_ms=round(elapsed_ms, 2),
                )

                return LLMResponse(
                    content=raw_content,
                    parsed_json=parsed_json,
                    model_name=candidate_model,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    latency_ms=elapsed_ms,
                )
            except Exception as exc:
                last_error = exc
                status_code = getattr(exc, "status_code", None)
                if has_next and (status_code in _FALLBACK_STATUS_CODES or status_code is None or isinstance(exc, ValueError)):
                    logger.warning(
                        "openrouter_model_fallback",
                        failed_model=candidate_model,
                        next_model=candidates[idx + 1],
                        status_code=status_code,
                        error=str(exc),
                    )
                    continue
                if not has_next:
                    break
                raise

        raise ValueError(f"OpenRouter API failed across models {candidates}: {last_error}")
