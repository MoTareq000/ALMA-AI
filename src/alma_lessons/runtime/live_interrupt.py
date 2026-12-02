"""
Gemini Live Interrupt & Shared Memory
=====================================
Builds a bounded shared-memory system instruction from the student's profile,
lesson progress up to the exact interrupt point, and session dialogue history,
and mints single-use Gemini Live ephemeral tokens so Web/Mobile clients can
connect directly to Gemini Live without exposing server credentials.
"""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from google import genai
from google.genai import types

from ..classification import ArchetypeClassifier
from ..config import config
from ..storage.memory_store import LessonVersionRecord
from ..storage.session_repository import StudentSessionRecord
from ..storage.student_repository import StudentProfile

_MAX_PRIOR_SLIDES_CHARS = 2500
_MAX_RECENT_DIALOGUES = 6
_MAX_RECENT_CHECKPOINTS = 6


def _extract_section_text(blocks: List[Any], max_chars: int = 800) -> Tuple[str, Optional[str]]:
    """Extract readable prose and the first code snippet from a list of content blocks."""
    prose_parts: List[str] = []
    first_code: Optional[str] = None
    for blk in blocks:
        if getattr(blk, "type", None) == "code" and getattr(blk, "code", None):
            if first_code is None:
                first_code = blk.code
        elif getattr(blk, "text", None):
            prose_parts.append(blk.text)
        elif getattr(blk, "items", None):
            prose_parts.append("; ".join(blk.items))
    prose = " ".join(prose_parts).strip()
    if len(prose) > max_chars:
        prose = prose[: max_chars - 3].rstrip() + "..."
    return prose, first_code


def resolve_section_order_for_segment(
    lesson_version: LessonVersionRecord,
    segment_order: int,
    explicit_section_order: Optional[int] = None,
) -> int:
    """Resolve the topic/section order matching a segmented slide, defaulting safely to 1."""
    if explicit_section_order is not None and explicit_section_order >= 1:
        return explicit_section_order
    segmentation = getattr(lesson_version, "segmentation", None)
    if segmentation and segmentation.topics:
        for topic in segmentation.topics:
            if any(seg.order_in_lesson == segment_order for seg in topic.segments):
                return topic.order
    return 1


