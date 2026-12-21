"""Job queue: a Google Sheet, or a local Excel workbook with the same columns.

`JOB_QUEUE=google` is the default. `JOB_QUEUE=local` reads and writes
`LOCAL_JOBS_PATH` (default `jobs.xlsx` in the project root when unset). A new home
puts that workbook in `Agent Project Docs/Job Roles`. Header names match
the Sheet, so pending / processing / ready_for_review rules stay in one place.
The workbook is created with a header row, frozen panes, and a filter the first
time it is missing. Cells stay text so Excel does not rewrite URLs.
"""

import threading
from copy import copy
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import column_index_from_string, get_column_letter
from openpyxl.worksheet.cell_range import CellRange
from openpyxl.worksheet.datavalidation import DataValidation

from applyapp.config import PROJECT_ROOT, Settings
from applyapp.google import sheets as gsheets
from applyapp.models import JobRow
from applyapp.posting import validate_public_url

QUEUES = ("google", "local")
# The review page reads the queue while a run writes status cells. One lock keeps
# a refresh from opening the workbook mid-save. It is not held during model calls.
_QUEUE_LOCK = threading.Lock()
LOCAL_HEADERS = [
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
    "Success (first interview)",
    "Date Added to the Queue",
    "Date Completed",
    "Date Applied",
]


def row_section(status: str) -> str:
    """Queue holds rows still to run. Everything else is completed work."""
    text = (status or "").strip().lower()
    if text in {"", "pending", "processing"}:
        return "queue"
    return "completed"


def section_for(job: JobRow) -> str:
    """Applied is its own list, even when Status is still ready for review."""
    status = (job.status or "").strip().lower()
    if gsheets.cell_is_applied(job.applied) or status == "applied":
        return "applied"
    return row_section(status)


def fetch_pending_jobs(settings: Settings) -> list[JobRow]:
    with _QUEUE_LOCK:
        if _queue(settings) == "local":
            return gsheets.jobs_from_grid(_read_local(settings))
        return gsheets.fetch_pending_jobs(settings)


def fetch_all_jobs(settings: Settings) -> list[JobRow]:
    """Ready, failed, running, and pending rows. The review page lists all of them."""
    with _QUEUE_LOCK:
        if _queue(settings) == "local":
            return gsheets.all_jobs_from_grid(_read_local(settings))
        return gsheets.fetch_all_jobs(settings)


def update_job(settings: Settings, job: JobRow, **changes: str) -> JobRow:
    with _QUEUE_LOCK:
        if _queue(settings) == "local":
            return _update_local(settings, job, changes)
        return gsheets.update_job(settings, job, **changes)


def job_by_row(settings: Settings, sheet_row: int) -> JobRow | None:
    for job in fetch_all_jobs(settings):
        if job.sheet_row == sheet_row:
            return job
    return None


def append_job(
    settings: Settings,
    *,
    job_url: str,
    company: str = "",
    role: str = "",
    posting_text: str = "",
) -> JobRow:
    """Add one public posting. Company, role, and pasted text are optional."""
    url = validate_public_url(job_url.strip())
    company = " ".join(company.split())[:300]
    role = " ".join(role.split())[:300]
    posting = posting_text.strip()[: settings.max_posting_chars]
    with _QUEUE_LOCK:
        if _queue(settings) == "local":
            return _append_local(settings, url, company, role, posting)
        return gsheets.append_sheet_row(
            settings,
            job_url=url,
            company=company,
            role=role,
            posting_text=posting,
        )


def retry_job(settings: Settings, sheet_row: int) -> JobRow:
    """Set Status back to pending and clear Error. File links stay until the next run."""
    job = job_by_row(settings, sheet_row)
    if job is None:
        raise KeyError(sheet_row)
    return update_job(settings, job, status="pending", error="", date_completed="")


