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


def _sample_row(**named: str) -> list[str]:
    row = [""] * len(LOCAL_HEADERS)
    for name, value in named.items():
        row[LOCAL_HEADERS.index(name)] = value
    return row


def _write_workbook(path: str, output: Path) -> None:
    resume = (output / "northwind-resume.docx").resolve().as_uri()
    cover = (output / "northwind-cover.docx").resolve().as_uri()
    folder = output.resolve().as_uri()
    queued = [
        ("contoso", "Contoso", "Analyst", "", "2026-12-16T15:00:00Z"),
        ("fabrikam", "Fabrikam", "Program Manager", "processing", "2026-12-16T15:10:00Z"),
        ("litware", "Litware", "Account Executive", "pending", "2026-12-15T18:00:00Z"),
        ("tailspin", "Tailspin Toys", "Recruiter", "pending", "2026-12-14T16:30:00Z"),
        ("fourth-coffee", "Fourth Coffee", "Customer Success Manager", "", "2026-12-17T13:20:00Z"),
    ]
    ready = [
        ("northwind", "Northwind", "Engineer", "2026-12-01T15:00:00Z", "2026-12-04T15:00:00Z"),
        ("lucerne", "Lucerne Publishing", "Editor", "2026-11-28T14:00:00Z", "2026-12-08T16:00:00Z"),
        ("graphic-design", "Graphic Design Institute", "Designer", "2026-12-02T19:00:00Z", "2026-12-09T15:30:00Z"),
        ("alpine", "Alpine Ski House", "Data Analyst", "2026-12-05T12:00:00Z", "2026-12-11T18:10:00Z"),
    ]
    failed = [
        ("adventure", "Adventure Works", "Site Reliability Engineer", "The posting page returned no description.", "2026-12-02T15:00:00Z", "2026-12-04T15:04:00Z"),
        ("coho", "Coho Winery", "Sales Manager", "The posting page timed out.", "2026-12-06T17:00:00Z", "2026-12-10T15:12:00Z"),
    ]
    applied = [
        ("wide-world", "Wide World Importers", "Product Designer", "TBD", "2026-12-01T15:00:00Z", "2026-12-03T15:00:00Z", "2026-12-05T15:00:00Z"),
        ("nod", "Nod Publishers", "Content Strategist", "Yes", "2026-11-20T15:00:00Z", "2026-11-22T15:00:00Z", "2026-11-24T15:00:00Z"),
        ("blue-yonder", "Blue Yonder Airlines", "Product Manager", "No", "2026-11-18T15:00:00Z", "2026-11-21T15:00:00Z", "2026-11-26T15:00:00Z"),
        ("proseware", "Proseware", "Security Analyst", "Yes", "2026-12-03T15:00:00Z", "2026-12-06T15:00:00Z", "2026-12-09T15:00:00Z"),
        ("margies", "Margie's Travel", "Operations Lead", "No", "2026-12-04T15:00:00Z", "2026-12-07T15:00:00Z", "2026-12-12T15:00:00Z"),
    ]
    rows = []
    for slug, company, role, status, added in queued:
        rows.append(
            _sample_row(
                **{
                    "Job Postings": f"https://jobs.example.com/{slug}",
                    "Company": company,
                    "Role": role,
                    "Status": status,
                    "Date Added to the Queue": added,
                }
            )
        )
    for slug, company, role, added, completed in ready:
        rows.append(
            _sample_row(
                **{
                    "Job Postings": f"https://jobs.example.com/{slug}",
                    "Company": company,
                    "Role": role,
                    "Resume": resume,
                    "Cover Letter": cover,
                    "Status": "ready_for_review",
                    "Output": folder,
                    "Processed": completed,
                    "Date Added to the Queue": added,
                    "Date Completed": completed,
                }
            )
        )
    for slug, company, role, error, added, completed in failed:
        rows.append(
            _sample_row(
                **{
                    "Job Postings": f"https://jobs.example.com/{slug}",
                    "Company": company,
                    "Role": role,
                    "Status": "error",
                    "Error": error,
                    "Processed": completed,
                    "Date Added to the Queue": added,
                    "Date Completed": completed,
                }
            )
        )
    for slug, company, role, interview, added, completed, applied_on in applied:
        rows.append(
            _sample_row(
                **{
                    "Job Postings": f"https://jobs.example.com/{slug}",
                    "Company": company,
                    "Role": role,
                    "Resume": resume,
                    "Cover Letter": cover,
                    "Status": "ready_for_review",
                    "Output": folder,
                    "Processed": completed,
                    "Applied": "Yes",
                    "Success (first interview)": interview,
                    "Date Added to the Queue": added,
                    "Date Completed": completed,
                    "Date Applied": applied_on,
                }
            )
        )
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
    for slug, _company, role, error in (
        ("adventure", "Adventure Works", "Site Reliability Engineer", "The posting page returned no description."),
        ("coho", "Coho Winery", "Sales Manager", "The posting page timed out."),
    ):
        save_record(
            settings,
            record_from_state(
                {
                    "job": jobs[f"https://jobs.example.com/{slug}"],
                    "posting_text": "",
                    "posting_title": role,
                },
                status="error",
                error=error,
            ),
        )
    reviews = [
        ("wide-world", "Wide World Importers", "Product Designer", ["Python"], ["Kubernetes"], ["Python", "Kubernetes"], "Alex Rivera\n\nPython services.", True, True),
        ("lucerne", "Lucerne Publishing", "Editor", ["Editing", "Python"], [], ["Editing", "Python"], "Alex Rivera\n\nEditing and Python services.", True, True),
        ("graphic-design", "Graphic Design Institute", "Designer", ["Figma"], ["Brand systems"], ["Figma", "Brand systems"], "Alex Rivera\n\nFigma libraries.", True, False),
        ("alpine", "Alpine Ski House", "Data Analyst", ["SQL", "Python"], ["Looker"], ["SQL", "Python", "Looker"], "Alex Rivera\n\nSQL and Python services.", True, True),
        ("nod", "Nod Publishers", "Content Strategist", ["Editing"], [], ["Editing", "Content strategy"], "Alex Rivera\n\nEditing programs.", True, True),
        ("blue-yonder", "Blue Yonder Airlines", "Product Manager", ["Roadmaps"], ["SQL"], ["Roadmaps", "SQL"], "Alex Rivera\n\nProduct roadmaps.", True, True),
        ("proseware", "Proseware", "Security Analyst", ["Python", "SQL"], [], ["Python", "SQL"], "Alex Rivera\n\nPython and SQL services.", True, True),
        ("margies", "Margie's Travel", "Operations Lead", ["Operations"], ["Salesforce"], ["Operations", "Salesforce"], "Alex Rivera\n\nOperations programs.", False, True),
    ]
    for slug, company, role, overlap, gaps, keywords, resume_text, resume_pass, cover_pass in reviews:
        save_record(
            settings,
            _record(
                jobs[f"https://jobs.example.com/{slug}"],
                resume,
                cover,
                qa,
                folder,
                status="ready_for_review",
                company=company,
                role=role,
                overlap=overlap,
                gaps=gaps,
                keywords=keywords,
                resume_text=resume_text,
                resume_pass=resume_pass,
                cover_pass=cover_pass,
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
    overlap: list[str] | None = None,
    gaps: list[str] | None = None,
    keywords: list[str] | None = None,
    resume_text: str = "Alex Rivera\n\nPython services.",
    resume_pass: bool = True,
    cover_pass: bool = True,
) -> dict:
    overlap = ["Python services"] if overlap is None else overlap
    gaps = ["Kubernetes"] if gaps is None else gaps
    keywords = ["Python", "Kubernetes"] if keywords is None else keywords
    return record_from_state(
        {
            "job": job,
            "revision_count": 1,
            "posting_text": f"{company} is hiring a {role}. " + ", ".join(keywords) + ".",
            "posting_title": role,
            "analysis": {
                "company": company,
                "role_title": role,
                "must_have_skills": keywords[:1] or ["Python"],
                "nice_to_have": ["SQL"],
                "overlap_with_seeds": overlap,
                "gaps_do_not_fabricate": gaps,
                "keywords_for_ats": keywords,
                "summary": "A sample fit map so the review page can be opened before setup.",
            },
            "resume": {"full_text": resume_text, "omitted_requirements": gaps},
            "cover_letter": {"full_text": f"Dear {company} Team,", "omitted_requirements": []},
            "critique": {
                "score": 8 if resume_pass and cover_pass else 3,
                "resume_pass": resume_pass,
                "cover_letter_pass": cover_pass,
                "resume_failures": [] if resume_pass else ["Resume: the operations program is not in the accomplishments."],
                "cover_failures": [] if cover_pass else ["Cover letter: the brand-systems claim is not in the accomplishments."],
                "practice_notes": [] if resume_pass and cover_pass else ["The draft is shorter than a person would submit."],
            },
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
