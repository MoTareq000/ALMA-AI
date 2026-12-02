import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

src_path = str(Path(__file__).parent.parent / "src")
if src_path not in sys.path:
    sys.path.insert(0, src_path)

from alma_lessons.config import config  # noqa: E402
from alma_lessons.domain import (  # noqa: E402
    Block,
    LessonContent,
    LessonSegmentation,
    LessonSpec,
    Section,
    Segment,
    TopicSegmentation,
)
from alma_lessons.main import app  # noqa: E402
from alma_lessons.api.security import rate_limiter  # noqa: E402
from alma_lessons.runtime import (  # noqa: E402
    build_live_shared_memory_prompt,
    mint_gemini_live_ephemeral_token,
    render_live_interrupt_widget_html,
)
from alma_lessons.storage import (  # noqa: E402
    CheckpointLog,
    ConceptMasteryItem,
    DialogueLog,
    StudentPreferences,
    StudentProfile,
    StudentSessionRecord,
    memory_store,
    session_repository,
    student_repository,
)


def _create_segmented_lesson():
    spec = LessonSpec(
        topic="For Loops",
        programming_language="Python",
        grade_level="Grade 8",
        learning_objectives=["Use range() in a for loop"],
    )
    content = LessonContent(
        title="For Loops in Python",
        programming_language="Python",
        grade_level="Grade 8",
        sections=[
            Section(
                order=1,
                title="Counting with range()",
                purpose="Teach range(start, stop)",
                blocks=[Block(type="paragraph", text="Loops repeat instructions.")],
            ),
            Section(
                order=2,
                title="Nested Loops",
                purpose="Combine loops inside loops",
                blocks=[Block(type="paragraph", text="Nested loops use outer and inner variables.")],
            ),
        ],
    )
    segmentation = LessonSegmentation(
        lesson_title="For Loops in Python",
        total_segments=3,
        est_total_duration_minutes=4.0,
        topics=[
            TopicSegmentation(
                topic_title="Counting with range()",
                order=1,
                purpose="Teach range",
                segments=[
                    Segment(
                        topic_title="Counting with range()",
                        order_in_topic=1,
                        order_in_lesson=1,
                        title="Why Loops Matter",
                        narration_text="Loops let us repeat tasks cleanly without copy-pasting.",
                        word_count=9,
                        est_seconds=5.0,
                    ),
                    Segment(
                        topic_title="Counting with range()",
                        order_in_topic=2,
                        order_in_lesson=2,
                        title="Using range(1, 5)",
                        narration_text="range(1, 5) produces 1, 2, 3, and 4—stopping right before 5.",
                        word_count=12,
                        est_seconds=6.0,
                        attached_code="for i in range(1, 5):\n    print(i)",
                        attached_code_language="python",
                    ),
                ],
            ),
            TopicSegmentation(
                topic_title="Nested Loops",
                order=2,
                purpose="Combine loops",
                segments=[
                    Segment(
                        topic_title="Nested Loops",
                        order_in_topic=1,
                        order_in_lesson=3,
                        title="Secret Future Grid Loop",
                        narration_text="SECRET_FUTURE_SPOILER nested grid explanation.",
                        word_count=5,
                        est_seconds=4.0,
                    ),
                ],
            ),
        ],
    )
    return memory_store.create_lesson(spec=spec, content=content, segmentation=segmentation)


def _create_student(student_id: str) -> StudentProfile:
    student = StudentProfile(
        student_id=student_id,
        first_name="Nadia",
        last_name="Kamel",
        email=f"{student_id}@alma.edu",
        student_code=f"STD-{student_id}",
        grade_level="Grade 8",
        lessons_completed=3,
        current_streak=2,
        struggling_concepts=[
            ConceptMasteryItem(
                concept_id="python.loops.range",
                concept_label="range() stop boundary",
                times_tested=3,
                times_correct=1,
                times_wrong=2,
                last_misconception="Thought range(1, 5) prints 5 too",
            )
        ],
        preferences=StudentPreferences(pacing="slow", tone="encouraging", language="en"),
    )
    return student_repository.create_student(student)