def mark_applied(settings: Settings, sheet_row: int) -> JobRow:
    """Write Yes in the Applied column. The page never submits the application."""
    job = job_by_row(settings, sheet_row)
    if job is None:
        raise KeyError(sheet_row)
    if row_section(job.status) != "completed":
        raise ValueError("Mark a completed row as applied.")
    if job.applied_col is None:
        _ensure_applied_column(settings)
        job = job_by_row(settings, sheet_row)
        if job is None or job.applied_col is None:
            raise RuntimeError("The queue has no Applied column.")
    changes = {"applied": gsheets.APPLIED_MARK}
    if not gsheets.cell_is_applied(job.applied):
        changes["date_applied"] = now_iso()
    if gsheets.interview_mark(job.interview) not in {"yes", "no"}:
        if job.interview_col is None:
            _ensure_interview_column(settings)
            job = job_by_row(settings, sheet_row)
            if job is None or job.interview_col is None:
                raise RuntimeError("The queue has no Success (first interview) column.")
        changes["interview"] = gsheets.INTERVIEW_TBD
    return update_job(settings, job, **changes)


def unmark_applied(settings: Settings, sheet_row: int) -> JobRow:
    """Clear Applied and Date Applied. The row returns to Completed with its files intact."""
    job = job_by_row(settings, sheet_row)
    if job is None:
        raise KeyError(sheet_row)
    if section_for(job) != "applied":
        raise ValueError("Unmark applied on a job that is already applied.")
    changes = {"applied": "", "date_applied": ""}
    if (job.status or "").strip().lower() == "applied":
        changes["status"] = "ready_for_review"
    return update_job(settings, job, **changes)


def mark_interview(settings: Settings, sheet_row: int) -> JobRow:
    """Write Yes in Success (first interview). Only a job the person already applied to."""
    return _set_interview(settings, sheet_row, gsheets.INTERVIEW_MARK)


def decline_interview(settings: Settings, sheet_row: int) -> JobRow:
    """Write No in Success (first interview). Only a job the person already applied to."""
    return _set_interview(settings, sheet_row, gsheets.INTERVIEW_NO)


def clear_interview(settings: Settings, sheet_row: int) -> JobRow:
    """Write TBD in Success (first interview). Only a job the person already applied to."""
    return _set_interview(settings, sheet_row, gsheets.INTERVIEW_TBD)


def _set_interview(settings: Settings, sheet_row: int, value: str) -> JobRow:
    job = job_by_row(settings, sheet_row)
    if job is None:
        raise KeyError(sheet_row)
    if section_for(job) != "applied":
        raise ValueError("Mark a first interview on a job you have already applied to.")
    if not value and job.interview_col is None:
        return job
    if job.interview_col is None:
        _ensure_interview_column(settings)
        job = job_by_row(settings, sheet_row)
        if job is None or job.interview_col is None:
            raise RuntimeError("The queue has no Success (first interview) column.")
    return update_job(settings, job, interview=value)


def requeue_job(settings: Settings, sheet_row: int) -> JobRow:
    """Clear Status, the file links, Applied, and Success (first interview) so the row can run again."""
    job = job_by_row(settings, sheet_row)
    if job is None:
        raise KeyError(sheet_row)
    if row_section(job.status) != "completed":
        raise ValueError("That row is already in the queue.")
    return update_job(
        settings,
        job,
        status="",
        error="",
        resume_doc_url="",
        cover_letter_doc_url="",
        applied="",
        interview="",
        date_completed="",
        date_applied="",
    )


def now_iso() -> str:
    return gsheets.now_iso()


def jobs_path(settings: Settings) -> Path:
    """Resolved workbook path. Blank LOCAL_JOBS_PATH means `<project>/jobs.xlsx`."""
    raw = settings.local_jobs_path.strip()
    path = Path(raw).expanduser() if raw else PROJECT_ROOT / "jobs.xlsx"
    if path.suffix.lower() != ".xlsx":
        path = path.with_suffix(".xlsx")
    return path if path.is_absolute() else PROJECT_ROOT / path


def queue_checks(settings: Settings) -> list[tuple[str, bool, str]]:
    """Doctor lines for the job queue."""
    queue = settings.job_queue.strip().lower() or "google"
    if queue not in QUEUES:
        return [("JOB_QUEUE", False, f"must be google or local, not {queue!r}")]
    if queue == "local":
        path = jobs_path(settings)
        parent_ok = path.parent.is_dir()
        detail = str(path)
        if not path.exists() and parent_ok:
            detail += " (created on first run)"
        return [
            ("JOB_QUEUE", True, "local"),
            ("LOCAL_JOBS_PATH", parent_ok, detail),
        ]
    return [
        ("JOB_QUEUE", True, "google"),
        ("GOOGLE_SHEET_ID", bool(settings.google_sheet_id), ""),
    ]


