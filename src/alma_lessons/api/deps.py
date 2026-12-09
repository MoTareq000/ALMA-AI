from typing import Optional
from ..config import config
from ..llm import BaseLLMClient, GoogleGeminiLLMClient, GroqLLMClient, OpenRouterLLMClient, FakeLLMClient

def get_llm_client(provider: Optional[str] = "gemini", model: Optional[str] = None) -> BaseLLMClient:
    """Factory dependency to instantiate appropriate LLM client based on requested provider."""
    # Sanitize inputs (handles Swagger UI default "string" placeholder)
    provider_str = (provider or "").strip().lower()
    if not provider_str or provider_str in ("string", "default", "none", "null"):
        provider_str = "gemini"

    model_clean = (model or "").strip()
    if not model_clean or model_clean.lower() in ("string", "default", "none", "null"):
        model_clean = None

    if "gemini" in provider_str or "google" in provider_str:
        return GoogleGeminiLLMClient(
            api_key=config.gemini_api_key,
            default_model=model_clean or config.default_generator_model
        )
    elif "groq" in provider_str:
        groq_model = (
            model_clean
            if (model_clean and not GroqLLMClient.is_incompatible_model(model_clean))
            else config.default_groq_model
        )
        return GroqLLMClient(
            api_key=config.groq_api_key,
            default_model=groq_model
        )
    elif "openrouter" in provider_str:
        openrouter_model = model_clean if (model_clean and "/" in model_clean) else config.default_openrouter_model
        return OpenRouterLLMClient(
            api_key=config.openrouter_api_key,
            default_model=openrouter_model
        )
    elif "fake" in provider_str:
        return FakeLLMClient()

    # Default fallback to Gemini
    return GoogleGeminiLLMClient(
        api_key=config.gemini_api_key,
        default_model=model_clean or config.default_generator_model
    )