def test_build_live_shared_memory_prompt_bounds_future_slides_and_includes_history():
    lesson = _create_segmented_lesson()
    student = _create_student("live_mem_student_1")
    sess_record = StudentSessionRecord(
        session_id="sess_live_mem_1",
        student_id=student.student_id,
        lesson_id=lesson.lesson_id,
        checkpoint_logs=[
            CheckpointLog(
                section_order=1,
                selected_answer="1..5",
                is_correct=False,
                detected_misconception="Included stop value",
                routed_to_remediation=True,
            )
        ],
        dialogue_logs=[
            DialogueLog(
                section_order=1,
                question="Does range start at zero by default?",
                spoken_answer="Yes, when you pass one number like range(5), it starts at 0.",
            )
        ],
    )

    try:
        prompt, summary = build_live_shared_memory_prompt(
            lesson_version=lesson.current_version,
            student=student,
            current_segment_order=2,
            paused_at_seconds=3.4,
            session_record=sess_record,
            initial_question_hint="Why didn't 5 print?",
        )

        # Includes profile, struggles, current slide code, checkpoint & dialogue memory
        assert "Nadia" in prompt
        assert "range() stop boundary" in prompt
        assert "Thought range(1, 5) prints 5 too" in prompt
        assert "Slide 1 (Why Loops Matter)" in prompt
        assert "Slide 2 (Using range(1, 5)) [Student paused at 3.4s]" in prompt
        assert "for i in range(1, 5):" in prompt
        assert "Included stop value" in prompt
        assert "Does range start at zero by default?" in prompt
        assert "Why didn't 5 print?" in prompt

        # Strictly excludes future slide content after interrupt point
        assert "Secret Future Grid Loop" not in prompt
        assert "SECRET_FUTURE_SPOILER" not in prompt

        assert summary["student_name"] == "Nadia"
        assert summary["segments_included"] == 2
        assert summary["current_segment_title"] == "Using range(1, 5)"
        assert summary["previous_dialogues_count"] == 1
        assert summary["checkpoint_logs_count"] == 1
        assert summary["struggling_concepts_count"] == 1
    finally:
        memory_store.lessons.pop(lesson.lesson_id, None)


def test_mint_gemini_live_ephemeral_token_config_and_missing_key():
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        mint_gemini_live_ephemeral_token("You are ALMA", api_key="")

    captured = {}

    class _FakeAuthTokens:
        def create(self, *, config):
            captured["token_config"] = config
            return SimpleNamespace(name="auth_tokens/mock_ephemeral_123")

    class _FakeClient:
        def __init__(self, *, api_key, http_options):
            captured["api_key"] = api_key
            captured["http_options"] = http_options
            self.auth_tokens = _FakeAuthTokens()

    with patch("alma_lessons.runtime.live_interrupt.genai.Client", _FakeClient):
        result = mint_gemini_live_ephemeral_token(
            "Shared memory instructions",
            api_key="test-gemini-key",
            model="gemini-2.5-flash-native-audio-preview-12-2025",
            voice_name="Kore",
            api_version="v1alpha",
        )

    assert captured["api_key"] == "test-gemini-key"
    assert captured["http_options"] == {"api_version": "v1alpha"}
    token_cfg = captured["token_config"]
    assert token_cfg.uses == 1
    live_cfg = token_cfg.live_connect_constraints.config
    assert live_cfg.system_instruction == "Shared memory instructions"
    assert live_cfg.speech_config.voice_config.prebuilt_voice_config.voice_name == "Kore"
    assert live_cfg.input_audio_transcription is not None
    assert live_cfg.output_audio_transcription is not None
    assert live_cfg.realtime_input_config.activity_handling.name == "START_OF_ACTIVITY_INTERRUPTS"

    assert result["ephemeral_token"] == "auth_tokens/mock_ephemeral_123"
    assert result["ws_url"] == (
        "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage."
        "v1alpha.GenerativeService.BidiGenerateContentConstrained"
        "?access_token=auth_tokens/mock_ephemeral_123"
    )
    assert result["client_setup_payload"]["setup"]["model"] == "models/gemini-2.5-flash-native-audio-preview-12-2025"


