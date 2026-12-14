"""
Student Adaptive Runtime API
=============================
Endpoints that power the student-facing lesson experience:
personalized greetings, checkpoint diagnosis, and in-lesson Q&A.
Synchronized with ALMA's StudentLessonSession MongoDB schema.
"""

import uuid
from pydantic import BaseModel, Field
from fastapi import APIRouter, HTTPException, Depends
from ..security import verify_api_key, rate_limiter
from ..deps import get_llm_client

from ...storage import memory_store, student_repository, session_repository
from ...domain import LessonContent, Segment
from ...config import config
from ...tts import get_tts_client, build_slide_audio_bundle
from ...classification import ArchetypeClassifier
from ...segmentation import ensure_lesson_segmented
from ...runtime import (
    build_live_shared_memory_prompt,
    mint_gemini_live_ephemeral_token,
    resolve_section_order_for_segment,
)
from ..schemas import (
    StartLessonSessionRequest,
    StartLessonSessionResponse,
    PersonalizedWrapperResponse,
    CheckpointAnswerRequest,
    CheckpointAnswerResponse,
    AskAlmaRequest,
    AskAlmaResponse,
    SlideAudioRequest,
    SlideAudioBundleResponse,
    LiveInterruptStartRequest,
    LiveInterruptStartResponse,
    LiveInterruptEndRequest,
    LiveInterruptEndResponse,
)

router = APIRouter(
    prefix="/runtime",
    tags=["Student Runtime"],
    dependencies=[Depends(verify_api_key)]
)


class CompleteLessonSessionRequest(BaseModel):
    session_id: str
    student_id: str = Field(description="Unique student ID")


@router.get("/students/{student_id}")
def get_student(student_id: str):
    """Get a student's profile and learning history."""
    student = student_repository.get_student(student_id)
    if not student:
        raise HTTPException(status_code=404, detail=f"Student '{student_id}' not found")
    return student


@router.get("/sessions/{session_id}")
def get_session(session_id: str):
    """Get live runtime session status and checkpoint/dialogue logs."""
    record = session_repository.get_session(session_id)
    if not record:
        raise HTTPException(status_code=404, detail=f"Session '{session_id}' not found")
    return record


@router.post("/lessons/{lesson_id}/start", response_model=StartLessonSessionResponse)
def start_lesson(lesson_id: str, req: StartLessonSessionRequest):
    """
    Start a lesson session for a student.
    Generates a personalized greeting based on their name, streak, and past struggles,
    and initializes an active session document in MongoDB.
    """
    session = memory_store.lessons.get(lesson_id)
    if not session:
        raise HTTPException(status_code=404, detail=f"Lesson '{lesson_id}' not found")

    ensure_lesson_segmented(session, memory_store)
    curr = session.current_version
    content: LessonContent = curr.content

    student = student_repository.get_student(req.student_id)
    if not student:
        raise HTTPException(status_code=404, detail=f"Student '{req.student_id}' not found")

    # Build personalized greeting
    name = student.first_name
    streak = student.current_streak
    struggles = [s.concept_label for s in student.struggling_concepts if s.times_wrong >= 2]

    greeting_parts = [f"Hey {name}!"]
    if streak >= 3:
        greeting_parts.append(f"Awesome job on your {streak}-lesson streak.")
    else:
        greeting_parts.append("Ready to learn something new today?")
    if struggles:
        greeting_parts.append(f"Remember last time we worked with {struggles[0]}? Today's lesson will make that crystal clear.")

    prefix_text = " ".join(greeting_parts)
    wrapper = PersonalizedWrapperResponse(
        prefix_audio_text=prefix_text,
        suffix_audio_text=f"Let's dive in, {name}!",
        student_name=name,
        streak=streak,
        struggling_concepts_addressed=struggles
    )

    total_segments = 0
    est_duration = 15.0
    if curr.segmentation:
        total_segments = curr.segmentation.total_segments
        est_duration = curr.segmentation.est_total_duration_minutes

    session_id = f"sess_{uuid.uuid4().hex[:8]}"

    # Persist live student lesson session in MongoDB
    session_repository.create_session(
        session_id=session_id,
        student_id=student.student_id,
        lesson_id=lesson_id,
        personalized_greeting=prefix_text
    )

    return StartLessonSessionResponse(
        session_id=session_id,
        lesson_id=lesson_id,
        lesson_title=content.title,
        student=student,
        personalized_wrapper=wrapper,
        total_segments=total_segments,
        est_duration_minutes=est_duration,
        segmentation=curr.segmentation
    )


