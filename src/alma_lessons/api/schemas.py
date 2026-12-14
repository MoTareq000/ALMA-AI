"""
API Request & Response Schemas
===============================
Pydantic models that define what the API accepts and returns.
"""

from typing import List, Dict, Any, Optional, Union
from datetime import datetime
from pydantic import BaseModel, Field

from ..domain import (
    LessonSpec,
    LessonContent,
    Section,
    Block,
    LessonSegmentation,
)
from ..storage import StudentProfile


# ── Lesson Generation ────────────────────────────────────────────────

class LessonCreateRequest(BaseModel):
    """What the teacher submits to generate a lesson."""
    spec: LessonSpec
    provider: Optional[str] = Field(default="gemini", description="LLM provider: gemini, groq, or openrouter")
    model: Optional[str] = Field(default=None, description="Specific model name (leave empty to use provider default)")
    course_id: Optional[str] = Field(default=None, description="Optional Course ObjectId")
    module_id: Optional[str] = Field(default=None, description="Optional Module ObjectId")
    created_by: Optional[str] = Field(default=None, description="Optional Teacher ObjectId")

    model_config = {
        "json_schema_extra": {
            "example": {
                "spec": {
                    "subject": "Computer Science",
                    "topic": "For Loops in Python",
                    "programming_language": "Python",
                    "grade_level": "Grade 8",
                    "learning_objectives": [
                        "Understand loop repetition syntax with range()",
                        "Trace loop variables across iterations"
                    ],
                    "target_duration_minutes": 15
                },
                "provider": "gemini",
                "model": "gemini-2.5-flash-lite"
            }
        }
    }


class FlatLessonGenerationRequest(BaseModel):
    """Flat request payload matching ALMA frontend / Postman POST /lesson-generations."""
    topic: str = Field(..., min_length=2, max_length=200)
    subject: str = Field(default="Computer Science")
    programming_language: str = Field(default="Python")
    grade_level: str = Field(default="Grade 8")
    desired_depth: Optional[str] = Field(default="standard")
    target_duration_minutes: Optional[int] = Field(default=15)
    duration: Optional[int] = Field(default=None)
    objectives: List[str] = Field(default_factory=list)
    learning_objectives: Optional[List[str]] = Field(default=None)
    prerequisites: Optional[Union[str, List[str]]] = Field(default=None)
    curriculum_standard: Optional[str] = Field(default=None)
    scope_constraints: Optional[str] = Field(default=None)
    special_instructions: Optional[str] = Field(default=None)
    reference_notes: Optional[str] = Field(default=None)
    course_id: Optional[str] = Field(default=None)
    module_id: Optional[str] = Field(default=None)
    requested_by: Optional[str] = Field(default=None)
    provider: Optional[str] = Field(default="gemini")
    model: Optional[str] = Field(default=None)
    test_mode: bool = Field(default=False)
    max_slides: Optional[int] = Field(default=None)
    whiteboard_generation: Optional[Dict[str, Any]] = Field(default=None)

    def to_lesson_create_request(self) -> LessonCreateRequest:
        raw_objs = self.objectives or self.learning_objectives or [f"Understand {self.topic}"]
        depth_raw = (self.desired_depth or "standard").strip().lower()
        if depth_raw in ("introductory", "basic"):
            depth = "basic"
        elif depth_raw in ("comprehensive", "advanced", "deep"):
            depth = "deep"
        else:
            depth = "standard"

        if isinstance(self.prerequisites, list):
            prereqs = [p.strip() for p in self.prerequisites if p and p.strip()]
        elif isinstance(self.prerequisites, str):
            prereqs = [p.strip() for p in self.prerequisites.replace("\n", ",").split(",") if p.strip()]
        else:
            prereqs = []

        curriculum_refs = [self.curriculum_standard.strip()] if self.curriculum_standard and self.curriculum_standard.strip() else []
        instructions_parts = [p.strip() for p in (self.special_instructions, self.reference_notes) if p and p.strip()]

        spec = LessonSpec(
            subject=self.subject,
            topic=self.topic.strip(),
            programming_language=self.programming_language,
            grade_level=self.grade_level,
            learning_objectives=raw_objs,
            desired_depth=depth,
            prerequisites=prereqs,
            curriculum_references=curriculum_refs,
            curriculum_scope_notes=self.scope_constraints.strip() if self.scope_constraints and self.scope_constraints.strip() else None,
            additional_instructions="\n\n".join(instructions_parts) if instructions_parts else None,
            target_duration_minutes=self.target_duration_minutes or self.duration or 15,
            test_mode=self.test_mode,
            max_slides=self.max_slides,
            course_id=self.course_id,
            module_id=self.module_id,
            created_by=self.requested_by,
        )
        return LessonCreateRequest(
            spec=spec,
            provider=self.provider or "gemini",
            model=self.model,
            course_id=self.course_id,
            module_id=self.module_id,
            created_by=self.requested_by,
        )


