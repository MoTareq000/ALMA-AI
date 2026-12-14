import base64
import os
from typing import Any, Optional, Dict, Tuple, List
import requests
import structlog
from .interface import BaseTTSClient
from .timing import build_timing_from_char_alignment
from ..config import config

logger = structlog.get_logger(__name__)

# Curated Premade Voices (Available on all ElevenLabs tiers including Free)
ELEVENLABS_VOICE_MAP: Dict[str, str] = {
    "Alice (Clear & Engaging Educator)": "Xb7hH8MSUJpSbSDYk0k2",
    "Sarah (Mature, Reassuring & Confident)": "EXAVITQu4vr4xnSDxMaL",
    "Charlie (Deep, Confident & Energetic)": "IKne3meq5aSn9XLyUdCD",
    "George (Warm & Captivating Storyteller)": "JBFqnCBsd6RMkjVDRZzb",
    "Roger (Laid-Back, Casual & Resonant)": "CwhRBWXzGAHq8TQ4Fs17",
    "Laura (Enthusiastic & Quirky Attitude)": "FGY2WhTYpPnrIDTdsKH5",
    "River (Relaxed, Neutral & Informative)": "SAz9YHcvj6GT2YYXdXww",
    "Liam (Energetic Creator Tutor)": "TX3LPaxmHKxFdv7VOQHJ",
}

DEFAULT_VOICE_ID = "Xb7hH8MSUJpSbSDYk0k2"  # Alice (Clear & Engaging Educator)


