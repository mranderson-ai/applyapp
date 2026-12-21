import json
import threading
import urllib.error
import urllib.request

import pytest
from openpyxl import Workbook, load_workbook

from applyapp.config import Settings
from applyapp.coverage import keyword_coverage
from applyapp.posting import UnsafeUrlError
from applyapp.queue import append_job, fetch_all_jobs, mark_applied, requeue_job, retry_job, section_for, unmark_applied, update_job
from applyapp.review import build_job, build_queue
from applyapp.runner import execute_run, process_jobs
from applyapp.runs import load_record, record_from_state, save_record
from applyapp.web import ReviewApp, bind_server, dispatch


def test_keyword_coverage_matches_phrases_and_not_prefixes():
    resume = "Built CI/CD pipelines in Kubernetes. Node.js services. Shipping Go tools. C# and C++."
    items = {item["keyword"]: item["covered"] for item in keyword_coverage(
        ["Kubernetes", "kubernetes", "CI/CD", "Node.js", "Go", "going", "C#", "C++", "Rust", "  "],
        resume,
    )}
    assert items["Kubernetes"] is True
    assert "kubernetes" not in items
    assert items["CI/CD"] is True
    assert items["Node.js"] is True
    assert items["Go"] is True
    assert items["going"] is False
    assert items["C#"] is True
    assert items["C++"] is True
    assert items["Rust"] is False
    assert keyword_coverage(["Go"], "We are going to the algorithm")[0]["covered"] is False


def test_private_url_is_not_added(tmp_path):
    settings = _settings(tmp_path)
    with pytest.raises(UnsafeUrlError):
        append_job(settings, job_url="http://127.0.0.1/latest/meta-data/")
    assert fetch_all_jobs(settings) == []


def test_local_append_and_retry(tmp_path, monkeypatch):
    _allow_public(monkeypatch)
    settings = _settings(tmp_path)
    first = append_job(
        settings,
        job_url="https://jobs.example.com/a",
        company="Northwind",
        role="Engineer",
        posting_text="Own the platform.",
    )
    second = append_job(settings, job_url="https://jobs.example.com/b")
    assert first.sheet_row == 2
    assert second.sheet_row == 3
    assert first.posting_text == "Own the platform."
    saved = update_job(settings, second, status="error", error="boom")
    assert saved.status == "error"
    retried = retry_job(settings, second.sheet_row)
    assert retried.status == "pending"
    assert retried.error == ""
    assert [job.sheet_row for job in fetch_all_jobs(settings)] == [2, 3]


def test_process_jobs_saves_a_record_and_keeps_the_error(tmp_path, monkeypatch):
    _allow_public(monkeypatch)
    settings = _settings(tmp_path)
    append_job(settings, job_url="https://jobs.example.com/ok", company="Northwind", role="Engineer")
    append_job(settings, job_url="https://jobs.example.com/bad")

    class Graph:
        def stream(self, state, stream_mode="values"):
            url = state["job"].job_url
            if url.endswith("/bad"):
                yield {**state, "posting_text": "partial posting"}
                raise RuntimeError("network down")
            yield {
                **state,
                "posting_text": "Python and Kubernetes.",
                "analysis": {
                    "company": "Northwind",
                    "role_title": "Engineer",
                    "must_have_skills": ["Python"],
                    "keywords_for_ats": ["Python"],
                    "gaps_do_not_fabricate": ["Kubernetes"],
                },
                "resume": {"full_text": "Python services", "omitted_requirements": ["Kubernetes"]},
                "cover_letter": {"full_text": "Dear Northwind Team", "omitted_requirements": []},
                "critique": {"resume_pass": True, "cover_letter_pass": True},
                "revision_count": 1,
            }

    result = process_jobs(settings, Graph())
    assert result.failures == 1
    assert result.exit_code == 1
    ready = load_record(settings, 2)
    assert ready["status"] == "ready_for_review"
    assert ready["resume_text"] == "Python services"
    assert "Kubernetes" in ready["qa_notes"]
    assert (tmp_path / "runs" / "row-2.json").stat().st_mode & 0o777 == 0o600
    failed = load_record(settings, 3)
    assert failed["posting_text"] == "partial posting"
    assert "network down" in failed["error"]
    rows = {job.sheet_row: job for job in fetch_all_jobs(settings)}
    # mark_processed lives in the real graph. This fake graph only checks the record.
    assert rows[2].status == "processing"
    assert rows[3].status == "error"


