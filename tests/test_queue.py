from openpyxl import Workbook, load_workbook
from openpyxl.worksheet.datavalidation import DataValidation

from applyapp.config import Settings
from applyapp.queue import fetch_pending_jobs, needs_google, queue_errors, update_job


def test_local_xlsx_round_trip(tmp_path):
    path = tmp_path / "jobs.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Job Postings", "Company", "Role", "Resume", "Cover Letter", "Status", "Error"])
    sheet.append(["https://jobs.example.com/a", "Northwind", "AE", "", "", "pending", ""])
    sheet.append(["https://jobs.example.com/b", "Contoso", "SE", "", "", "ready_for_review", ""])
    workbook.save(path)

    settings = Settings(job_queue="local", local_jobs_path=str(path))
    jobs = fetch_pending_jobs(settings)
    assert len(jobs) == 1
    assert jobs[0].company == "Northwind"
    update_job(
        settings,
        jobs[0],
        status="ready_for_review",
        company="Northwind Labs",
        resume_doc_url="file:///tmp/resume.docx",
        error="",
    )
    saved = load_workbook(path)
    sheet = saved.active
    headers = [sheet.cell(1, col).value for col in range(1, 9)]
    assert headers[3] == "Posting Text"
    assert sheet["B2"].value == "Northwind Labs"
    assert sheet["G2"].value == "ready_for_review"
    assert sheet["E2"].value == "file:///tmp/resume.docx"
    assert fetch_pending_jobs(settings) == []


def test_missing_workbook_is_created_empty(tmp_path):
    path = tmp_path / "fresh.xlsx"
    settings = Settings(job_queue="local", local_jobs_path=str(path))
    assert fetch_pending_jobs(settings) == []
    saved = load_workbook(path)
    assert saved.active["A1"].value == "Job Postings"
    assert saved.active["D1"].value == "Posting Text"
    assert saved.active.freeze_panes == "A2"
    assert saved.active.data_validations.dataValidation
    assert queue_errors(settings) == []


def test_existing_workbook_gains_posting_text_without_losing_tracking_columns(tmp_path):
    path = tmp_path / "tracker.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(
        [
            "Job Postings",
            "Company",
            "Role",
            "Organization",
            "Level",
            "Resume",
            "Cover Letter",
            "Status",
            "Error",
            "Applied",
            "Notes",
            "Reason",
        ]
    )
    sheet.append(["https://jobs.example.com/a", "Contoso", "Solutions Engineer", "", "", "", "", "pending", "", "", "Yes", ""])
    sheet.column_dimensions["K"].width = 24
    validation = DataValidation(type="list", formula1='"TBD,Yes,No"', allow_blank=True)
    validation.add("K2:K14")
    sheet.add_data_validation(validation)
    workbook.save(path)

    settings = Settings(job_queue="local", local_jobs_path=str(path))
    jobs = fetch_pending_jobs(settings)
    assert len(jobs) == 1
    assert jobs[0].company == "Contoso"
    assert jobs[0].role == "Solutions Engineer"
    assert jobs[0].posting_text == ""

    saved = load_workbook(path)
    headers = [saved.active.cell(1, col).value for col in range(1, 13)]
    assert headers[3] == "Posting Text"
    assert headers[10] == "Applied"
    assert headers[11] == "Notes"
    assert saved.active["B2"].value == "Contoso"
    assert saved.active["L2"].value == "Yes"
    ranges = [str(item.sqref) for item in saved.active.data_validations.dataValidation]
    assert ranges == ["L2:L14"]
    assert saved.active.column_dimensions["L"].width == 24


def test_old_workbook_gains_step_dates_and_keeps_the_finish_time(tmp_path):
    path = tmp_path / "jobs.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Job Postings", "Company", "Role", "Status", "Processed"])
    sheet.append(["https://jobs.example.com/a", "Northwind", "Engineer", "ready_for_review", "2026-12-04T15:00:00Z"])
    sheet.append(["https://jobs.example.com/b", "Contoso", "Analyst", "pending", "2026-12-01T15:00:00Z"])
    workbook.save(path)

    from applyapp.queue import fetch_all_jobs

    settings = Settings(job_queue="local", local_jobs_path=str(path))
    jobs = {job.company: job for job in fetch_all_jobs(settings)}
    assert jobs["Northwind"].date_completed == "2026-12-04T15:00:00Z"
    assert jobs["Contoso"].date_completed == ""
    saved = load_workbook(path).active
    headers = [saved.cell(1, col).value for col in range(1, (saved.max_column or 1) + 1)]
    headers = [header for header in headers if header]
    assert headers[-3:] == ["Date Added to the Queue", "Date Completed", "Date Applied"]


def test_old_interview_header_is_renamed_and_a_six_week_tbd_becomes_no(tmp_path):
    from datetime import datetime, timedelta, timezone

    from applyapp.queue import fetch_all_jobs

    path = tmp_path / "jobs.xlsx"
    old = (datetime.now(timezone.utc) - timedelta(weeks=6, days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    fresh = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Job Postings", "Status", "Applied", "First Interview", "Date Applied"])
    sheet.append(["https://jobs.example.com/old", "ready_for_review", "Yes", "TBD", old])
    sheet.append(["https://jobs.example.com/new", "ready_for_review", "Yes", "", fresh])
    sheet.append(["https://jobs.example.com/booked", "ready_for_review", "Yes", "Yes", old])
    workbook.save(path)

    settings = Settings(job_queue="local", local_jobs_path=str(path))
    jobs = {job.job_url: job for job in fetch_all_jobs(settings)}
    assert jobs["https://jobs.example.com/old"].interview == "No"
    assert jobs["https://jobs.example.com/new"].interview == "TBD"
    assert jobs["https://jobs.example.com/booked"].interview == "Yes"
    saved = load_workbook(path).active
    headers = [saved.cell(1, col).value for col in range(1, 6)]
    assert headers[3] == "Success (first interview)"
    assert saved.cell(2, 4).value == "No"
    assert saved.cell(3, 4).value == "TBD"
    assert saved.cell(4, 4).value == "Yes"
    formulas = [str(item.formula1) for item in saved.data_validations.dataValidation]
    assert any("TBD,Yes,No" in formula for formula in formulas)


def test_google_queue_still_requires_a_sheet_and_oauth():
    settings = Settings(job_queue="google", document_store="google", google_sheet_id="")
    assert "GOOGLE_SHEET_ID" in queue_errors(settings)
    assert needs_google(settings) is True


def test_fully_local_setup_does_not_need_google():
    settings = Settings(job_queue="local", document_store="local")
    assert needs_google(settings) is False
