"""Google Sheet backend for the job queue.

`queue.py` chooses Sheet vs jobs.xlsx. Header discovery lives here and is shared:
names, not column letters, because the sheet may include Organization, Level,
Resume, and Cover Letter. Status `processing` is treated as pending so a crashed
run is retried instead of stuck forever. `field_columns` is the single map of
update kwargs → columns; the Sheet turns those into A1 cells and the workbook
writes them in place.
"""

from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from applyapp.config import Settings
from applyapp.google.auth import parse_google_id, sheets_service
from applyapp.models import JobRow

URL_HEADERS = ("job postings", "job_url", "job url", "url", "link", "posting")
COMPANY_HEADERS = ("company", "employer")
ORG_HEADERS = ("organization", "org")
ROLE_HEADERS = ("role", "title", "job title")
POSTING_TEXT_HEADER = "Posting Text"
POSTING_TEXT_HEADERS = ("posting text", "job description", "pasted description")
POSTING_TEXT_NOTE = (
    "When the page cannot be read, paste the full job description here. "
    "Company must be the employer and Role must be the official title, copied exactly. "
    "Clear Status and run the row again. Leave this blank when the link can be read."
)
LEVEL_HEADERS = ("level", "seniority")
RESUME_HEADERS = ("resume",)
COVER_HEADERS = ("cover letter", "cover_letter", "coverletter")
STATUS_HEADERS = ("status",)
ERROR_HEADERS = ("error",)
OUTPUT_HEADERS = ("output_folder_url", "output", "folder")
PROCESSED_HEADERS = ("processed_at", "processed")
APPLIED_HEADER = "Applied"
APPLIED_HEADERS = ("applied",)
APPLIED_MARK = "Yes"
APPLIED_NOTE = "Yes after you submit this application yourself. ApplyApp does not submit it."
INTERVIEW_HEADER = "Success (first interview)"
INTERVIEW_HEADERS = ("success (first interview)", "first interview", "interview")
INTERVIEW_MARK = "Yes"
INTERVIEW_NO = "No"
INTERVIEW_TBD = "TBD"
INTERVIEW_WEEKS = 6
INTERVIEW_NOTE = (
    "TBD when you mark the row applied and do not yet know. "
    "Yes when this application books a first interview. ApplyApp counts only Yes. "
    "No when the employer replied and a first interview was declined. "
    "A TBD still open 6 weeks after Date Applied is written No."
)
DATE_ADDED_HEADER = "Date Added to the Queue"
DATE_ADDED_HEADERS = ("date added to the queue",)
DATE_ADDED_NOTE = "When this row was added to the queue."
DATE_COMPLETED_HEADER = "Date Completed"
DATE_COMPLETED_HEADERS = ("date completed",)
DATE_COMPLETED_NOTE = "When a run finished this row, ready for review or failed."
DATE_APPLIED_HEADER = "Date Applied"
DATE_APPLIED_HEADERS = ("date applied",)
DATE_APPLIED_NOTE = "When you marked this row applied after submitting it yourself."
DATE_COLUMNS = (
    (DATE_ADDED_HEADER, DATE_ADDED_HEADERS, DATE_ADDED_NOTE, 220),
    (DATE_COMPLETED_HEADER, DATE_COMPLETED_HEADERS, DATE_COMPLETED_NOTE, 180),
    (DATE_APPLIED_HEADER, DATE_APPLIED_HEADERS, DATE_APPLIED_NOTE, 180),
)
PENDING_STATUSES = {"", "pending", "processing"}  # processing = reclaim after a crash
_APPLIED_YES = {"yes", "y", "true", "applied"}
_INTERVIEW_YES = {"yes", "y", "true"}
_INTERVIEW_NO = {"no", "n", "false"}


def _sheet_id(settings: Settings) -> str:
    raw = settings.google_sheet_id.strip()
    sheet_id = parse_google_id(raw)
    if sheet_id:
        return sheet_id
    if raw:
        raise RuntimeError("GOOGLE_SHEET_ID must be a Google URL or file id.")
    raise RuntimeError("GOOGLE_SHEET_ID is missing.")


def _norm(value: str) -> str:
    return " ".join(value.strip().lower().replace("_", " ").split())