def test_completed_rows_can_be_marked_applied_and_returned(tmp_path, monkeypatch):
    _allow_public(monkeypatch)
    settings = _settings(tmp_path)
    pending = append_job(settings, job_url="https://jobs.example.com/wait", company="Contoso", role="Analyst")
    ready = append_job(settings, job_url="https://jobs.example.com/done", company="Northwind", role="Engineer")
    update_job(
        settings,
        ready,
        status="ready_for_review",
        resume_doc_url="file:///tmp/resume.docx",
        cover_letter_doc_url="file:///tmp/cover.docx",
        error="old",
        applied="TBD",
    )
    listed = {job["sheet_row"]: job for job in build_queue(settings)["jobs"]}
    assert listed[pending.sheet_row]["section"] == "queue"
    assert listed[pending.sheet_row]["keywords"] is None
    assert listed[ready.sheet_row]["section"] == "completed"
    assert listed[ready.sheet_row]["applied"] is False
    assert listed[ready.sheet_row]["fit"] is None

    app = ReviewApp(settings)
    headers = {"Host": "127.0.0.1", "Content-Type": "application/json"}
    too_soon = dispatch(app, "POST", f"/api/jobs/{pending.sheet_row}/applied", headers, b"{}")
    assert too_soon.status == 400
    still_queued = dispatch(app, "POST", f"/api/jobs/{pending.sheet_row}/requeue", headers, b"{}")
    assert still_queued.status == 400

    applied = json.loads(dispatch(app, "POST", f"/api/jobs/{ready.sheet_row}/applied", headers, b"{}").body)
    assert applied["job"]["applied"] is True
    assert applied["job"]["section"] == "applied"
    assert applied["job"]["resume_doc_url"] == "file:///tmp/resume.docx"
    saved = load_workbook(tmp_path / "jobs.xlsx")
    assert saved.active.cell(ready.sheet_row, 13).value == "Yes"

    returned = json.loads(dispatch(app, "POST", f"/api/jobs/{ready.sheet_row}/requeue", headers, b"{}").body)
    assert returned["job"]["section"] == "queue"
    assert returned["job"]["status"] == "pending"
    assert returned["job"]["applied"] is False
    assert returned["job"]["resume_doc_url"] == ""
    assert returned["job"]["cover_letter_doc_url"] == ""
    assert returned["viewable"] is False
    sheet = load_workbook(tmp_path / "jobs.xlsx").active
    assert sheet.cell(ready.sheet_row, 9).value in ("", None)
    assert sheet.cell(ready.sheet_row, 7).value in ("", None)
    assert sheet.cell(ready.sheet_row, 8).value in ("", None)
    assert sheet.cell(ready.sheet_row, 13).value in ("", None)
    assert sheet.cell(ready.sheet_row, 10).value in ("", None)


