from pathlib import Path
from fastapi.testclient import TestClient
from alma_lessons.main import app
from alma_lessons.tts import AudioCacheManager, FakeTTSClient
from alma_lessons.domain import (
    LessonSpec,
    LessonContent,
    Section,
    Block,
    LessonSegmentation,
    TopicSegmentation,
    Segment,
)
from alma_lessons.storage import memory_store

client = TestClient(app)


def test_audio_cache_key_and_storage(tmp_path: Path):
    cache = AudioCacheManager(cache_dir=tmp_path)
    text = "Hello students, today we learn loops."
    key1 = cache.compute_cache_key(text, voice_name="en-US-Journey-F", speaking_rate=1.0)
    key2 = cache.compute_cache_key(text, voice_name="en-US-Journey-F", speaking_rate=1.0)
    assert key1 == key2

    # Save audio
    fake_bytes = b"\xff\xfb\x90\x00" + (b"\x00" * 100)
    saved_path = cache.save_audio(key1, fake_bytes)
    assert saved_path.is_file()
    assert cache.has_audio(key1) is True
    assert cache.get_audio_path(key1) == saved_path


def test_fake_tts_client():
    fake = FakeTTSClient()
    audio = fake.synthesize("Test text")
    assert isinstance(audio, bytes)
    assert len(audio) > 0


def test_audio_streaming_endpoints(tmp_path: Path):
    # Test 404 for missing file
    r = client.get("/api/v1/audio/nonexistent_12345.mp3")
    assert r.status_code == 404

    # Test invalid extension
    r = client.get("/api/v1/audio/malicious.txt")
    assert r.status_code == 400

    # Create dummy lesson with segmentation in memory store
    spec = LessonSpec(
        subject="Programming",
        topic="Audio Test Topic",
        programming_language="Python",
        grade_level="Grade 7",
        learning_objectives=["Understand audio"],
    )
    content = LessonContent(
        title="Audio Test Lesson",
        programming_language="Python",
        grade_level="Grade 7",
        target_duration_minutes=10,
        introduction=[Block(type="paragraph", text="Welcome.")],
        objectives=["Understand audio"],
        sections=[Section(order=1, title="Intro", purpose="Explain", blocks=[Block(type="paragraph", text="Loops repeat.")])],
        conclusion=[Block(type="paragraph", text="Done.")],
    )
    seg = Segment(
        topic_title="Intro",
        order_in_topic=1,
        order_in_lesson=1,
        title="Intro - Part 1",
        narration_text="Here is our first narrated audio segment.",
        word_count=7,
        est_seconds=5.0,
    )
    segmentation = LessonSegmentation(
        lesson_title="Audio Test Lesson",
        total_segments=1,
        est_total_duration_minutes=0.5,
        topics=[TopicSegmentation(topic_title="Intro", order=1, purpose="Explain", segments=[seg])],
    )

    session = memory_store.create_lesson(spec=spec, content=content, segmentation=segmentation)
    lesson_id = session.lesson_id

    # Synthesize using fake provider (cost-free, offline)
    resp = client.post(f"/api/v1/lessons/{lesson_id}/synthesize-audio?provider=fake")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "success"
    assert data["total_segments"] == 1

    # Verify segment has audio_file and audio_url
    updated_session = memory_store.lessons.get(lesson_id)
    updated_seg = updated_session.current_version.segmentation.topics[0].segments[0]
    assert updated_seg.audio_file is not None
    assert updated_seg.audio_url is not None

    # Fetch the audio file through the streaming endpoint
    audio_resp = client.get(updated_seg.audio_url)
    assert audio_resp.status_code == 200
    assert audio_resp.headers["content-type"] == "audio/mpeg"
    assert len(audio_resp.content) > 0


