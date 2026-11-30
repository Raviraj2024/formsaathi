from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def _bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).lower() in {"1", "true", "yes", "on"}


def _secret(data_dir: Path) -> str:
    configured = os.getenv("APP_SECRET", "").strip()
    if configured:
        return configured
    data_dir.mkdir(parents=True, exist_ok=True)
    secret_file = data_dir / "app_secret"
    if secret_file.exists():
        return secret_file.read_text(encoding="utf-8").strip()
    value = secrets.token_urlsafe(48)
    secret_file.write_text(value, encoding="utf-8")
    try:
        secret_file.chmod(0o600)
    except OSError:
        pass
    return value


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    upload_dir: Path
    audio_dir: Path
    db_path: Path
    secret: str
    demo_mode: bool
    llm_base_url: str
    llm_api_key: str
    llm_model: str
    employee_username: str
    employee_password: str
    tts_url: str
    tts_voice: str
    tts_lang_default: str
    secure_cookies: bool
    max_upload_bytes: int = 15 * 1024 * 1024

    @property
    def llm_ready(self) -> bool:
        return bool(self.llm_base_url and self.llm_api_key and self.llm_model)


def load_settings() -> Settings:
    data = Path(os.getenv("DATA_DIR", ROOT / "data"))
    uploads = Path(os.getenv("UPLOAD_DIR", ROOT / "uploads"))
    audio = Path(os.getenv("AUDIO_CACHE_DIR", ROOT / "audio_cache"))
    return Settings(
        data_dir=data,
        upload_dir=uploads,
        audio_dir=audio,
        db_path=Path(os.getenv("DATABASE_PATH", data / "formsaathi.db")),
        secret=_secret(data),
        demo_mode=_bool("DEMO_MODE", True),
        llm_base_url=os.getenv("LLM_BASE_URL", "").rstrip("/"),
        llm_api_key=os.getenv("LLM_API_KEY", ""),
        llm_model=os.getenv("LLM_MODEL", ""),
        employee_username=os.getenv("EMPLOYEE_USERNAME", ""),
        employee_password=os.getenv("EMPLOYEE_PASSWORD", ""),
        tts_url=os.getenv("TTS_URL", "http://tts:8001").rstrip("/"),
        tts_voice=os.getenv("TTS_VOICE", "Vaidehi"),
        tts_lang_default=os.getenv("TTS_LANG_DEFAULT", "hi"),
        secure_cookies=_bool("SECURE_COOKIES", False),
    )


settings = load_settings()
