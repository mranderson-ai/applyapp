"""Local review page. Bind is 127.0.0.1 only.

The page is a later desktop window's contents. This process serves it and
calls the same queue, files, and run lock as `applyapp run`. POST bodies must
be JSON so a page on another site cannot submit the form.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import threading
import webbrowser
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from applyapp.account import apply_api_key, apply_step, build_account, collect_notices
from applyapp.chat import chat_status, send_message
from applyapp.config import PROJECT_ROOT, Settings
from applyapp.errors import redact_secrets
from applyapp.google.auth import credentials
from applyapp.posting import UnsafeUrlError
from applyapp.queue import (
    append_job,
    clear_interview,
    decline_interview,
    mark_applied,
    mark_interview,
    requeue_job,
    unmark_applied,
    retry_job,
)
from applyapp.review import build_job, build_queue, resolve_target, source_labels
from applyapp.runner import RunResult, execute_run, missing_runtime

logger = logging.getLogger("applyapp")
_MAX_BODY = 1_000_000
_MAX_FILE = 20_000_000
_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_JOB = re.compile(r"^/api/jobs/(\d+)$")
_JOB_RETRY = re.compile(r"^/api/jobs/(\d+)/retry$")
_JOB_APPLIED = re.compile(r"^/api/jobs/(\d+)/applied$")
_JOB_UNAPPLIED = re.compile(r"^/api/jobs/(\d+)/applied/clear$")
_JOB_INTERVIEW_CLEAR = re.compile(r"^/api/jobs/(\d+)/interview/clear$")
_JOB_INTERVIEW_NO = re.compile(r"^/api/jobs/(\d+)/interview/no$")
_JOB_INTERVIEW = re.compile(r"^/api/jobs/(\d+)/interview$")
_JOB_REQUEUE = re.compile(r"^/api/jobs/(\d+)/requeue$")
_JOB_OPEN = re.compile(r"^/api/jobs/(\d+)/open/(resume|cover|qa|folder)$")
_JOB_FILE = re.compile(r"^/api/jobs/(\d+)/file/(resume|cover|qa)$")
_JOB_CHAT = re.compile(r"^/api/jobs/(\d+)/chat$")
_STATIC = {
    "index.html": "text/html; charset=utf-8",
    "app.css": "text/css; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
    "rail.js": "text/javascript; charset=utf-8",
}
_SECURITY = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
        "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


@dataclass
class HTTPResponse:
    status: int = 200
    body: bytes = b""
    content_type: str = "application/json; charset=utf-8"
    headers: dict[str, str] = field(default_factory=dict)


class RunSupervisor:
    """One background run. The queue lock still stops a second process."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self.running = False
        self.last: dict | None = None
        self.revision = 0
        self.changes: list[dict] = []

    def note_status(self, sheet_row: int, status: str) -> None:
        """Record one row's status change. This does not read the spreadsheet."""
        with self._guard:
            self.revision += 1
            self.changes.append({"revision": self.revision, "sheet_row": int(sheet_row), "status": status})
            if len(self.changes) > 50:
                self.changes = self.changes[-50:]

    def start(self, settings: Settings, limit: int | None) -> dict:
        with self._guard:
            if self.running:
                return {"started": False, "running": True, "message": "A run is already in progress."}
            self.running = True
        thread = threading.Thread(target=self._run, args=(settings, limit), name="applyapp-run", daemon=True)
        thread.start()
        return {"started": True, "running": True}

    def status(self) -> dict:
        with self._guard:
            return {"running": self.running, "last": self.last}

    def activity(self, since: int) -> dict:
        """Run progress for the page. No spreadsheet read."""
        with self._guard:
            changes = [item for item in self.changes if item["revision"] > since]
            return {
                "running": self.running,
                "revision": self.revision,
                "last_run": self.last,
                "changes": changes,
            }

    def _run(self, settings: Settings, limit: int | None) -> None:
        try:
            result = execute_run(settings, limit=limit, on_status=self.note_status)
        except Exception as exc:
            logger.exception("Review run failed")
            result = RunResult(exit_code=1, message=redact_secrets(str(exc))[:500])
        with self._guard:
            self.running = False
            self.last = result.to_public()