def _col_index(headers: list[str], names: tuple[str, ...]) -> int | None:
    normalized = [_norm(header) for header in headers]
    for name in names:
        if name in normalized:
            return normalized.index(name)
    return None


def header_index(headers: list[str], names: tuple[str, ...]) -> int | None:
    """0-based column for the first matching header, or None."""
    return _col_index(headers, names)


def cell_is_applied(value: str) -> bool:
    """True when the Applied cell means the person already submitted this job."""
    return _norm(value) in _APPLIED_YES


def cell_is_interview(value: str) -> bool:
    """True only for Yes. TBD and No are not a first interview."""
    return interview_mark(value) == "yes"


def interview_mark(value: str) -> str:
    """`yes`, `no`, `tbd`, or blank."""
    norm = _norm(value)
    if norm in _INTERVIEW_YES:
        return "yes"
    if norm in _INTERVIEW_NO:
        return "no"
    if norm == "tbd":
        return "tbd"
    return ""


def parse_queue_time(value: str) -> datetime | None:
    """UTC time from a Date Applied cell. None when the cell is empty or not a timestamp."""
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        parsed = None
        for pattern in ("%m/%d/%Y", "%m/%d/%Y %H:%M:%S", "%m/%d/%Y %H:%M"):
            try:
                parsed = datetime.strptime(text, pattern)
                break
            except ValueError:
                continue
        if parsed is None:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def interview_maintenance_writes(rows: list[list[str]], *, now: datetime | None = None) -> list[tuple[str, str]]:
    """Keep Success (first interview) on TBD, Yes, or No for applied rows.

    A blank cell on an applied row is TBD: you do not know yet. TBD becomes No
    when Date Applied is 6 weeks old or older. Yes and No are left as written.
    """
    if not rows:
        return []
    headers = rows[0]
    interview_col = _col_index(headers, INTERVIEW_HEADERS)
    if interview_col is None:
        return []
    applied_col = _col_index(headers, APPLIED_HEADERS)
    status_col = _col_index(headers, STATUS_HEADERS)
    date_col = _col_index(headers, DATE_APPLIED_HEADERS)
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    cutoff = moment.astimezone(timezone.utc) - timedelta(weeks=INTERVIEW_WEEKS)
    writes: list[tuple[str, str]] = []
    for index, row in enumerate(rows[1:], start=2):
        def cell(col: int | None, source: list[str] = row) -> str:
            if col is None or col >= len(source):
                return ""
            return str(source[col]).strip()

        mark = interview_mark(cell(interview_col))
        if mark in {"yes", "no"}:
            continue
        applied = cell_is_applied(cell(applied_col)) or cell(status_col).lower() == "applied"
        if not applied:
            continue
        stamped = parse_queue_time(cell(date_col))
        if stamped is not None and stamped <= cutoff:
            writes.append((_a1(interview_col, index), INTERVIEW_NO))
            continue
        if mark == "":
            writes.append((_a1(interview_col, index), INTERVIEW_TBD))
    return writes


def _a1(col_index: int, row: int) -> str:
    col = col_index + 1
    letters = ""
    while col:
        col, rem = divmod(col - 1, 26)
        letters = chr(65 + rem) + letters
    return f"{letters}{row}"


def _is_url(value: str) -> bool:
    parsed = urlparse(value.strip())
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def _read_grid(settings: Settings) -> list[list[str]]:
    service = sheets_service(settings)
    result = (
        service.spreadsheets()
        .values()
        .get(spreadsheetId=_sheet_id(settings), range="A:ZZ")
        .execute()
    )
    return result.get("values") or []


def fetch_pending_jobs(settings: Settings) -> list[JobRow]:
    return jobs_from_grid(_prepared_grid(settings))


def fetch_all_jobs(settings: Settings) -> list[JobRow]:
    """Every URL row, including ready and error, for the review page."""
    return all_jobs_from_grid(_prepared_grid(settings))


