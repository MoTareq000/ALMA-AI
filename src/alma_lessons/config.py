from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field

ROOT_DIR = Path(__file__).resolve().parent.parent.parent

class PipelineConfig(BaseSettings):
    """Central configuration for ALMA AI Lesson Generation Pipeline.
    Single source of truth for runtime defaults, models, storage, and security.
    """
    model_config = SettingsConfigDict(
        env_file=str(ROOT_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore"
    )

    # API Keys
    groq_api_key: str = Field(default="", alias="GROQ_API_KEY")
    openrouter_api_key: str = Field(default="", alias="OPENROUTER_API_KEY")
    gemini_api_key: str = Field(default="", alias="GEMINI_API_KEY")

    # LLM Models & Providers
    default_provider: str = Field(default="google", alias="DEFAULT_PROVIDER")
    default_generator_model: str = Field(default="gemini-2.5-flash-lite", alias="DEFAULT_GENERATOR_MODEL")
    default_judge_model: str = Field(default="gemini-2.5-flash-lite", alias="DEFAULT_JUDGE_MODEL")  # Reserved, not used yet
    default_bridge_model: str = Field(default="gemini-2.5-flash-lite", alias="DEFAULT_BRIDGE_MODEL")
    default_gemini_model: str = Field(default="gemini-2.5-flash-lite", alias="DEFAULT_GEMINI_MODEL")
    default_groq_model: str = Field(default="openai/gpt-oss-120b", alias="DEFAULT_GROQ_MODEL")
    groq_fallback_models: str = Field(
        default="qwen/qwen3.8-27b,openai/gpt-oss-20b",
        alias="GROQ_FALLBACK_MODELS",
    )
    default_openrouter_model: str = Field(default="google/gemma-4-31b-it:free", alias="DEFAULT_OPENROUTER_MODEL")
    openrouter_fallback_models: str = Field(
        default="google/gemma-4-26b-a4b-it:free,nvidia/nemotron-3.5-lightning:free,meta/muse-ember-1.1:free",
        alias="OPENROUTER_FALLBACK_MODELS",
    )

    default_words_per_minute: int = Field(default=140, alias="DEFAULT_WORDS_PER_MINUTE")
    prompt_dir: Path = Field(default=ROOT_DIR / "prompts" / "v1")

    # Storage Settings
    mongodb_uri: str = Field(default="mongodb://127.0.0.1:27017", alias="MONGODB_URI")
    mongodb_db_name: str = Field(default="ALMA", alias="MONGODB_DB_NAME")
    use_mongodb: bool = Field(default=True, alias="USE_MONGODB")
    require_mongodb: bool = Field(default=False, alias="REQUIRE_MONGODB")

    # Security & Guardrails
    allowed_origins: str = Field(
        default="http://localhost:3000,http://127.0.0.1:3000,http://localhost:5000,http://localhost:8501,http://127.0.0.1:8501,https://alma-academy.tech,https://www.alma-academy.tech,https://api.alma-academy.tech",
        alias="ALLOWED_ORIGINS",
    )
    alma_api_keys: str = Field(default="", alias="ALMA_API_KEYS")
    alma_auth_disabled: bool = Field(default=True, alias="ALMA_AUTH_DISABLED")
    jwt_secret: str = Field(default="", alias="JWT_SECRET")
    jwt_issuer: str = Field(default="alma-api", alias="JWT_ISSUER")
    jwt_audience: str = Field(default="alma-web", alias="JWT_AUDIENCE")
    max_upload_mb: int = Field(default=10, alias="MAX_UPLOAD_MB")
    rate_limit_per_hour: int = Field(default=10, alias="RATE_LIMIT_PER_HOUR")
    max_active_generations: int = Field(default=5, alias="MAX_ACTIVE_GENERATIONS")

    # Runtime Data & Job Backend
    alma_seed_demo_data: bool = Field(default=False, alias="ALMA_SEED_DEMO_DATA")
    job_backend: str = Field(default="inprocess", alias="JOB_BACKEND")  # "inprocess" or "rq"
    redis_url: str = Field(default="redis://127.0.0.1:6379/0", alias="REDIS_URL")

    # Text-to-Speech Settings
    tts_provider: str = Field(default="kokoro", alias="TTS_PROVIDER")  # "kokoro", "edge", "elevenlabs", "google_cloud", "gtts", "fake"
    elevenlabs_api_key: str = Field(default="", alias="ELEVENLABS_API_KEY")
    elevenlabs_backup_api_key: str = Field(default="", alias="ELEVENLABS_BACKUP_API_KEY")
    hf_token: str = Field(default="", alias="HF_TOKEN")
    gcp_tts_api_key: str = Field(default="", alias="GCP_TTS_API_KEY")
    gcp_service_account_json: str = Field(default="", alias="GOOGLE_APPLICATION_CREDENTIALS")
    tts_voice_name: str = Field(default="af_heart", alias="TTS_VOICE_NAME")
    tts_speaking_rate: float = Field(default=1.0, alias="TTS_SPEAKING_RATE")
    audio_cache_dir: Path = Field(default=ROOT_DIR / "data" / "audio", alias="AUDIO_CACHE_DIR")

    # Gemini Live Interrupt Settings
    gemini_live_model: str = Field(
        default="gemini-2.5-flash-native-audio-preview-12-2025",
        alias="GEMINI_LIVE_MODEL",
    )
    gemini_live_voice: str = Field(default="Kore", alias="GEMINI_LIVE_VOICE")
    gemini_live_api_version: str = Field(default="v1alpha", alias="GEMINI_LIVE_API_VERSION")
    gemini_live_session_ttl_minutes: int = Field(default=30, alias="GEMINI_LIVE_SESSION_TTL_MINUTES")
    gemini_live_new_session_ttl_minutes: int = Field(default=2, alias="GEMINI_LIVE_NEW_SESSION_TTL_MINUTES")

config = PipelineConfig()
