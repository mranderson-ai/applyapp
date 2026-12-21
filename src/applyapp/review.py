"""JSON the review page renders. No HTTP here.

A row is viewable once it is `ready_for_review` or `error`. Pending and running
rows stay on the queue list without the fit map, so a refresh during a run
does not draw a half-finished draft. File opens stay inside `LOCAL_OUTPUT_DIR`
or are https links the queue already stored.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlparse

from applyapp.config import Settings
from applyapp.coverage import keyword_coverage
from applyapp.models import JobRow, rehome_match_gaps
from applyapp.posting import validate_public_url
from applyapp.google.sheets import cell_is_applied, cell_is_interview, interview_mark
from applyapp.queue import fetch_all_jobs, job_by_row, jobs_path, section_for
from applyapp.runs import record_for_job

VIEWABLE = {"ready_for_review", "error"}
_STAGES = (
    ("posting", "Posting"),
    ("analysis", "Analysis"),
    ("resume", "Resume"),
    ("cover", "Cover letter"),
    ("critique", "Critique"),
    ("files", "Files"),
)
_OPEN = {"resume", "cover", "qa", "folder"}


@dataclass(frozen=True)
class Target:
    """Something the review page is allowed to open or download."""

    kind: str
    value: str
    filename: str = ""


def source_labels(settings: Settings) -> tuple[str, str]:
    queue = settings.job_queue.strip().lower() or "google"
    store = settings.document_store.strip().lower() or "google"
    if queue == "local":
        queue_label = f"Queue · {jobs_path(settings).name}"
    else:
        queue_label = "Queue · Google Sheet"
    store_label = "Files · this Mac" if store == "local" else "Files · Google Drive"
    return queue_label, store_label


def display_status(status: str) -> str:
    text = (status or "").strip().lower()
    if text in {"", "pending"}:
        return "pending"
    return text


def build_queue(settings: Settings) -> dict:
    queue_label, store_label = source_labels(settings)
    jobs = []
    for job in fetch_all_jobs(settings):
        status = display_status(job.status)
        record = _matching_record(settings, job) if status in VIEWABLE else None
        jobs.append(_summary(job, status=status, has_record=record is not None, record=record))
    applied = [item for item in jobs if item["section"] == "applied"]
    first_interviews = sum(1 for item in applied if item["interview"])
    return {
        "queue": settings.job_queue.strip().lower() or "google",
        "document_store": settings.document_store.strip().lower() or "google",
        "queue_label": queue_label,
        "store_label": store_label,
        "jobs": jobs,
        "interview_kpis": {
            "first_interviews": first_interviews,
            "applied": len(applied),
            "conversion": None if not applied else first_interviews / len(applied),
        },
    }


def build_job(settings: Settings, sheet_row: int) -> dict:
    job = job_by_row(settings, sheet_row)
    if job is None:
        raise KeyError(sheet_row)
    status = display_status(job.status)
    summary = _summary(job, status=status, has_record=False)
    if status not in VIEWABLE:
        return {
            "viewable": False,
            "job": summary,
            "company": job.company,
            "role": job.role,
            "note": "The fit map, keyword coverage, and preview show up once this row is ready for review or has errored.",
        }
    record = _matching_record(settings, job)
    summary["has_record"] = record is not None
    company, role = _identity(job, record)
    payload = {
        "viewable": True,
        "job": summary,
        "company": company,
        "role": role,
        "error": (record or {}).get("error") or job.error,
        "files": _files(job, record),
        "processed_at": job.processed_at or (record or {}).get("processed_at") or "",
    }
    if record is None:
        payload["note"] = (
            "This row finished before a review record was saved. "
            "Run it again to capture the fit map, keyword coverage, and preview."
        )
        return payload
    passes = _passes(record)
    failures = _failure_reasons(record)
    payload.update(
        {
            "revision_count": int(record.get("revision_count") or 0),
            "pipeline": _pipeline(record, status),
            "fit": _fit(record),
            "keywords": _keywords(record),
            "score": _score(record),
            "critique_failures": failures,
            "practice_notes": _practice_notes(record),
            "preview": {
                "resume_blocks": record.get("resume_blocks") or [],
                "cover_blocks": record.get("cover_blocks") or [],
                "resume_text": record.get("resume_text") or "",
                "cover_text": record.get("cover_text") or "",
                "qa_notes": record.get("qa_notes") or "",
            },
            "posting_text": record.get("posting_text") or "",
            "passes": passes,
            "banner": _banner(passes, status, record),
        }
    )
    return payload


def resolve_target(settings: Settings, sheet_row: int, which: str) -> Target:
    """A file or link for one viewable row. Local files must sit in the output folder."""
    if which not in _OPEN:
        raise ValueError("Unknown file.")
    job = job_by_row(settings, sheet_row)
    if job is None:
        raise KeyError(sheet_row)
    if display_status(job.status) not in VIEWABLE:
        raise ValueError("Open the files once this row is ready for review or has errored.")
    record = _matching_record(settings, job)
    url = _file_url(job, record, which)
    if not url:
        raise LookupError("There is no file for that yet.")
    https = _https(url)
    if https:
        validate_public_url(https)
        return Target(kind="https", value=https)
    path = _file_path(url)
    if path is None or not _within_output(settings, path):
        raise PermissionError("That file is outside the output folder.")
    if which == "folder":
        if not path.is_dir():
            raise LookupError("That folder is not on this computer.")
        return Target(kind="directory", value=str(path), filename=path.name)
    if not path.is_file() or path.suffix.lower() != ".docx":
        raise LookupError("That file is not on this computer.")
    return Target(kind="file", value=str(path), filename=path.name)


def _summary(job: JobRow, *, status: str, has_record: bool, record: dict | None = None) -> dict:
    return {
        "sheet_row": job.sheet_row,
        "job_url": job.job_url,
        "company": job.company,
        "role": job.role,
        "status": status,
        "error": job.error,
        "processed_at": job.processed_at,
        "output_folder_url": job.output_folder_url,
        "resume_doc_url": job.resume_doc_url,
        "cover_letter_doc_url": job.cover_letter_doc_url,
        "viewable": status in VIEWABLE,
        "has_record": has_record,
        "applied": cell_is_applied(job.applied) or status == "applied",
        "interview": cell_is_interview(job.interview),
        "interview_mark": interview_mark(job.interview),
        "date_added": job.date_added,
        "date_completed": job.date_completed,
        "date_applied": job.date_applied,
        "section": section_for(job),
        "keywords": _keyword_brief(record) if record else None,
        "fit": _fit_brief(record) if record else None,
        "score": _score(record) if record else None,
        "critique_passed": _critique_passed(record) if record else None,
    }


def _matching_record(settings: Settings, job: JobRow) -> dict | None:
    return record_for_job(settings, job)


def _mapping(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _identity(job: JobRow, record: dict | None) -> tuple[str, str]:
    record = record or {}
    analysis = _mapping(record.get("analysis"))
    company = job.company or record.get("company") or analysis.get("company") or ""
    role = job.role or record.get("role") or analysis.get("role_title") or ""
    return str(company), str(role)


def _files(job: JobRow, record: dict | None) -> dict[str, str]:
    record = record or {}
    return {
        "resume": job.resume_doc_url or record.get("resume_doc_url") or "",
        "cover": job.cover_letter_doc_url or record.get("cover_letter_doc_url") or "",
        "folder": job.output_folder_url or record.get("output_folder_url") or "",
        "qa": record.get("qa_doc_url") or "",
    }


def _file_url(job: JobRow, record: dict | None, which: str) -> str:
    files = _files(job, record)
    return files.get(which) or ""


def _fit(record: dict) -> dict:
    analysis = rehome_match_gaps(_mapping(record.get("analysis")))
    omitted = [{"source": "resume", "text": item} for item in record.get("resume_omitted") or []]
    omitted.extend({"source": "cover", "text": item} for item in record.get("cover_omitted") or [])
    return {
        "must_have": _string_list(analysis.get("must_have_skills")),
        "nice_to_have": _string_list(analysis.get("nice_to_have")),
        "overlap": _string_list(analysis.get("overlap_with_seeds")),
        "gaps": _string_list(analysis.get("gaps_do_not_fabricate")),
        "omitted": omitted,
        "summary": str(analysis.get("summary") or ""),
        "tone": str(analysis.get("posting_tone") or ""),
    }


def _keywords(record: dict) -> dict:
    analysis = _mapping(record.get("analysis"))
    items = keyword_coverage(_string_list(analysis.get("keywords_for_ats")), str(record.get("resume_text") or ""))
    covered = sum(1 for item in items if item["covered"])
    return {"items": items, "covered": covered, "total": len(items)}


def _keyword_brief(record: dict) -> dict | None:
    data = _keywords(record)
    if not data["total"]:
        return None
    return {
        "covered": data["covered"],
        "total": data["total"],
        "sample": [str(item["keyword"]) for item in data["items"][:4]],
    }


def _fit_brief(record: dict) -> dict | None:
    fit = _fit(record)
    if not (fit["overlap"] or fit["gaps"] or fit["omitted"] or fit["must_have"]):
        return None
    return {
        "overlap": len(fit["overlap"]),
        "gaps": len(fit["gaps"]),
        "omitted": len(fit["omitted"]),
    }


def _pipeline(record: dict, status: str) -> list[dict[str, str]]:
    flags = {
        "posting": bool(str(record.get("posting_text") or "").strip()),
        "analysis": bool(_mapping(record.get("analysis"))),
        "resume": bool(str(record.get("resume_text") or "").strip()),
        "cover": bool(str(record.get("cover_text") or "").strip()),
        "critique": bool(_mapping(record.get("critique"))),
        "files": bool(record.get("resume_doc_url") or record.get("cover_letter_doc_url")),
    }
    stages: list[dict[str, str]] = []
    failed = False
    for key, label in _STAGES:
        if flags[key]:
            state = "done"
        elif status == "error" and not failed:
            state = "failed"
            failed = True
        else:
            state = "pending"
        stages.append({"id": key, "label": label, "state": state})
    return stages


def _passes(record: dict) -> dict[str, bool] | None:
    critique = _mapping(record.get("critique"))
    if "resume_pass" not in critique and "cover_letter_pass" not in critique:
        return None
    return {
        "resume_pass": bool(critique.get("resume_pass")),
        "cover_letter_pass": bool(critique.get("cover_letter_pass")),
    }


def _banner(passes: dict[str, bool] | None, status: str, record: dict | None = None) -> str:
    if status != "ready_for_review":
        return ""
    reasons = _failure_reasons(record or {})
    if not reasons:
        return ""
    return "Critique failed. " + " ".join(reasons)


def _critique(record: dict | None) -> dict:
    if not record:
        return {}
    return _mapping(record.get("critique"))


def _score(record: dict | None) -> int | None:
    value = _critique(record).get("score")
    try:
        score = int(value)
    except (TypeError, ValueError):
        return None
    if 1 <= score <= 10:
        return score
    return None


def _critique_passed(record: dict | None) -> bool | None:
    critique = _critique(record)
    if not critique:
        return None
    if "resume_failures" in critique or "cover_failures" in critique:
        return not _failure_reasons(record or {})
    if "resume_pass" not in critique and "cover_letter_pass" not in critique:
        return None
    return bool(critique.get("resume_pass")) and bool(critique.get("cover_letter_pass"))


def _failure_reasons(record: dict) -> list[str]:
    critique = _critique(record)
    if "resume_failures" in critique or "cover_failures" in critique:
        return _string_list(critique.get("resume_failures")) + _string_list(critique.get("cover_failures"))
    reasons: list[str] = []
    if critique.get("resume_pass") is False:
        reasons.append(_legacy_reason("Resume", critique.get("resume_feedback"), critique.get("accuracy_notes")))
    if critique.get("cover_letter_pass") is False:
        reasons.append(_legacy_reason("Cover letter", critique.get("cover_letter_feedback"), critique.get("tone_notes")))
    return [item for item in reasons if item]


def _legacy_reason(label: str, feedback: object, notes: object) -> str:
    text = " ".join(str(feedback or "").split()) or " ".join(str(notes or "").split())
    if text:
        return f"{label}: {text}"
    return f"{label}: the critique recorded a failure and did not name the unsupported fact."


def _practice_notes(record: dict) -> list[str]:
    return _string_list(_critique(record).get("practice_notes"))


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if str(item).strip()]


def _https(url: str) -> str:
    text = url.strip()
    parsed = urlparse(text)
    if parsed.scheme != "https" or not parsed.hostname:
        return ""
    if any(ord(char) < 32 for char in text):
        return ""
    return text


def _file_path(url: str) -> Path | None:
    parsed = urlparse(url.strip())
    if parsed.scheme != "file":
        return None
    return Path(unquote(parsed.path))


def _within_output(settings: Settings, path: Path) -> bool:
    root = settings.local_output_dir.strip()
    if not root:
        return False
    try:
        resolved = path.expanduser().resolve()
        root_path = Path(root).expanduser().resolve()
    except OSError:
        return False
    return resolved.is_relative_to(root_path)
