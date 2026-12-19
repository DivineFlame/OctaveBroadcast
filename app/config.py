"""Application settings, read from environment variables."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    # Public base URL of the app, e.g. https://avatar.example.com (used to build share links)
    public_base_url: str = field(default_factory=lambda: os.environ.get("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/"))
    database_url: str = field(default_factory=lambda: os.environ.get("DATABASE_URL", "sqlite:///./data/octavebroadcast.db"))
    redis_url: str = field(default_factory=lambda: os.environ.get("REDIS_URL", "redis://localhost:6379/0"))
    data_dir: Path = field(default_factory=lambda: Path(os.environ.get("DATA_DIR", "./data")).resolve())

    # Security
    secret_key: str = field(default_factory=lambda: os.environ.get("SECRET_KEY", "change-me-in-production"))
    admin_email: str = field(default_factory=lambda: os.environ.get("ADMIN_EMAIL", "admin@example.com"))
    admin_password: str = field(default_factory=lambda: os.environ.get("ADMIN_PASSWORD", ""))
    cookie_secure: bool = field(default_factory=lambda: _bool("COOKIE_SECURE", True))
    session_hours: int = field(default_factory=lambda: int(os.environ.get("SESSION_HOURS", "72")))
    webhook_token: str = field(default_factory=lambda: os.environ.get("DOGRAH_WEBHOOK_TOKEN", ""))
    # Optional: lets the app create and update Dograh agents from a play's script
    dograh_api_url: str = field(default_factory=lambda: os.environ.get("DOGRAH_API_URL", "https://app.dograh.com").rstrip("/"))
    dograh_api_key: str = field(default_factory=lambda: os.environ.get("DOGRAH_API_KEY", ""))
    # Where the Dograh dashboard opens (differs from the API address on some self-hosted installs)
    dograh_app_url: str = field(default_factory=lambda: os.environ.get("DOGRAH_APP_URL", "").rstrip("/"))

    # Jobs: "rq" (production, Redis queue), "sync" (run inline, for tests/dev), "none" (don't run)
    queue_mode: str = field(default_factory=lambda: os.environ.get("QUEUE_MODE", "rq"))
    queue_name: str = field(default_factory=lambda: os.environ.get("QUEUE_NAME", "avatars"))
    job_timeout_seconds: int = field(default_factory=lambda: int(os.environ.get("JOB_TIMEOUT_SECONDS", "3600")))

    # Uploads and data retention
    max_upload_mb: int = field(default_factory=lambda: int(os.environ.get("MAX_UPLOAD_MB", "1024")))
    # false = delete the original upload once its avatar pack is ready (it can't be reprocessed then)
    keep_source_video: bool = field(default_factory=lambda: _bool("KEEP_SOURCE_VIDEO", True))
    # Time zone used for monthly usage limits (the month resets at midnight on the 1st here)
    app_timezone: str = field(default_factory=lambda: os.environ.get("APP_TIMEZONE", "Asia/Kolkata"))
    # Delete viewing records older than this many days (0 = keep forever)
    run_retention_days: int = field(default_factory=lambda: int(os.environ.get("RUN_RETENTION_DAYS", "0")))

    # Video processing
    face_model_path: str = field(default_factory=lambda: os.environ.get("FACE_LANDMARKER_MODEL", "/models/face_landmarker.task"))
    processing_fps: int = field(default_factory=lambda: int(os.environ.get("PROCESSING_FPS", "25")))
    max_frame_height: int = field(default_factory=lambda: int(os.environ.get("MAX_FRAME_HEIGHT", "720")))
    max_mouth_patches: int = field(default_factory=lambda: int(os.environ.get("MAX_MOUTH_PATCHES", "240")))

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def avatars_dir(self) -> Path:
        """Public avatar packs, served at /media/avatars/<id>/pack/..."""
        return self.data_dir / "avatars"

    @property
    def ads_dir(self) -> Path:
        """Ad images shown around the avatar, served at /media/ads/<play id>/<file>"""
        return self.data_dir / "ads"

    @property
    def intros_dir(self) -> Path:
        """Welcome clips played while a call connects, served at /media/intros/<play id>/<file>"""
        return self.data_dir / "intros"

    @property
    def private_dir(self) -> Path:
        """Private per-avatar files (voice sample), only served to signed-in admins."""
        return self.data_dir / "private"


_settings: Settings | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
        _settings.data_dir.mkdir(parents=True, exist_ok=True)
        _settings.uploads_dir.mkdir(parents=True, exist_ok=True)
        _settings.avatars_dir.mkdir(parents=True, exist_ok=True)
        _settings.private_dir.mkdir(parents=True, exist_ok=True)
        _settings.ads_dir.mkdir(parents=True, exist_ok=True)
        _settings.intros_dir.mkdir(parents=True, exist_ok=True)
    return _settings


def reset_settings() -> None:
    """Used by tests after changing environment variables."""
    global _settings
    _settings = None