def test_applied_jobs_can_be_marked_as_a_first_interview(tmp_path, monkeypatch):
    _allow_public(monkeypatch)
    settings = _settings(tmp_path)
    ready = append_job(settings, job_url="https://jobs.example.com/done", company="Northwind", role="Engineer")
    waiting = append_job(settings, job_url="https://jobs.example.com/wait", company="Contoso", role="Analyst")
    update_job(settings, ready, status="ready_for_review")
    update_job(settings, waiting, status="ready_for_review")
    app = ReviewApp(settings)
    headers = {"Host": "127.0.0.1", "Content-Type": "application/json"}
    marked = json.loads(dispatch(app, "POST", f"/api/jobs/{ready.sheet_row}/applied", headers, b"{}").body)
    assert marked["job"]["interview"] is False
    assert marked["job"]["interview_mark"] == "tbd"
    too_soon = dispatch(app, "POST", f"/api/jobs/{waiting.sheet_row}/interview", headers, b"{}")
    assert too_soon.status == 400
    interviewed = json.loads(dispatch(app, "POST", f"/api/jobs/{ready.sheet_row}/interview", headers, b"{}").body)
    assert interviewed["job"]["interview"] is True
    assert interviewed["job"]["section"] == "applied"
    queue = build_queue(settings)
    assert queue["interview_kpis"] == {"first_interviews": 1, "applied": 1, "conversion": 1.0}
    saved = load_workbook(tmp_path / "jobs.xlsx").active
    headers_row = [saved.cell(1, col).value for col in range(1, (saved.max_column or 1) + 1)]
    interview_col = headers_row.index("Success (first interview)") + 1
    assert saved.cell(ready.sheet_row, interview_col).value == "Yes"
    assert interviewed["job"]["interview_mark"] == "yes"
    declined = json.loads(dispatch(app, "POST", f"/api/jobs/{ready.sheet_row}/interview/no", headers, b"{}").body)
    assert declined["job"]["interview"] is False
    assert declined["job"]["interview_mark"] == "no"
    assert declined["job"]["section"] == "applied"
    assert build_queue(settings)["interview_kpis"]["first_interviews"] == 0
    assert load_workbook(tmp_path / "jobs.xlsx").active.cell(ready.sheet_row, interview_col).value == "No"
    too_soon_no = dispatch(app, "POST", f"/api/jobs/{waiting.sheet_row}/interview/no", headers, b"{}")
    assert too_soon_no.status == 400
    cleared = json.loads(dispatch(app, "POST", f"/api/jobs/{ready.sheet_row}/interview/clear", headers, b"{}").body)
    assert cleared["job"]["interview"] is False
    assert cleared["job"]["interview_mark"] == "tbd"
    assert load_workbook(tmp_path / "jobs.xlsx").active.cell(ready.sheet_row, interview_col).value == "TBD"
    again = json.loads(dispatch(app, "POST", f"/api/jobs/{ready.sheet_row}/interview", headers, b"{}").body)
    assert again["job"]["interview"] is True
    assert again["job"]["interview_mark"] == "yes"
    returned = requeue_job(settings, ready.sheet_row)
    assert returned.interview == ""
    assert load_workbook(tmp_path / "jobs.xlsx").active.cell(ready.sheet_row, interview_col).value in ("", None)
    bulk = json.loads(
        dispatch(
            app,
            "POST",
            "/api/jobs/bulk",
            headers,
            json.dumps({"action": "interview", "sheet_rows": [waiting.sheet_row]}).encode(),
        ).body
    )
    assert bulk["updated"] == []
    assert bulk["errors"][0]["sheet_row"] == waiting.sheet_row
    dispatch(app, "POST", f"/api/jobs/{waiting.sheet_row}/applied", headers, b"{}")
    bulk_no = json.loads(
        dispatch(
            app,
            "POST",
            "/api/jobs/bulk",
            headers,
            json.dumps({"action": "interview_no", "sheet_rows": [waiting.sheet_row]}).encode(),
        ).body
    )
    assert bulk_no["updated"][0]["interview_mark"] == "no"
    bulk_clear = json.loads(
        dispatch(
            app,
            "POST",
            "/api/jobs/bulk",
            headers,
            json.dumps({"action": "interview_clear", "sheet_rows": [waiting.sheet_row]}).encode(),
        ).body
    )
    assert bulk_clear["updated"][0]["interview_mark"] == "tbd"