def _prepared_grid(settings: Settings) -> list[list[str]]:
    """Headers the review page needs, plus completion dates copied from Processed."""
    ensure_posting_text_column(settings)
    ensure_date_columns(settings)
    rows = _read_grid(settings)
    if rows and _interview_header_needs_rename(rows[0]):
        align_interview_column(settings)
        rows = _read_grid(settings)
    writes = completed_date_backfill(rows)
    writes.extend(interview_maintenance_writes(rows))
    if not writes:
        return rows
    _write_cells(settings, writes)
    return _read_grid(settings)


def _interview_header_needs_rename(headers: list[str]) -> bool:
    column = _col_index(headers, INTERVIEW_HEADERS)
    if column is None:
        return False
    return _norm(str(headers[column])) != _norm(INTERVIEW_HEADER)


def _write_cells(settings: Settings, updates: list[tuple[str, str]]) -> None:
    if not updates:
        return
    service = sheets_service(settings)
    data = [{"range": cell, "values": [[value]]} for cell, value in updates]
    service.spreadsheets().values().batchUpdate(
        spreadsheetId=_sheet_id(settings),
        body={"valueInputOption": "RAW", "data": data},
    ).execute()


def append_sheet_row(
    settings: Settings,
    *,
    job_url: str,
    company: str = "",
    role: str = "",
    posting_text: str = "",
) -> JobRow:
    """Add one row to the Sheet and return it. The caller has already checked the URL."""
    ensure_posting_text_column(settings)
    ensure_date_columns(settings)
    grid = _read_grid(settings)
    headers = list(grid[0]) if grid else [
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
        "Output",
        "Processed",
        "Applied",
        DATE_ADDED_HEADER,
        DATE_COMPLETED_HEADER,
        DATE_APPLIED_HEADER,
    ]
    values = blank_row(
        headers,
        job_url=job_url,
        company=company,
        role=role,
        posting_text=posting_text,
        added_at=now_iso(),
    )
    service = sheets_service(settings)
    service.spreadsheets().values().append(
        spreadsheetId=_sheet_id(settings),
        range="A1",
        valueInputOption="RAW",
        insertDataOption="INSERT_ROWS",
        body={"values": [values]},
    ).execute()
    matches = [job for job in all_jobs_from_grid(_read_grid(settings)) if job.job_url == job_url]
    if not matches:
        raise RuntimeError("The queue did not return the row that was just added.")
    return matches[-1]


def blank_row(
    headers: list[str],
    *,
    job_url: str,
    company: str = "",
    role: str = "",
    posting_text: str = "",
    added_at: str = "",
) -> list[str]:
    """One new queue row aligned to whatever headers the sheet already uses."""
    if _col_index(headers, URL_HEADERS) is None:
        raise RuntimeError("The queue has no Job Postings column.")
    row = [""] * len(headers)

    def put(names: tuple[str, ...], value: str) -> None:
        index = _col_index(headers, names)
        if index is not None and value:
            row[index] = value

    put(URL_HEADERS, job_url)
    put(COMPANY_HEADERS, company)
    put(ROLE_HEADERS, role)
    put(POSTING_TEXT_HEADERS, posting_text)
    put(DATE_ADDED_HEADERS, added_at)
    return row


