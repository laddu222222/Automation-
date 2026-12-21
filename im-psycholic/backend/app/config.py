"""Central configuration for I'M PSYCHOLIC.

All secrets come from environment / backend/.env (never hardcoded).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

try:
    from dotenv import load_dotenv
except Exception:  # pragma: no cover - dotenv optional at runtime
    def load_dotenv(*_a, **_k):
        return False

# backend/app/config.py -> backend/ (this file's parent dir)
BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_ROOT = BACKEND_DIR.parent

load_dotenv(BACKEND_DIR / ".env")


def _env(key: str, default: str = "") -> str:
    return os.environ.get(key, default).strip()


def _env_int(key: str, default: int) -> int:
    try:
        return int(_env(key, str(default)))
    except ValueError:
        return default


def _env_list(key: str, default: str = "") -> list[str]:
    raw = _env(key, default)
    return [x.strip() for x in raw.split(",") if x.strip()]


def _env_bool(key: str, default: bool = False) -> bool:
    raw = _env(key, "1" if default else "0").lower()
    return raw in ("1", "true", "yes", "on")


def _env_float(key: str, default: float) -> float:
    try:
        return float(_env(key, str(default)) or default)
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    # Core
    app_secret: str = field(default_factory=lambda: _env("APP_SECRET", "dev-secret-change-me"))
    admin_username: str = field(default_factory=lambda: _env("ADMIN_USERNAME", "admin"))
    admin_password: str = field(default_factory=lambda: _env("ADMIN_PASSWORD", ""))
    data_dir: Path = field(default_factory=lambda: (BACKEND_DIR / _env("DATA_DIR", "../data")).resolve())
    log_level: str = field(default_factory=lambda: _env("LOG_LEVEL", "INFO"))

    # Gemini
    gemini_api_key: str = field(default_factory=lambda: _env("GEMINI_API_KEY"))
    # Extra free-tier keys. Each key gets its own 20 requests/day/model, so
    # rotating across keys multiplies the usable daily budget. Order is stable:
    # GEMINI_API_KEY, GEMINI_API_KEY_2, GEMINI_API_KEY_3, then GEMINI_API_KEYS.
    gemini_api_key_2: str = field(default_factory=lambda: _env("GEMINI_API_KEY_2"))
    gemini_api_key_3: str = field(default_factory=lambda: _env("GEMINI_API_KEY_3"))
    gemini_api_keys_extra: tuple = field(default_factory=lambda: tuple(
        _env_list("GEMINI_API_KEYS")))
    gemini_model_fast: str = field(default_factory=lambda: _env("GEMINI_MODEL_FAST", "gemini-3.8-flash,gemini-3.7-flash,gemini-3.6-flash,gemini-3.5-flash"))
    gemini_model_pro: str = field(default_factory=lambda: _env("GEMINI_MODEL_PRO", "gemini-3.1-pro-preview,gemini-pro-latest"))
    gemini_image_model: str = field(default_factory=lambda: _env("GEMINI_IMAGE_MODEL", "gemini-2.5-flash-image"))
    # empty = this Gemini key has no Veo access; the chain skips to the next provider
    gemini_video_model: str = field(default_factory=lambda: _env("GEMINI_VIDEO_MODEL", ""))

    # Image generation: Cloudflare Workers AI first, NVIDIA NIM, Gemini AI.
    image_provider_order: tuple = field(default_factory=lambda: tuple(
        _env_list("IMAGE_PROVIDER_ORDER", "cloudflare,nvidia,gemini")))
    # Scene reference image (img2img conditioning). Keeps the two hosts and the
    # studio identical in every scene; replace the file to change the look.
    scene_reference_image: str = field(
        default_factory=lambda: _env("SCENE_REFERENCE_IMAGE", ""))
    fal_key: str = field(default_factory=lambda: _env("FAL_KEY"))
    openai_api_key: str = field(default_factory=lambda: _env("OPENAI_API_KEY"))
    groq_api_key: str = field(default_factory=lambda: _env("GROQ_API_KEY"))
    hf_token: str = field(default_factory=lambda: _env("HF_TOKEN"))
    sambanova_api_key: str = field(default_factory=lambda: _env("SAMBANOVA_API_KEY"))
    mistral_api_key: str = field(default_factory=lambda: _env("MISTRAL_API_KEY"))
    jogg_api_key: str = field(default_factory=lambda: _env("JOGG_API_KEY"))
    krea_api_key: str = field(default_factory=lambda: _env("KREA_API_KEY"))
    apify_api_token: str = field(default_factory=lambda: _env("APIFY_API_TOKEN"))
    nvidia_api_key: str = field(default_factory=lambda: _env("NVIDIA_API_KEY"))
    cloudflare_api_token: str = field(default_factory=lambda: _env("CLOUDFLARE_API_TOKEN"))
    cloudflare_account_id: str = field(default_factory=lambda: _env("CLOUDFLARE_ACCOUNT_ID"))
    pollinations_enabled: bool = field(default_factory=lambda: _env_bool("POLLINATIONS_ENABLED", False))
    pollinations_model: str = field(default_factory=lambda: _env("POLLINATIONS_MODEL", "flux"))
    pollinations_api_key: str = field(default_factory=lambda: _env("POLLINATIONS_API_KEY"))
    pollinations_timeout: int = field(default_factory=lambda: _env_int("POLLINATIONS_TIMEOUT", 150))
    # The public endpoint allows roughly 1 image / 45 s per IP. Requests wait
    # for a slot instead of hammering the service.
    pollinations_min_interval: float = field(default_factory=lambda: _env_float("POLLINATIONS_MIN_INTERVAL", 45.0))
    pollinations_max_wait: float = field(default_factory=lambda: _env_float("POLLINATIONS_MAX_WAIT", 90.0))

    # Optional stock media (only used when a valid key is supplied).
    pexels_api_key: str = field(default_factory=lambda: _env("PEXELS_API_KEY"))
    pixabay_api_key: str = field(default_factory=lambda: _env("PIXABAY_API_KEY"))

    # Local AntiGem youtube-automation extension (YouTube SEO plugin).
    youtube_seo_plugin_enabled: bool = field(default_factory=lambda: _env_bool(
        "YOUTUBE_SEO_PLUGIN_ENABLED", True))
    youtube_seo_plugin_js: str = field(default_factory=lambda: _env(
        "YOUTUBE_SEO_PLUGIN_JS",
        "/data/user/0/ai.antigem/files/home/extensions/youtube-automation/youtube-seo-advanced.js"))

    # Local AntiGem Blender Forge extension: real 3D meshes + CPU PNG renders.
    blender_forge_enabled: bool = field(default_factory=lambda: _env_bool(
        "BLENDER_FORGE_ENABLED", True))
    blender_forge_js: str = field(default_factory=lambda: _env(
        "BLENDER_FORGE_JS",
        "/data/user/0/ai.antigem/files/home/extensions/blender-forge/worker.js"))
    blender_forge_timeout: int = field(default_factory=lambda: _env_int(
        "BLENDER_FORGE_TIMEOUT", 180))
    thumbnail_3d_enabled: bool = field(default_factory=lambda: _env_bool(
        "THUMBNAIL_3D_ENABLED", True))

    # Local AntiGem 2D Video Editing Studio: kinetic vertical cards for Shorts.
    two_d_studio_enabled: bool = field(default_factory=lambda: _env_bool(
        "TWO_D_STUDIO_ENABLED", True))
    two_d_studio_dir: str = field(default_factory=lambda: _env(
        "TWO_D_STUDIO_DIR",
        "/data/user/0/ai.antigem/files/home/extensions/2d-video-editing-studio"))
    shorts_2d_intro: bool = field(default_factory=lambda: _env_bool(
        "SHORTS_2D_INTRO", True))
    shorts_2d_style: str = field(default_factory=lambda: _env(
        "SHORTS_2D_STYLE", "kinetic"))

    budget_longform: int = field(default_factory=lambda: _env_int("BUDGET_LONGFORM", 80))
    budget_shorts: int = field(default_factory=lambda: _env_int("BUDGET_SHORTS", 15))
    budget_reserve: int = field(default_factory=lambda: _env_int("BUDGET_RESERVE", 5))
    # Free-tier safety: Gemini's free tier allows 20 requests/day/model.
    # 0 disables the local cap (paid plan). Calls beyond the cap are deferred
    # to the next Pacific-midnight quota reset instead of failing the job.
    gemini_daily_requests_per_model: int = field(
        default_factory=lambda: _env_int("GEMINI_DAILY_REQUESTS_PER_MODEL", 20))
    # Keep this many requests/model free for production-critical stages when
    # optional agents (analytics extras, directives, trend enrichment) run.
    gemini_critical_reserve: int = field(
        default_factory=lambda: _env_int("GEMINI_CRITICAL_RESERVE", 5))

    # ElevenLabs
    elevenlabs_api_key: str = field(default_factory=lambda: _env("ELEVENLABS_API_KEY"))
    eleven_voice_male: str = field(default_factory=lambda: _env("ELEVEN_VOICE_MALE"))
    eleven_voice_female: str = field(default_factory=lambda: _env("ELEVEN_VOICE_FEMALE"))
    eleven_model_id: str = field(default_factory=lambda: _env("ELEVEN_MODEL_ID", "eleven_multilingual_v2"))
    eleven_stability: float = field(default_factory=lambda: float(_env("ELEVEN_STABILITY", "0.5") or 0.5))
    eleven_similarity: float = field(default_factory=lambda: float(_env("ELEVEN_SIMILARITY", "0.75") or 0.75))

    # Video providers
    video_provider_order: tuple = field(default_factory=lambda: tuple(_env_list("VIDEO_PROVIDER_ORDER", "veo,runway,kling,local")))
    replicate_api_token: str = field(default_factory=lambda: _env("REPLICATE_API_TOKEN"))
    runway_api_key: str = field(default_factory=lambda: _env("RUNWAY_API_KEY"))
    runway_base_url: str = field(default_factory=lambda: _env("RUNWAY_BASE_URL", "https://api.dev.runwayml.com/v1"))
    kling_access_key: str = field(default_factory=lambda: _env("KLING_ACCESS_KEY"))
    kling_secret_key: str = field(default_factory=lambda: _env("KLING_SECRET_KEY"))
    # direct bearer key (Kling Open API "api-key-kling-..." style) - takes priority
    kling_api_key: str = field(default_factory=lambda: _env("KLING_API_KEY"))
    kling_base_url: str = field(default_factory=lambda: _env("KLING_BASE_URL", "https://api.klingai.com"))

    # YouTube
    youtube_client_id: str = field(default_factory=lambda: _env("YOUTUBE_CLIENT_ID"))
    youtube_client_secret: str = field(default_factory=lambda: _env("YOUTUBE_CLIENT_SECRET"))
    youtube_refresh_token: str = field(default_factory=lambda: _env("YOUTUBE_REFRESH_TOKEN"))
    youtube_api_key: str = field(default_factory=lambda: _env("YOUTUBE_API_KEY"))

    # Schedules
    schedule_tz: str = field(default_factory=lambda: _env("SCHEDULE_TZ", "Asia/Kolkata"))
    research_time: str = field(default_factory=lambda: _env("RESEARCH_TIME", "03:00"))
    publish_time: str = field(default_factory=lambda: _env("PUBLISH_TIME", "03:00"))
    analytics_time: str = field(default_factory=lambda: _env("ANALYTICS_TIME", "06:00"))
    maintenance_time: str = field(default_factory=lambda: _env("MAINTENANCE_TIME", "04:30"))
    shorts_publish_times: tuple = field(default_factory=lambda: tuple(_env_list("SHORTS_PUBLISH_TIMES")))

    # Production targets
    daily_longform_count: int = field(default_factory=lambda: _env_int("DAILY_LONGFORM_COUNT", 1))
    daily_shorts_min: int = field(default_factory=lambda: _env_int("DAILY_SHORTS_MIN", 2))
    daily_shorts_max: int = field(default_factory=lambda: _env_int("DAILY_SHORTS_MAX", 3))
    min_longform_seconds: int = field(default_factory=lambda: _env_int("MIN_LONGFORM_SECONDS", 480))
    target_longform_seconds: int = field(default_factory=lambda: _env_int("TARGET_LONGFORM_SECONDS", 600))

    # Notifications
    telegram_bot_token: str = field(default_factory=lambda: _env("TELEGRAM_BOT_TOKEN"))
    telegram_chat_id: str = field(default_factory=lambda: _env("TELEGRAM_CHAT_ID"))

    # Reliability
    jwt_expire_hours: int = field(default_factory=lambda: _env_int("JWT_EXPIRE_HOURS", 12))
    retry_base_seconds: int = field(default_factory=lambda: _env_int("RETRY_BASE_SECONDS", 30))
    retry_max_seconds: int = field(default_factory=lambda: _env_int("RETRY_MAX_SECONDS", 1800))
    job_max_attempts: int = field(default_factory=lambda: _env_int("JOB_MAX_ATTEMPTS", 5))

    # ---- derived values ----
    @property
    def gemini_api_keys(self) -> list[str]:
        """All configured Gemini keys, de-duplicated, in priority order."""
        raw = ([self.gemini_api_key, self.gemini_api_key_2, self.gemini_api_key_3]
               + list(self.gemini_api_keys_extra))
        out: list[str] = []
        for key in raw:
            key = (key or "").strip()
            if key and key not in out:
                out.append(key)
        return out

    # ---- derived paths ----
    @property
    def db_path(self) -> Path:
        return self.data_dir / "psycholic.db"

    @property
    def storage_dir(self) -> Path:
        return self.data_dir / "storage"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def assets_dir(self) -> Path:
        return PROJECT_ROOT / "assets"

    def ensure_dirs(self) -> None:
        for p in (self.data_dir, self.storage_dir, self.logs_dir,
                  self.storage_dir / "longform", self.storage_dir / "shorts",
                  self.storage_dir / "thumbnails", self.storage_dir / "audio",
                  self.storage_dir / "scenes", self.storage_dir / "broll",
                  self.storage_dir / "subtitles"):
            p.mkdir(parents=True, exist_ok=True)


settings = Settings()

# Channel identity - persistent brand/character specification reused by
# every agent (prompt reuse = quota optimization, spec section 16.7).
CHANNEL_IDENTITY = {
    "project_name": "I'M PSYCHOLIC",
    "niche": ["Dark Psychology", "Self-Improvement"],
    "primary_audience": "USA",
    "secondary_audiences": ["Canada", "UK", "Australia"],
    "language": "English",
    "visual_style": "Premium 3D Animated Psychology Podcast Edition - two stylized hosts "
                    "seated at a round wooden podcast table with two boom-arm condenser "
                    "microphones and a small mixer, cream armchairs, dark tiled "
                    "acoustic-panel wall with potted plants, cinematic soft key light "
                    "with warm rim light, deep navy and charcoal palette, shallow depth "
                    "of field, no text, no watermark, no logos, not photorealistic, "
                    "not live action",
    "male_character": {
        "name": "Male Host",
        "role": "Podcast host / questioner / topic introducer",
        "appearance": "Stylish confident 3D animated young man, curly dark hair, "
                      "orange-tinted sunglasses, orange over-ear headphones, navy blazer "
                      "over grey tee, luxury wristwatch, expressive friendly smile",
        "voice": "Indian English accent, deep and mature, confident and professional, "
                 "natural conversational tone, medium speed, clear pronunciation",
    },
    "female_character": {
        "name": "Female Guest",
        "role": "Podcast guest / answerer / psychology explainer",
        "appearance": "Stylish professional 3D animated young woman, blonde curly hair, "
                      "black round glasses, black over-ear headphones, cream blouse, "
                      "olive trousers, warm expressive smile and natural hand gestures",
        "voice": "Indian English accent, sweet and pleasant, soft and calm, expressive and warm, "
                 "medium-slow speed, clear pronunciation",
    },
    "content_safety": "Dark Psychology content focuses on awareness, understanding human behavior, "
                      "recognizing manipulation, personal protection and healthy self-improvement. "
                      "Never teach coercive manipulation, abuse, exploitation or harmful tactics.",
}
