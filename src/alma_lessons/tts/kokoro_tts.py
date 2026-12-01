import os
from typing import Optional, Tuple
import structlog
from huggingface_hub import InferenceClient
from huggingface_hub.errors import HfHubHTTPError
from .interface import BaseTTSClient
from ..config import config

logger = structlog.get_logger(__name__)


class KokoroTTSClient(BaseTTSClient):
    """Kokoro-82M Text-to-Speech client using Hugging Face Hub (fal-ai provider).
    If Hugging Face returns a 402 Payment Required (e.g. no pre-paid credits on HF account),
    it seamlessly falls back to the high-definition Edge Neural TTS engine so learning is never interrupted.
    """

    provider_name = "kokoro"

    def __init__(self, api_key: Optional[str] = None, allow_fallback: bool = True):
        if api_key is not None:
            self.api_key = api_key
        else:
            self.api_key = config.hf_token or os.environ.get("HF_TOKEN", "")
        self.model_id = "hexgrad/Kokoro-82M"
        self.provider = "fal-ai"
        self.allow_fallback = allow_fallback

    def synthesize(
        self,
        text: str,
        voice_name: Optional[str] = None,
        speaking_rate: Optional[float] = None,
    ) -> bytes:
        audio_bytes, _, _ = self.synthesize_with_metadata(
            text=text, voice_name=voice_name, speaking_rate=speaking_rate
        )
        return audio_bytes

    def synthesize_with_metadata(
        self,
        text: str,
        voice_name: Optional[str] = None,
        speaking_rate: Optional[float] = None,
    ) -> Tuple[bytes, str, str]:
        logger.info(
            "kokoro_tts_synthesis_requested",
            model=self.model_id,
            provider=self.provider,
            chars=len(text),
        )

        try:
            client = InferenceClient(
                provider=self.provider,
                api_key=self.api_key,
            )
            audio_bytes = client.text_to_speech(
                text.strip(),
                model=self.model_id,
            )
            return audio_bytes, self.provider_name, (voice_name or self.model_id)

        except Exception as e:
            if isinstance(e, HfHubHTTPError) and ("402" in str(e) or "Payment Required" in str(e)):
                logger.warning(
                    "kokoro_hf_payment_required_fallback",
                    detail="Hugging Face 'fal-ai' provider requires pre-paid credits on your HF account. Seamlessly falling back to Edge Neural voice.",
                )
            else:
                logger.warning("kokoro_tts_error", error=str(e))

            if not self.allow_fallback:
                raise

            from .edge_tts_client import EdgeTTSClient

            fallback_voice = "en-US-JennyNeural"
            fallback_bytes = EdgeTTSClient().synthesize(
                text=text,
                voice_name=fallback_voice,
                speaking_rate=speaking_rate,
            )
            return fallback_bytes, "edge", fallback_voice