def test_separate_core_and_wrapper_caching_o1(tmp_path: Path):
    """Verify core narration is cached once O(1) across students and only prefix/suffix are synthesized."""
    from alma_lessons.tts import (
        synthesize_cached_part,
        build_slide_audio_bundle,
        get_cached_slide_audio_bundle,
    )
    from alma_lessons.storage.student_repository import StudentProfile

    class SpyTTSClient(FakeTTSClient):
        provider_name = "spy_tts"

        def __init__(self):
            super().__init__()
            self.calls = []

        def synthesize(self, text: str, voice_name=None, speaking_rate=None) -> bytes:
            self.calls.append(text)
            return super().synthesize(text, voice_name=voice_name, speaking_rate=speaking_rate)

    cache = AudioCacheManager(cache_dir=tmp_path)
    spy = SpyTTSClient()
    core_text = "A for loop repeats a block of code a fixed number of times."
    seg = Segment(
        topic_title="Loops",
        order_in_topic=1,
        order_in_lesson=1,
        title="Loops Intro",
        narration_text=core_text,
        word_count=13,
        est_seconds=6.0,
    )

    # Teacher pre-synthesizes core once
    core_part = synthesize_cached_part(spy, core_text, voice_name="voice_a", speaking_rate=1.0, cache=cache)
    assert core_part.cached is False
    assert len(spy.calls) == 1

    student_a = StudentProfile(
        student_id="stu_a", first_name="Ahmed", last_name="Ali", email="a@test.edu", student_code="A1", grade_level="Grade 8"
    )
    student_b = StudentProfile(
        student_id="stu_b", first_name="Sara", last_name="Omar", email="s@test.edu", student_code="B1", grade_level="Grade 8"
    )

    # Student A: core hits cache, only prefix + suffix synthesized
    spy.calls.clear()
    bundle_a = build_slide_audio_bundle(
        tts_client=spy,
        student=student_a,
        segment=seg,
        slide_idx=0,
        total_slides=2,
        voice_name="voice_a",
        speaking_rate=1.0,
        lesson_title="For Loops",
        cache=cache,
    )
    assert bundle_a.core.cached is True
    assert core_text not in spy.calls
    assert len(spy.calls) == 2  # prefix + suffix only
    assert len(bundle_a.stitched_bytes) > 0

    # Student B: core ALSO hits cache, only Sara's prefix + suffix synthesized
    spy.calls.clear()
    bundle_b = build_slide_audio_bundle(
        tts_client=spy,
        student=student_b,
        segment=seg,
        slide_idx=0,
        total_slides=2,
        voice_name="voice_a",
        speaking_rate=1.0,
        lesson_title="For Loops",
        cache=cache,
    )
    assert bundle_b.core.cached is True
    assert bundle_b.core.cache_key == bundle_a.core.cache_key
    assert core_text not in spy.calls
    assert len(spy.calls) == 2

    # Second replay for Student A hits cache for all 3 parts (0 TTS calls)
    cached_replay = get_cached_slide_audio_bundle(
        student=student_a,
        segment=seg,
        slide_idx=0,
        total_slides=2,
        voice_name="voice_a",
        speaking_rate=1.0,
        provider="spy_tts",
        lesson_title="For Loops",
        cache=cache,
    )
    assert cached_replay is not None
    assert cached_replay.newly_synthesized_chars == 0


def test_fallback_does_not_poison_primary_cache(tmp_path: Path, monkeypatch):
    """Verify ElevenLabs fallback caches under 'edge' provider key, never 'elevenlabs'."""
    from alma_lessons.tts import ElevenLabsTTSClient, EdgeTTSClient, synthesize_cached_part, get_cached_part_if_exists

    cache = AudioCacheManager(cache_dir=tmp_path)
    monkeypatch.setattr(
        EdgeTTSClient,
        "synthesize",
        lambda self, text, voice_name=None, speaking_rate=None: b"\xff\xfb\x90\x00EDGE_FALLBACK",
    )

    # Missing API key triggers fallback to Edge
    el_client = ElevenLabsTTSClient(api_key="", allow_fallback=True)
    part = synthesize_cached_part(
        tts_client=el_client,
        text="Fallback test text.",
        voice_name="Xb7hH8MSUJpSbSDYk0k2",
        speaking_rate=1.0,
        cache=cache,
    )
    assert part.provider_used == "edge"
    assert part.voice_used == "en-US-JennyNeural"
    assert get_cached_part_if_exists("Fallback test text.", "Xb7hH8MSUJpSbSDYk0k2", 1.0, provider="elevenlabs", cache=cache) is None
    assert get_cached_part_if_exists("Fallback test text.", "en-US-JennyNeural", 1.0, provider="edge", cache=cache) is not None