def build_live_shared_memory_prompt(
    lesson_version: LessonVersionRecord,
    student: StudentProfile,
    current_segment_order: int = 1,
    current_section_order: Optional[int] = None,
    paused_at_seconds: Optional[float] = None,
    session_record: Optional[StudentSessionRecord] = None,
    initial_question_hint: Optional[str] = None,
) -> Tuple[str, Dict[str, Any]]:
    """
    Build the Gemini Live system instruction seeded with student + lesson shared memory
    strictly up to the interrupt point (no future lesson spoilers).
    """
    content = lesson_version.content
    archetype = ArchetypeClassifier.classify(student)
    archetype_info = ArchetypeClassifier.get_info(archetype)

    active_struggles = [
        s for s in student.struggling_concepts
        if s.times_wrong > 0
    ]
    struggle_lines = []
    for s in active_struggles[:5]:
        misc = f" — last misconception: {s.last_misconception}" if s.last_misconception else ""
        struggle_lines.append(f"- {s.concept_label} (missed {s.times_wrong}x){misc}")

    lang_code = student.preferences.language if student.preferences else "en"
    lang_label = "Arabic" if lang_code == "ar" else "English"
    pacing = student.preferences.pacing if student.preferences else "standard"
    tone = student.preferences.tone if student.preferences else "encouraging"

    lines: List[str] = [
        "### ROLE & SPOKEN VOICE RULES",
        (
            f"You are ALMA, an encouraging, warm computer science voice tutor. "
            f"{student.first_name} just clicked Interrupt while listening to the lesson to talk with you live."
        ),
        (
            f"Respond in {lang_label}. Keep every spoken reply natural, conversational, and concise "
            f"(2 to 4 sentences unless {student.first_name} asks for a deeper walkthrough)."
        ),
        (
            "Do NOT read markdown symbols, bullet markers, or code fences aloud—describe code logic "
            "plainly as a human teacher speaking out loud. Stay strictly grounded in what has been taught "
            "so far and avoid spoiling upcoming slides. After answering, briefly ask if they want a follow-up "
            "or are ready to resume the lesson."
        ),
        (
            f"Adapt to their learning style ({archetype_info['name']}): {archetype_info['description']} "
            f"Preferred tone: {tone}; preferred pacing: {pacing}."
        ),
        "",
        "### STUDENT PROFILE & MASTERY MEMORY",
        (
            f"Name: {student.first_name} ({student.grade_level}) | Archetype: {archetype} | "
            f"Lessons completed: {student.lessons_completed} | Current streak: {student.current_streak}"
        ),
    ]
    if struggle_lines:
        lines.append("Known struggling concepts:")
        lines.extend(struggle_lines)
    else:
        lines.append("Known struggling concepts: None recorded yet.")

    lines.extend([
        "",
        f"### LESSON CONTEXT UP TO INTERRUPT POINT ({content.title} — {content.programming_language})",
    ])

    segments_included = 0
    current_segment_title: Optional[str] = None
    segmentation = getattr(lesson_version, "segmentation", None)

    if segmentation and segmentation.topics:
        all_slides = sorted(
            [seg for topic in segmentation.topics for seg in topic.segments],
            key=lambda s: s.order_in_lesson,
        )
        covered = [seg for seg in all_slides if seg.order_in_lesson <= current_segment_order]
        if not covered and all_slides:
            covered = [all_slides[0]]

        segments_included = len(covered)
        if covered:
            prior_slides = covered[:-1]
            current_slide = covered[-1]
            current_segment_title = current_slide.title

            if prior_slides:
                prior_chunks: List[str] = []
                used_chars = 0
                for seg in reversed(prior_slides):
                    snippet = seg.narration_text.strip()
                    if len(snippet) > 350:
                        snippet = snippet[:347].rstrip() + "..."
                    entry = f"- Slide {seg.order_in_lesson} ({seg.title}): {snippet}"
                    if used_chars + len(entry) > _MAX_PRIOR_SLIDES_CHARS:
                        break
                    prior_chunks.append(entry)
                    used_chars += len(entry)
                if prior_chunks:
                    lines.append("Earlier slides already heard by the student:")
                    lines.extend(reversed(prior_chunks))

            pause_note = (
                f" [Student paused at {paused_at_seconds:.1f}s]"
                if paused_at_seconds is not None else ""
            )
            lines.append(
                f"Current slide when interrupted — Slide {current_slide.order_in_lesson} "
                f"({current_slide.title}){pause_note}:"
            )
            lines.append(f"Narration: {current_slide.narration_text.strip()}")
            if current_slide.attached_code:
                code_lang = current_slide.attached_code_language or content.programming_language
                lines.append(f"On-screen {code_lang} code:\n{current_slide.attached_code.strip()}")
    else:
        cutoff_section = current_section_order or 1
        covered_sections = sorted(
            [sec for sec in content.sections if sec.order <= cutoff_section],
            key=lambda sec: sec.order,
        )
        if not covered_sections and content.sections:
            covered_sections = [content.sections[0]]
        segments_included = len(covered_sections)
        if covered_sections:
            current_segment_title = covered_sections[-1].title
            for sec in covered_sections:
                prose, code = _extract_section_text(sec.blocks)
                lines.append(f"- Section {sec.order} ({sec.title}): {prose}")
                if code and sec == covered_sections[-1]:
                    lines.append(f"Current section code:\n{code.strip()}")

    checkpoint_logs = session_record.checkpoint_logs if session_record else []
    dialogue_logs = session_record.dialogue_logs if session_record else []

    if checkpoint_logs or dialogue_logs:
        lines.extend(["", "### LIVE SESSION HISTORY"])
        if checkpoint_logs:
            lines.append("Recent checkpoint results in this session:")
            for cp in checkpoint_logs[-_MAX_RECENT_CHECKPOINTS:]:
                status = "Correct" if cp.is_correct else "Incorrect"
                misc = f" (misconception: {cp.detected_misconception})" if cp.detected_misconception else ""
                lines.append(f"- Section {cp.section_order}: {status}{misc}")
        if dialogue_logs:
            lines.append("Earlier Q&A turns in this session:")
            for dlg in dialogue_logs[-_MAX_RECENT_DIALOGUES:]:
                lines.append(f"- Student: {dlg.question.strip()}")
                lines.append(f"  ALMA: {dlg.spoken_answer.strip()}")

    if initial_question_hint and initial_question_hint.strip():
        lines.extend([
            "",
            f"### INITIAL QUESTION HINT\nThe student indicated: {initial_question_hint.strip()}",
        ])

    system_instruction = "\n".join(lines).strip()
    memory_summary = {
        "student_name": student.first_name,
        "archetype": archetype,
        "segments_included": segments_included,
        "current_segment_title": current_segment_title,
        "previous_dialogues_count": len(dialogue_logs),
        "checkpoint_logs_count": len(checkpoint_logs),
        "struggling_concepts_count": len(active_struggles),
        "system_instruction_chars": len(system_instruction),
    }
    return system_instruction, memory_summary