def queue_errors(settings: Settings) -> list[str]:
    return [name for name, passed, _detail in queue_checks(settings) if not passed]


def needs_google(settings: Settings) -> bool:
    """OAuth is required when the queue or the document store still uses Google."""
    queue = settings.job_queue.strip().lower() or "google"
    store = settings.document_store.strip().lower() or "google"
    return queue != "local" or store != "local"


def _queue(settings: Settings) -> str:
    queue = settings.job_queue.strip().lower() or "google"
    if queue not in QUEUES:
        raise RuntimeError(f"JOB_QUEUE must be google or local, not {queue!r}.")
    return queue


def _read_local(settings: Settings) -> list[list[str]]:
    path = jobs_path(settings)
    if not path.exists():
        _create_workbook(path)
    workbook = load_workbook(path, data_only=False)
    sheet = workbook.active
    changed = ensure_worksheet_posting_text(sheet)
    changed = ensure_worksheet_dates(sheet) or changed
    changed = align_worksheet_interview(sheet) or changed
    rows = _rows_from_sheet(sheet)
    writes = gsheets.completed_date_backfill(rows)
    writes.extend(gsheets.interview_maintenance_writes(rows))
    if writes:
        for cell, value in writes:
            _write_text_cell(sheet[cell], value)
        changed = True
    if changed:
        workbook.save(path)
        rows = _rows_from_sheet(sheet)
    if not rows or not any(rows[0]):
        _create_workbook(path)
        return [LOCAL_HEADERS]
    return rows


def _rows_from_sheet(sheet) -> list[list[str]]:
    rows: list[list[str]] = []
    for cells in sheet.iter_rows(min_row=1, max_row=sheet.max_row or 1, values_only=True):
        rows.append([_cell_text(value) for value in cells])
    return rows


def _update_local(settings: Settings, job: JobRow, changes: dict[str, str]) -> JobRow:
    path = jobs_path(settings)
    if not path.exists():
        _create_workbook(path)
    workbook = load_workbook(path)
    sheet = workbook.active
    for field, col in gsheets.field_columns(job).items():
        if field not in changes or col is None:
            continue
        _write_text_cell(sheet.cell(row=job.sheet_row, column=col + 1), changes[field])
    workbook.save(path)
    return job.model_copy(update=changes)


def _append_local(
    settings: Settings,
    job_url: str,
    company: str,
    role: str,
    posting_text: str,
) -> JobRow:
    """First empty Job Postings cell, so the preformatted blank rows stay the table."""
    path = jobs_path(settings)
    if not path.exists():
        _create_workbook(path)
    workbook = load_workbook(path)
    sheet = workbook.active
    ensure_worksheet_posting_text(sheet)
    ensure_worksheet_dates(sheet)
    headers = [_cell_text(sheet.cell(1, col).value) for col in range(1, (sheet.max_column or 1) + 1)]
    while headers and not headers[-1]:
        headers.pop()
    url_col = gsheets.header_index(headers, gsheets.URL_HEADERS)
    if url_col is None:
        raise RuntimeError("The queue has no Job Postings column.")
    target = None
    for row in range(2, (sheet.max_row or 1) + 2):
        if not _cell_text(sheet.cell(row, url_col + 1).value):
            target = row
            break
    if target is None:
        raise RuntimeError("The queue has no empty row.")
    values = gsheets.blank_row(
        headers,
        job_url=job_url,
        company=company,
        role=role,
        posting_text=posting_text,
        added_at=gsheets.now_iso(),
    )
    for index, value in enumerate(values, start=1):
        if value:
            _write_text_cell(sheet.cell(target, index), value)
    workbook.save(path)
    matches = [job for job in gsheets.all_jobs_from_grid(_read_local(settings)) if job.sheet_row == target]
    if not matches:
        raise RuntimeError("The queue did not return the row that was just added.")
    return matches[0]