class ElevenLabsTTSClient(BaseTTSClient):
    """ElevenLabs High-Definition Text-to-Speech client using ElevenLabs REST API.
    Provides ultra-realistic human speech.
    If API quota is exhausted (429/402) or request fails and allow_fallback=True,
    falls back to Microsoft Edge Neural voices while reporting the fallback provider
    so callers never poison the ElevenLabs audio cache.
    """

    provider_name = "elevenlabs"

    def __init__(
        self,
        api_key: Optional[str] = None,
        backup_api_key: Optional[str] = None,
        allow_fallback: bool = True,
    ):
        raw_primary = api_key if api_key is not None else (config.elevenlabs_api_key or os.environ.get("ELEVENLABS_API_KEY", ""))
        raw_backup = (
            backup_api_key
            if backup_api_key is not None
            else (getattr(config, "elevenlabs_backup_api_key", "") or os.environ.get("ELEVENLABS_BACKUP_API_KEY", ""))
        )
        self.api_key = (raw_primary or "").strip().strip('"').strip("'")
        self.backup_api_key = (raw_backup or "").strip().strip('"').strip("'")
        self.base_url = "https://api.elevenlabs.io/v1/text-to-speech"
        self.model_id = "eleven_turbo_v2_5"
        self.allow_fallback = allow_fallback

    def resolve_voice(self, voice_name: Optional[str] = None) -> str:
        return self._resolve_voice_id(voice_name)

    def _resolve_voice_id(self, voice_name: Optional[str]) -> str:
        if not voice_name:
            return DEFAULT_VOICE_ID
        if voice_name in ELEVENLABS_VOICE_MAP.values():
            return voice_name
        if voice_name in ELEVENLABS_VOICE_MAP:
            return ELEVENLABS_VOICE_MAP[voice_name]
        # Check by prefix / substring
        for name, vid in ELEVENLABS_VOICE_MAP.items():
            if voice_name.lower() in name.lower() or voice_name.lower() in vid.lower():
                return vid
        return DEFAULT_VOICE_ID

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

    def _candidate_api_keys(self) -> List[str]:
        """Return ordered, deduplicated non-empty ElevenLabs API keys (primary, then backup)."""
        keys: List[str] = []
        for k in (self.api_key, self.backup_api_key):
            if k and k not in keys:
                keys.append(k)
        return keys

    def _synthesize_with_key(
        self,
        url: str,
        api_key: str,
        clean_text: str,
        base_voice_settings: Dict[str, float],
    ) -> bytes:
        """Attempt ElevenLabs synthesis using a single API key (with 400 multilingual fallback)."""
        headers = {
            "xi-api-key": api_key,
            "Content-Type": "application/json",
            "Accept": "audio/mpeg",
        }
        payload = {
            "text": clean_text,
            "model_id": self.model_id,
            "voice_settings": dict(base_voice_settings),
        }

        resp = requests.post(url, json=payload, headers=headers, timeout=20)
        if resp.status_code == 200:
            return resp.content

        logger.warning(
            "elevenlabs_api_non_200",
            status_code=resp.status_code,
            response_text=resp.text[:200],
        )

        # Try fallback model if turbo failed with 400 (strip speed in case model rejects it)
        if resp.status_code == 400:
            fallback_payload = {
                "text": clean_text,
                "model_id": "eleven_multilingual_v2",
                "voice_settings": {"stability": 0.5, "similarity_boost": 0.75},
            }
            retry_resp = requests.post(url, json=fallback_payload, headers=headers, timeout=20)
            if retry_resp.status_code == 200:
                return retry_resp.content

        raise RuntimeError(f"ElevenLabs API returned HTTP {resp.status_code}: {resp.text[:150]}")

    def _synthesize_with_timestamps_key(
        self,
        url: str,
        api_key: str,
        clean_text: str,
        base_voice_settings: Dict[str, float],
    ) -> Tuple[bytes, Optional[Dict[str, Any]]]:
        """Call ElevenLabs /with-timestamps endpoint and return (audio_bytes, alignment)."""
        headers = {
            "xi-api-key": api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        payload = {
            "text": clean_text,
            "model_id": self.model_id,
            "voice_settings": dict(base_voice_settings),
        }

        resp = requests.post(url, json=payload, headers=headers, timeout=25)
        if resp.status_code == 400:
            fallback_payload = {
                "text": clean_text,
                "model_id": "eleven_multilingual_v2",
                "voice_settings": {"stability": 0.5, "similarity_boost": 0.75},
            }
            resp = requests.post(url, json=fallback_payload, headers=headers, timeout=25)

        if resp.status_code != 200:
            logger.warning(
                "elevenlabs_timestamps_api_non_200",
                status_code=resp.status_code,
                response_text=resp.text[:200],
            )
            raise RuntimeError(f"ElevenLabs API returned HTTP {resp.status_code}: {resp.text[:150]}")

        body = resp.json() if resp.content else {}
        audio_b64 = body.get("audio_base64")
        if not audio_b64:
            raise RuntimeError("ElevenLabs /with-timestamps response missing audio_base64")
        audio_bytes = base64.b64decode(audio_b64)
        alignment = body.get("alignment") or body.get("normalized_alignment")
        return audio_bytes, alignment if isinstance(alignment, dict) else None

    def synthesize_with_timestamps(
        self,
        text: str,
        voice_name: Optional[str] = None,
        speaking_rate: Optional[float] = None,
        whiteboard_captions: Optional[List[Dict[str, Any]]] = None,
    ) -> Tuple[bytes, str, str, Optional[Dict[str, Any]]]:
        clean_text = text.strip()
        if not clean_text:
            return b"", self.provider_name, (voice_name or DEFAULT_VOICE_ID), None

        voice_id = self._resolve_voice_id(voice_name)
        url = f"{self.base_url}/{voice_id}/with-timestamps"

        voice_settings: Dict[str, float] = {
            "stability": 0.5,
            "similarity_boost": 0.75,
        }
        if speaking_rate is not None:
            voice_settings["speed"] = round(max(0.7, min(1.2, float(speaking_rate))), 2)

        logger.info(
            "elevenlabs_tts_timestamps_requested",
            voice_id=voice_id,
            chars=len(clean_text),
            model=self.model_id,
            speed=voice_settings.get("speed"),
        )

        try:
            candidate_keys = self._candidate_api_keys()
            if not candidate_keys:
                raise ValueError("Missing ELEVENLABS_API_KEY")

            last_error: Optional[Exception] = None
            for idx, active_key in enumerate(candidate_keys):
                try:
                    audio_bytes, alignment = self._synthesize_with_timestamps_key(
                        url=url,
                        api_key=active_key,
                        clean_text=clean_text,
                        base_voice_settings=voice_settings,
                    )
                    timing = None
                    if alignment:
                        timing = build_timing_from_char_alignment(
                            text=clean_text,
                            characters=alignment.get("characters") or [],
                            character_start_times_seconds=alignment.get("character_start_times_seconds") or [],
                            character_end_times_seconds=alignment.get("character_end_times_seconds") or [],
                            whiteboard_captions=whiteboard_captions,
                        )
                    return audio_bytes, self.provider_name, voice_id, timing
                except Exception as key_err:
                    last_error = key_err
                    if idx < len(candidate_keys) - 1:
                        logger.warning(
                            "elevenlabs_tts_switching_to_backup_key",
                            error=str(key_err),
                        )

            raise last_error if last_error is not None else RuntimeError("ElevenLabs synthesis failed")

        except Exception as e:
            if not self.allow_fallback:
                raise

            logger.warning(
                "elevenlabs_tts_fallback_to_edge",
                error=str(e),
                detail="Falling back to Edge Neural voice (en-US-JennyNeural) with WordBoundary timings.",
            )
            from .edge_tts_client import EdgeTTSClient

            fallback_voice = "en-US-JennyNeural"
            fallback_bytes, fb_provider, fb_voice, fb_timing = EdgeTTSClient().synthesize_with_timestamps(
                text=clean_text,
                voice_name=fallback_voice,
                speaking_rate=speaking_rate,
                whiteboard_captions=whiteboard_captions,
            )
            return fallback_bytes, fb_provider, fb_voice, fb_timing

    def synthesize_with_metadata(
        self,
        text: str,
        voice_name: Optional[str] = None,
        speaking_rate: Optional[float] = None,
    ) -> Tuple[bytes, str, str]:
        clean_text = text.strip()
        if not clean_text:
            return b"", self.provider_name, (voice_name or DEFAULT_VOICE_ID)

        voice_id = self._resolve_voice_id(voice_name)
        url = f"{self.base_url}/{voice_id}"

        voice_settings: Dict[str, float] = {
            "stability": 0.5,
            "similarity_boost": 0.75,
        }
        if speaking_rate is not None:
            # ElevenLabs voice_settings.speed supports [0.7, 1.2]
            voice_settings["speed"] = round(max(0.7, min(1.2, float(speaking_rate))), 2)

        logger.info(
            "elevenlabs_tts_synthesis_requested",
            voice_id=voice_id,
            chars=len(clean_text),
            model=self.model_id,
            speed=voice_settings.get("speed"),
        )

        try:
            candidate_keys = self._candidate_api_keys()
            if not candidate_keys:
                raise ValueError("Missing ELEVENLABS_API_KEY")

            last_error: Optional[Exception] = None
            for idx, active_key in enumerate(candidate_keys):
                try:
                    audio_bytes = self._synthesize_with_key(
                        url=url,
                        api_key=active_key,
                        clean_text=clean_text,
                        base_voice_settings=voice_settings,
                    )
                    return audio_bytes, self.provider_name, voice_id
                except Exception as key_err:
                    last_error = key_err
                    if idx < len(candidate_keys) - 1:
                        logger.warning(
                            "elevenlabs_tts_switching_to_backup_key",
                            error=str(key_err),
                        )

            raise last_error if last_error is not None else RuntimeError("ElevenLabs synthesis failed")

        except Exception as e:
            if not self.allow_fallback:
                raise

            logger.warning(
                "elevenlabs_tts_fallback_to_edge",
                error=str(e),
                detail="Falling back to Edge Neural voice (en-US-JennyNeural) seamlessly.",
            )
            from .edge_tts_client import EdgeTTSClient

            fallback_voice = "en-US-JennyNeural"
            fallback_bytes = EdgeTTSClient().synthesize(
                text=clean_text,
                voice_name=fallback_voice,
                speaking_rate=speaking_rate,
            )
            return fallback_bytes, "edge", fallback_voice
