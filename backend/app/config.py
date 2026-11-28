"""Application configuration and runtime path management."""

from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Central settings loaded from environment variables and .env."""

    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Paths
    project_root: Path = PROJECT_ROOT
    data_dir: Path = PROJECT_ROOT / "data"
    db_path: Path = PROJECT_ROOT / "data" / "autoclipper.db"
    assets_dir: Path = PROJECT_ROOT / "data" / "assets"
    ring_buffer_dir: Path = PROJECT_ROOT / "data" / "ring_buffers"
    raw_clips_dir: Path = PROJECT_ROOT / "data" / "raw_clips"
    rendered_clips_dir: Path = PROJECT_ROOT / "data" / "rendered_clips"
    browser_profiles_dir: Path = PROJECT_ROOT / "data" / "browser_profiles"
    temp_dir: Path = PROJECT_ROOT / "data" / "tmp"

    # LLM / B-Roll APIs
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3-flash-preview"
    gemini_judge_model: str = "gemini-3-flash-preview"
    groq_api_key: str = ""
    groq_model: str = "llama-3.3-70b-versatile"
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen2.5:7b"
    pexels_api_key: str = ""
    llm_quota_saver_mode: bool = True

    # Whisper & Rendering
    whisper_model_size: str = "base"
    whisper_device: str = "auto"
    whisper_compute_type: str = "auto"
    use_nvenc: bool = True
    render_video_crf: int = 24

    # Storage Janitor & Queue Backpressure
    storage_max_gb: float = 4.0
    storage_janitor_enabled: bool = True
    storage_janitor_interval_sec: int = 900
    storage_keep_published_hours: float = 24.0
    storage_max_queued_clips_per_campaign: int = 15
    storage_delete_raw_after_render: bool = True

    # Campaign Lifecycle & Auto-Rotation
    campaign_lifecycle_enabled: bool = True
    campaign_lifecycle_interval_sec: int = 1800
    campaign_focus_niche: str = "GTA6"
    campaign_auto_rotate_new: bool = True
    campaign_target_active_count: int = 3
    campaign_include_logo_campaigns: bool = False

    # Server
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    frontend_origin: str = "http://localhost:5173"

    # Official Platform OAuth / API Publishing
    youtube_client_id: str = ""
    youtube_client_secret: str = ""
    youtube_default_privacy: str = "public"
    tiktok_client_key: str = ""
    tiktok_client_secret: str = ""
    tiktok_post_mode: str = "inbox"
    instagram_app_id: str = ""
    instagram_app_secret: str = ""
    oauth_redirect_base_url: str = "http://127.0.0.1:8000"

    def ensure_directories(self) -> None:
        """Create required runtime directories if missing."""
        for directory in (
            self.data_dir,
            self.assets_dir,
            self.ring_buffer_dir,
            self.raw_clips_dir,
            self.rendered_clips_dir,
            self.browser_profiles_dir,
            self.temp_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)


settings = Settings()
settings.ensure_directories()


def persist_env_keys(updates: dict[str, str]) -> None:
    """Update or append key=value entries in the project's .env file."""
    env_path = settings.project_root / ".env"
    lines: list[str] = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    remaining = dict(updates)
    new_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if "=" in line and not stripped.startswith("#"):
            key, _val = line.split("=", 1)
            k = key.strip()
            if k in remaining:
                new_lines.append(f"{k}={remaining.pop(k)}")
                continue
        new_lines.append(line)
    for k, v in remaining.items():
        new_lines.append(f"{k}={v}")
    env_path.write_text("\n".join(new_lines).rstrip() + "\n", encoding="utf-8")