class ReviewApp:
    def __init__(self, settings: Settings, *, sample: bool = False, env_path: Path | None = None) -> None:
        self.settings = settings
        self.sample = sample
        self.env_path = env_path if env_path is not None else PROJECT_ROOT / ".env"
        self.supervisor = RunSupervisor()
        self._google_guard = threading.Lock()
        self.google_sign_in = {"running": False, "error": "", "message": ""}


class ReviewServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def hosted_review() -> bool:
    """True when this process is the published review page, not the desktop server."""
    return bool(os.environ.get("CURSOR_APP_ID") or os.environ.get("VERCEL"))


_hosted_app: ReviewApp | None = None


def hosted_review_app() -> ReviewApp:
    """The published page. One sample queue per process, never the user's files."""
    global _hosted_app
    if _hosted_app is None:
        from applyapp.sample import sample_settings

        _hosted_app = ReviewApp(sample_settings(), sample=True)
    return _hosted_app


class _WsgiHeaders:
    """WSGI environ as the header mapping `dispatch` already uses."""

    def __init__(self, environ: dict) -> None:
        values: dict[str, str] = {}
        for key, value in environ.items():
            if not isinstance(key, str) or not key.startswith("HTTP_"):
                continue
            values[key[5:].replace("_", "-").lower()] = str(value)
        if environ.get("CONTENT_TYPE"):
            values["content-type"] = str(environ["CONTENT_TYPE"])
        if environ.get("CONTENT_LENGTH") not in (None, ""):
            values["content-length"] = str(environ["CONTENT_LENGTH"])
        self._values = values

    def get(self, name: str, default=None):
        if name is None:
            return default
        return self._values.get(str(name).lower(), default)


def app(environ, start_response):
    """WSGI callable the publish host loads. Sample jobs only."""
    method = str(environ.get("REQUEST_METHOD") or "GET")
    path = str(environ.get("PATH_INFO") or "/")
    query = str(environ.get("QUERY_STRING") or "")
    target = f"{path}?{query}" if query else path
    try:
        length = int(environ.get("CONTENT_LENGTH") or 0)
    except (TypeError, ValueError):
        length = 0
    if length < 0:
        length = 0
    stream = environ.get("wsgi.input")
    body = stream.read(length) if stream is not None and length else b""
    response = dispatch(hosted_review_app(), method, target, _WsgiHeaders(environ), body)
    try:
        reason = HTTPStatus(response.status).phrase
    except ValueError:
        reason = "Error"
    header_items = [
        ("Content-Type", response.content_type),
        ("Content-Length", str(len(response.body))),
    ]
    header_items.extend(_SECURITY.items())
    header_items.extend(response.headers.items())
    start_response(f"{response.status} {reason}", header_items)
    return [response.body]


def bind_server(app: ReviewApp, port: int = 0) -> ReviewServer:
    return ReviewServer(("127.0.0.1", port), handler_for(app))


def serve(settings: Settings, *, port: int = 8765, open_browser: bool = True, sample: bool = False) -> int:
    """Block until Ctrl+C. Prints the local URL. Returns a process exit code."""
    app = ReviewApp(settings, sample=sample or hosted_review())
    bind = "0.0.0.0" if hosted_review() else "127.0.0.1"
    try:
        httpd = ReviewServer((bind, port), handler_for(app))
    except OSError as exc:
        print(f"Could not listen on {bind}:{port}: {exc}")
        return 1
    host, bound = httpd.server_address[:2]
    url = f"http://{host}:{bound}/"
    queue_label, store_label = source_labels(settings)
    print(queue_label)
    print(store_label)
    if sample:
        print("Sample jobs only. Your queue is not open.")
    print(f"Review page: {url}")
    print("Nothing is submitted from this page. Ctrl+C stops it.")
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            logger.exception("Could not open a browser")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print()
        return 0
    finally:
        httpd.server_close()
    return 0