def all_jobs_from_grid(rows: list[list[str]]) -> list[JobRow]:
    """Every row with a public http(s) URL, including finished and failed rows."""
    if not rows:
        return []
    headers = rows[0]
    url_col = _col_index(headers, URL_HEADERS)
    company_col = _col_index(headers, COMPANY_HEADERS)
    org_col = _col_index(headers, ORG_HEADERS)
    role_col = _col_index(headers, ROLE_HEADERS)
    posting_text_col = _col_index(headers, POSTING_TEXT_HEADERS)
    level_col = _col_index(headers, LEVEL_HEADERS)
    resume_col = _col_index(headers, RESUME_HEADERS)
    cover_col = _col_index(headers, COVER_HEADERS)
    status_col = _col_index(headers, STATUS_HEADERS)
    error_col = _col_index(headers, ERROR_HEADERS)
    output_col = _col_index(headers, OUTPUT_HEADERS)
    processed_col = _col_index(headers, PROCESSED_HEADERS)
    applied_col = _col_index(headers, APPLIED_HEADERS)
    interview_col = _col_index(headers, INTERVIEW_HEADERS)
    date_added_col = _col_index(headers, DATE_ADDED_HEADERS)
    date_completed_col = _col_index(headers, DATE_COMPLETED_HEADERS)
    date_applied_col = _col_index(headers, DATE_APPLIED_HEADERS)

    jobs: list[JobRow] = []
    for index, row in enumerate(rows[1:], start=2):
        def cell(col: int | None) -> str:
            if col is None or col >= len(row):
                return ""
            return str(row[col]).strip()

        job_url = cell(url_col)
        if not _is_url(job_url):
            job_url = next((item.strip() for item in row if _is_url(str(item))), "")
        if not job_url:
            continue

        company = cell(company_col) or cell(org_col)
        role = cell(role_col)
        posting_text = cell(posting_text_col)
        level = cell(level_col)
        # A pasted description uses the Role cell as the official title, so do not
        # invent one from Level when that cell is waiting for the human's title.
        if not role and level and not posting_text:
            role = f"{level} {cell(org_col)}".strip()

        jobs.append(
            JobRow(
                sheet_row=index,
                job_url=job_url,
                company=company,
                role=role,
                posting_text=posting_text,
                status=cell(status_col).lower(),
                processed_at=cell(processed_col),
                output_folder_url=cell(output_col),
                error=cell(error_col),
                resume_doc_url=cell(resume_col),
                cover_letter_doc_url=cell(cover_col),
                applied=cell(applied_col),
                interview=cell(interview_col),
                date_added=cell(date_added_col),
                date_completed=cell(date_completed_col),
                date_applied=cell(date_applied_col),
                resume_col=resume_col,
                cover_col=cover_col,
                status_col=status_col,
                error_col=error_col,
                output_col=output_col,
                processed_col=processed_col,
                company_col=company_col,
                role_col=role_col,
                applied_col=applied_col,
                interview_col=interview_col,
                date_added_col=date_added_col,
                date_completed_col=date_completed_col,
                date_applied_col=date_applied_col,
            )
        )
    return jobs


def jobs_from_grid(rows: list[list[str]]) -> list[JobRow]:
    """Pending and stuck rows. Pure (no network) so tests can cover header mapping."""
    if not rows:
        return []
    headers = rows[0]
    status_col = _col_index(headers, STATUS_HEADERS)
    pending: list[JobRow] = []
    for job in all_jobs_from_grid(rows):
        already_done = bool(job.resume_doc_url or job.cover_letter_doc_url)
        if status_col is None:
            if already_done:
                continue
        elif job.status not in PENDING_STATUSES:
            continue
        pending.append(job)
    return pending


def field_columns(job: JobRow) -> dict[str, int | None]:
    """Update kwargs → column index. None means that header was not on the sheet."""
    return {
        "status": job.status_col,
        "error": job.error_col,
        "output_folder_url": job.output_col,
        "processed_at": job.processed_col,
        "resume_doc_url": job.resume_col,
        "cover_letter_doc_url": job.cover_col,
        "company": job.company_col,
        "role": job.role_col,
        "applied": job.applied_col,
        "interview": job.interview_col,
        "date_added": job.date_added_col,
        "date_completed": job.date_completed_col,
        "date_applied": job.date_applied_col,
    }


def job_field_writes(job: JobRow, changes: dict[str, str]) -> list[tuple[str, str]]:
    """Map update_job kwargs to A1 cells. Skip fields whose header was never found."""
    updates: list[tuple[str, str]] = []
    for field, col in field_columns(job).items():
        if field in changes and col is not None:
            updates.append((_a1(col, job.sheet_row), changes[field]))
    return updates


def update_job(settings: Settings, job: JobRow, **changes: str) -> JobRow:
    updated = job.model_copy(update=changes)
    updates = job_field_writes(updated, changes)

    if not updates:
        return updated

    service = sheets_service(settings)
    data = [{"range": cell, "values": [[value]]} for cell, value in updates]
    service.spreadsheets().values().batchUpdate(
        spreadsheetId=_sheet_id(settings),
        body={"valueInputOption": "RAW", "data": data},
    ).execute()
    return updated