class LessonSummaryResponse(BaseModel):
    """Lightweight lesson card for dashboard listing."""
    lesson_id: str
    title: str
    topic: str
    programming_language: str
    grade_level: str
    target_duration_minutes: int
    current_version_no: int
    current_state: str
    versions_count: int
    course_id: Optional[str] = None
    module_id: Optional[str] = None
    created_at: Union[datetime, str]


class LessonFullResponse(BaseModel):
    """Complete lesson data: content + validation + segmentation."""
    lesson_id: str
    spec: LessonSpec
    current_version_no: int
    approved_version_no: Optional[int] = None
    current_state: str
    content: LessonContent
    validation_report: Optional[Dict[str, Any]] = None
    segmentation: Optional[LessonSegmentation] = None
    course_id: Optional[str] = None
    module_id: Optional[str] = None
    created_by: Optional[str] = None
    created_at: Union[datetime, str]


# ── Teacher Actions ──────────────────────────────────────────────────

class TeacherEditRequest(BaseModel):
    """Teacher modifies lesson content (creates a new version)."""
    title: str
    sections: List[Section]
    introduction: Optional[List[Block]] = None
    conclusion: Optional[List[Block]] = None


class ApproveLessonRequest(BaseModel):
    acknowledged_warnings: List[str] = Field(default_factory=list)


class RejectLessonRequest(BaseModel):
    rejection_reason: str = Field(default="Content scope unsuitable")


class RegenerateLessonRequest(BaseModel):
    """Teacher requests AI to re-generate the lesson with guidance notes."""
    teacher_feedback: str = Field(..., description="What should the AI improve or change")
    provider: Optional[str] = "gemini"
    model: Optional[str] = None


# ── Background Job Tracking ──────────────────────────────────────────

class JobStatusResponse(BaseModel):
    """Status of a background generation/regeneration job."""
    job_id: str
    lesson_id: Optional[str] = None
    topic: Optional[str] = None
    programming_language: Optional[str] = "Python"
    grade_level: Optional[str] = "Grade 8"
    model: Optional[str] = None
    course_id: Optional[str] = None
    module_id: Optional[str] = None
    requested_by: Optional[str] = None
    status: str
    current_step: str
    progress_percent: float
    step_message: str
    error: Optional[str] = None
    created_at: Union[datetime, str]
    completed_at: Optional[Union[datetime, str]] = None


# ── Curriculum ───────────────────────────────────────────────────────

class CurriculumExtractResponse(BaseModel):
    raw_text_length: int
    extracted_metadata: Dict[str, Any]
    suggested_spec: LessonSpec


# ── Student Runtime ──────────────────────────────────────────────────

class StartLessonSessionRequest(BaseModel):
    student_id: str = Field(description="Unique student ID")


class PersonalizedWrapperResponse(BaseModel):
    prefix_audio_text: str
    suffix_audio_text: Optional[str] = None
    student_name: str
    streak: int
    struggling_concepts_addressed: List[str] = Field(default_factory=list)