def dispatch(app: ReviewApp, method: str, target: str, headers, body: bytes) -> HTTPResponse:
    try:
        return _dispatch(app, method, target, headers, body)
    except UnsafeUrlError as exc:
        return _error(400, str(exc))
    except KeyError:
        return _error(404, "That row is not in the queue.")
    except PermissionError:
        return _error(403, "That file is outside the output folder.")
    except LookupError as exc:
        return _error(404, str(exc) or "That file is not on this computer.")
    except ValueError as exc:
        return _error(400, str(exc))
    except RuntimeError as exc:
        logger.warning("Review request failed: %s", redact_secrets(str(exc)))
        return _error(400, str(exc))
    except Exception as exc:
        logger.error("Review request failed: %s", redact_secrets(str(exc)))
        return _error(500, "The review page hit an unexpected error.")


def handler_for(app: ReviewApp):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:
            self._handle("GET")

        def do_POST(self) -> None:
            self._handle("POST")

        def log_message(self, fmt: str, *args) -> None:
            logger.debug("%s - %s", self.address_string(), fmt % args)

        def _handle(self, method: str) -> None:
            try:
                body = _read_body(self.headers, self.rfile) if method == "POST" else b""
            except ValueError as exc:
                self._send(_error(400, str(exc)))
                return
            self._send(dispatch(app, method, self.path, self.headers, body))

        def _send(self, response: HTTPResponse) -> None:
            try:
                self.send_response(response.status)
                self.send_header("Content-Type", response.content_type)
                self.send_header("Content-Length", str(len(response.body)))
                self.send_header("Connection", "close")
                for key, value in _SECURITY.items():
                    self.send_header(key, value)
                for key, value in response.headers.items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(response.body)
            except (BrokenPipeError, ConnectionResetError):
                return

    return Handler


def _dispatch(app: ReviewApp, method: str, target: str, headers, body: bytes) -> HTTPResponse:
    if not _host_ok(headers):
        return _error(403, "The review page is only on this computer.")
    if method == "POST" and not _origin_ok(headers):
        return _error(403, "The review page is only on this computer.")
    path = _request_path(target)
    if method == "GET" and path in {"/", "/index.html"}:
        return _static("index.html")
    if method == "GET" and path in {"/app.css", "/app.js", "/rail.js"}:
        return _static(path[1:])
    if method == "GET" and path == "/api/queue":
        return _json(200, _queue_payload(app))
    if method == "GET" and path == "/api/account":
        return _json(200, _account_payload(app))
    if method == "GET" and path == "/api/activity":
        return _json(200, app.supervisor.activity(_since(target)))
    match = _JOB.fullmatch(path)
    if method == "GET" and match:
        return _json(200, build_job(app.settings, int(match.group(1))))
    match = _JOB_FILE.fullmatch(path)
    if method == "GET" and match:
        return _download(app, int(match.group(1)), match.group(2))
    match = _JOB_CHAT.fullmatch(path)
    if method == "GET" and match:
        return _json(200, _chat_view(app, int(match.group(1))))
    if method == "POST":
        _require_json(headers)
        payload = _object(body)
        if path == "/api/jobs":
            job = append_job(
                app.settings,
                job_url=str(payload.get("job_url") or ""),
                company=str(payload.get("company") or ""),
                role=str(payload.get("role") or ""),
                posting_text=str(payload.get("posting_text") or ""),
            )
            return _json(201, build_job(app.settings, job.sheet_row)["job"])
        if path == "/api/run":
            return _start_run(app, payload)
        if path == "/api/account/google":
            return _json(202, _start_google_sign_in(app))
        if path == "/api/account/key":
            _refuse_sample(app)
            app.settings = apply_api_key(app.settings, app.env_path, str(payload.get("id") or ""), payload.get("api_key"))
            return _json(200, _account_payload(app))
        if path == "/api/account/step":
            _refuse_sample(app)
            app.settings = apply_step(app.settings, app.env_path, str(payload.get("step") or ""), payload)
            return _json(200, _account_payload(app))
        if path == "/api/jobs/bulk":
            return _json(200, _bulk(app, payload))
        match = _JOB_RETRY.fullmatch(path)
        if match:
            retry_job(app.settings, int(match.group(1)))
            return _json(200, build_job(app.settings, int(match.group(1))))
        match = _JOB_UNAPPLIED.fullmatch(path)
        if match:
            unmark_applied(app.settings, int(match.group(1)))
            return _json(200, build_job(app.settings, int(match.group(1))))
        match = _JOB_APPLIED.fullmatch(path)
        if match:
            mark_applied(app.settings, int(match.group(1)))
            return _json(200, build_job(app.settings, int(match.group(1))))
        match = _JOB_INTERVIEW_CLEAR.fullmatch(path)
        if match:
            clear_interview(app.settings, int(match.group(1)))
            return _json(200, build_job(app.settings, int(match.group(1))))
        match = _JOB_INTERVIEW_NO.fullmatch(path)
        if match:
            decline_interview(app.settings, int(match.group(1)))
            return _json(200, build_job(app.settings, int(match.group(1))))
        match = _JOB_INTERVIEW.fullmatch(path)
        if match:
            mark_interview(app.settings, int(match.group(1)))
            return _json(200, build_job(app.settings, int(match.group(1))))
        match = _JOB_REQUEUE.fullmatch(path)
        if match:
            requeue_job(app.settings, int(match.group(1)))
            return _json(200, build_job(app.settings, int(match.group(1))))
        match = _JOB_OPEN.fullmatch(path)
        if match:
            return _json(200, _open(app, int(match.group(1)), match.group(2)))
        match = _JOB_CHAT.fullmatch(path)
        if match:
            _refuse_sample(app)
            return _json(200, send_message(app.settings, int(match.group(1)), str(payload.get("message") or "")))
    return _error(404, "Not found.")