def posting_text_insert_at(headers: list[str]) -> int | None:
    """0-based index for a new Posting Text column, or None when it already exists.

    The column sits immediately after Role so Company, Role, and the pasted
    description stay together. Sheets that have no Role column get it appended.
    """
    if _col_index(headers, POSTING_TEXT_HEADERS) is not None:
        return None
    role_col = _col_index(headers, ROLE_HEADERS)
    if role_col is not None:
        return role_col + 1
    filled = [index for index, header in enumerate(headers) if str(header).strip()]
    return (filled[-1] + 1) if filled else 0


def ensure_posting_text_column(settings: Settings) -> None:
    """Add Posting Text to the live Sheet when the header is missing."""
    service = sheets_service(settings)
    spreadsheet_id = _sheet_id(settings)
    meta = service.spreadsheets().get(
        spreadsheetId=spreadsheet_id,
        fields="sheets.properties",
    ).execute()
    sheets = meta.get("sheets") or []
    if not sheets:
        return
    props = sheets[0]["properties"]
    gid = props["sheetId"]
    title = props["title"].replace("'", "''")
    result = (
        service.spreadsheets()
        .values()
        .get(spreadsheetId=spreadsheet_id, range=f"'{title}'!1:1")
        .execute()
    )
    headers = (result.get("values") or [[]])[0]
    insert_at = posting_text_insert_at(headers)
    if insert_at is None:
        return
    service.spreadsheets().batchUpdate(
        spreadsheetId=spreadsheet_id,
        body={
            "requests": [
                {
                    "insertDimension": {
                        "range": {
                            "sheetId": gid,
                            "dimension": "COLUMNS",
                            "startIndex": insert_at,
                            "endIndex": insert_at + 1,
                        },
                        "inheritFromBefore": True,
                    }
                },
                {
                    "updateCells": {
                        "range": {
                            "sheetId": gid,
                            "startRowIndex": 0,
                            "endRowIndex": 1,
                            "startColumnIndex": insert_at,
                            "endColumnIndex": insert_at + 1,
                        },
                        "rows": [
                            {
                                "values": [
                                    {
                                        "userEnteredValue": {"stringValue": POSTING_TEXT_HEADER},
                                        "note": POSTING_TEXT_NOTE,
                                    }
                                ]
                            }
                        ],
                        "fields": "userEnteredValue,note",
                    }
                },
                {
                    "updateDimensionProperties": {
                        "range": {
                            "sheetId": gid,
                            "dimension": "COLUMNS",
                            "startIndex": insert_at,
                            "endIndex": insert_at + 1,
                        },
                        "properties": {"pixelSize": 360},
                        "fields": "pixelSize",
                    }
                },
            ]
        },
    ).execute()


def applied_column_requests(sheet_id: int, insert_at: int) -> list[dict]:
    """Batch request that appends an Applied header. `insert_at` is 0-based."""
    return [
        {
            "insertDimension": {
                "range": {
                    "sheetId": sheet_id,
                    "dimension": "COLUMNS",
                    "startIndex": insert_at,
                    "endIndex": insert_at + 1,
                },
                "inheritFromBefore": insert_at > 0,
            }
        },
        {
            "updateCells": {
                "range": {
                    "sheetId": sheet_id,
                    "startRowIndex": 0,
                    "endRowIndex": 1,
                    "startColumnIndex": insert_at,
                    "endColumnIndex": insert_at + 1,
                },
                "rows": [
                    {
                        "values": [
                            {
                                "userEnteredValue": {"stringValue": APPLIED_HEADER},
                                "note": APPLIED_NOTE,
                            }
                        ]
                    }
                ],
                "fields": "userEnteredValue,note",
            }
        },
        {
            "updateDimensionProperties": {
                "range": {
                    "sheetId": sheet_id,
                    "dimension": "COLUMNS",
                    "startIndex": insert_at,
                    "endIndex": insert_at + 1,
                },
                "properties": {"pixelSize": 120},
                "fields": "pixelSize",
            }
        },
    ]