def test_unmark_applied_returns_the_row_to_completed_and_clears_the_date(tmp_path, monkeypatch):
    _allow_public(monkeypatch)
    settings = _settings(tmp_path)
    ready = append_job(settings, job_url="https://jobs.example.com/done", company="Northwind", role="Engineer")
    waiting = append_job(settings, job_url="https://jobs.example.com/wait", company="Contoso", role="Analyst")
    finished = "2026-12-01T12:00:00Z"
    update_job(
        settings,
        ready,
        status="ready_for_review",
        resume_doc_url="file:///tmp/resume.docx",
        cover_letter_doc_url="file:///tmp/cover.docx",
        date_completed=finished,
    )
    update_job(settings, waiting, status="pending")
    marked = mark_applied(settings, ready.sheet_row)
    assert marked.date_applied
    update_job(settings, marked, interview="Yes")
    app = ReviewApp(settings)
    headers = {"Host": "127.0.0.1", "Content-Type": "application/json"}
    cleared = json.loads(dispatch(app, "POST", f"/api/jobs/{ready.sheet_row}/applied/clear", headers, b"{}").body)
    job = cleared["job"]
    assert job["section"] == "completed"
    assert job["applied"] is False
    assert job["date_applied"] == ""
    assert job["date_completed"] == finished
    assert job["resume_doc_url"] == "file:///tmp/resume.docx"
    assert job["cover_letter_doc_url"] == "file:///tmp/cover.docx"
    assert job["status"] == "ready_for_review"
    assert job["interview_mark"] == "yes"
    saved = load_workbook(tmp_path / "jobs.xlsx").active
    header_row = [saved.cell(1, col).value for col in range(1, (saved.max_column or 1) + 1)]
    assert saved.cell(ready.sheet_row, header_row.index("Date Applied") + 1).value in ("", None)
    assert saved.cell(ready.sheet_row, header_row.index("Applied") + 1).value in ("", None)
    assert saved.cell(ready.sheet_row, header_row.index("Date Completed") + 1).value == finished
    assert saved.cell(ready.sheet_row, header_row.index("Success (first interview)") + 1).value == "Yes"
    with pytest.raises(ValueError):
        unmark_applied(settings, ready.sheet_row)
    too_soon = dispatch(app, "POST", f"/api/jobs/{waiting.sheet_row}/applied/clear", headers, b"{}")
    assert too_soon.status == 400
    legacy = append_job(settings, job_url="https://jobs.example.com/legacy", company="Fabrikam", role="PM")
    update_job(settings, legacy, status="applied", applied="Yes", date_applied="2026-12-02T00:00:00Z")
    restored = unmark_applied(settings, legacy.sheet_row)
    assert restored.status == "ready_for_review"
    assert restored.date_applied == ""
    assert section_for(restored) == "completed"
    mark_applied(settings, ready.sheet_row)
    bulk = json.loads(
        dispatch(
            app,
            "POST",
            "/api/jobs/bulk",
            headers,
            json.dumps({"action": "unmark", "sheet_rows": [ready.sheet_row, waiting.sheet_row]}).encode(),
        ).body
    )
    assert bulk["updated"][0]["section"] == "completed"
    assert bulk["updated"][0]["date_applied"] == ""
    assert bulk["errors"][0]["sheet_row"] == waiting.sheet_row


def test_mark_applied_adds_the_column_when_the_sheet_has_none(tmp_path, monkeypatch):
    _allow_public(monkeypatch)
    path = tmp_path / "jobs.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Job Postings", "Company", "Role", "Status", "Resume", "Cover Letter"])
    sheet.append(["https://jobs.example.com/a", "Northwind", "Engineer", "ready_for_review", "file:///tmp/resume.docx", ""])
    workbook.save(path)
    settings = _settings(tmp_path)
    marked = mark_applied(settings, 2)
    assert marked.applied == "Yes"
    saved = load_workbook(path).active
    headers = [saved.cell(1, col).value for col in range(1, (saved.max_column or 1) + 1)]
    headers = [header for header in headers if header]
    assert "Posting Text" in headers
    assert "Applied" in headers
    assert headers[-1] == "Success (first interview)"
    assert saved.cell(2, headers.index("Success (first interview)") + 1).value == "TBD"
    applied_col = headers.index("Applied") + 1
    resume_col = headers.index("Resume") + 1
    status_col = headers.index("Status") + 1
    assert saved.cell(2, applied_col).value == "Yes"
    again = requeue_job(settings, 2)
    assert again.status == ""
    assert again.resume_doc_url == ""
    cleared = load_workbook(path).active
    assert cleared.cell(2, applied_col).value in ("", None)
    assert cleared.cell(2, resume_col).value in ("", None)
    assert cleared.cell(2, status_col).value in ("", None)


def test_execute_run_stops_when_setup_is_incomplete(tmp_path):
    settings = _settings(tmp_path, anthropic_api_key="", local_seed_dir="", local_output_dir="")
    result = execute_run(settings)
    assert result.exit_code == 1
    assert result.missing


def test_execute_run_with_an_empty_queue(tmp_path):
    settings = _settings(tmp_path)
    result = execute_run(settings)
    assert result.exit_code == 0
    assert result.message == "No new job rows to process."


