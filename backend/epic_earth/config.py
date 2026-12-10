"""Settings, read once from environment variables (see backend/.env.example)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


def _int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


def _float(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


@dataclass
class Settings:
    # Where NASA's EPIC service lives. No API key is needed for this host.
    epic_base_url: str = field(default_factory=lambda: _env("EPIC_BASE_URL", "https://epic.gsfc.nasa.gov"))

    # Database: SQLite by default; any SQLAlchemy URL works (e.g. Postgres).
    data_dir: Path = field(default_factory=lambda: Path(_env("DATA_DIR", "./data")))
    database_url: str = field(default_factory=lambda: _env("DATABASE_URL", ""))

    # Storage for finished videos: "local" (served by this app) or "s3"
    # (any S3-compatible store, e.g. Cloudflare R2).
    storage_backend: str = field(default_factory=lambda: _env("STORAGE_BACKEND", "local"))
    s3_bucket: str = field(default_factory=lambda: _env("S3_BUCKET", ""))
    s3_endpoint_url: str = field(default_factory=lambda: _env("S3_ENDPOINT_URL", ""))
    s3_region: str = field(default_factory=lambda: _env("S3_REGION", "auto"))
    s3_prefix: str = field(default_factory=lambda: _env("S3_PREFIX", "renders/"))
    # Public URL that serves the bucket (e.g. an R2 custom domain).
    s3_public_base_url: str = field(default_factory=lambda: _env("S3_PUBLIC_BASE_URL", ""))

    # Public URL of this API, used to build links to locally stored media.
    public_base_url: str = field(default_factory=lambda: _env("PUBLIC_BASE_URL", "http://localhost:8000"))
    # Comma-separated origins allowed to call the API from a browser.
    cors_origins: str = field(default_factory=lambda: _env("CORS_ORIGINS", "*"))

    # Rendering.
    video_size: int = field(default_factory=lambda: _int("VIDEO_SIZE", 2048))  # full-resolution MP4
    web_video_size: int = field(default_factory=lambda: _int("WEB_VIDEO_SIZE", 1024))  # MP4 for the player
    fps: int = field(default_factory=lambda: _int("FPS", 30))
    duration_seconds: float = field(default_factory=lambda: _float("DURATION_SECONDS", 60))
    video_crf: int = field(default_factory=lambda: _int("VIDEO_CRF", 20))
    video_preset: str = field(default_factory=lambda: _env("VIDEO_PRESET", "medium"))
    gif_size: int = field(default_factory=lambda: _int("GIF_SIZE", 400))
    gif_fps: int = field(default_factory=lambda: _int("GIF_FPS", 15))
    gif_duration_seconds: float = field(default_factory=lambda: _float("GIF_DURATION_SECONDS", 12))
    render_threads: int = field(default_factory=lambda: _int("RENDER_THREADS", os.cpu_count() or 2))

    # Job queue.
    worker_concurrency: int = field(default_factory=lambda: _int("WORKER_CONCURRENCY", 1))
    max_queued_jobs: int = field(default_factory=lambda: _int("MAX_QUEUED_JOBS", 20))
    # Start the background worker inside the API process.
    run_worker: bool = field(default_factory=lambda: _env("RUN_WORKER", "1") == "1")
    # Days need at least this many photos to make a video.
    min_images: int = field(default_factory=lambda: _int("MIN_IMAGES", 4))

    def __post_init__(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        if not self.database_url:
            self.database_url = f"sqlite:///{(self.data_dir / 'epic_earth.db').resolve()}"

    @property
    def frame_count(self) -> int:
        return int(round(self.fps * self.duration_seconds))

    @property
    def render_key(self) -> str:
        """Identifies the output settings. Changing any of them (or the
        renderer version) makes every date render afresh."""
        from . import RENDERER_VERSION

        return (
            f"v{RENDERER_VERSION}-{self.video_size}px-{self.fps}fps-{self.duration_seconds:g}s"
        )

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


_settings: Settings | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings


def set_settings(settings: Settings) -> None:
    """For tests."""
    global _settings
    _settings = settings