def mint_gemini_live_ephemeral_token(
    system_instruction: str,
    *,
    api_key: Optional[str] = None,
    model: Optional[str] = None,
    voice_name: Optional[str] = None,
    api_version: Optional[str] = None,
    session_ttl_minutes: Optional[int] = None,
    new_session_ttl_minutes: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Mint a single-use Gemini Live ephemeral auth token locked to the shared-memory
    system instruction so client apps can connect directly via WebSocket.
    """
    resolved_key = api_key if api_key is not None else config.gemini_api_key
    if not resolved_key or not resolved_key.strip():
        raise ValueError("GEMINI_API_KEY is not configured")

    raw_model = (model or config.gemini_live_model).strip()
    model_resource = raw_model if raw_model.startswith("models/") else f"models/{raw_model}"
    resolved_voice = (voice_name or config.gemini_live_voice).strip()
    resolved_api_version = (api_version or config.gemini_live_api_version).strip()
    resolved_session_ttl = (
        session_ttl_minutes
        if session_ttl_minutes is not None
        else config.gemini_live_session_ttl_minutes
    )
    resolved_new_ttl = (
        new_session_ttl_minutes
        if new_session_ttl_minutes is not None
        else config.gemini_live_new_session_ttl_minutes
    )

    now = datetime.now(timezone.utc)
    expire_time = now + timedelta(minutes=resolved_session_ttl)
    new_session_expire_time = now + timedelta(minutes=resolved_new_ttl)

    live_config = types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        system_instruction=system_instruction,
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(
                    voice_name=resolved_voice,
                )
            )
        ),
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        realtime_input_config=types.RealtimeInputConfig(
            activity_handling=types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS,
        ),
    )

    token_config = types.CreateAuthTokenConfig(
        uses=1,
        expire_time=expire_time,
        new_session_expire_time=new_session_expire_time,
        live_connect_constraints=types.LiveConnectConstraints(
            model=model_resource,
            config=live_config,
        ),
    )

    client = genai.Client(
        api_key=resolved_key,
        http_options={"api_version": resolved_api_version},
    )
    token = client.auth_tokens.create(config=token_config)

    ws_url = (
        f"wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage."
        f"{resolved_api_version}.GenerativeService.BidiGenerateContentConstrained"
        f"?access_token={token.name}"
    )

    client_setup_payload = {
        "setup": {
            "model": model_resource,
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {
                    "voiceConfig": {
                        "prebuiltVoiceConfig": {
                            "voiceName": resolved_voice,
                        }
                    }
                },
            },
            "inputAudioTranscription": {},
            "outputAudioTranscription": {},
        }
    }

    return {
        "ephemeral_token": token.name,
        "ws_url": ws_url,
        "model": model_resource,
        "api_version": resolved_api_version,
        "voice_name": resolved_voice,
        "expires_at": expire_time.isoformat(),
        "new_session_expires_at": new_session_expire_time.isoformat(),
        "client_setup_payload": client_setup_payload,
    }