def test_elevenlabs_passes_clamped_speaking_rate(monkeypatch):
    """Verify ElevenLabs sends clamped 'speed' in voice_settings."""
    from alma_lessons.tts import ElevenLabsTTSClient

    captured = {}

    class DummyResp:
        status_code = 200
        content = b"\xff\xfb\x90\x00EL_OK"
        text = ""

    def fake_post(url, json=None, headers=None, timeout=None):
        captured["payload"] = json
        return DummyResp()

    monkeypatch.setattr("alma_lessons.tts.elevenlabs_tts.requests.post", fake_post)

    el = ElevenLabsTTSClient(api_key="test_key")
    audio, prov, _ = el.synthesize_with_metadata("Hello", speaking_rate=1.4)
    assert audio == b"\xff\xfb\x90\x00EL_OK"
    assert prov == "elevenlabs"
    assert captured["payload"]["voice_settings"]["speed"] == 1.2


def test_runtime_slide_audio_bundle_endpoint():
    """Verify /runtime/lessons/{id}/segments/{order}/audio returns 3 separate URLs and reuses O(1) core."""
    from alma_lessons.storage import student_repository, StudentProfile

    if not student_repository.get_student("stu_bundle_test"):
        student_repository.create_student(
            StudentProfile(
                student_id="stu_bundle_test",
                first_name="Omar",
                last_name="Nabil",
                email="omar@test.edu",
                student_code="OMAR-01",
                grade_level="Grade 8",
            )
        )

    spec = LessonSpec(
        subject="CS",
        topic="Slide Audio Bundle",
        programming_language="Python",
        grade_level="Grade 8",
        learning_objectives=["Test O(1) core reuse"],
    )
    content = LessonContent(
        title="Slide Audio Bundle",
        programming_language="Python",
        grade_level="Grade 8",
        target_duration_minutes=5,
        introduction=[Block(type="paragraph", text="Intro.")],
        objectives=["Test O(1) core reuse"],
        sections=[Section(order=1, title="Core", purpose="Explain", blocks=[Block(type="paragraph", text="Variables store values.")])],
        conclusion=[Block(type="paragraph", text="End.")],
    )
    seg = Segment(
        topic_title="Core",
        order_in_topic=1,
        order_in_lesson=1,
        title="Core - Part 1",
        narration_text="Unique core narration for slide audio bundle test.",
        word_count=8,
        est_seconds=4.0,
    )
    segmentation = LessonSegmentation(
        lesson_title="Slide Audio Bundle",
        total_segments=1,
        est_total_duration_minutes=0.5,
        topics=[TopicSegmentation(topic_title="Core", order=1, purpose="Explain", segments=[seg])],
    )
    session = memory_store.create_lesson(spec=spec, content=content, segmentation=segmentation)

    # 1. Pre-synthesize lesson core segments
    r_pre = client.post(f"/api/v1/lessons/{session.lesson_id}/synthesize-audio?provider=fake&voice_name=fake_voice")
    assert r_pre.status_code == 200

    # 2. Request personalized audio bundle for student
    r_bundle = client.post(
        f"/api/v1/runtime/lessons/{session.lesson_id}/segments/1/audio",
        json={
            "student_id": "stu_bundle_test",
            "provider": "fake",
            "voice_name": "fake_voice",
            "speaking_rate": 1.0,
            "use_personalized": True,
        },
    )
    assert r_bundle.status_code == 200
    b_data = r_bundle.json()
    assert b_data["core_cached"] is True
    assert b_data["prefix_audio_url"].startswith("/api/v1/audio/")
    assert b_data["core_audio_url"].startswith("/api/v1/audio/")
    assert b_data["suffix_audio_url"].startswith("/api/v1/audio/")
    assert client.get(b_data["prefix_audio_url"]).status_code == 200
    assert client.get(b_data["core_audio_url"]).status_code == 200
    assert client.get(b_data["suffix_audio_url"]).status_code == 200