@router.post("/lessons/{lesson_id}/checkpoints/answer", response_model=CheckpointAnswerResponse)
def answer_checkpoint(lesson_id: str, req: CheckpointAnswerRequest):
    """
    Student answers a checkpoint question.
    Returns whether they're correct, any detected misconception,
    and either advances them or routes them to remediation content.
    Persists checkpoint telemetry in MongoDB student_lesson_sessions.
    """
    session = memory_store.lessons.get(lesson_id)
    if not session:
        raise HTTPException(status_code=404, detail=f"Lesson '{lesson_id}' not found")

    curr = session.current_version
    section = next((s for s in curr.content.sections if s.order == req.section_order), None)
    if not section:
        raise HTTPException(status_code=404, detail=f"Section {req.section_order} not found")

    diag = section.diagnostic_check
    if not diag:
        raise HTTPException(status_code=400, detail="This section has no diagnostic checkpoint")

    chosen = (req.selected_option or req.selected_answer or req.student_answer_text or "").strip()
    is_correct = chosen.lower() == diag.correct_answer.strip().lower()

    misconception = None
    if not is_correct and diag.misconception_map:
        misconception = diag.misconception_map.get(chosen)

    student = student_repository.get_student(req.student_id)
    if not student:
        raise HTTPException(status_code=404, detail=f"Student '{req.student_id}' not found")

    concept_id = getattr(diag, "concept_tag", None) or f"section_{section.order}_concept"

    # Update student mastery tracking
    student_repository.record_checkpoint_result(
        student_id=student.student_id,
        concept_id=concept_id,
        concept_label=section.title,
        is_correct=is_correct,
        misconception=misconception
    )

    # Persist in student_lesson_sessions collection
    session_repository.log_checkpoint(
        session_id=req.session_id,
        section_order=req.section_order,
        selected_answer=chosen,
        is_correct=is_correct,
        detected_misconception=misconception,
        routed_to_remediation=not is_correct
    )

    if is_correct:
        return CheckpointAnswerResponse(
            is_correct=True,
            explanation=diag.explanation,
            detected_misconception=None,
            action="CONTINUE",
            remediation_blocks=None,
            current_streak=student.current_streak,
            feedback_message=f"Spot-on, {student.first_name}! {diag.explanation}"
        )

    # Wrong answer → route to remediation
    fb = f"Not quite, {student.first_name}."
    if misconception:
        fb += f" Note: {misconception}."
    fb += f" {diag.explanation}"

    return CheckpointAnswerResponse(
        is_correct=False,
        explanation=diag.explanation,
        detected_misconception=misconception,
        action="ROUTE_TO_REMEDIATION",
        remediation_blocks=section.remediation_blocks if section.remediation_blocks else [],
        current_streak=0,
        feedback_message=fb
    )


@router.post("/lessons/{lesson_id}/ask-alma", response_model=AskAlmaResponse, dependencies=[Depends(rate_limiter)])
def ask_alma(lesson_id: str, req: AskAlmaRequest):
    """Student asks a question — ALMA answers using the LLM grounded in the current section and logs dialogue."""
    session = memory_store.lessons.get(lesson_id)
    if not session:
        raise HTTPException(status_code=404, detail=f"Lesson '{lesson_id}' not found")

    curr = session.current_version
    section = next((s for s in curr.content.sections if s.order == req.current_section_order), None)
    sec_title = section.title if section else "this concept"

    student = student_repository.get_student(req.student_id)
    if not student:
        raise HTTPException(status_code=404, detail=f"Student '{req.student_id}' not found")
    name = student.first_name

    # Find a relevant code block and prose context from the section
    ref_code = None
    prose_context = ""
    if section:
        prose_parts = []
        for b in section.blocks:
            if b.type == "code" and b.code and ref_code is None:
                ref_code = b.code
            elif b.text:
                prose_parts.append(b.text)
        prose_context = "\n".join(prose_parts)[:1200]

    # Call configured LLM grounded in section context; fallback gracefully if offline/unconfigured
    spoken_answer = ""
    try:
        llm_client = get_llm_client()
        tutor_prompt = (
            f"You are ALMA, a friendly computer science tutor helping {name} ({student.grade_level}).\n"
            f"Lesson: {curr.content.title} ({curr.content.programming_language})\n"
            f"Current Section: {sec_title}\n"
            f"Section Explanation:\n{prose_context}\n"
            f"Section Code:\n{ref_code or 'None'}\n\n"
            f"Student Question: {req.question_text}\n\n"
            f"Answer directly, concisely (2-4 sentences), and encouragingly using only concepts from this lesson."
        )
        llm_resp = llm_client.generate(prompt=tutor_prompt, json_mode=False, temperature=0.3, max_tokens=300)
        spoken_answer = (llm_resp.content or "").strip()
    except Exception:
        spoken_answer = ""

    if not spoken_answer:
        spoken_answer = (
            f"Great question, {name}! In '{sec_title}', focus on how each instruction updates the program state step by step."
        )

    # Persist dialogue in MongoDB
    session_repository.log_dialogue(
        session_id=req.session_id,
        section_order=req.current_section_order,
        question=req.question_text,
        spoken_answer=spoken_answer
    )

    return AskAlmaResponse(
        student_name=name,
        question=req.question_text,
        spoken_answer=spoken_answer,
        referenced_code=ref_code
    )