def interview_validation_request(sheet_id: int, column: int) -> dict:
    """Dropdown for one Success (first interview) column. `column` is 0-based."""
    return {
        "setDataValidation": {
            "range": {
                "sheetId": sheet_id,
                "startRowIndex": 1,
                "endRowIndex": 1000,
                "startColumnIndex": column,
                "endColumnIndex": column + 1,
            },
            "rule": {
                "condition": {
                    "type": "ONE_OF_LIST",
                    "values": [
                        {"userEnteredValue": INTERVIEW_TBD},
                        {"userEnteredValue": INTERVIEW_MARK},
                        {"userEnteredValue": INTERVIEW_NO},
                    ],
                },
                "showCustomUi": True,
                "strict": True,
                "inputMessage": INTERVIEW_NOTE,
            },
        }
    }


def interview_rename_requests(sheet_id: int, column: int) -> list[dict]:
    """Rename an existing First Interview header and set its dropdown. `column` is 0-based."""
    return [
        {
            "updateCells": {
                "range": {
                    "sheetId": sheet_id,
                    "startRowIndex": 0,
                    "endRowIndex": 1,
                    "startColumnIndex": column,
                    "endColumnIndex": column + 1,
                },
                "rows": [
                    {
                        "values": [
                            {
                                "userEnteredValue": {"stringValue": INTERVIEW_HEADER},
                                "note": INTERVIEW_NOTE,
                            }
                        ]
                    }
                ],
                "fields": "userEnteredValue,note",
            }
        },
        {
            "updateDimensionProperties": {
                "range": {
                    "sheetId": sheet_id,
                    "dimension": "COLUMNS",
                    "startIndex": column,
                    "endIndex": column + 1,
                },
                "properties": {"pixelSize": 220},
                "fields": "pixelSize",
            }
        },
        interview_validation_request(sheet_id, column),
    ]


def interview_column_requests(sheet_id: int, insert_at: int) -> list[dict]:
    """Batch request that appends a Success (first interview) header. `insert_at` is 0-based."""
    requests = applied_column_requests(sheet_id, insert_at)
    requests[1]["updateCells"]["rows"][0]["values"][0]["userEnteredValue"]["stringValue"] = INTERVIEW_HEADER
    requests[1]["updateCells"]["rows"][0]["values"][0]["note"] = INTERVIEW_NOTE
    requests[2]["updateDimensionProperties"]["properties"]["pixelSize"] = 220
    requests.append(interview_validation_request(sheet_id, insert_at))
    return requests


def align_interview_column(settings: Settings) -> None:
    """Rename First Interview on the live Sheet and set the TBD, Yes, No dropdown."""
    service = sheets_service(settings)
    spreadsheet_id = _sheet_id(settings)
    meta = service.spreadsheets().get(
        spreadsheetId=spreadsheet_id,
        fields="sheets.properties",
    ).execute()
    sheets = meta.get("sheets") or []
    if not sheets:
        return
    props = sheets[0]["properties"]
    gid = props["sheetId"]
    title = props["title"].replace("'", "''")
    result = (
        service.spreadsheets()
        .values()
        .get(spreadsheetId=spreadsheet_id, range=f"'{title}'!1:1")
        .execute()
    )
    headers = (result.get("values") or [[]])[0]
    column = _col_index(headers, INTERVIEW_HEADERS)
    if column is None or not _interview_header_needs_rename(headers):
        return
    service.spreadsheets().batchUpdate(
        spreadsheetId=spreadsheet_id,
        body={"requests": interview_rename_requests(gid, column)},
    ).execute()


def ensure_interview_column(settings: Settings) -> int:
    """0-based Success (first interview) column. Adds the header when the Sheet does not have one."""
    service = sheets_service(settings)
    spreadsheet_id = _sheet_id(settings)
    meta = service.spreadsheets().get(
        spreadsheetId=spreadsheet_id,
        fields="sheets.properties",
    ).execute()
    sheets = meta.get("sheets") or []
    if not sheets:
        raise RuntimeError("The queue has no Success (first interview) column.")
    props = sheets[0]["properties"]
    gid = props["sheetId"]
    title = props["title"].replace("'", "''")
    result = (
        service.spreadsheets()
        .values()
        .get(spreadsheetId=spreadsheet_id, range=f"'{title}'!1:1")
        .execute()
    )
    headers = (result.get("values") or [[]])[0]
    existing = _col_index(headers, INTERVIEW_HEADERS)
    if existing is not None:
        return existing
    insert_at = len(headers)
    service.spreadsheets().batchUpdate(
        spreadsheetId=spreadsheet_id,
        body={"requests": interview_column_requests(gid, insert_at)},
    ).execute()
    return insert_at