def test_elevenlabs_uses_primary_key_when_successful():
    from unittest.mock import MagicMock, patch
    from alma_lessons.tts.elevenlabs_tts import ElevenLabsTTSClient

    ok_resp = MagicMock(status_code=200, content=b"primary-audio")
    with patch("alma_lessons.tts.elevenlabs_tts.requests.post", return_value=ok_resp) as mock_post:
        tts = ElevenLabsTTSClient(api_key="primary_key", backup_api_key="backup_key", allow_fallback=False)
        audio, provider, _ = tts.synthesize_with_metadata("Hello ALMA!")

    assert audio == b"primary-audio"
    assert provider == "elevenlabs"
    assert mock_post.call_count == 1
    assert mock_post.call_args.kwargs["headers"]["xi-api-key"] == "primary_key"


def test_elevenlabs_falls_back_to_backup_key_on_429_or_401():
    from unittest.mock import MagicMock, patch
    import pytest
    from alma_lessons.tts.elevenlabs_tts import ElevenLabsTTSClient

    for status in (401, 429):
        fail_resp = MagicMock(status_code=status, text="quota/auth failure")
        ok_resp = MagicMock(status_code=200, content=b"backup-audio")
        with patch("alma_lessons.tts.elevenlabs_tts.requests.post", side_effect=[fail_resp, ok_resp]) as mock_post:
            tts = ElevenLabsTTSClient(api_key="primary_key", backup_api_key="backup_key", allow_fallback=False)
            audio, provider, _ = tts.synthesize_with_metadata("Hello ALMA!")

        assert audio == b"backup-audio"
        assert provider == "elevenlabs"
        assert mock_post.call_count == 2
        assert mock_post.call_args_list[0].kwargs["headers"]["xi-api-key"] == "primary_key"
        assert mock_post.call_args_list[1].kwargs["headers"]["xi-api-key"] == "backup_key"

    # Both fail and allow_fallback=False raises
    both_fail = [
        MagicMock(status_code=429, text="primary exhausted"),
        MagicMock(status_code=401, text="backup unauthorized"),
    ]
    with patch("alma_lessons.tts.elevenlabs_tts.requests.post", side_effect=both_fail):
        tts = ElevenLabsTTSClient(api_key="primary_key", backup_api_key="backup_key", allow_fallback=False)
        with pytest.raises(RuntimeError, match="HTTP 401"):
            tts.synthesize_with_metadata("Hello ALMA!")


