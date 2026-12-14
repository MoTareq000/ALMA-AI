"""
Separate Core + Wrapper Audio Caching & Stitching
==================================================
Implements true O(1) core audio caching:
- Approved core narration (`segment.narration_text`) is synthesized once and cached
  under `(provider, voice_name, speaking_rate, core_text)`.
- Runtime personalization wrappers (`prefix`, `suffix`) are synthesized and cached
  independently (~10-20 words each), never re-synthesizing core narration per student.
- Fallback providers cache under their own `(actual_provider, actual_voice)` key
  to prevent poisoning primary engine cache entries.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional
from .interface import BaseTTSClient
from .audio_cache import AudioCacheManager, audio_cache
from .personalizer import build_personalized_script
from .timing import reproject_timing_for_captions
from ..storage.student_repository import StudentProfile
from ..domain.segment import Segment


@dataclass
class CachedAudioPart:
    text: str
    cache_key: str
    audio_path: Optional[Path]
    audio_url: str
    cached: bool
    provider_used: str
    voice_used: str
    chars: int
    audio_timing: Optional[Dict[str, Any]] = None


@dataclass
class SlideAudioBundle:
    core: CachedAudioPart
    prefix: Optional[CachedAudioPart]
    suffix: Optional[CachedAudioPart]
    stitched_bytes: bytes

    @property
    def newly_synthesized_chars(self) -> int:
        total = 0
        for part in (self.prefix, self.core, self.suffix):
            if part is not None and not part.cached:
                total += part.chars
        return total


def _strip_id3v2_header(data: bytes) -> bytes:
    """Strip leading ID3v2 metadata header if present so MP3 frames concatenate cleanly."""
    if len(data) >= 10 and data[:3] == b"ID3":
        # Synchsafe 28-bit integer size in bytes 6..9
        size_bytes = data[6:10]
        tag_size = (
            ((size_bytes[0] & 0x7F) << 21)
            | ((size_bytes[1] & 0x7F) << 14)
            | ((size_bytes[2] & 0x7F) << 7)
            | (size_bytes[3] & 0x7F)
        )
        offset = 10 + tag_size
        if offset < len(data):
            return data[offset:]
    return data


def stitch_mp3_parts(parts: List[bytes]) -> bytes:
    """Concatenate cached MP3 byte buffers into a single playable MP3 stream."""
    valid_parts = [p for p in parts if p]
    if not valid_parts:
        return b""
    if len(valid_parts) == 1:
        return valid_parts[0]
    out = [valid_parts[0]]
    for part in valid_parts[1:]:
        out.append(_strip_id3v2_header(part))
    return b"".join(out)


def get_cached_part_if_exists(
    text: str,
    voice_name: str,
    speaking_rate: float = 1.0,
    provider: str = "default",
    cache: Optional[AudioCacheManager] = None,
) -> Optional[CachedAudioPart]:
    """Check if an audio part already exists in cache without calling any TTS API."""
    clean_text = text.strip()
    if not clean_text:
        return None
    mgr = cache or audio_cache
    c_key = mgr.compute_cache_key(
        text=clean_text,
        voice_name=voice_name,
        speaking_rate=speaking_rate,
        provider=provider,
    )
    path = mgr.get_audio_path(c_key)
    if path is None:
        return None
    return CachedAudioPart(
        text=clean_text,
        cache_key=c_key,
        audio_path=path,
        audio_url=f"/api/v1/audio/{c_key}.mp3",
        cached=True,
        provider_used=provider,
        voice_used=voice_name,
        chars=len(clean_text),
        audio_timing=mgr.get_timing(c_key),
    )


def synthesize_cached_part(
    tts_client: BaseTTSClient,
    text: str,
    voice_name: Optional[str] = None,
    speaking_rate: float = 1.0,
    cache: Optional[AudioCacheManager] = None,
    include_timestamps: bool = False,
    whiteboard_captions: Optional[List[Dict[str, Any]]] = None,
    persist_remote: bool = True,
) -> CachedAudioPart:
    """Fetch a single text chunk from cache, or synthesize and cache it under the actual provider."""
    clean_text = text.strip()
    mgr = cache or audio_cache
    expected_provider = getattr(tts_client, "provider_name", "default")
    canonical_voice = tts_client.resolve_voice(voice_name)

    existing = get_cached_part_if_exists(
        text=clean_text,
        voice_name=canonical_voice,
        speaking_rate=speaking_rate,
        provider=expected_provider,
        cache=mgr,
    )
    if existing is not None:
        if include_timestamps and existing.audio_timing is not None:
            existing.audio_timing = reproject_timing_for_captions(
                existing.audio_timing,
                clean_text,
                whiteboard_captions=whiteboard_captions,
            )
        return existing

    if not clean_text:
        empty_key = mgr.compute_cache_key("", voice_name=canonical_voice, speaking_rate=speaking_rate, provider=expected_provider)
        return CachedAudioPart(
            text="",
            cache_key=empty_key,
            audio_path=None,
            audio_url="",
            cached=True,
            provider_used=expected_provider,
            voice_used=canonical_voice,
            chars=0,
        )

    timing: Optional[Dict[str, Any]] = None
    if include_timestamps:
        audio_bytes, actual_provider, actual_voice, timing = tts_client.synthesize_with_timestamps(
            text=clean_text,
            voice_name=canonical_voice,
            speaking_rate=speaking_rate,
            whiteboard_captions=whiteboard_captions,
        )
    else:
        audio_bytes, actual_provider, actual_voice = tts_client.synthesize_with_metadata(
            text=clean_text,
            voice_name=canonical_voice,
            speaking_rate=speaking_rate,
        )

    # Compute key using the engine/voice that ACTUALLY produced the bytes (prevents cache poisoning)
    actual_key = mgr.compute_cache_key(
        text=clean_text,
        voice_name=actual_voice or canonical_voice,
        speaking_rate=speaking_rate,
        provider=actual_provider or expected_provider,
    )
    already_cached_fallback = mgr.has_audio(actual_key)
    path = (
        mgr.get_audio_path(actual_key)
        if already_cached_fallback
        else mgr.save_audio(actual_key, audio_bytes, persist_remote=persist_remote)
    )

    if include_timestamps:
        if timing is not None:
            mgr.save_timing(actual_key, timing, persist_remote=persist_remote)
            timing = reproject_timing_for_captions(
                timing,
                clean_text,
                whiteboard_captions=whiteboard_captions,
            )
        elif already_cached_fallback:
            cached_t = mgr.get_timing(actual_key)
            if cached_t is not None:
                timing = reproject_timing_for_captions(
                    cached_t,
                    clean_text,
                    whiteboard_captions=whiteboard_captions,
                )

    return CachedAudioPart(
        text=clean_text,
        cache_key=actual_key,
        audio_path=path,
        audio_url=f"/api/v1/audio/{actual_key}.mp3",
        cached=already_cached_fallback,
        provider_used=actual_provider,
        voice_used=actual_voice,
        chars=len(clean_text),
        audio_timing=timing,
    )


def get_cached_slide_audio_bundle(
    student: StudentProfile,
    segment: Segment,
    slide_idx: int,
    total_slides: int,
    voice_name: str,
    speaking_rate: float = 1.0,
    provider: str = "default",
    lesson_title: str = "",
    archetype: Optional[str] = None,
    use_personalized: bool = True,
    cache: Optional[AudioCacheManager] = None,
) -> Optional[SlideAudioBundle]:
    """Return a ready-to-play SlideAudioBundle ONLY if all required parts are already cached."""
    mgr = cache or audio_cache
    prefix_text, core_text, suffix_text, _ = build_personalized_script(
        student=student,
        segment=segment,
        slide_idx=slide_idx,
        total_slides=total_slides,
        lesson_title=lesson_title,
        archetype=archetype,
    )

    core_part = get_cached_part_if_exists(
        text=core_text,
        voice_name=voice_name,
        speaking_rate=speaking_rate,
        provider=provider,
        cache=mgr,
    )
    if core_part is None or core_part.audio_path is None:
        return None

    if not use_personalized:
        return SlideAudioBundle(
            core=core_part,
            prefix=None,
            suffix=None,
            stitched_bytes=core_part.audio_path.read_bytes(),
        )

    prefix_part = get_cached_part_if_exists(
        text=prefix_text, voice_name=voice_name, speaking_rate=speaking_rate, provider=provider, cache=mgr
    )
    suffix_part = get_cached_part_if_exists(
        text=suffix_text, voice_name=voice_name, speaking_rate=speaking_rate, provider=provider, cache=mgr
    )
    if (
        prefix_part is None
        or prefix_part.audio_path is None
        or suffix_part is None
        or suffix_part.audio_path is None
    ):
        return None

    stitched = stitch_mp3_parts([
        prefix_part.audio_path.read_bytes(),
        core_part.audio_path.read_bytes(),
        suffix_part.audio_path.read_bytes(),
    ])
    return SlideAudioBundle(
        core=core_part,
        prefix=prefix_part,
        suffix=suffix_part,
        stitched_bytes=stitched,
    )


def build_slide_audio_bundle(
    tts_client: BaseTTSClient,
    student: StudentProfile,
    segment: Segment,
    slide_idx: int,
    total_slides: int,
    voice_name: str,
    speaking_rate: float = 1.0,
    lesson_title: str = "",
    archetype: Optional[str] = None,
    use_personalized: bool = True,
    cache: Optional[AudioCacheManager] = None,
    override_core_text: Optional[str] = None,
    whiteboard_captions: Optional[List[Dict[str, Any]]] = None,
) -> SlideAudioBundle:
    """Synthesize missing parts separately and stitch [Prefix] + [Core (O(1))] + [Suffix]."""
    mgr = cache or audio_cache
    prefix_text, core_text, suffix_text, _ = build_personalized_script(
        student=student,
        segment=segment,
        slide_idx=slide_idx,
        total_slides=total_slides,
        lesson_title=lesson_title,
        archetype=archetype,
    )
    if override_core_text and override_core_text.strip():
        core_text = override_core_text.strip()

    core_part = synthesize_cached_part(
        tts_client=tts_client,
        text=core_text,
        voice_name=voice_name,
        speaking_rate=speaking_rate,
        cache=mgr,
        include_timestamps=True,
        whiteboard_captions=whiteboard_captions,
        persist_remote=True,
    )
    core_bytes = core_part.audio_path.read_bytes() if core_part.audio_path else b""

    if not use_personalized:
        return SlideAudioBundle(
            core=core_part,
            prefix=None,
            suffix=None,
            stitched_bytes=core_bytes,
        )

    prefix_part = synthesize_cached_part(
        tts_client=tts_client,
        text=prefix_text,
        voice_name=voice_name,
        speaking_rate=speaking_rate,
        cache=mgr,
        persist_remote=False,
    )
    suffix_part = synthesize_cached_part(
        tts_client=tts_client,
        text=suffix_text,
        voice_name=voice_name,
        speaking_rate=speaking_rate,
        cache=mgr,
        persist_remote=False,
    )

    prefix_bytes = prefix_part.audio_path.read_bytes() if prefix_part.audio_path else b""
    suffix_bytes = suffix_part.audio_path.read_bytes() if suffix_part.audio_path else b""

    stitched = stitch_mp3_parts([prefix_bytes, core_bytes, suffix_bytes])
    return SlideAudioBundle(
        core=core_part,
        prefix=prefix_part,
        suffix=suffix_part,
        stitched_bytes=stitched,
    )