@router.post("/lessons/{lesson_id}/complete")
def complete_lesson(lesson_id: str, req: CompleteLessonSessionRequest):
    """Mark a student's lesson session completed and increment their completed count."""
    record = session_repository.complete_session(req.session_id)
    if not record:
        raise HTTPException(status_code=404, detail=f"Session '{req.session_id}' not found")

    student = student_repository.get_student(req.student_id)
    if not student:
        raise HTTPException(status_code=404, detail=f"Student '{req.student_id}' not found")

    if hasattr(student_repository, "increment_lessons_completed"):
        try:
            student_repository.increment_lessons_completed(req.student_id, lesson_id=lesson_id)
        except TypeError:
            student_repository.increment_lessons_completed(req.student_id)

    return {
        "status": "completed",
        "session_id": req.session_id,
        "completed_at": record.completed_at
    }


@router.post("/lessons/{lesson_id}/segments/{segment_order}/audio", response_model=SlideAudioBundleResponse)
def get_slide_audio_bundle(lesson_id: str, segment_order: int, req: SlideAudioRequest):
    """Return separate [prefix, core (O(1) cached), suffix] audio URLs for sequential client playback."""
    session = memory_store.lessons.get(lesson_id)
    if not session:
        raise HTTPException(status_code=404, detail=f"Lesson '{lesson_id}' not found")

    ensure_lesson_segmented(session, memory_store)
    curr = session.current_version
    if not curr or not curr.segmentation or not curr.segmentation.topics:
        raise HTTPException(status_code=400, detail="Lesson has no segmented topics")

    all_slides = [s for t in curr.segmentation.topics for s in t.segments]
    slide_idx = next((i for i, s in enumerate(all_slides) if s.order_in_lesson == segment_order), None)
    if slide_idx is None:
        if not (req.narration_text and req.narration_text.strip()):
            raise HTTPException(status_code=404, detail=f"Segment #{segment_order} not found")
        clean_override = req.narration_text.strip()
        target_segment = Segment(
            topic_title=curr.content.title,
            order_in_topic=1,
            order_in_lesson=segment_order,
            title=f"{curr.content.title} - Part {segment_order}",
            narration_text=clean_override,
            word_count=len(clean_override.split()),
            est_seconds=max(5.0, round(len(clean_override.split()) / 2.5, 1)),
        )
        effective_slide_idx = max(0, segment_order - 1)
        effective_total_slides = max(len(all_slides), segment_order, 1)
    else:
        target_segment = all_slides[slide_idx]
        effective_slide_idx = slide_idx
        effective_total_slides = len(all_slides)

    student = student_repository.get_student(req.student_id)
    if not student:
        raise HTTPException(status_code=404, detail=f"Student '{req.student_id}' not found")

    tts_client = get_tts_client(provider=req.provider)
    voice_name = tts_client.resolve_voice(req.voice_name or config.tts_voice_name)
    archetype = ArchetypeClassifier.classify(student)

    bundle = build_slide_audio_bundle(
        tts_client=tts_client,
        student=student,
        segment=target_segment,
        slide_idx=effective_slide_idx,
        total_slides=effective_total_slides,
        voice_name=voice_name,
        speaking_rate=req.speaking_rate,
        lesson_title=curr.content.title,
        archetype=archetype,
        use_personalized=req.use_personalized,
        override_core_text=req.narration_text,
        whiteboard_captions=req.whiteboard_captions,
    )

    return SlideAudioBundleResponse(
        segment_order=segment_order,
        core_text=bundle.core.text,
        core_audio_url=bundle.core.audio_url,
        core_cached=bundle.core.cached,
        core_provider=bundle.core.provider_used,
        audio_timing=bundle.core.audio_timing,
        prefix_text=bundle.prefix.text if bundle.prefix else None,
        prefix_audio_url=bundle.prefix.audio_url if bundle.prefix else None,
        prefix_cached=bundle.prefix.cached if bundle.prefix else True,
        suffix_text=bundle.suffix.text if bundle.suffix else None,
        suffix_audio_url=bundle.suffix.audio_url if bundle.suffix else None,
        suffix_cached=bundle.suffix.cached if bundle.suffix else True,
        newly_synthesized_chars=bundle.newly_synthesized_chars,
    )