def test_review_page_round_trip(tmp_path, monkeypatch):
    _allow_public(monkeypatch)
    settings = _settings(tmp_path)
    app = ReviewApp(settings)
    httpd = bind_server(app)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        status, _headers, body = _request(httpd, "GET", "/")
        assert status == 200
        assert b"Add to queue" in body
        assert b"menu-completed" in body
        assert b"menu-applied" in body
        assert b'id="rail-toggle"' in body
        assert b'src="/rail.js"' in body
        assert b"applyapp-rail" not in body
        status, _headers, rail = _request(httpd, "GET", "/rail.js")
        assert status == 200
        assert b"applyapp-rail" in rail
        status, _headers, css = _request(httpd, "GET", "/app.css")
        assert status == 200
        assert b"#e8b4d0" not in css
        assert b"#f0b4c8" not in css
        assert b"#1a2142" in css
        assert b"#7b61ff" in css
        assert b"Courier New" in css
        status, _headers, script = _request(httpd, "GET", "/app.js")
        assert status == 200
        assert b"Errors only" in script
        assert b"table-toolbar" in script
        assert b"toolbar-selection" in script
        assert b"filter-query" in script
        assert b"bulk-interview-select" in script
        assert b"checkHead.hidden = onQueue" in script
        assert b"ATS keywords" in script
        assert b"Mark applied" in script
        assert b"Unmark applied" in script
        assert b"bulk-unapplied" in script
        assert b"applied/clear" in script
        assert b"col-resize" in script
        assert b"applyapp-columns" in script
        assert b"table-layout: fixed" in css
        assert b"text-overflow: ellipsis" in css
        assert b"appliedButton.hidden = !onCompleted" in script
        assert b"unmarkButton.hidden = !onApplied" in script
        assert b'job.section === "completed" && !job.applied' in script
        assert b"Return to queue" in script
        assert b'class: "danger"' in script
        assert b"Mark pending and run again later" in script
        assert b"Interview yes" in script
        assert b"Interview no" in script
        assert b"Success (first interview)" in script
        assert b"TBD" in script
        assert b"Number of Jobs Applied" in script
        assert b"Number of First Interviews" in script
        assert b"First Interview Conversion Rate" in script
        assert b"Refresh" in body
        status, _headers, added = _request(
            httpd,
            "POST",
            "/api/jobs",
            {"job_url": "https://jobs.example.com/new", "company": "Northwind", "role": "AE"},
        )
        assert status == 201
        job = json.loads(added)
        assert job["status"] == "pending"
        assert job["viewable"] is False
        status, _headers, detail = _request(httpd, "GET", f"/api/jobs/{job['sheet_row']}")
        payload = json.loads(detail)
        assert payload["viewable"] is False
        assert "fit" not in payload
        assert "keywords" not in payload
        status, _headers, rejected = _request(
            httpd,
            "POST",
            "/api/run",
            {},
            {"Origin": "https://evil.example"},
        )
        assert status == 403
        assert b"only on this computer" in rejected
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_ready_row_shows_fit_keywords_and_preview(tmp_path, monkeypatch):
    _allow_public(monkeypatch)
    monkeypatch.setattr("applyapp.review.validate_public_url", lambda url: url)
    settings = _settings(tmp_path)
    output = tmp_path / "output"
    resume = output / "resume.docx"
    cover = output / "cover.docx"
    qa = output / "qa.docx"
    resume.write_bytes(b"PK\x03\x04resume")
    cover.write_bytes(b"PK\x03\x04cover")
    qa.write_bytes(b"PK\x03\x04qa")
    job = append_job(settings, job_url="https://jobs.example.com/role", company="Northwind", role="Engineer")
    updated = update_job(
        settings,
        job,
        status="ready_for_review",
        resume_doc_url=resume.resolve().as_uri(),
        cover_letter_doc_url=cover.resolve().as_uri(),
        output_folder_url=output.resolve().as_uri(),
        error="",
    )
    save_record(settings, record_from_state(_state(updated, resume, cover, qa, output), status="ready_for_review"))
    app = ReviewApp(settings)
    headers = {"Host": "127.0.0.1"}
    detail = json.loads(dispatch(app, "GET", "/api/jobs/2", headers, b"").body)
    assert detail["viewable"] is True
    assert detail["fit"]["must_have"] == ["Python"]
    assert detail["fit"]["gaps"] == ["Kubernetes"]
    assert detail["fit"]["overlap"] == ["Python services"]
    assert {item["source"] for item in detail["fit"]["omitted"]} == {"resume", "cover"}
    covered = {item["keyword"]: item["covered"] for item in detail["keywords"]["items"]}
    assert covered["Python"] is True
    assert covered["Kubernetes"] is False
    assert detail["keywords"]["covered"] == 2
    assert detail["preview"]["resume_blocks"][0]["text"] == "Alex Rivera"
    assert "QA notes" in detail["preview"]["qa_notes"] or "proofread" in detail["preview"]["qa_notes"]
    assert detail["banner"]
    assert detail["critique_failures"]
    assert "Resume:" in detail["critique_failures"][0]
    assert detail["score"] is None
    assert detail["pipeline"][-1]["state"] == "done"
    listed = build_queue(settings)["jobs"][0]
    assert listed["score"] is None
    assert listed["keywords"]["covered"] == 2
    assert listed["keywords"]["total"] == 3
    assert "Python" in listed["keywords"]["sample"]
    assert listed["fit"] == {"overlap": 1, "gaps": 1, "omitted": 2}
    downloaded = dispatch(app, "GET", "/api/jobs/2/file/resume", headers, b"")
    assert downloaded.status == 200
    assert downloaded.body.startswith(b"PK")
    opened = json.loads(dispatch(app, "POST", "/api/jobs/2/open/resume", {**headers, "Content-Type": "application/json"}, b"{}").body)
    assert opened["opened"] is False
    assert opened["download"] == "/api/jobs/2/file/resume"

    outside = tmp_path / "secret.docx"
    outside.write_bytes(b"PK secret")
    update_job(settings, updated, resume_doc_url=outside.resolve().as_uri())
    blocked = dispatch(app, "GET", "/api/jobs/2/file/resume", headers, b"")
    assert blocked.status == 403

    update_job(settings, updated, resume_doc_url="https://docs.google.com/document/d/abc", status="ready_for_review")
    remote = dispatch(app, "GET", "/api/jobs/2/file/resume", headers, b"")
    assert remote.status == 302
    assert remote.headers["Location"] == "https://docs.google.com/document/d/abc"
    update_job(settings, updated, resume_doc_url="https://evil.example/phish", status="ready_for_review")
    refused = dispatch(app, "GET", "/api/jobs/2/file/resume", headers, b"")
    assert refused.status == 400
    assert "Location" not in refused.headers

    retry_job(settings, 2)
    hidden = json.loads(dispatch(app, "GET", "/api/jobs/2", headers, b"").body)
    assert hidden["viewable"] is False
    assert "fit" not in hidden