def test_unsegmented_lesson_auto_segments_on_runtime_and_audio():
    """Seeded lessons with segmentation=None must auto-segment instead of returning 400."""
    from alma_lessons.storage import student_repository
    from alma_lessons.storage.student_repository import StudentProfile

    if not student_repository.get_student("stu_autoseg_test"):
        student_repository.create_student(
            StudentProfile(
                student_id="stu_autoseg_test",
                first_name="Laila",
                last_name="Samir",
                email="laila@test.edu",
                student_code="LAILA-01",
                grade_level="Grade 8",
            )
        )

    def _create_unsegmented(topic: str):
        spec = LessonSpec(
            subject="CS",
            topic=topic,
            programming_language="Python",
            grade_level="Grade 8",
            learning_objectives=["Understand data types"],
        )
        content = LessonContent(
            title=topic,
            programming_language="Python",
            grade_level="Grade 8",
            target_duration_minutes=12,
            introduction=[Block(type="paragraph", text=f"Welcome to {topic}.")],
            objectives=["Understand data types"],
            sections=[
                Section(
                    order=1,
                    title="Concept Overview",
                    purpose="Introduce the core concept",
                    blocks=[
                        Block(type="paragraph", text="Integers store whole numbers and strings store text."),
                        Block(type="code", language="python", code="age = 14\nprint(age)"),
                    ],
                )
            ],
            conclusion=[Block(type="paragraph", text=f"Great work completing {topic}!")],
        )
        return memory_store.create_lesson(spec=spec, content=content, segmentation=None)

    # 1. Runtime /start and /segments/1/audio auto-segment on the fly
    sess_runtime = _create_unsegmented("Data Types Seeded Runtime")
    assert sess_runtime.current_version.segmentation is None

    r_start = client.post(
        f"/api/v1/runtime/lessons/{sess_runtime.lesson_id}/start",
        json={"student_id": "stu_autoseg_test"},
    )
    assert r_start.status_code == 200
    start_data = r_start.json()
    assert start_data["total_segments"] >= 3
    assert start_data["segmentation"] is not None
    assert len(start_data["segmentation"]["topics"]) >= 3

    r_audio = client.post(
        f"/api/v1/runtime/lessons/{sess_runtime.lesson_id}/segments/1/audio",
        json={
            "student_id": "stu_autoseg_test",
            "provider": "fake",
            "voice_name": "fake_voice",
            "use_personalized": True,
        },
    )
    assert r_audio.status_code == 200
    audio_data = r_audio.json()
    assert audio_data["core_audio_url"].startswith("/api/v1/audio/")
    assert audio_data["prefix_audio_url"].startswith("/api/v1/audio/")
    assert audio_data["suffix_audio_url"].startswith("/api/v1/audio/")

    # 2. /synthesize-audio also auto-segments when called directly on an unsegmented lesson
    sess_synth = _create_unsegmented("Data Types Seeded Synth")
    assert sess_synth.current_version.segmentation is None

    r_synth = client.post(f"/api/v1/lessons/{sess_synth.lesson_id}/synthesize-audio?provider=fake")
    assert r_synth.status_code == 200
    synth_data = r_synth.json()
    assert synth_data["status"] == "success"
    assert synth_data["total_segments"] >= 3


def test_char_alignment_builds_valid_english_and_arabic_timing():
    from alma_lessons.tts.timing import build_timing_from_char_alignment

    # 1. English with whiteboard_captions
    text_en = "First store four. Now print it."
    chars = list(text_en)
    starts = [round(i * 0.1, 3) for i in range(len(chars))]
    ends = [round(i * 0.1 + 0.08, 3) for i in range(len(chars))]
    captions = [
        {"scene_id": "s2", "text": "First store four."},
        {"scene_id": "s4", "text": "Now print it."},
    ]

    timing_en = build_timing_from_char_alignment(
        text=text_en,
        characters=chars,
        character_start_times_seconds=starts,
        character_end_times_seconds=ends,
        whiteboard_captions=captions,
    )
    assert timing_en is not None
    assert timing_en["version"] == 1
    assert timing_en["duration_seconds"] > 0
    assert len(timing_en["cues"]) == 2
    assert timing_en["cues"][0]["scene_id"] == "s2"
    assert timing_en["cues"][1]["scene_id"] == "s4"
    assert [w["text"] for w in timing_en["cues"][0]["words"]] == ["First", "store", "four."]
    assert [w["text"] for w in timing_en["cues"][1]["words"]] == ["Now", "print", "it."]

    # 2. Egyptian Arabic + English CS code-switching
    text_ar = "هنا بنستخدم for loop عشان نكرر الكود. النتيجة 10."
    ar_chars = list(text_ar)
    ar_starts = [round(i * 0.08, 3) for i in range(len(ar_chars))]
    ar_ends = [round(i * 0.08 + 0.06, 3) for i in range(len(ar_chars))]
    timing_ar = build_timing_from_char_alignment(
        text=text_ar,
        characters=ar_chars,
        character_start_times_seconds=ar_starts,
        character_end_times_seconds=ar_ends,
    )
    assert timing_ar is not None
    assert len(timing_ar["cues"]) == 2
    assert "for" in [w["text"] for w in timing_ar["cues"][0]["words"]]