def _create_workbook(path: Path) -> None:
    """Header row a person can filter and type under. Status has a dropdown."""
    path.parent.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Jobs"
    header_font = Font(name="Calibri", bold=True, color="FFFFFF", size=11)
    header_fill = PatternFill("solid", fgColor="1A2B44")
    widths = [52, 22, 28, 48, 22, 16, 46, 46, 22, 40, 46, 22, 14, 32, 28, 22, 22]
    for index, header in enumerate(LOCAL_HEADERS, start=1):
        cell = sheet.cell(1, index, header)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(vertical="center")
        sheet.column_dimensions[get_column_letter(index)].width = widths[index - 1]
    sheet.row_dimensions[1].height = 22
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = f"A1:{get_column_letter(len(LOCAL_HEADERS))}200"
    sheet["A1"].comment = Comment(
        "Paste a public job URL in this column. Leave Status blank to process the row.",
        "ApplyApp",
        width=240,
        height=40,
    )
    posting_col = LOCAL_HEADERS.index("Posting Text") + 1
    sheet.cell(1, posting_col).comment = Comment(
        gsheets.POSTING_TEXT_NOTE,
        "ApplyApp",
        width=280,
        height=80,
    )
    status_col = get_column_letter(LOCAL_HEADERS.index("Status") + 1)
    validation = DataValidation(
        type="list",
        formula1='"pending,processing,ready_for_review,error"',
        allow_blank=True,
    )
    validation.error = "Use pending, processing, ready_for_review, or error."
    validation.errorTitle = "Status"
    validation.add(f"{status_col}2:{status_col}200")
    sheet.add_data_validation(validation)
    _add_applied_validation(sheet, LOCAL_HEADERS.index("Applied") + 1)
    _add_interview_validation(sheet, LOCAL_HEADERS.index("Success (first interview)") + 1)
    for row in range(2, 201):
        for col in range(1, len(LOCAL_HEADERS) + 1):
            sheet.cell(row, col).number_format = "@"
    workbook.save(path)


def ensure_worksheet_posting_text(sheet) -> bool:
    """Insert Posting Text after Role on a workbook that was created before the column existed.

    Cell values move with the column. Dropdowns, merged ranges, and column widths
    are shifted with them so tracking columns such as Applied stay attached to
    their data.
    """
    last_col = sheet.max_column or 1
    headers = [_cell_text(sheet.cell(1, col).value) for col in range(1, last_col + 1)]
    while headers and not headers[-1]:
        headers.pop()
    insert_at = gsheets.posting_text_insert_at(headers)
    if insert_at is None:
        return False
    column = insert_at + 1
    merges = list(sheet.merged_cells.ranges)
    for cell_range in merges:
        sheet.unmerge_cells(str(cell_range))
    sheet.insert_cols(column)
    for cell_range in merges:
        min_col, max_col = cell_range.min_col, cell_range.max_col
        if min_col >= column:
            min_col += 1
            max_col += 1
        elif max_col >= column:
            max_col += 1
        sheet.merge_cells(
            start_row=cell_range.min_row,
            start_column=min_col,
            end_row=cell_range.max_row,
            end_column=max_col,
        )
    _shift_data_validations(sheet, column)
    _shift_column_widths(sheet, column)
    _write_posting_text_header(sheet, column)
    return True


def ensure_worksheet_dates(sheet) -> bool:
    """Append Date Added, Date Completed, and Date Applied when a workbook is missing them."""
    last_col = sheet.max_column or 1
    headers = [_cell_text(sheet.cell(1, col).value) for col in range(1, last_col + 1)]
    while headers and not headers[-1]:
        headers.pop()
    changed = False
    for header, names, note, _width in gsheets.DATE_COLUMNS:
        if gsheets.header_index(headers, names) is not None:
            continue
        column = len(headers) + 1
        _write_tracking_header(sheet, column, header, note, 24)
        headers.append(header)
        changed = True
    if changed:
        _extend_filter(sheet, len(headers))
    return changed


def _extend_filter(sheet, last_col: int) -> None:
    ref = sheet.auto_filter.ref
    if not ref:
        return
    current = CellRange(ref)
    if current.max_col >= last_col:
        return
    sheet.auto_filter.ref = str(
        CellRange(
            min_col=current.min_col,
            min_row=current.min_row,
            max_col=last_col,
            max_row=current.max_row,
        )
    )