def test_bulk_requeue_and_applied(tmp_path, monkeypatch):
    _allow_public(monkeypatch)
    settings = _settings(tmp_path)
    ready = append_job(settings, job_url="https://jobs.example.com/one", company="Northwind", role="Engineer")
    failed = append_job(settings, job_url="https://jobs.example.com/two", company="Contoso", role="Analyst")
    update_job(settings, ready, status="ready_for_review")
    update_job(settings, failed, status="error", error="boom")
    app = ReviewApp(settings)
    headers = {"Host": "127.0.0.1", "Content-Type": "application/json"}
    result = json.loads(
        dispatch(
            app,
            "POST",
            "/api/jobs/bulk",
            headers,
            json.dumps({"action": "applied", "sheet_rows": [ready.sheet_row, failed.sheet_row, ready.sheet_row]}).encode(),
        ).body
    )
    sections = {item["sheet_row"]: item["section"] for item in result["updated"]}
    assert sections == {ready.sheet_row: "applied", failed.sheet_row: "applied"}
    assert result["errors"] == []
    returned = json.loads(
        dispatch(
            app,
            "POST",
            "/api/jobs/bulk",
            headers,
            json.dumps({"action": "requeue", "sheet_rows": [ready.sheet_row, 99]}).encode(),
        ).body
    )
    assert returned["updated"][0]["section"] == "queue"
    assert returned["updated"][0]["status"] == "pending"
    assert returned["errors"][0]["sheet_row"] == 99


def test_step_dates_follow_add_finish_apply_and_return(tmp_path, monkeypatch):
    _allow_public(monkeypatch)
    from applyapp.nodes import mark_processed

    settings = _settings(tmp_path)
    added = append_job(settings, job_url="https://jobs.example.com/dated", company="Northwind", role="Engineer")
    assert added.date_added
    finished = mark_processed(
        {
            "job": added,
            "analysis": {},
            "output_folder_url": "",
            "resume_doc_url": "file:///tmp/resume.docx",
            "cover_letter_doc_url": "file:///tmp/cover.docx",
        },
        settings,
    )["job"]
    assert finished.date_completed == finished.processed_at
    marked = mark_applied(settings, added.sheet_row)
    assert marked.date_applied
    assert marked.date_added == added.date_added
    returned = requeue_job(settings, added.sheet_row)
    assert returned.date_added == added.date_added
    assert returned.date_completed == ""
    assert returned.date_applied == ""
    saved = load_workbook(tmp_path / "jobs.xlsx").active
    headers = [saved.cell(1, col).value for col in range(1, (saved.max_column or 1) + 1)]
    assert saved.cell(added.sheet_row, headers.index("Date Added to the Queue") + 1).value == added.date_added
    assert saved.cell(added.sheet_row, headers.index("Date Completed") + 1).value in ("", None)
    assert saved.cell(added.sheet_row, headers.index("Date Applied") + 1).value in ("", None)