def _account_payload(app: ReviewApp) -> dict:
    if app.sample or hosted_review():
        payload = build_account(app.settings, sample=True)
    else:
        last = (app.supervisor.status().get("last") or {}).get("message") or ""
        payload = build_account(app.settings, collect_notices(app.settings, str(last)))
    with app._google_guard:
        payload["google_sign_in"] = dict(app.google_sign_in)
    return payload


def _chat_view(app: ReviewApp, sheet_row: int) -> dict:
    if app.sample or hosted_review():
        return {
            "configured": False,
            "model": "",
            "detail": "Job chat opens on your own queue.",
            "sample": True,
            "messages": [],
        }
    return chat_status(app.settings, sheet_row)


def _refuse_sample(app: ReviewApp) -> None:
    if app.sample or hosted_review():
        raise RuntimeError("This sample page cannot change sign-ins, models, or job chat. Open your own queue with python -m applyapp ui.")


def _start_google_sign_in(app: ReviewApp) -> dict:
    """Open the existing browser sign-in. The 7:00 run never calls this."""
    _refuse_sample(app)
    from applyapp.queue import needs_google

    if not needs_google(app.settings):
        raise RuntimeError("Google is not used. The queue and the files are on this computer.")
    with app._google_guard:
        if app.google_sign_in["running"]:
            return {"started": False, "running": True, "message": "Google sign-in is already open."}
        app.google_sign_in = {"running": True, "error": "", "message": "Waiting for Google sign-in."}
    thread = threading.Thread(target=_google_sign_in, args=(app,), name="applyapp-google-auth", daemon=True)
    thread.start()
    return {"started": True, "running": True, "message": "Waiting for Google sign-in."}


def _google_sign_in(app: ReviewApp) -> None:
    try:
        credentials(app.settings, interactive=True)
    except Exception as exc:
        logger.exception("Google sign-in failed")
        message = redact_secrets(str(exc))[:500] or "Google sign-in failed."
        with app._google_guard:
            app.google_sign_in = {"running": False, "error": message, "message": ""}
        return
    with app._google_guard:
        app.google_sign_in = {"running": False, "error": "", "message": "Google sign-in saved a new token."}


def _queue_payload(app: ReviewApp) -> dict:
    try:
        payload = build_queue(app.settings)
    except Exception as exc:
        logger.error("Could not read the queue: %s", redact_secrets(str(exc)))
        queue_label, store_label = source_labels(app.settings)
        payload = {
            "queue": app.settings.job_queue.strip().lower() or "google",
            "document_store": app.settings.document_store.strip().lower() or "google",
            "queue_label": queue_label,
            "store_label": store_label,
            "jobs": [],
            "interview_kpis": {"first_interviews": 0, "applied": 0, "conversion": None},
            "error": redact_secrets(str(exc))[:500] or "The queue could not be read.",
        }
    status = app.supervisor.status()
    payload["running"] = status["running"]
    payload["last_run"] = status["last"]
    payload["missing"] = missing_runtime(app.settings)
    payload["sample"] = app.sample
    return payload