def _write_tracking_header(sheet, column: int, header: str, note: str, width: float) -> None:
    source = sheet.cell(1, column - 1) if column > 1 else None
    cell = sheet.cell(1, column, header)
    if source is not None and source.has_style:
        cell.font = copy(source.font)
        cell.fill = copy(source.fill)
        cell.alignment = copy(source.alignment)
        cell.border = copy(source.border)
    cell.comment = Comment(note, "ApplyApp", width=240, height=48)
    sheet.column_dimensions[get_column_letter(column)].width = width
    for row in range(2, max(sheet.max_row or 1, 2) + 1):
        sheet.cell(row, column).number_format = "@"


def _shift_data_validations(sheet, column: int) -> None:
    for validation in sheet.data_validations.dataValidation:
        shifted: list[str] = []
        for cell_range in validation.sqref.ranges:
            min_col = cell_range.min_col
            max_col = cell_range.max_col
            if min_col >= column:
                min_col += 1
                max_col += 1
            elif max_col >= column:
                max_col += 1
            shifted.append(
                str(
                    CellRange(
                        min_col=min_col,
                        min_row=cell_range.min_row,
                        max_col=max_col,
                        max_row=cell_range.max_row,
                    )
                )
            )
        validation.sqref = " ".join(shifted)


def _shift_column_widths(sheet, column: int) -> None:
    widths: dict[int, float] = {}
    for letter, dim in list(sheet.column_dimensions.items()):
        if not letter or dim.width is None:
            continue
        widths[column_index_from_string(letter)] = dim.width
    for index in sorted((index for index in widths if index >= column), reverse=True):
        sheet.column_dimensions[get_column_letter(index + 1)].width = widths[index]
        del sheet.column_dimensions[get_column_letter(index)]
    sheet.column_dimensions[get_column_letter(column)].width = 48


def _write_posting_text_header(sheet, column: int) -> None:
    source = sheet.cell(1, column - 1) if column > 1 else None
    cell = sheet.cell(1, column, gsheets.POSTING_TEXT_HEADER)
    if source is not None and source.has_style:
        cell.font = copy(source.font)
        cell.fill = copy(source.fill)
        cell.alignment = copy(source.alignment)
        cell.border = copy(source.border)
    cell.comment = Comment(gsheets.POSTING_TEXT_NOTE, "ApplyApp", width=280, height=80)
    for row in range(2, max(sheet.max_row or 1, 2) + 1):
        sheet.cell(row, column).number_format = "@"


def align_worksheet_interview(sheet) -> bool:
    """Rename First Interview and keep a TBD, Yes, No dropdown on that column."""
    last_col = sheet.max_column or 1
    headers = [_cell_text(sheet.cell(1, col).value) for col in range(1, last_col + 1)]
    while headers and not headers[-1]:
        headers.pop()
    index = gsheets.header_index(headers, gsheets.INTERVIEW_HEADERS)
    if index is None:
        return False
    column = index + 1
    changed = False
    cell = sheet.cell(1, column)
    if _cell_text(cell.value) != gsheets.INTERVIEW_HEADER:
        cell.value = gsheets.INTERVIEW_HEADER
        cell.comment = Comment(gsheets.INTERVIEW_NOTE, "ApplyApp", width=280, height=72)
        sheet.column_dimensions[get_column_letter(column)].width = 32
        changed = True
    validation = _validation_for_column(sheet, column)
    if validation is None:
        _add_interview_validation(sheet, column)
        changed = True
    elif str(validation.formula1 or "").replace('"', "") != "TBD,Yes,No" or validation.errorTitle != gsheets.INTERVIEW_HEADER:
        validation.formula1 = '"TBD,Yes,No"'
        validation.error = "Use TBD, Yes, or No."
        validation.errorTitle = gsheets.INTERVIEW_HEADER
        validation.allow_blank = True
        changed = True
    return changed


def _validation_for_column(sheet, column: int):
    for validation in sheet.data_validations.dataValidation:
        ranges = list(validation.sqref.ranges)
        if len(ranges) == 1 and ranges[0].min_col == column and ranges[0].max_col == column:
            return validation
    return None


def _ensure_interview_column(settings: Settings) -> int:
    """0-based Success (first interview) column. Adds the header when this workbook does not have one."""
    if _queue(settings) != "local":
        return gsheets.ensure_interview_column(settings)
    with _QUEUE_LOCK:
        return _ensure_local_interview(settings)


