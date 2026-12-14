from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Tuple


class BaseTTSClient(ABC):
    """Abstract client interface for Text-to-Speech synthesis."""

    provider_name: str = "default"

    def resolve_voice(self, voice_name: Optional[str] = None) -> str:
        """Normalize a voice label/alias to its canonical voice ID for cache key consistency."""
        return voice_name or "default"

    @abstractmethod
    def synthesize(
        self,
        text: str,
        voice_name: Optional[str] = None,
        speaking_rate: Optional[float] = None,
    ) -> bytes:
        """Synthesize text into MP3 audio bytes."""
        pass

    def synthesize_with_metadata(
        self,
        text: str,
        voice_name: Optional[str] = None,
        speaking_rate: Optional[float] = None,
    ) -> Tuple[bytes, str, str]:
        """Synthesize audio and return (audio_bytes, actual_provider, actual_voice).

        Subclasses that fall back to another engine should override this so callers
        know which provider/voice actually produced the bytes and avoid cache poisoning.
        """
        audio_bytes = self.synthesize(text, voice_name=voice_name, speaking_rate=speaking_rate)
        return audio_bytes, self.provider_name, (voice_name or "default")

    def synthesize_with_timestamps(
        self,
        text: str,
        voice_name: Optional[str] = None,
        speaking_rate: Optional[float] = None,
        whiteboard_captions: Optional[List[Dict[str, Any]]] = None,
    ) -> Tuple[bytes, str, str, Optional[Dict[str, Any]]]:
        """Synthesize audio and return (audio_bytes, actual_provider, actual_voice, audio_timing)."""
        audio_bytes, actual_provider, actual_voice = self.synthesize_with_metadata(
            text=text,
            voice_name=voice_name,
            speaking_rate=speaking_rate,
        )
        return audio_bytes, actual_provider, actual_voice, None