def _bulk(app: ReviewApp, payload: dict) -> dict:
    action = str(payload.get("action") or "")
    if action not in {"requeue", "applied", "unmark", "interview", "interview_no", "interview_clear"}:
        raise ValueError("Choose return to queue, mark applied, unmark applied, interview yes, interview no, or TBD.")
    rows = payload.get("sheet_rows")
    if not isinstance(rows, list) or not rows:
        raise ValueError("Choose at least one job.")
    if len(rows) > 100:
        raise ValueError("Choose 100 jobs or fewer.")
    updated = []
    errors = []
    seen: set[int] = set()
    for raw in rows:
        if isinstance(raw, bool) or not isinstance(raw, int):
            errors.append({"sheet_row": None, "error": "That row number is not valid."})
            continue
        if raw in seen:
            continue
        seen.add(raw)
        try:
            if action == "requeue":
                requeue_job(app.settings, raw)
            elif action == "unmark":
                unmark_applied(app.settings, raw)
            elif action == "interview":
                mark_interview(app.settings, raw)
            elif action == "interview_no":
                decline_interview(app.settings, raw)
            elif action == "interview_clear":
                clear_interview(app.settings, raw)
            else:
                mark_applied(app.settings, raw)
        except KeyError:
            errors.append({"sheet_row": raw, "error": "That row is not in the queue."})
        except ValueError as exc:
            errors.append({"sheet_row": raw, "error": str(exc)})
        else:
            updated.append(build_job(app.settings, raw)["job"])
    return {"updated": updated, "errors": errors}


def _start_run(app: ReviewApp, payload: dict) -> HTTPResponse:
    if app.sample or hosted_review():
        return _error(400, "This is a sample queue. Set up ApplyApp, then run python -m applyapp ui for your own jobs.")
    missing = missing_runtime(app.settings)
    if missing:
        response = _error(400, "ApplyApp is not ready to run.")
        body = json.loads(response.body)
        body["missing"] = missing
        response.body = json.dumps(body).encode("utf-8")
        return response
    limit = _limit(payload)
    started = app.supervisor.start(app.settings, limit)
    if not started["started"]:
        return _json(409, started)
    return _json(202, started)


def _open(app: ReviewApp, sheet_row: int, which: str) -> dict:
    target = resolve_target(app.settings, sheet_row, which)
    result: dict[str, object] = {"opened": False, "kind": target.kind}
    if target.kind == "https":
        result["url"] = target.value
    elif target.kind == "file":
        result["download"] = f"/api/jobs/{sheet_row}/file/{which}"
    else:
        result["path"] = target.value
    if sys.platform == "darwin" and target.kind in {"file", "directory"}:
        opened = _open_local(app, target.value)
        if opened:
            result["opened"] = True
        else:
            logger.warning("Could not open the %s file for row %s", which, sheet_row)
    return result


def _open_local(app: ReviewApp, value: str) -> bool:
    """Open a file inside the output folder. Never a URL, and never an option string."""
    root = app.settings.local_output_dir.strip()
    if not root:
        return False
    try:
        path = Path(value).expanduser().resolve()
        root_path = Path(root).expanduser().resolve()
    except OSError:
        return False
    if not path.is_relative_to(root_path):
        return False
    try:
        subprocess.run(["/usr/bin/open", "--", str(path)], check=True)
    except (OSError, subprocess.CalledProcessError):
        return False
    return True