def test_word_boundary_timing_converts_edge_ticks():
    from alma_lessons.tts.timing import build_timing_from_word_boundaries

    text = "Hello world. Next step."
    boundaries = [
        {"offset": 500_000, "duration": 3_000_000, "text": "Hello"},
        {"offset": 4_000_000, "duration": 3_500_000, "text": "world"},
        {"offset": 9_000_000, "duration": 2_500_000, "text": "Next"},
        {"offset": 12_000_000, "duration": 3_000_000, "text": "step"},
    ]
    timing = build_timing_from_word_boundaries(text=text, word_boundaries=boundaries)
    assert timing is not None
    assert len(timing["cues"]) == 2
    assert timing["cues"][0]["start_seconds"] == 0.05
    assert timing["cues"][1]["end_seconds"] >= 1.5
    assert [w["text"] for w in timing["cues"][0]["words"]] == ["Hello", "world."]


def test_elevenlabs_synthesize_with_timestamps_mocked(monkeypatch):
    import base64
    from alma_lessons.tts.elevenlabs_tts import ElevenLabsTTSClient

    sample_text = "Store four. Print x."
    chars = list(sample_text)
    starts = [round(i * 0.1, 3) for i in range(len(chars))]
    ends = [round(i * 0.1 + 0.08, 3) for i in range(len(chars))]
    fake_mp3 = b"\xff\xfb\x90\x00" + (b"\x01" * 40)

    class _FakeResp:
        status_code = 200
        content = b"ok"
        text = "ok"

        def json(self):
            return {
                "audio_base64": base64.b64encode(fake_mp3).decode("ascii"),
                "alignment": {
                    "characters": chars,
                    "character_start_times_seconds": starts,
                    "character_end_times_seconds": ends,
                },
            }

    captured_urls = []

    def _fake_post(url, json=None, headers=None, timeout=None):
        captured_urls.append(url)
        return _FakeResp()

    monkeypatch.setattr("alma_lessons.tts.elevenlabs_tts.requests.post", _fake_post)

    tts = ElevenLabsTTSClient(api_key="test-key", backup_api_key="", allow_fallback=False)
    audio_bytes, prov, voice_id, timing = tts.synthesize_with_timestamps(
        text=sample_text,
        whiteboard_captions=[
            {"scene_id": "s1", "text": "Store four."},
            {"scene_id": "s2", "text": "Print x."},
        ],
    )
    assert audio_bytes == fake_mp3
    assert prov == "elevenlabs"
    assert captured_urls and captured_urls[0].endswith("/with-timestamps")
    assert timing is not None
    assert timing["cues"][0]["scene_id"] == "s1"
    assert timing["cues"][1]["scene_id"] == "s2"


def test_audio_cache_timing_sidecar(tmp_path: Path):
    cache = AudioCacheManager(cache_dir=tmp_path)
    key = cache.compute_cache_key("Store four.", voice_name="Alice", speaking_rate=1.0, provider="elevenlabs")
    assert cache.get_timing(key) is None

    timing = {
        "version": 1,
        "duration_seconds": 1.2,
        "cues": [{"text": "Store four.", "start_seconds": 0.0, "end_seconds": 1.2}],
    }
    cache.save_timing(key, timing)
    assert cache.get_timing_path(key) is not None
    assert cache.get_timing(key) == timing