@router.post(
    "/lessons/{lesson_id}/live-interrupt/start",
    response_model=LiveInterruptStartResponse,
    dependencies=[Depends(rate_limiter)],
)
def start_live_interrupt(lesson_id: str, req: LiveInterruptStartRequest):
    """
    Start a NotebookLM-style Gemini Live voice interrupt.
    Builds shared memory from the student's profile, lesson history up to the exact
    interrupt slide, and session logs, then mints a single-use ephemeral token.
    """
    session = memory_store.lessons.get(lesson_id)
    if not session:
        raise HTTPException(status_code=404, detail=f"Lesson '{lesson_id}' not found")

    student = student_repository.get_student(req.student_id)
    if not student:
        raise HTTPException(status_code=404, detail=f"Student '{req.student_id}' not found")

    session_record = session_repository.get_session(req.session_id) if req.session_id else None
    curr = session.current_version

    system_instruction, memory_summary = build_live_shared_memory_prompt(
        lesson_version=curr,
        student=student,
        current_segment_order=req.current_segment_order,
        current_section_order=req.current_section_order,
        paused_at_seconds=req.paused_at_seconds,
        session_record=session_record,
        initial_question_hint=req.initial_question_hint,
    )

    try:
        token_data = mint_gemini_live_ephemeral_token(
            system_instruction=system_instruction,
            voice_name=req.voice_name,
        )
    except ValueError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Failed to mint Gemini Live token: {e}")

    return LiveInterruptStartResponse(
        interrupt_id=f"live_{uuid.uuid4().hex[:8]}",
        ephemeral_token=token_data["ephemeral_token"],
        ws_url=token_data["ws_url"],
        model=token_data["model"],
        api_version=token_data["api_version"],
        voice_name=token_data["voice_name"],
        expires_at=token_data["expires_at"],
        new_session_expires_at=token_data["new_session_expires_at"],
        memory_summary=memory_summary,
        client_setup_payload=token_data["client_setup_payload"],
    )


@router.post(
    "/lessons/{lesson_id}/live-interrupt/end",
    response_model=LiveInterruptEndResponse,
)
def end_live_interrupt(lesson_id: str, req: LiveInterruptEndRequest):
    """
    Persist conversation transcripts from a Gemini Live interrupt back into
    MongoDB student_lesson_sessions so shared memory spans future interrupts.
    """
    session = memory_store.lessons.get(lesson_id)
    if not session:
        raise HTTPException(status_code=404, detail=f"Lesson '{lesson_id}' not found")

    student = student_repository.get_student(req.student_id)
    if not student:
        raise HTTPException(status_code=404, detail=f"Student '{req.student_id}' not found")

    session_record = session_repository.get_session(req.session_id)
    if not session_record:
        raise HTTPException(status_code=404, detail=f"Session '{req.session_id}' not found")

    section_order = resolve_section_order_for_segment(
        lesson_version=session.current_version,
        segment_order=req.current_segment_order,
        explicit_section_order=req.current_section_order,
    )

    turns_saved = 0
    latest_record = session_record
    for turn in req.turns:
        q = turn.student_text.strip()
        a = turn.alma_text.strip()
        if not q and not a:
            continue
        updated = session_repository.log_dialogue(
            session_id=req.session_id,
            section_order=section_order,
            question=q or "[Voice interrupt]",
            spoken_answer=a or "[Voice response]",
        )
        if updated:
            latest_record = updated
        turns_saved += 1

    return LiveInterruptEndResponse(
        status="saved",
        session_id=req.session_id,
        turns_saved=turns_saved,
        total_dialogue_logs=len(latest_record.dialogue_logs),
    )
