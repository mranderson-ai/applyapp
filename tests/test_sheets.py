from datetime import datetime, timezone

from applyapp.google.sheets import (
    all_jobs_from_grid,
    applied_column_requests,
    blank_row,
    cell_is_applied,
    cell_is_interview,
    completed_date_backfill,
    interview_maintenance_writes,
    interview_mark,
    interview_rename_requests,
    job_field_writes,
    jobs_from_grid,
)
from applyapp.models import JobRow

HEADERS = [
    "Job Postings",
    "Company",
    "Role",
    "Organization",
    "Level",
    "Resume",
    "Cover Letter",
    "Status",
    "Error",
]


def test_pending_and_processing_are_runnable():
    rows = [
        HEADERS,
        ["https://jobs.example.com/a", "Northwind", "Partner", "", "", "", "", "pending", ""],
        ["https://jobs.example.com/b", "Contoso", "SE", "", "", "", "", "processing", ""],
        ["https://jobs.example.com/c", "X", "Y", "", "", "http://docs", "", "ready_for_review", ""],
        ["https://jobs.example.com/d", "Z", "W", "", "", "", "", "error", "boom"],
        ["not-a-url", "", "", "", "", "", "", "pending", ""],
    ]
    jobs = jobs_from_grid(rows)
    assert [job.sheet_row for job in jobs] == [2, 3]
    assert jobs[0].company == "Northwind"
    assert jobs[1].status == "processing"


def test_all_jobs_keep_finished_rows_and_file_links():
    rows = [
        HEADERS,
        ["https://jobs.example.com/a", "Northwind", "Partner", "", "", "", "", "pending", ""],
        ["https://jobs.example.com/b", "Contoso", "SE", "", "", "", "", "processing", ""],
        ["https://jobs.example.com/c", "X", "Y", "", "", "http://docs", "", "ready_for_review", ""],
        ["https://jobs.example.com/d", "Z", "W", "", "", "", "", "error", "boom"],
    ]
    jobs = all_jobs_from_grid(rows)
    assert [job.status for job in jobs] == ["pending", "processing", "ready_for_review", "error"]
    assert jobs[2].resume_doc_url == "http://docs"
    assert jobs[3].error == "boom"


def test_blank_row_follows_headers():
    headers = ["Company", "Job Postings", "Role", "Posting Text"]
    row = blank_row(headers, job_url="https://jobs.example.com/a", company="Northwind", role="AE", posting_text="Own it.")
    assert row == ["Northwind", "https://jobs.example.com/a", "AE", "Own it."]


def test_blank_status_with_url_is_pending():
    rows = [
        HEADERS,
        ["https://jobs.example.com/a", "Acme", "AE", "", "", "", "", "", ""],
    ]
    jobs = jobs_from_grid(rows)
    assert len(jobs) == 1
    assert jobs[0].status == ""


def test_posting_text_is_kept_with_company_and_role():
    headers = [
        "Job Postings",
        "Company",
        "Role",
        "Posting Text",
        "Organization",
        "Level",
        "Resume",
        "Cover Letter",
        "Status",
        "Error",
    ]
    description = "Own the partner sales cycle. " * 20
    rows = [
        headers,
        [
            "https://jobs.example.com/a",
            "Northwind",
            "Solutions Engineer",
            description,
            "",
            "Senior",
            "",
            "",
            "pending",
            "",
        ],
    ]
    jobs = jobs_from_grid(rows)
    assert len(jobs) == 1
    assert jobs[0].posting_text == description.strip()
    assert jobs[0].company == "Northwind"
    assert jobs[0].role == "Solutions Engineer"


def test_blank_role_is_not_invented_when_a_description_was_pasted():
    headers = ["Job Postings", "Company", "Role", "Posting Text", "Organization", "Level", "Status"]
    rows = [
        headers,
        ["https://jobs.example.com/a", "Northwind", "", "A real description. " * 20, "Sales", "Senior", "pending"],
    ]
    jobs = jobs_from_grid(rows)
    assert jobs[0].role == ""
    assert jobs[0].posting_text.startswith("A real description.")


def test_writes_company_role_and_error():
    job = JobRow(
        sheet_row=2,
        job_url="https://jobs.example.com/a",
        company_col=1,
        role_col=2,
        resume_col=5,
        cover_col=6,
        status_col=7,
        error_col=8,
    )
    writes = dict(
        job_field_writes(
            job,
            {
                "status": "ready_for_review",
                "company": "Northwind",
                "role": "Partner Consultant",
                "error": "",
                "resume_doc_url": "https://docs.google.com/document/d/abc",
            },
        )
    )
    assert writes["B2"] == "Northwind"
    assert writes["C2"] == "Partner Consultant"
    assert writes["H2"] == "ready_for_review"
    assert writes["I2"] == ""
    assert writes["F2"].endswith("/abc")