def _ensure_local_interview(settings: Settings) -> int:
    path = jobs_path(settings)
    if not path.exists():
        _create_workbook(path)
    workbook = load_workbook(path)
    sheet = workbook.active
    headers = [_cell_text(sheet.cell(1, col).value) for col in range(1, (sheet.max_column or 1) + 1)]
    while headers and not headers[-1]:
        headers.pop()
    existing = gsheets.header_index(headers, gsheets.INTERVIEW_HEADERS)
    if existing is not None:
        return existing
    column = len(headers) + 1
    _write_interview_header(sheet, column)
    _add_interview_validation(sheet, column)
    workbook.save(path)
    return column - 1


def _write_interview_header(sheet, column: int) -> None:
    source = sheet.cell(1, column - 1) if column > 1 else None
    cell = sheet.cell(1, column, gsheets.INTERVIEW_HEADER)
    if source is not None and source.has_style:
        cell.font = copy(source.font)
        cell.fill = copy(source.fill)
        cell.alignment = copy(source.alignment)
        cell.border = copy(source.border)
    cell.comment = Comment(gsheets.INTERVIEW_NOTE, "ApplyApp", width=260, height=48)
    sheet.column_dimensions[get_column_letter(column)].width = 18
    for row in range(2, max(sheet.max_row or 1, 2) + 1):
        sheet.cell(row, column).number_format = "@"


def _add_interview_validation(sheet, column: int) -> None:
    letter = get_column_letter(column)
    validation = DataValidation(type="list", formula1='"TBD,Yes,No"', allow_blank=True)
    validation.error = "Use TBD, Yes, or No."
    validation.errorTitle = gsheets.INTERVIEW_HEADER
    validation.add(f"{letter}2:{letter}200")
    sheet.add_data_validation(validation)


def _ensure_applied_column(settings: Settings) -> int:
    """0-based Applied column. Adds the header when this workbook does not have one."""
    if _queue(settings) != "local":
        return gsheets.ensure_applied_column(settings)
    with _QUEUE_LOCK:
        return _ensure_local_applied(settings)


def _ensure_local_applied(settings: Settings) -> int:
    path = jobs_path(settings)
    if not path.exists():
        _create_workbook(path)
    workbook = load_workbook(path)
    sheet = workbook.active
    headers = [_cell_text(sheet.cell(1, col).value) for col in range(1, (sheet.max_column or 1) + 1)]
    while headers and not headers[-1]:
        headers.pop()
    existing = gsheets.header_index(headers, gsheets.APPLIED_HEADERS)
    if existing is not None:
        return existing
    column = len(headers) + 1
    _write_applied_header(sheet, column)
    _add_applied_validation(sheet, column)
    workbook.save(path)
    return column - 1


def _write_applied_header(sheet, column: int) -> None:
    source = sheet.cell(1, column - 1) if column > 1 else None
    cell = sheet.cell(1, column, gsheets.APPLIED_HEADER)
    if source is not None and source.has_style:
        cell.font = copy(source.font)
        cell.fill = copy(source.fill)
        cell.alignment = copy(source.alignment)
        cell.border = copy(source.border)
    cell.comment = Comment(gsheets.APPLIED_NOTE, "ApplyApp", width=240, height=48)
    sheet.column_dimensions[get_column_letter(column)].width = 14
    for row in range(2, max(sheet.max_row or 1, 2) + 1):
        sheet.cell(row, column).number_format = "@"


def _add_applied_validation(sheet, column: int) -> None:
    letter = get_column_letter(column)
    validation = DataValidation(type="list", formula1='"TBD,Yes,No"', allow_blank=True)
    validation.error = "Use TBD, Yes, or No."
    validation.errorTitle = "Applied"
    validation.add(f"{letter}2:{letter}200")
    sheet.add_data_validation(validation)


def _write_text_cell(cell, value: str) -> None:
    """Store queue text as text. A leading = would otherwise become a formula."""
    text = "" if value is None else str(value)
    cell.value = text
    if text[:1] in {"=", "+", "-", "@", "\t", "\r"}:
        cell.data_type = "s"
    cell.number_format = "@"
    cell.font = Font(name="Calibri", size=11)


def _cell_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%dT%H:%M:%SZ")
    return str(value).strip()
