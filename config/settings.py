"""
config/settings.py
------------------
Central configuration loaded from .env via pydantic-settings.
All other modules import `settings` from here — never read env vars directly.
"""

from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
    )

    # LLM
    openai_api_key: str = Field(default="", description="OpenAI API key")
    openai_api_base: str | None = Field(default=None, description="Optional: reseller/proxy base URL")
    openai_model: str | None = Field(default=None, description="Optional: override model name from .env")
    llm_model: str = Field(
        default="gpt-4o",
        description="OpenAI model to use for all agent calls",
    )

    # File watcher
    watch_path: str = Field(default="", description="Root shared drive path to monitor")
    file_watcher_debounce: float = Field(
        default=3.0, description="Seconds to wait after last file event before processing"
    )

    # RAG / ChromaDB
    chroma_db_path: str = Field(default="./chroma_db")
    rag_collection_name: str = Field(default="dqr_kb")
    rag_top_k: int = Field(default=6, description="Number of RAG chunks to retrieve per query")

    # API
    api_host: str = Field(default="0.0.0.0")
    api_port: int = Field(default=8000)

    # Logging
    log_level: str = Field(default="INFO")

    # Multi-agent system
    template_folder_path: str = Field(
        default="",
        description="Path to root folder containing .do file templates per activity",
    )
    recipient_email: str = Field(
        default="",
        description="Email address to send DQR completion reports to",
    )

    # DQR behaviour
    # Issues with severity below this threshold are auto-fixed; at or above, they get a comment
    auto_fix_severity_threshold: int = Field(
        default=2,
        description="1=trivial auto-fix, 2=minor auto-fix, 3+=author comment required",
    )

    # DQR validation thresholds (example defaults; set your programme's own values in .env)
    winsor_tail: float = Field(
        default=0.01, description="Share trimmed at each tail when winsorising (0.01 = 1st/99th percentile)"
    )
    member_absence_months: int = Field(
        default=6, description="Household members absent longer than this many months are excluded"
    )
    participant_min_age: int = Field(default=18, description="Minimum eligible participant age")
    participant_max_age: int = Field(default=100, description="Maximum plausible participant age")
    group_min_size: int = Field(default=10, description="Minimum expected savings group size")
    group_max_size: int = Field(default=30, description="Maximum expected savings group size")


# Convenience accessor used by agent modules — prefers OPENAI_MODEL if set
def get_model(s: Settings) -> str:
    return s.openai_model or s.llm_model

settings = Settings()