def test_live_interrupt_start_and_end_endpoints_roundtrip():
    lesson = _create_segmented_lesson()
    student = _create_student("live_api_student_1")
    client = TestClient(app)
    saved_rate_history = {k: list(v) for k, v in rate_limiter._history.items()}

    start_resp = client.post(
        f"/api/v1/runtime/lessons/{lesson.lesson_id}/start",
        json={"student_id": student.student_id},
    )
    assert start_resp.status_code == 200
    session_id = start_resp.json()["session_id"]

    captured_prompts = []

    def _fake_minter(system_instruction, voice_name=None):
        captured_prompts.append(system_instruction)
        return {
            "ephemeral_token": "auth_tokens/test_tok_1",
            "ws_url": "wss://example.test/ws?access_token=auth_tokens/test_tok_1",
            "model": "models/gemini-2.5-flash-native-audio-preview-12-2025",
            "api_version": "v1alpha",
            "voice_name": voice_name or "Kore",
            "expires_at": "2026-12-01T21:00:00+00:00",
            "new_session_expires_at": "2026-12-01T20:32:00+00:00",
            "client_setup_payload": {"setup": {"model": "models/gemini-2.5-flash-native-audio-preview-12-2025"}},
        }

    try:
        # 1. Missing lesson or student returns 404
        assert client.post(
            "/api/v1/runtime/lessons/nonexistent_lesson/live-interrupt/start",
            json={"student_id": student.student_id, "current_segment_order": 1},
        ).status_code == 404
        assert client.post(
            f"/api/v1/runtime/lessons/{lesson.lesson_id}/live-interrupt/start",
            json={"student_id": "nonexistent_student", "current_segment_order": 1},
        ).status_code == 404

        # 2. Missing GEMINI_API_KEY returns 503
        with patch.object(config, "gemini_api_key", ""):
            missing_key_resp = client.post(
                f"/api/v1/runtime/lessons/{lesson.lesson_id}/live-interrupt/start",
                json={
                    "session_id": session_id,
                    "student_id": student.student_id,
                    "current_segment_order": 2,
                },
            )
            assert missing_key_resp.status_code == 503

        # 3. First live interrupt succeeds with mocked minter
        with patch("alma_lessons.api.routers.runtime.mint_gemini_live_ephemeral_token", side_effect=_fake_minter):
            resp1 = client.post(
                f"/api/v1/runtime/lessons/{lesson.lesson_id}/live-interrupt/start",
                json={
                    "session_id": session_id,
                    "student_id": student.student_id,
                    "current_segment_order": 2,
                    "paused_at_seconds": 4.2,
                    "voice_name": "Puck",
                },
            )
        assert resp1.status_code == 200
        body1 = resp1.json()
        assert body1["ephemeral_token"] == "auth_tokens/test_tok_1"
        assert body1["voice_name"] == "Puck"
        assert body1["interrupt_id"].startswith("live_")
        assert body1["memory_summary"]["previous_dialogues_count"] == 0
        assert body1["memory_summary"]["segments_included"] == 2

        # 4. Save live interrupt transcript turns via /end
        end_resp = client.post(
            f"/api/v1/runtime/lessons/{lesson.lesson_id}/live-interrupt/end",
            json={
                "session_id": session_id,
                "student_id": student.student_id,
                "current_segment_order": 2,
                "interrupt_id": body1["interrupt_id"],
                "duration_seconds": 18.5,
                "turns": [
                    {
                        "student_text": "Wait, why did range(1, 5) stop at 4?",
                        "alma_text": "Great catch Nadia! Python excludes the stop number 5.",
                    },
                    {"student_text": "   ", "alma_text": ""},
                ],
            },
        )
        assert end_resp.status_code == 200
        end_body = end_resp.json()
        assert end_body["status"] == "saved"
        assert end_body["turns_saved"] == 1
        assert end_body["total_dialogue_logs"] == 1

        stored_session = session_repository.get_session(session_id)
        assert stored_session is not None
        assert len(stored_session.dialogue_logs) == 1
        assert stored_session.dialogue_logs[0].section_order == 1

        # 5. Subsequent interrupt automatically includes saved transcript in shared memory
        with patch("alma_lessons.api.routers.runtime.mint_gemini_live_ephemeral_token", side_effect=_fake_minter):
            resp2 = client.post(
                f"/api/v1/runtime/lessons/{lesson.lesson_id}/live-interrupt/start",
                json={
                    "session_id": session_id,
                    "student_id": student.student_id,
                    "current_segment_order": 2,
                },
            )
        assert resp2.status_code == 200
        assert resp2.json()["memory_summary"]["previous_dialogues_count"] == 1
        assert "Wait, why did range(1, 5) stop at 4?" in captured_prompts[-1]
        assert "Python excludes the stop number 5." in captured_prompts[-1]
    finally:
        memory_store.lessons.pop(lesson.lesson_id, None)
        rate_limiter._history.clear()
        rate_limiter._history.update(saved_rate_history)


def test_render_live_interrupt_widget_html_escapes_and_embeds_config():
    html = render_live_interrupt_widget_html(
        ws_url="wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1alpha.GenerativeService.BidiGenerateContentConstrained?access_token=auth_tokens/mock",
        client_setup_payload={"setup": {"model": "models/gemini-2.5-flash-native-audio-preview-12-2025"}},
        student_name="Alex",
        slide_title="Loops </script><script>alert(1)</script>",
        lesson_id="lesson_123",
        session_id="sess_abc",
        student_id="stu_alex",
        segment_order=1,
    )
    assert "BidiGenerateContentConstrained" in html
    assert "live-interrupt/end" in html
    assert "realtimeInput" in html
    assert "<\\/script>" in html
    assert "</script><script>alert(1)</script>" not in html
