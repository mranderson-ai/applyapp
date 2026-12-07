"""Structured review records, one JSON file per queue row.

The graph keeps analysis, drafts, and critique in memory, then writes a prose
QA file. The review page needs the structured fields (skills, gaps, keywords,
blocks) after the process has exited, including when a row errors partway
through. Records stay on this computer. Drive still holds the Docs when that
is the document store. The file is private to the user account because it
contains the resume and the posting.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from applyapp.config import PROJECT_ROOT, Settings, write_private_text
from applyapp.errors import redact_secrets
from applyapp.models import JobRow
from applyapp.nodes import _qa_notes

logger = logging.getLogger(__name__)
_TEXT_CAP = 80_000


def runs_directory(settings: Settings) -> Path:
    """Where review JSON is written.

    `RUNS_DIR` wins. Otherwise a local output folder gets a `.runs` directory
    beside the Word files. Drive-only setups use `~/ApplyApp/runs`.
    """
    raw = settings.runs_dir.strip()
    if raw:
        path = Path(raw).expanduser()
        return path.resolve() if path.is_absolute() else (PROJECT_ROOT / path).resolve()
    output = settings.local_output_dir.strip()
    if output:
        return Path(output).expanduser().resolve() / ".runs"
    return (Path.home() / "ApplyApp" / "runs").resolve()


def save_record(settings: Settings, record: dict) -> Path:
    directory = runs_directory(settings)
    directory.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass
    path = directory / f"row-{int(record['sheet_row'])}.json"
    write_private_text(path, json.dumps(record, indent=2, ensure_ascii=False) + "\n")
    logger.info("Saved review record for row %s", record["sheet_row"])
    return path


def load_record(settings: Settings, sheet_row: int) -> dict | None:
    path = runs_directory(settings) / f"row-{int(sheet_row)}.json"
    data = _read_record(path)
    if data is None:
        return None
    if int(data.get("sheet_row") or 0) != int(sheet_row):
        return None
    return data


def record_for_job(settings: Settings, job: JobRow) -> dict | None:
    """The review for this posting, even if the sheet row number has changed.

    Records are filed by the row number at save time. Inserting rows above a
    finished job moves it, so the page matches the posting URL instead.
    """
    url = (job.job_url or "").strip()
    if not url:
        return None
    direct = load_record(settings, job.sheet_row)
    if direct and (direct.get("job_url") or "").strip() == url:
        return direct
    best: dict | None = None
    best_stamp = ""
    root = runs_directory(settings)
    if not root.is_dir():
        return None
    for path in root.glob("row-*.json"):
        data = _read_record(path)
        if data is None or (data.get("job_url") or "").strip() != url:
            continue
        stamp = str(data.get("processed_at") or "")
        if best is None or stamp >= best_stamp:
            best = data
            best_stamp = stamp
    return best


def _read_record(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        logger.warning("Could not read review record %s", path.name)
        return None
    if not isinstance(data, dict):
        return None
    return data


def record_from_state(state: dict, *, status: str, error: str = "") -> dict:
    """Pick the fields the review page draws. Seed text stays out of the file."""
    normalized = dict(state)
    job = _as_job(normalized.get("job"))
    normalized["job"] = job
    for key in ("analysis", "resume", "cover_letter", "critique"):
        normalized[key] = _as_dict(normalized.get(key))
    analysis = normalized["analysis"]
    resume = normalized["resume"]
    cover = normalized["cover_letter"]
    try:
        qa = _qa_notes(normalized)
    except Exception:
        logger.exception("Could not build QA notes for row %s", job.sheet_row)
        qa = ""
    return {
        "version": 1,
        "sheet_row": job.sheet_row,
        "job_url": job.job_url,
        "company": job.company or str(analysis.get("company") or ""),
        "role": job.role or str(analysis.get("role_title") or ""),
        "status": status,
        "error": redact_secrets(error)[:500],
        "processed_at": job.processed_at,
        "posting_title": str(normalized.get("posting_title") or "")[:500],
        "posting_text": str(normalized.get("posting_text") or "")[:_TEXT_CAP],
        "analysis": _plain(analysis),
        "resume_text": str(resume.get("full_text") or "")[:_TEXT_CAP],
        "cover_text": str(cover.get("full_text") or "")[:_TEXT_CAP],
        "resume_omitted": _strings(resume.get("omitted_requirements")),
        "cover_omitted": _strings(cover.get("omitted_requirements")),
        "critique": _plain(normalized["critique"]),
        "revision_count": int(normalized.get("revision_count") or 0),
        "resume_blocks": _blocks(normalized.get("formatted_resume")),
        "cover_blocks": _blocks(normalized.get("formatted_cover_letter")),
        "output_folder_url": str(normalized.get("output_folder_url") or job.output_folder_url or ""),
        "resume_doc_url": str(normalized.get("resume_doc_url") or job.resume_doc_url or ""),
        "cover_letter_doc_url": str(normalized.get("cover_letter_doc_url") or job.cover_letter_doc_url or ""),
        "qa_doc_url": str(normalized.get("qa_doc_url") or ""),
        "qa_notes": qa,
    }


def _as_job(value: object) -> JobRow:
    if isinstance(value, JobRow):
        return value
    if isinstance(value, dict):
        return JobRow.model_validate(value)
    raise RuntimeError("The job graph lost the queue row.")


def _as_dict(value: object) -> dict:
    if value is None:
        return {}
    if hasattr(value, "model_dump"):
        value = value.model_dump()
    return dict(value) if isinstance(value, dict) else {}


def _plain(value: object) -> object:
    return json.loads(json.dumps(value, default=str))


def _strings(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    items: list[str] = []
    for item in value:
        text = " ".join(str(item).split())
        if text:
            items.append(text)
    return items


def _blocks(value: object) -> list[dict[str, str]]:
    if isinstance(value, dict):
        value = value.get("blocks") or []
    if not isinstance(value, list):
        return []
    blocks: list[dict[str, str]] = []
    for block in value:
        if hasattr(block, "model_dump"):
            block = block.model_dump()
        if not isinstance(block, dict) or not block.get("kind"):
            continue
        blocks.append({"kind": str(block.get("kind")), "text": str(block.get("text") or "")})
    return blocks