class StartLessonSessionResponse(BaseModel):
    session_id: str
    lesson_id: str
    lesson_title: str
    student: StudentProfile
    personalized_wrapper: PersonalizedWrapperResponse
    total_segments: int
    est_duration_minutes: float
    segmentation: Optional[LessonSegmentation] = None


class CheckpointAnswerRequest(BaseModel):
    session_id: str
    student_id: str = Field(description="Unique student ID")
    section_order: int
    selected_option: Optional[str] = None
    selected_answer: Optional[str] = None
    student_answer_text: Optional[str] = None


class CheckpointAnswerResponse(BaseModel):
    is_correct: bool
    explanation: str
    detected_misconception: Optional[str] = None
    action: str = Field(description="'CONTINUE' or 'ROUTE_TO_REMEDIATION'")
    remediation_blocks: Optional[List[Block]] = None
    current_streak: int
    feedback_message: str


class AskAlmaRequest(BaseModel):
    session_id: str
    student_id: str = Field(description="Unique student ID")
    current_section_order: int
    question_text: str


class AskAlmaResponse(BaseModel):
    student_name: str
    question: str
    spoken_answer: str
    referenced_code: Optional[str] = None


class SlideAudioRequest(BaseModel):
    student_id: str = Field(description="Unique student ID")
    provider: Optional[str] = Field(default=None, description="TTS provider (e.g. elevenlabs, edge, gtts, fake)")
    voice_name: Optional[str] = Field(default=None, description="Voice ID or name")
    speaking_rate: float = Field(default=1.0, ge=0.7, le=1.5)
    use_personalized: bool = Field(default=True, description="Include dynamic student prefix/suffix wrappers")
    narration_text: Optional[str] = Field(default=None, description="Exact compiled whiteboard/segment narration script to synthesize")
    narration_script_hash: Optional[str] = Field(default=None)
    audio_timing_version: Optional[int] = Field(default=None)
    whiteboard_captions: Optional[List[Dict[str, Any]]] = Field(
        default=None,
        description="Compiled whiteboard draw_caption cues with scene_id and text",
    )


class SlideAudioBundleResponse(BaseModel):
    segment_order: int
    core_text: str
    core_audio_url: str
    core_cached: bool
    core_provider: str
    audio_timing: Optional[Dict[str, Any]] = None
    prefix_text: Optional[str] = None
    prefix_audio_url: Optional[str] = None
    prefix_cached: bool = True
    suffix_text: Optional[str] = None
    suffix_audio_url: Optional[str] = None
    suffix_cached: bool = True
    newly_synthesized_chars: int = 0


# ── Gemini Live Interrupt (Option 1: Ephemeral Token) ─────────────────

class LiveInterruptStartRequest(BaseModel):
    session_id: Optional[str] = None
    student_id: str = Field(description="Unique student ID")
    current_segment_order: int = Field(default=1, ge=1)
    current_section_order: Optional[int] = Field(default=None, ge=1)
    paused_at_seconds: Optional[float] = Field(default=None, ge=0.0)
    voice_name: Optional[str] = None
    initial_question_hint: Optional[str] = None


class LiveInterruptStartResponse(BaseModel):
    interrupt_id: str
    ephemeral_token: str
    ws_url: str
    model: str
    api_version: str
    voice_name: str
    expires_at: str
    new_session_expires_at: str
    memory_summary: Dict[str, Any]
    client_setup_payload: Dict[str, Any]


class LiveInterruptTurn(BaseModel):
    student_text: str = Field(default="")
    alma_text: str = Field(default="")


class LiveInterruptEndRequest(BaseModel):
    session_id: str
    student_id: str = Field(description="Unique student ID")
    current_segment_order: int = Field(default=1, ge=1)
    current_section_order: Optional[int] = Field(default=None, ge=1)
    interrupt_id: Optional[str] = None
    turns: List[LiveInterruptTurn] = Field(default_factory=list)
    duration_seconds: Optional[float] = Field(default=None, ge=0.0)


class LiveInterruptEndResponse(BaseModel):
    status: str = "saved"
    session_id: str
    turns_saved: int
    total_dialogue_logs: int