def test_runtime_slide_audio_honors_narration_text_and_caches_timings(monkeypatch, tmp_path: Path):
    import base64
    from alma_lessons.storage.student_repository import StudentProfile
    from alma_lessons.tts.elevenlabs_tts import ElevenLabsTTSClient

    fake_student = StudentProfile(
        student_id="stu_sync_test",
        first_name="Omar",
        last_name="Hassan",
        email="stu_sync_test@test.edu",
        student_code="OMAR-SYNC-01",
        grade_level="Grade 8",
    )
    monkeypatch.setattr("alma_lessons.api.routers.runtime.student_repository.get_student", lambda sid: fake_student)

    tmp_cache = AudioCacheManager(cache_dir=tmp_path)
    monkeypatch.setattr("alma_lessons.tts.stitching.audio_cache", tmp_cache)

    spec = LessonSpec(
        subject="CS",
        topic="Runtime Sync Test",
        programming_language="Python",
        grade_level="Grade 8",
        learning_objectives=["Sync board"],
    )
    content = LessonContent(
        title="Runtime Sync Lesson",
        programming_language="Python",
        grade_level="Grade 8",
        target_duration_minutes=10,
        introduction=[Block(type="paragraph", text="Welcome.")],
        objectives=["Sync board"],
        sections=[Section(order=1, title="Variables", purpose="Explain", blocks=[Block(type="paragraph", text="Original text.")])],
        conclusion=[Block(type="paragraph", text="Done.")],
    )
    seg = Segment(
        topic_title="Variables",
        order_in_topic=1,
        order_in_lesson=1,
        title="Variables - Part 1",
        narration_text="Old segment narration text.",
        word_count=4,
        est_seconds=3.0,
    )
    segmentation = LessonSegmentation(
        lesson_title="Runtime Sync Lesson",
        total_segments=1,
        est_total_duration_minutes=0.5,
        topics=[TopicSegmentation(topic_title="Variables", order=1, purpose="Explain", segments=[seg])],
    )
    session = memory_store.create_lesson(spec=spec, content=content, segmentation=segmentation)

    compiled_script = "First store four. Print the value."
    chars = list(compiled_script)
    starts = [round(i * 0.08, 3) for i in range(len(chars))]
    ends = [round(i * 0.08 + 0.06, 3) for i in range(len(chars))]
    fake_mp3 = b"\xff\xfb\x90\x00" + (b"\x02" * 40)

    class _FakeResp:
        status_code = 200
        content = b"ok"
        text = "ok"

        def json(self):
            return {
                "audio_base64": base64.b64encode(fake_mp3).decode("ascii"),
                "alignment": {
                    "characters": chars,
                    "character_start_times_seconds": starts,
                    "character_end_times_seconds": ends,
                },
            }

    monkeypatch.setattr("alma_lessons.tts.elevenlabs_tts.requests.post", lambda *a, **kw: _FakeResp())
    monkeypatch.setattr(
        "alma_lessons.api.routers.runtime.get_tts_client",
        lambda provider=None: ElevenLabsTTSClient(api_key="test-key", backup_api_key="", allow_fallback=False),
    )

    resp = client.post(
        f"/api/v1/runtime/lessons/{session.lesson_id}/segments/1/audio",
        json={
            "student_id": "stu_sync_test",
            "provider": "elevenlabs",
            "use_personalized": False,
            "narration_text": compiled_script,
            "whiteboard_captions": [
                {"scene_id": "s2", "text": "First store four.", "time_offset": 0.4},
                {"scene_id": "s5", "text": "Print the value.", "time_offset": 3.1},
            ],
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["core_text"] == compiled_script
    assert body["audio_timing"] is not None
    assert body["audio_timing"]["version"] == 1
    assert body["audio_timing"]["cues"][0]["scene_id"] == "s2"
    assert body["audio_timing"]["cues"][1]["scene_id"] == "s5"

    # Also verify missing segment_order succeeds when Express sends narration_text
    resp_extra = client.post(
        f"/api/v1/runtime/lessons/{session.lesson_id}/segments/99/audio",
        json={
            "student_id": "stu_sync_test",
            "provider": "elevenlabs",
            "use_personalized": False,
            "narration_text": compiled_script,
        },
    )
    assert resp_extra.status_code == 200
    assert resp_extra.json()["core_text"] == compiled_script




