"""Runtime settings loaded from the project `.env` (never from chat context).

`PROJECT_ROOT` is two levels above this file (`src/applyapp/config.py` → repo root)
so `.env`, `credentials.json`, and `token.json` resolve the same way whether you
run from Cursor, a LaunchAgent, or a future desktop wrapper.
"""

import os
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """All knobs the unattended worker needs. Extra env vars are ignored."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    anthropic_api_key: str = ""
    # Sonnet 5 is the quality/cost default for several structured calls per job.
    anthropic_model: str = "claude-sonnet-5"
    # OpenAI-compatible hosts (OpenAI, OpenRouter, Groq, Ollama, vLLM) use this key
    # when a step's provider is `openai` and that step has no key of its own.
    openai_api_key: str = ""

    # Defaults for every LLM step. Blank model/key inherit the Anthropic fields above
    # so an existing `.env` keeps working. Per-step vars override these.
    llm_provider: str = "anthropic"
    llm_model: str = ""
    llm_api_key: str = ""
    llm_base_url: str = ""

    analyze_provider: str = ""
    analyze_model: str = ""
    analyze_api_key: str = ""
    analyze_base_url: str = ""

    resume_provider: str = ""
    resume_model: str = ""
    resume_api_key: str = ""
    resume_base_url: str = ""

    cover_provider: str = ""
    cover_model: str = ""
    cover_api_key: str = ""
    cover_base_url: str = ""

    format_provider: str = ""
    format_model: str = ""
    format_api_key: str = ""
    format_base_url: str = ""

    critique_provider: str = ""
    critique_model: str = ""
    critique_api_key: str = ""
    critique_base_url: str = ""

    # Job chat on a completed row. Blank inherits LLM_* and then the Anthropic defaults.
    # The 7:00 run does not call this step.
    chat_provider: str = ""
    chat_model: str = ""
    chat_api_key: str = ""
    chat_base_url: str = ""

    google_sheet_id: str = ""
    # `google` is the Sheet. `local` is Agent Project Docs/Job Roles/jobs.xlsx with the same headers.
    job_queue: str = "google"
    local_jobs_path: str = ""
    google_seed_folder_id: str = ""
    google_output_folder_id: str = ""
    # Agent project docs are not seeds: the optimization paper and the document design spec.
    google_agent_docs_folder_id: str = ""
    # `google` reads and writes Drive Docs. `local` reads LOCAL_SEED_DIR and writes formatted .docx files.
    document_store: str = "google"
    local_seed_dir: str = ""
    local_agent_docs_dir: str = ""
    local_output_dir: str = ""
    # Review records for the local UI. Blank uses `.runs` inside LOCAL_OUTPUT_DIR,
    # or ~/ApplyApp/runs when finished files live in Drive.
    runs_dir: str = ""
    google_credentials_path: Path = Field(default=PROJECT_ROOT / "credentials.json")
    google_token_path: Path = Field(default=PROJECT_ROOT / "token.json")

    # Critique may send the writer back around this many times, then we format anyway.
    max_revisions: int = 2
    max_posting_chars: int = 50_000
    # Shared budget for accomplishments, the optimization paper, the design spec, voice, and prior resumes.
    max_seed_chars: int = 150_000


def write_private_text(path: Path, text: str) -> None:
    """Write a secret file other accounts on this machine cannot read."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.chmod(path, 0o600)


def tighten_private_file(path: Path) -> None:
    """Restrict an existing secret file. Missing files and chmod failures are ignored."""
    if not path.exists():
        return
    try:
        os.chmod(path, 0o600)
    except OSError:
        return


def get_settings() -> Settings:
    tighten_private_file(PROJECT_ROOT / ".env")
    settings = Settings()
    tighten_private_file(Path(settings.google_credentials_path))
    tighten_private_file(Path(settings.google_token_path))
    return settings
