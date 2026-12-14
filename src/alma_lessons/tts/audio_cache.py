import hashlib
import json
import logging
from pathlib import Path
from typing import Any, Dict, Optional
from ..config import config

logger = logging.getLogger(__name__)


class AudioCacheManager:
    """Two-tier cache for synthesized audio files and optional timing metadata.

    - L1 (hot): local disk at `cache_dir` (fast FileResponse streaming).
    - L2 (persistent): MongoDB GridFS bucket (`audio_cache`) for reusable core
      lesson audio and timings so ephemeral hosts (e.g., Render) survive restarts
      without re-spending TTS credits. Per-student personalized wrappers pass
      `persist_remote=False` so they stay on L1 local disk only.
    """

    def __init__(
        self,
        cache_dir: Optional[Path] = None,
        use_gridfs: Optional[bool] = None,
        bucket_name: str = "audio_cache",
    ):
        self.cache_dir = Path(cache_dir or config.audio_cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        # Default to GridFS only for the shared production cache (when no custom test cache_dir is passed)
        self.use_gridfs = (cache_dir is None) if use_gridfs is None else bool(use_gridfs)
        self.bucket_name = bucket_name
        self._bucket = None
        self._db = None

    def _get_gridfs_bucket(self):
        """Lazily resolve MongoDB GridFSBucket; return None if MongoDB is unavailable."""
        if not self.use_gridfs:
            return None
        if self._bucket is not None:
            return self._bucket
        try:
            import gridfs
            from ..storage.mongo_client import get_mongo_db

            db = get_mongo_db()
            if db is None:
                return None
            self._db = db
            self._bucket = gridfs.GridFSBucket(db, bucket_name=self.bucket_name)
            return self._bucket
        except Exception as err:
            logger.warning("GridFS audio cache unavailable, using local disk only: %s", err)
            return None

    def _gridfs_has_file(self, filename: str) -> bool:
        bucket = self._get_gridfs_bucket()
        if bucket is None or self._db is None:
            return False
        try:
            files_col = self._db[f"{self.bucket_name}.files"]
            return files_col.find_one({"filename": filename}, {"_id": 1}) is not None
        except Exception as err:
            logger.warning("GridFS lookup failed for %s: %s", filename, err)
            return False

    def _gridfs_download_to_disk(self, filename: str, target: Path) -> bool:
        bucket = self._get_gridfs_bucket()
        if bucket is None:
            return False
        try:
            import gridfs

            stream = bucket.open_download_stream_by_name(filename)
            try:
                data = stream.read()
            finally:
                stream.close()
            if data:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                return True
            return False
        except gridfs.errors.NoFile:
            return False
        except Exception as err:
            logger.warning("GridFS download failed for %s: %s", filename, err)
            return False

    def _gridfs_upload_bytes(self, filename: str, data: bytes, content_type: str) -> None:
        bucket = self._get_gridfs_bucket()
        if bucket is None or not data:
            return
        try:
            if self._gridfs_has_file(filename):
                return
            bucket.upload_from_stream(
                filename,
                data,
                metadata={"content_type": content_type},
            )
        except Exception as err:
            logger.warning("GridFS upload failed for %s: %s", filename, err)

    @staticmethod
    def compute_cache_key(
        text: str,
        voice_name: str,
        speaking_rate: float = 1.0,
        provider: str = "default",
    ) -> str:
        """Generate deterministic sha256 hash for speech content, provider, and acoustic params."""
        clean_text = text.strip()
        prov = (provider or "default").strip().lower()
        data = f"{prov}::{voice_name}::{speaking_rate:.2f}::{clean_text}"
        return hashlib.sha256(data.encode("utf-8")).hexdigest()

    def get_audio_path(self, cache_key: str) -> Optional[Path]:
        """Return Path to cached audio file (hydrating from GridFS to local disk if needed)."""
        filename = f"{cache_key}.mp3"
        target = self.cache_dir / filename
        if target.is_file():
            return target
        if self._gridfs_download_to_disk(filename, target):
            return target
        return None

    def has_audio(self, cache_key: str) -> bool:
        """Check if audio exists in local disk cache or GridFS."""
        filename = f"{cache_key}.mp3"
        if (self.cache_dir / filename).is_file():
            return True
        return self._gridfs_has_file(filename)

    def save_audio(
        self,
        cache_key: str,
        audio_bytes: bytes,
        persist_remote: bool = True,
    ) -> Path:
        """Save synthesized audio bytes to local disk and (optionally) MongoDB GridFS."""
        filename = f"{cache_key}.mp3"
        target = self.cache_dir / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(audio_bytes)
        if persist_remote:
            self._gridfs_upload_bytes(filename, audio_bytes, content_type="audio/mpeg")
        return target

    def get_timing_path(self, cache_key: str) -> Optional[Path]:
        """Return Path to cached timing JSON sidecar (hydrating from GridFS if needed)."""
        filename = f"{cache_key}.timings.json"
        target = self.cache_dir / filename
        if target.is_file():
            return target
        if self._gridfs_download_to_disk(filename, target):
            return target
        return None

    def get_timing(self, cache_key: str) -> Optional[Dict[str, Any]]:
        """Load cached audio_timing dict if present and valid JSON, else None."""
        target = self.get_timing_path(cache_key)
        if target is None:
            return None
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def save_timing(
        self,
        cache_key: str,
        timing: Dict[str, Any],
        persist_remote: bool = True,
    ) -> Path:
        """Save audio_timing JSON sidecar next to the cached MP3 and (optionally) GridFS."""
        filename = f"{cache_key}.timings.json"
        target = self.cache_dir / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        raw = json.dumps(timing, ensure_ascii=False)
        target.write_text(raw, encoding="utf-8")
        if persist_remote:
            self._gridfs_upload_bytes(filename, raw.encode("utf-8"), content_type="application/json")
        return target


audio_cache = AudioCacheManager()

