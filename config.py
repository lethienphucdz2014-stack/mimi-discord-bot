from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent


def _parse_channel_ids(raw: str) -> set[int]:
    ids: set[int] = set()
    for part in raw.split(","):
        cleaned = part.strip()
        if cleaned.isdigit():
            ids.add(int(cleaned))
    return ids


@dataclass(frozen=True)
class Settings:
    """Application configuration loaded from environment variables."""

    discord_token: str
    ai_provider: str = "auto"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    ollama_base_url: str = "http://localhost:11434"
    ollama_fast_model: str = "gemma3:1b"
    ollama_model: str = "gemma3:4b"
    ollama_num_ctx: int = 2048
    openai_base_url: str = "https://api.groq.com/openai/v1"
    openai_api_key: str = ""
    openai_model: str = "llama-3.3-70b-versatile"
    bot_name: str = "Mimi"
    default_pronouns: str = "cậu - mình"
    default_mood: str = "ngot_ngao"
    max_history_messages: int = 24
    temperature: float = 0.9
    max_output_tokens: int = 240
    allowed_channel_ids: set[int] = field(default_factory=set)
    db_path: Path = BASE_DIR / "data" / "waguri_memory.db"
    extra_persona: str = ""
    health_port: int = 0


def load_settings(env_path: Path | None = None) -> Settings:
    """Load settings from `.env` and environment variables."""
    target_env = env_path or (BASE_DIR / ".env")
    if target_env.exists():
        load_dotenv(dotenv_path=target_env, override=False)

    provider = os.getenv("AI_PROVIDER", "auto").strip().lower()
    if provider not in {"auto", "gemini", "ollama", "openai_compatible"}:
        raise ValueError(
            f"AI_PROVIDER không hợp lệ: '{provider}'. Hãy chọn 'auto', 'gemini', 'ollama', hoặc 'openai_compatible'."
        )

    db_raw = os.getenv("DB_PATH", "").strip()
    db_path = Path(db_raw) if db_raw else (BASE_DIR / "data" / "waguri_memory.db")
    port_raw = os.getenv("PORT", os.getenv("HEALTH_PORT", "0")).strip()

    return Settings(
        discord_token=os.getenv("DISCORD_TOKEN", "").strip(),
        ai_provider=provider,
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip(),
        ollama_base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").strip().rstrip("/"),
        ollama_fast_model=os.getenv("OLLAMA_FAST_MODEL", "gemma3:1b").strip(),
        ollama_model=os.getenv("OLLAMA_MODEL", "gemma3:4b").strip(),
        ollama_num_ctx=max(512, int(os.getenv("OLLAMA_NUM_CTX", "2048"))),
        openai_base_url=os.getenv("OPENAI_BASE_URL", "https://api.groq.com/openai/v1").strip().rstrip("/"),
        openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
        openai_model=os.getenv("OPENAI_MODEL", "llama-3.3-70b-versatile").strip(),
        bot_name=os.getenv("BOT_NAME", "Mimi").strip() or "Mimi",
        default_pronouns=os.getenv("DEFAULT_PRONOUNS", "cậu - mình").strip() or "cậu - mình",
        default_mood=os.getenv("DEFAULT_MOOD", "ngot_ngao").strip() or "ngot_ngao",
        max_history_messages=max(4, int(os.getenv("MAX_HISTORY_MESSAGES", "24"))),
        temperature=float(os.getenv("TEMPERATURE", "0.9")),
        max_output_tokens=max(80, int(os.getenv("MAX_OUTPUT_TOKENS", "240"))),
        allowed_channel_ids=_parse_channel_ids(os.getenv("ALLOWED_CHANNEL_IDS", "")),
        db_path=db_path,
        extra_persona=os.getenv("EXTRA_PERSONA", "").strip(),
        health_port=int(port_raw) if port_raw.isdigit() else 0,
    )