def ensure_applied_column(settings: Settings) -> int:
    """0-based Applied column. Adds the header when the Sheet does not have one."""
    service = sheets_service(settings)
    spreadsheet_id = _sheet_id(settings)
    meta = service.spreadsheets().get(
        spreadsheetId=spreadsheet_id,
        fields="sheets.properties",
    ).execute()
    sheets = meta.get("sheets") or []
    if not sheets:
        raise RuntimeError("The queue has no Applied column.")
    props = sheets[0]["properties"]
    gid = props["sheetId"]
    title = props["title"].replace("'", "''")
    result = (
        service.spreadsheets()
        .values()
        .get(spreadsheetId=spreadsheet_id, range=f"'{title}'!1:1")
        .execute()
    )
    headers = (result.get("values") or [[]])[0]
    existing = _col_index(headers, APPLIED_HEADERS)
    if existing is not None:
        return existing
    insert_at = len(headers)
    service.spreadsheets().batchUpdate(
        spreadsheetId=spreadsheet_id,
        body={"requests": applied_column_requests(gid, insert_at)},
    ).execute()
    return insert_at


def date_column_requests(sheet_id: int, insert_at: int, header: str, note: str, width: int) -> list[dict]:
    """Batch request that appends one step-date header. `insert_at` is 0-based."""
    requests = applied_column_requests(sheet_id, insert_at)
    cell = requests[1]["updateCells"]["rows"][0]["values"][0]
    cell["userEnteredValue"]["stringValue"] = header
    cell["note"] = note
    requests[2]["updateDimensionProperties"]["properties"]["pixelSize"] = width
    return requests


def ensure_date_columns(settings: Settings) -> None:
    """Append any missing step-date headers. Existing dates stay where they are."""
    service = sheets_service(settings)
    spreadsheet_id = _sheet_id(settings)
    meta = service.spreadsheets().get(
        spreadsheetId=spreadsheet_id,
        fields="sheets.properties",
    ).execute()
    sheets = meta.get("sheets") or []
    if not sheets:
        return
    props = sheets[0]["properties"]
    gid = props["sheetId"]
    title = props["title"].replace("'", "''")
    result = (
        service.spreadsheets()
        .values()
        .get(spreadsheetId=spreadsheet_id, range=f"'{title}'!1:1")
        .execute()
    )
    headers = list((result.get("values") or [[]])[0])
    requests: list[dict] = []
    insert_at = len(headers)
    for header, names, note, width in DATE_COLUMNS:
        if _col_index(headers, names) is not None:
            continue
        requests.extend(date_column_requests(gid, insert_at, header, note, width))
        headers.append(header)
        insert_at += 1
    if not requests:
        return
    service.spreadsheets().batchUpdate(
        spreadsheetId=spreadsheet_id,
        body={"requests": requests},
    ).execute()


def completed_date_backfill(rows: list[list[str]]) -> list[tuple[str, str]]:
    """Copy Processed into Date Completed when a finished row has no completion date.

    Pending and running rows are left alone. The value already in Processed is the
    finish time, so older workbooks gain the column without inventing a new stamp.
    """
    if not rows:
        return []
    headers = rows[0]
    completed_col = _col_index(headers, DATE_COMPLETED_HEADERS)
    processed_col = _col_index(headers, PROCESSED_HEADERS)
    status_col = _col_index(headers, STATUS_HEADERS)
    if completed_col is None or processed_col is None:
        return []
    writes: list[tuple[str, str]] = []
    for index, row in enumerate(rows[1:], start=2):
        def cell(col: int | None, source: list[str] = row) -> str:
            if col is None or col >= len(source):
                return ""
            return str(source[col]).strip()

        if cell(completed_col):
            continue
        if cell(status_col).lower() in PENDING_STATUSES:
            continue
        processed = cell(processed_col)
        if not processed:
            continue
        writes.append((_a1(completed_col, index), processed))
    return writes


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
