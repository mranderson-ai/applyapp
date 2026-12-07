"""A local queue of fictional jobs so the review page can open with no setup.

The workbook and review records live in a temporary folder. Nothing here is
written to the user's Sheet or jobs.xlsx.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from openpyxl import Workbook

from applyapp.config import Settings
from applyapp.models import JobRow
from applyapp.queue import LOCAL_HEADERS, fetch_all_jobs
from applyapp.runs import record_from_state, save_record


def sample_settings() -> Settings:
    """Settings for a throwaway local queue. Safe to open before `applyapp init`."""
    root = Path(tempfile.mkdtemp(prefix="applyapp-sample-"))
    (root / "seeds").mkdir()
    output = root / "output"
    output.mkdir()
    settings = Settings(
        job_queue="local",
        document_store="local",
        local_jobs_path=str(root / "jobs.xlsx"),
        local_seed_dir=str(root / "seeds"),
        local_output_dir=str(output),
        runs_dir=str(root / "runs"),
        anthropic_api_key="sample",
    )
    _write_workbook(settings.local_jobs_path, output)
    _write_records(settings, output)
    return settings


def _write_workbook(path: str, output: Path) -> None:
    resume = (output / "northwind-resume.docx").resolve().as_uri()
    cover = (output / "northwind-cover.docx").resolve().as_uri()
    folder = output.resolve().as_uri()
    rows = [
        ["https://jobs.example.com/contoso", "Contoso", "Analyst", "", "", "", "", "", "", "", "", "", ""],
        ["https://jobs.example.com/fabrikam", "Fabrikam", "Program Manager", "", "", "", "", "", "processing", "", "", "", ""],
        [
            "https://jobs.example.com/northwind",
            "Northwind",
            "Engineer",
            "",
            "",
            "",
            resume,
            cover,
            "ready_for_review",
            "",
            folder,
            "2026-12-04T15:00:00+00:00",
            "",
        ],
        [
            "https://jobs.example.com/adventure",
            "Adventure Works",
            "Site Reliability Engineer",
            "",
            "",
            "",
            "",
            "",
            "error",
            "The posting page returned no description.",
            "",
            "2026-12-04T15:04:00+00:00",
            "",
        ],
        [
            "https://jobs.example.com/wide-world",
            "Wide World Importers",
            "Product Designer",
            "",
            "",
            "",
            resume,
            cover,
            "ready_for_review",
            "",
            folder,
            "2026-12-03T15:00:00+00:00",
            "Yes",
        ],
    ]
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(LOCAL_HEADERS)
    for row in rows:
        sheet.append(row)
    for name in ("northwind-resume.docx", "northwind-cover.docx", "qa.docx"):
        (output / name).write_bytes(b"PK\x03\x04sample")
    workbook.save(path)


def _write_records(settings: Settings, output: Path) -> None:
    jobs = {job.job_url: job for job in fetch_all_jobs(settings)}
    resume = (output / "northwind-resume.docx").resolve().as_uri()
    cover = (output / "northwind-cover.docx").resolve().as_uri()
    qa = (output / "qa.docx").resolve().as_uri()
    folder = output.resolve().as_uri()
    save_record(settings, _record(jobs["https://jobs.example.com/northwind"], resume, cover, qa, folder, status="ready_for_review"))
    failed = jobs["https://jobs.example.com/adventure"]
    save_record(
        settings,
        record_from_state(
            {
                "job": failed,
                "posting_text": "",
                "posting_title": "Site Reliability Engineer",
            },
            status="error",
            error="The posting page returned no description.",
        ),
    )
    save_record(
        settings,
        _record(
            jobs["https://jobs.example.com/wide-world"],
            resume,
            cover,
            qa,
            folder,
            status="ready_for_review",
            company="Wide World Importers",
            role="Product Designer",
        ),
    )


def _record(
    job: JobRow,
    resume: str,
    cover: str,
    qa: str,
    folder: str,
    *,
    status: str,
    company: str = "Northwind",
    role: str = "Engineer",
) -> dict:
    return record_from_state(
        {
            "job": job,
            "revision_count": 1,
            "posting_text": f"{company} is hiring a {role}. Python and Kubernetes.",
            "posting_title": role,
            "analysis": {
                "company": company,
                "role_title": role,
                "must_have_skills": ["Python"],
                "nice_to_have": ["SQL"],
                "overlap_with_seeds": ["Python services"],
                "gaps_do_not_fabricate": ["Kubernetes"],
                "keywords_for_ats": ["Python", "Kubernetes"],
                "summary": "A sample fit map so the review page can be opened before setup.",
            },
            "resume": {"full_text": "Alex Rivera\n\nPython services.", "omitted_requirements": ["Kubernetes"]},
            "cover_letter": {"full_text": f"Dear {company} Team,", "omitted_requirements": []},
            "critique": {"resume_pass": True, "cover_letter_pass": True},
            "formatted_resume": {
                "blocks": [
                    {"kind": "name", "text": "Alex Rivera"},
                    {"kind": "section", "text": "Experience"},
                    {"kind": "bullet", "text": "Python services"},
                ]
            },
            "formatted_cover_letter": {"blocks": [{"kind": "paragraph", "text": f"Dear {company} Team,"}]},
            "resume_doc_url": resume,
            "cover_letter_doc_url": cover,
            "output_folder_url": folder,
            "qa_doc_url": qa,
        },
        status=status,
    )
