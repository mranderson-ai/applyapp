"""Run the queue the same way the CLI and the review page do.

Each row is snapshotted as the graph finishes a step. The page does not show
those steps live. The last snapshot is saved when the row is ready for review,
or when it errors, so the fit map still has whatever the run managed to produce.
"""

from __future__ import annotations

import copy
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from applyapp.config import PROJECT_ROOT, Settings
from applyapp.documents import storage_errors
from applyapp.errors import error_message
from applyapp.graph import build_job_graph
from applyapp.llm import STEPS, ModelConfigError, resolve_model
from applyapp.lock import RunLock
from applyapp.models import JobRow
from applyapp.nodes import claim_job, mark_error
from applyapp.queue import fetch_pending_jobs, needs_google, queue_errors
from applyapp.runs import record_from_state, save_record

logger = logging.getLogger("applyapp")
LOCK_PATH = PROJECT_ROOT / "tmp" / "applyapp.run.lock"


@dataclass
class RunResult:
    exit_code: int
    processed: int = 0
    failures: int = 0
    locked: bool = False
    message: str = ""
    missing: list[str] = field(default_factory=list)

    def to_public(self) -> dict:
        """Status for the review page. Never includes an API key."""
        return {
            "ok": self.exit_code == 0 and not self.locked and not self.missing,
            "locked": self.locked,
            "processed": self.processed,
            "failures": self.failures,
            "message": self.message,
            "missing": list(self.missing),
        }


def model_checks(settings: Settings):
    """Resolve every step. A config error is reported; an empty key is reported separately."""
    found = []
    for step in STEPS:
        try:
            found.append((step, resolve_model(settings, step), ""))
        except ModelConfigError as exc:
            found.append((step, None, str(exc)))
    return found


def model_specs(settings: Settings):
    specs = []
    for step, spec, error in model_checks(settings):
        if error or spec is None:
            raise ModelConfigError(error or f"{step}: model is not configured.")
        if not spec.api_key:
            raise ModelConfigError(f"{step}: API key missing.")
        specs.append((step, spec))
    return specs


def missing_runtime(settings: Settings) -> list[str]:
    missing = []
    for step, spec, error in model_checks(settings):
        if error:
            missing.append(error)
        elif spec is None or not spec.api_key:
            missing.append(f"{step} API key")
    missing.extend(queue_errors(settings))
    missing.extend(storage_errors(settings))
    if needs_google(settings) and not Path(settings.google_credentials_path).exists():
        missing.append("credentials.json")
    return missing


def execute_run(
    settings: Settings,
    limit: int | None = None,
    on_status: Callable[[int, str], None] | None = None,
) -> RunResult:
    """Take the run lock, then process pending rows. Exit 0 when another run holds the lock."""
    missing = missing_runtime(settings)
    if missing:
        for item in missing:
            logger.error("Missing %s", item)
        return RunResult(exit_code=1, missing=list(missing), message="Missing " + ", ".join(missing))

    lock = RunLock(LOCK_PATH)
    if not lock.acquire():
        logger.info("Another ApplyApp run is already in progress.")
        return RunResult(
            exit_code=0,
            locked=True,
            message="Another ApplyApp run is already in progress.",
        )
    try:
        return process_jobs(settings, limit=limit, on_status=on_status)
    finally:
        lock.release()


def process_jobs(
    settings: Settings,
    graph=None,
    limit: int | None = None,
    on_status: Callable[[int, str], None] | None = None,
) -> RunResult:
    """Claim each job, run the graph, and save a review record."""
    jobs = fetch_pending_jobs(settings)
    if limit is not None:
        jobs = jobs[:limit]
        logger.info("Limiting to %s pending row(s).", limit)
    if not jobs:
        logger.info("No new job rows to process.")
        return RunResult(exit_code=0, message="No new job rows to process.")
    if graph is None:
        graph = build_job_graph(settings)

    try:
        specs = model_specs(settings)
    except ModelConfigError as exc:
        return RunResult(exit_code=1, message=str(exc), missing=[str(exc)])
    for step, spec in specs:
        logger.info("Model %s: %s", step, spec.label())

    failures = 0
    for job in jobs:
        if job.status == "processing":
            logger.info("Reclaiming stuck row %s", job.sheet_row)
        claimed = claim_job(job, settings)
        if job.status != claimed.status:
            _notify(on_status, claimed.sheet_row, claimed.status)
        logger.info("Processing row %s: %s", claimed.sheet_row, claimed.job_url)
        latest: dict = {"job": claimed, "revision_count": 0}
        try:
            saw = False
            for chunk in _iter_states(graph, {"job": claimed, "revision_count": 0}):
                saw = True
                latest = _capture(chunk)
            if not saw:
                raise RuntimeError("The job graph did not return a result.")
        except Exception as exc:
            failures += 1
            message = error_message(exc)
            logger.exception("Failed row %s: %s", claimed.sheet_row, message)
            try:
                latest["job"] = mark_error(_job_from(latest), settings, message)
            except Exception:
                logger.exception("Could not write Error cell for row %s", claimed.sheet_row)
            else:
                failed = _job_from(latest)
                _notify(on_status, failed.sheet_row, failed.status)
            _save(settings, latest, status="error", error=message)
            continue
        _save(settings, latest, status="ready_for_review", error="")
        finished = _job_from(latest)
        if finished.status != "processing":
            _notify(on_status, finished.sheet_row, finished.status)
        logger.info("Ready for review: row %s", claimed.sheet_row)

    processed = len(jobs)
    ready = processed - failures
    if failures and ready:
        message = f"{failures} row(s) failed. {ready} ready for review."
    elif failures:
        message = f"{failures} row(s) failed."
    else:
        message = f"{processed} row(s) ready for review."
    return RunResult(exit_code=1 if failures else 0, processed=processed, failures=failures, message=message)


def _notify(on_status: Callable[[int, str], None] | None, sheet_row: int, status: str) -> None:
    """Tell the review page that one queue row changed status. The sheet is not read here."""
    if on_status is None:
        return
    on_status(sheet_row, status)


def _save(settings: Settings, state: dict, *, status: str, error: str) -> None:
    try:
        save_record(settings, record_from_state(state, status=status, error=error))
    except Exception:
        logger.exception("Could not save the review record")


def _iter_states(graph, initial: dict):
    stream = getattr(graph, "stream", None)
    if stream is None:
        yield graph.invoke(initial)
        return
    yield from stream(initial, stream_mode="values")


def _capture(chunk: object) -> dict:
    state = _state_from_chunk(chunk)
    try:
        return copy.deepcopy(state)
    except Exception:
        return dict(state)


def _state_from_chunk(chunk: object) -> dict:
    if isinstance(chunk, dict):
        return chunk
    if isinstance(chunk, tuple):
        for item in reversed(chunk):
            if isinstance(item, dict):
                return item
    raise RuntimeError("The job graph returned a state this run could not read.")


def _job_from(state: dict) -> JobRow:
    job = state.get("job")
    if isinstance(job, JobRow):
        return job
    if isinstance(job, dict):
        return JobRow.model_validate(job)
    raise RuntimeError("The job graph lost the queue row.")
