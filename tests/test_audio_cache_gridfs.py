import gridfs
from pathlib import Path
from unittest.mock import patch

from alma_lessons.domain.segment import Segment
from alma_lessons.storage.student_repository import StudentProfile
from alma_lessons.tts.audio_cache import AudioCacheManager
from alma_lessons.tts.interface import BaseTTSClient
from alma_lessons.tts.stitching import build_slide_audio_bundle


class _FakeDownloadStream:
    def __init__(self, data: bytes):
        self._data = data

    def read(self) -> bytes:
        return self._data

    def close(self) -> None:
        return None


class _FakeFilesCollection:
    def __init__(self, store: dict[str, bytes]):
        self._store = store

    def find_one(self, query: dict, projection=None):
        fname = query.get("filename")
        if fname in self._store:
            return {"_id": fname}
        return None


class _FakeGridFSBucket:
    def __init__(self, store: dict[str, bytes]):
        self._store = store

    def upload_from_stream(self, filename: str, data: bytes, metadata=None):
        self._store[filename] = bytes(data)

    def open_download_stream_by_name(self, filename: str):
        if filename not in self._store:
            raise gridfs.errors.NoFile(filename)
        return _FakeDownloadStream(self._store[filename])


class _FakeDB:
    def __init__(self, bucket_name: str = "audio_cache"):
        self.store: dict[str, bytes] = {}
        self.bucket_name = bucket_name
        self._files = _FakeFilesCollection(self.store)

    def __getitem__(self, item: str):
        if item == f"{self.bucket_name}.files":
            return self._files
        raise KeyError(item)


class _CountingTTSClient(BaseTTSClient):
    provider_name = "fake_counted"

    def __init__(self):
        self.calls: list[str] = []

    def resolve_voice(self, voice_name=None) -> str:
        return voice_name or "alice"

    def synthesize(self, text: str, voice_name=None, speaking_rate=None) -> bytes:
        self.calls.append(text)
        return f"MP3:{text}".encode("utf-8")

    def synthesize_with_timestamps(self, text: str, voice_name=None, speaking_rate=None, whiteboard_captions=None):
        audio = self.synthesize(text, voice_name=voice_name, speaking_rate=speaking_rate)
        timing = {
            "version": 1,
            "duration_seconds": 3.5,
            "cues": [{"start_seconds": 0.0, "end_seconds": 3.5, "text": text}],
        }
        return audio, self.provider_name, self.resolve_voice(voice_name), timing


def _attach_fake_gridfs(mgr: AudioCacheManager, fake_db: _FakeDB):
    bucket = _FakeGridFSBucket(fake_db.store)
    mgr._db = fake_db
    mgr._bucket = bucket
    return bucket


def test_core_audio_and_timings_survive_ephemeral_disk_wipe(tmp_path: Path):
    fake_db = _FakeDB()
    tts = _CountingTTSClient()

    disk_v1 = tmp_path / "render_container_1"
    mgr1 = AudioCacheManager(cache_dir=disk_v1, use_gridfs=True)
    _attach_fake_gridfs(mgr1, fake_db)

    student = StudentProfile(
        student_id="stu_1",
        first_name="Omar",
        last_name="Hassan",
        email="omar@example.com",
        student_code="STU-001",
        grade_level="Grade 8",
        current_streak=4,
    )
    segment = Segment(
        order_in_lesson=1,
        order_in_topic=1,
        title="Loops Intro",
        topic_title="Loops",
        narration_text="A for loop repeats a block of code.",
        word_count=8,
        est_seconds=5.0,
    )

    bundle1 = build_slide_audio_bundle(
        tts_client=tts,
        student=student,
        segment=segment,
        slide_idx=0,
        total_slides=1,
        voice_name="alice",
        use_personalized=True,
        cache=mgr1,
    )

    assert len(tts.calls) == 3  # core + prefix + suffix synthesized once
    core_mp3 = f"{bundle1.core.cache_key}.mp3"
    core_timing = f"{bundle1.core.cache_key}.timings.json"
    prefix_mp3 = f"{bundle1.prefix.cache_key}.mp3"
    suffix_mp3 = f"{bundle1.suffix.cache_key}.mp3"

    # Only CORE audio + timings are persisted to MongoDB GridFS; personalized wrappers stay local
    assert core_mp3 in fake_db.store
    assert core_timing in fake_db.store
    assert prefix_mp3 not in fake_db.store
    assert suffix_mp3 not in fake_db.store

    # Simulate Render restart/redeploy: completely fresh empty local disk, same MongoDB GridFS
    disk_v2 = tmp_path / "render_container_2"
    mgr2 = AudioCacheManager(cache_dir=disk_v2, use_gridfs=True)
    _attach_fake_gridfs(mgr2, fake_db)

    assert mgr2.has_audio(bundle1.core.cache_key) is True
    assert not (disk_v2 / core_mp3).exists()

    # Second play by another student or replay: CORE hits GridFS (0 TTS calls for core!)
    tts_calls_before = len(tts.calls)
    student2 = StudentProfile(
        student_id="stu_2",
        first_name="Salma",
        last_name="Ali",
        email="salma@example.com",
        student_code="STU-002",
        grade_level="Grade 8",
    )
    bundle2 = build_slide_audio_bundle(
        tts_client=tts,
        student=student2,
        segment=segment,
        slide_idx=0,
        total_slides=1,
        voice_name="alice",
        use_personalized=False,
        cache=mgr2,
    )

    assert len(tts.calls) == tts_calls_before  # 0 TTS credits spent!
    assert bundle2.core.cached is True
    assert bundle2.core.audio_path is not None and bundle2.core.audio_path.is_file()
    assert bundle2.core.audio_timing is not None
    assert bundle2.core.audio_timing["duration_seconds"] == 3.5


def test_stream_audio_hydrates_from_gridfs(tmp_path: Path):
    from fastapi.testclient import TestClient
    from alma_lessons.main import app

    fake_db = _FakeDB()
    mgr = AudioCacheManager(cache_dir=tmp_path, use_gridfs=True)
    _attach_fake_gridfs(mgr, fake_db)

    key = "abc123deadbeef"
    fake_db.store[f"{key}.mp3"] = b"ID3-FAKE-AUDIO-BYTES"
    assert not (tmp_path / f"{key}.mp3").exists()

    with patch("alma_lessons.api.routers.audio.audio_cache", mgr):
        client = TestClient(app)
        resp = client.get(f"/api/v1/audio/{key}.mp3")

    assert resp.status_code == 200
    assert resp.content == b"ID3-FAKE-AUDIO-BYTES"
    assert (tmp_path / f"{key}.mp3").is_file()


def test_gridfs_errors_degrade_gracefully_to_local_disk(tmp_path: Path):
    class _BrokenBucket:
        def upload_from_stream(self, *args, **kwargs):
            raise RuntimeError("Mongo unreachable")

        def open_download_stream_by_name(self, filename):
            raise RuntimeError("Mongo unreachable")

    mgr = AudioCacheManager(cache_dir=tmp_path, use_gridfs=True)
    mgr._bucket = _BrokenBucket()
    mgr._db = None

    saved = mgr.save_audio("localonly", b"MP3BYTES", persist_remote=True)
    assert saved.is_file()
    assert mgr.has_audio("localonly") is True
    assert mgr.get_audio_path("localonly") == saved
    assert mgr.get_audio_path("missing_everywhere") is None