def test_sample_queue_covers_every_section():
    from applyapp.sample import sample_settings

    settings = sample_settings()
    jobs = build_queue(settings)["jobs"]
    grouped = {"queue": [], "completed": [], "applied": []}
    for job in jobs:
        grouped[job["section"]].append(job)
    assert {len(grouped[name]) for name in grouped} == {5, 6}
    assert len(grouped["queue"]) == 5
    assert len(grouped["completed"]) == 6
    assert len(grouped["applied"]) == 5
    assert all(job["date_added"] for job in jobs)
    assert all(job["date_completed"] for job in grouped["completed"] + grouped["applied"])
    assert all(job["date_applied"] for job in grouped["applied"])
    interviews = [job for job in grouped["applied"] if job["interview"]]
    assert len(interviews) == 2
    assert build_queue(settings)["interview_kpis"] == {
        "first_interviews": 2,
        "applied": 5,
        "conversion": 0.4,
    }
    ready = next(job for job in jobs if job["company"] == "Northwind")
    assert ready["keywords"]["covered"] == 1
    assert ready["fit"]["gaps"] == 1
    detail = build_job(settings, ready["sheet_row"])
    assert detail["preview"]["resume_blocks"][0]["text"] == "Alex Rivera"


def test_review_follows_the_posting_when_the_row_moves(tmp_path, monkeypatch):
    _allow_public(monkeypatch)
    monkeypatch.setattr("applyapp.review.validate_public_url", lambda url: url)
    settings = _settings(tmp_path)
    output = tmp_path / "output"
    resume = output / "resume.docx"
    cover = output / "cover.docx"
    qa = output / "qa.docx"
    job = append_job(settings, job_url="https://jobs.example.com/role", company="Northwind", role="Engineer")
    updated = update_job(settings, job, status="ready_for_review")
    record = record_from_state(_state(updated, resume, cover, qa, output), status="ready_for_review")
    record["sheet_row"] = 9
    record["processed_at"] = "2026-12-07T12:00:00Z"
    save_record(settings, record)
    older = dict(record)
    older["sheet_row"] = 4
    older["processed_at"] = "2020-01-01T00:00:00Z"
    older["analysis"] = dict(record["analysis"])
    older["analysis"]["must_have_skills"] = ["COBOL"]
    save_record(settings, older)
    detail = build_job(settings, updated.sheet_row)
    assert detail["viewable"] is True
    assert detail["fit"]["must_have"] == ["Python"]
    assert load_record(settings, updated.sheet_row) is None


def test_activity_reports_status_without_reading_the_queue(tmp_path, monkeypatch):
    def boom(*_args, **_kwargs):
        raise AssertionError("activity read the queue")

    monkeypatch.setattr("applyapp.review.fetch_all_jobs", boom)
    monkeypatch.setattr("applyapp.queue.fetch_all_jobs", boom)
    app = ReviewApp(_settings(tmp_path))
    app.supervisor.note_status(4, "processing")
    app.supervisor.note_status(4, "ready_for_review")
    headers = {"Host": "127.0.0.1"}
    first = json.loads(dispatch(app, "GET", "/api/activity?since=0", headers, b"").body)
    assert first["running"] is False
    assert [item["status"] for item in first["changes"]] == ["processing", "ready_for_review"]
    second = json.loads(dispatch(app, "GET", "/api/activity?since=2", headers, b"").body)
    assert second["changes"] == []
    junk = json.loads(dispatch(app, "GET", "/api/activity?since=nope", headers, b"").body)
    assert len(junk["changes"]) == 2


def test_process_jobs_reports_each_status_change(tmp_path, monkeypatch):
    _allow_public(monkeypatch)
    settings = _settings(tmp_path)
    append_job(settings, job_url="https://jobs.example.com/ok", company="Northwind", role="Engineer")
    notes = []

    class Graph:
        def stream(self, state, stream_mode="values"):
            yield {**state, "job": state["job"].model_copy(update={"status": "ready_for_review"})}

    process_jobs(settings, Graph(), on_status=lambda row, status: notes.append((row, status)))
    assert notes == [(2, "processing"), (2, "ready_for_review")]