def test_applied_column_is_read_and_written():
    headers = HEADERS + ["Applied"]
    rows = [
        headers,
        ["https://jobs.example.com/a", "Northwind", "Partner", "", "", "", "", "ready_for_review", "", "Yes"],
        ["https://jobs.example.com/b", "Contoso", "SE", "", "", "", "", "ready_for_review", "", "No"],
        ["https://jobs.example.com/c", "Fabrikam", "Writer", "", "", "", "", "pending", "", "TBD"],
    ]
    jobs = all_jobs_from_grid(rows)
    assert [cell_is_applied(job.applied) for job in jobs] == [True, False, False]
    assert jobs[0].applied_col == 9
    writes = dict(job_field_writes(jobs[1], {"applied": "Yes", "status": ""}))
    assert writes["J3"] == "Yes"
    assert writes["H3"] == ""
    requests = applied_column_requests(4, 9)
    assert requests[0]["insertDimension"]["range"]["startIndex"] == 9
    assert requests[1]["updateCells"]["rows"][0]["values"][0]["userEnteredValue"]["stringValue"] == "Applied"


def test_step_dates_are_read_with_the_row():
    headers = HEADERS + ["Processed", "Date Added to the Queue", "Date Completed", "Date Applied"]
    rows = [
        headers,
        [
            "https://jobs.example.com/a",
            "Northwind",
            "Partner",
            "",
            "",
            "",
            "",
            "ready_for_review",
            "",
            "2026-12-04T15:00:00Z",
            "2026-12-01T15:00:00Z",
            "2026-12-04T15:00:00Z",
            "",
        ],
    ]
    job = all_jobs_from_grid(rows)[0]
    assert job.date_added == "2026-12-01T15:00:00Z"
    assert job.date_completed == "2026-12-04T15:00:00Z"
    assert job.date_applied == ""
    writes = dict(job_field_writes(job, {"date_applied": "2026-12-05T15:00:00Z"}))
    assert writes["M2"] == "2026-12-05T15:00:00Z"


def test_completed_date_backfill_copies_processed_for_finished_rows():
    headers = HEADERS + ["Processed", "Date Completed"]
    rows = [
        headers,
        ["https://jobs.example.com/a", "Northwind", "Partner", "", "", "", "", "pending", "", "2026-12-01T15:00:00Z", ""],
        ["https://jobs.example.com/b", "Contoso", "SE", "", "", "", "", "ready_for_review", "", "2026-12-04T15:00:00Z", ""],
        ["https://jobs.example.com/c", "Fabrikam", "Writer", "", "", "", "", "error", "", "2026-12-04T16:00:00Z", "2026-12-02T15:00:00Z"],
    ]
    assert completed_date_backfill(rows) == [("K3", "2026-12-04T15:00:00Z")]


def test_only_yes_counts_as_a_first_interview():
    assert interview_mark("Yes") == "yes"
    assert interview_mark("No") == "no"
    assert interview_mark("TBD") == "tbd"
    assert interview_mark("") == ""
    assert cell_is_interview("Yes") is True
    assert cell_is_interview("TBD") is False
    assert cell_is_interview("No") is False


def test_tbd_becomes_no_six_weeks_after_date_applied():
    headers = ["Job Postings", "Status", "Applied", "First Interview", "Date Applied"]
    rows = [
        headers,
        ["https://jobs.example.com/old", "ready_for_review", "Yes", "TBD", "2026-10-01T15:00:00Z"],
        ["https://jobs.example.com/edge", "ready_for_review", "Yes", "TBD", "2026-10-09T15:00:00Z"],
        ["https://jobs.example.com/fresh", "ready_for_review", "Yes", "TBD", "2026-10-10T15:00:00Z"],
        ["https://jobs.example.com/blank", "ready_for_review", "Yes", "", "2026-11-01T15:00:00Z"],
        ["https://jobs.example.com/yes", "ready_for_review", "Yes", "Yes", "2026-09-01T15:00:00Z"],
        ["https://jobs.example.com/no", "ready_for_review", "Yes", "No", "2026-09-01T15:00:00Z"],
        ["https://jobs.example.com/waiting", "ready_for_review", "No", "TBD", "2026-09-01T15:00:00Z"],
        ["https://jobs.example.com/undated", "ready_for_review", "Yes", "", ""],
    ]
    now = datetime(2026, 11, 20, 15, 0, tzinfo=timezone.utc)
    assert dict(interview_maintenance_writes(rows, now=now)) == {
        "D2": "No",
        "D3": "No",
        "D5": "TBD",
        "D9": "TBD",
    }


def test_renaming_the_interview_header_sets_the_dropdown():
    requests = interview_rename_requests(7, 13)
    header = requests[0]["updateCells"]["rows"][0]["values"][0]
    assert header["userEnteredValue"]["stringValue"] == "Success (first interview)"
    rule = requests[2]["setDataValidation"]["rule"]
    values = [item["userEnteredValue"] for item in rule["condition"]["values"]]
    assert values == ["TBD", "Yes", "No"]
    assert rule["showCustomUi"] is True
    assert requests[2]["setDataValidation"]["range"]["startColumnIndex"] == 13