def _download(app: ReviewApp, sheet_row: int, which: str) -> HTTPResponse:
    target = resolve_target(app.settings, sheet_row, which)
    if target.kind == "https":
        location = _google_doc_url(target.value)
        if not location:
            raise ValueError("That link cannot be opened from this page.")
        return HTTPResponse(status=302, body=b"", content_type="text/plain; charset=utf-8", headers={"Location": location})
    if target.kind != "file":
        raise LookupError("That file is not on this computer.")
    path = Path(target.value)
    if path.stat().st_size > _MAX_FILE:
        raise ValueError("That file is too large to download from the review page.")
    filename = _download_name(target.filename)
    return HTTPResponse(
        status=200,
        body=path.read_bytes(),
        content_type=_DOCX,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _google_doc_url(url: str) -> str:
    """A redirect target for Docs and Drive only. Any other address stays off Location."""
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme != "https" or not host or parsed.username or parsed.password:
        return ""
    if any(ord(char) < 32 for char in url):
        return ""
    allowed = host in {"docs.google.com", "drive.google.com"} or host.endswith(".googleusercontent.com")
    if not allowed:
        return ""
    return url


def _download_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "", name or "")
    cleaned = cleaned.strip("._")[:120]
    return cleaned or "document.docx"


def _static(name: str) -> HTTPResponse:
    content_type = _STATIC[name]
    return HTTPResponse(status=200, body=_read_static(name), content_type=content_type)


def _read_static(name: str) -> bytes:
    from importlib.resources import files

    resource = files("applyapp").joinpath("ui", name)
    try:
        if resource.is_file():
            return resource.read_bytes()
    except (FileNotFoundError, OSError):
        pass
    path = Path(__file__).resolve().parent / "ui" / name
    if path.is_file():
        return path.read_bytes()
    raise FileNotFoundError(name)


def _json(status: int, payload: dict) -> HTTPResponse:
    return HTTPResponse(status=status, body=json.dumps(payload).encode("utf-8"))


def _error(status: int, message: str) -> HTTPResponse:
    return _json(status, {"error": redact_secrets(message)[:500]})


def _request_path(target: str) -> str:
    path = unquote(urlparse(target).path)
    if "\\" in path or ".." in path.split("/"):
        raise PermissionError("That file is outside the output folder.")
    if not path.startswith("/"):
        path = "/" + path
    if len(path) > 1:
        path = path.rstrip("/")
    return path


def _host_ok(headers) -> bool:
    if hosted_review():
        return True
    host = str(headers.get("Host") or "")
    hostname = host.split(":")[0].strip("[]").lower()
    return hostname in {"127.0.0.1", "localhost"}


def _origin_ok(headers) -> bool:
    if hosted_review():
        return _same_site(headers)
    origin = headers.get("Origin")
    if not origin:
        return True
    hostname = (urlparse(str(origin)).hostname or "").lower()
    return hostname in {"127.0.0.1", "localhost"}


def _same_site(headers) -> bool:
    """Posted from this page. Do not compare Origin with Host; the host rewrites Host."""
    site = headers.get("Sec-Fetch-Site")
    if site is None:
        origin = headers.get("Origin")
        if origin is None:
            return False
        return str(origin).strip().lower() not in {"", "null"}
    return str(site).strip().lower() in {"same-origin", "none"}


def _require_json(headers) -> None:
    content_type = str(headers.get("Content-Type") or "")
    if content_type.split(";")[0].strip().lower() != "application/json":
        raise ValueError("Send JSON.")


def _object(body: bytes) -> dict:
    if not body:
        return {}
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Send JSON.") from exc
    if not isinstance(payload, dict):
        raise ValueError("Send a JSON object.")
    return payload


def _since(target: str) -> int:
    raw = (parse_qs(urlparse(target).query).get("since") or ["0"])[0]
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return 0
    return value if value > 0 else 0


def _limit(payload: dict) -> int | None:
    if "limit" not in payload or payload["limit"] in (None, ""):
        return None
    limit = payload["limit"]
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise ValueError("Limit must be a whole number.")
    if limit < 1:
        raise ValueError("Limit must be at least 1.")
    if limit > 100:
        raise ValueError("Limit must be 100 or fewer.")
    return limit


def _read_body(headers, stream) -> bytes:
    raw = headers.get("Content-Length")
    if raw in (None, ""):
        return b""
    try:
        length = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("Send JSON.") from exc
    if length < 0 or length > _MAX_BODY:
        raise ValueError("Request is too large.")
    return stream.read(length) if length else b""
