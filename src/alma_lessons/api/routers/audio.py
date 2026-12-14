import logging
from pathlib import Path
from typing import Optional
from fastapi import APIRouter, HTTPException, Depends
from fastapi.responses import FileResponse

from ...config import config
from ...storage import memory_store
from ...segmentation import ensure_lesson_segmented
from ...tts import audio_cache, get_tts_client, synthesize_cached_part
from ..security import verify_api_key, rate_limiter

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Audio & Voice"])


@router.get("/audio/{filename}")
def stream_audio(filename: str):
    """Stream a cached MP3 audio file (hydrating from GridFS if not on local disk)."""
    # Prevent directory traversal
    clean_name = Path(filename).name
    if not clean_name.endswith(".mp3"):
        raise HTTPException(status_code=400, detail="Invalid audio file format")

    cache_key = clean_name[:-4]
    file_path = audio_cache.get_audio_path(cache_key)
    if file_path is None or not file_path.is_file():
        raise HTTPException(status_code=404, detail="Audio file not found")

    return FileResponse(
        path=file_path,
        media_type="audio/mpeg",
        filename=clean_name,
    )


@router.post("/lessons/{lesson_id}/synthesize-audio", dependencies=[Depends(verify_api_key), Depends(rate_limiter)])
def synthesize_lesson_audio(
    lesson_id: str,
    provider: Optional[str] = None,
    voice_name: Optional[str] = None,
    speaking_rate: Optional[float] = None,
):
    """Synthesize frozen core voice narration for all segments of an approved lesson."""
    session = memory_store.lessons.get(lesson_id)
    if not session:
        raise HTTPException(status_code=404, detail=f"Lesson '{lesson_id}' not found")

    ensure_lesson_segmented(session, memory_store)
    version = session.current_version
    if not version or not version.segmentation or not version.segmentation.topics:
        raise HTTPException(status_code=400, detail="Lesson has no segmented topics to synthesize")

    tts_client = get_tts_client(provider=provider)
    chosen_voice = tts_client.resolve_voice(voice_name or config.tts_voice_name)
    chosen_rate = speaking_rate if speaking_rate is not None else config.tts_speaking_rate
    synthesized_count = 0
    cached_count = 0

    for topic_seg in version.segmentation.topics:
        for seg in topic_seg.segments:
            text = seg.narration_text.strip()
            if not text:
                continue

            try:
                part = synthesize_cached_part(
                    tts_client=tts_client,
                    text=text,
                    voice_name=chosen_voice,
                    speaking_rate=chosen_rate,
                )
            except Exception as err:
                logger.error("Failed to synthesize segment audio: %s", err)
                raise HTTPException(status_code=500, detail=f"TTS synthesis failed: {err}")

            if part.cached:
                cached_count += 1
            else:
                synthesized_count += 1

            seg.audio_file = f"{part.cache_key}.mp3"
            seg.audio_url = part.audio_url

    # Persist updated session
    if hasattr(memory_store, "_persist"):
        memory_store._persist(session)

    return {
        "status": "success",
        "lesson_id": lesson_id,
        "voice": chosen_voice,
        "total_segments": sum(len(t.segments) for t in version.segmentation.topics),
        "synthesized_count": synthesized_count,
        "cached_count": cached_count,
    }