def test_queue_read_failure_is_explained(tmp_path, monkeypatch):
    def boom(_settings):
        raise RuntimeError("credentials.json is missing")

    monkeypatch.setattr("applyapp.review.fetch_all_jobs", boom)
    body = json.loads(dispatch(ReviewApp(_settings(tmp_path)), "GET", "/api/queue", {"Host": "127.0.0.1"}, b"").body)
    assert body["jobs"] == []
    assert "credentials.json" in body["error"]


def test_ui_without_setup_opens_sample_jobs(monkeypatch, tmp_path):
    monkeypatch.setattr("applyapp.cli.PROJECT_ROOT", tmp_path)
    seen = {}

    def fake_serve(settings, *, port, open_browser, sample=False):
        seen["sample"] = sample
        seen["queue"] = settings.job_queue
        seen["port"] = port
        seen["browser"] = open_browser
        return 0

    monkeypatch.setattr("applyapp.cli.serve", fake_serve)
    from applyapp.cli import main

    assert main(["ui", "--no-browser"]) == 0
    assert seen == {"sample": True, "queue": "local", "port": 8765, "browser": False}


def test_cross_origin_and_bad_limit_are_refused(tmp_path):
    app = ReviewApp(_settings(tmp_path))
    headers = {"Host": "127.0.0.1", "Content-Type": "application/json", "Origin": "https://evil.example"}
    assert dispatch(app, "POST", "/api/run", headers, b"{}").status == 403
    local = {"Host": "evil.example"}
    assert dispatch(app, "GET", "/api/queue", local, b"").status == 403
    refused = json.loads(
        dispatch(
            app,
            "POST",
            "/api/run",
            {"Host": "127.0.0.1", "Content-Type": "application/json"},
            b'{"limit": 0}',
        ).body
    )
    assert "at least 1" in refused["error"]


def _settings(tmp_path, **extra) -> Settings:
    seeds = tmp_path / "seeds"
    output = tmp_path / "output"
    seeds.mkdir(exist_ok=True)
    output.mkdir(exist_ok=True)
    values = dict(
        job_queue="local",
        document_store="local",
        local_jobs_path=str(tmp_path / "jobs.xlsx"),
        local_seed_dir=str(seeds),
        local_output_dir=str(output),
        runs_dir=str(tmp_path / "runs"),
        anthropic_api_key="test-key",
    )
    values.update(extra)
    return Settings(**values)


def _allow_public(monkeypatch) -> None:
    monkeypatch.setattr("applyapp.queue.validate_public_url", lambda url: url.strip())


def _state(job, resume, cover, qa, output) -> dict:
    return {
        "job": job,
        "revision_count": 2,
        "posting_text": "We need Python and Kubernetes.",
        "posting_title": "Engineer",
        "analysis": {
            "company": "Northwind",
            "role_title": "Engineer",
            "must_have_skills": ["Python"],
            "nice_to_have": ["SQL"],
            "overlap_with_seeds": ["Python services"],
            "gaps_do_not_fabricate": ["Kubernetes"],
            "keywords_for_ats": ["Python", "Kubernetes", "Go"],
            "summary": "A platform role.",
        },
        "resume": {"full_text": "Alex Rivera\n\nPython services and Go tools.", "omitted_requirements": ["Kubernetes"]},
        "cover_letter": {"full_text": "Dear Northwind Team", "omitted_requirements": ["Kubernetes certification"]},
        "critique": {"resume_pass": False, "cover_letter_pass": True, "grammar_notes": "Clean"},
        "formatted_resume": {"blocks": [{"kind": "name", "text": "Alex Rivera"}, {"kind": "bullet", "text": "Python services"}]},
        "formatted_cover_letter": {"blocks": [{"kind": "paragraph", "text": "Dear Northwind Team"}]},
        "resume_doc_url": resume.resolve().as_uri(),
        "cover_letter_doc_url": cover.resolve().as_uri(),
        "output_folder_url": output.resolve().as_uri(),
        "qa_doc_url": qa.resolve().as_uri(),
    }


def _request(httpd, method, path, body=None, headers=None):
    url = f"http://127.0.0.1:{httpd.server_address[1]}{path}"
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method)
    if body is not None:
        req.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=5) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers, exc.read()
