"""The publish host loads a top-level WSGI app named app."""

import ast
import io
import json
import tomllib
from pathlib import Path

from applyapp import web

ROOT = Path(__file__).resolve().parents[1]


def test_publish_entrypoint_is_a_top_level_app():
    source = (ROOT / "app.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    defined = [node.name for node in tree.body if isinstance(node, ast.FunctionDef)]
    assert "app" in defined
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert project["tool"]["vercel"]["entrypoint"] == "app:app"


def test_published_page_serves_sample_jobs(monkeypatch):
    monkeypatch.setenv("VERCEL", "1")
    web._hosted_app = None
    status, body = _call("/")
    assert status.startswith("200")
    assert b"Review" in body
    queue_status, queue_body = _call("/api/queue")
    assert queue_status.startswith("200")
    payload = json.loads(queue_body)
    assert payload["sample"] is True
    assert payload["jobs"]


def test_published_page_does_not_run_the_sample_queue(monkeypatch):
    monkeypatch.setenv("VERCEL", "1")
    web._hosted_app = None
    status, body = _call(
        "/api/run",
        method="POST",
        body=b"{}",
        content_type="application/json",
        origin="https://review.example",
        fetch_site="same-origin",
    )
    assert status.startswith("400")
    assert b"sample" in body.lower()


def test_wsgi_app_stays_on_this_computer_without_the_host_flag(monkeypatch):
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.delenv("CURSOR_APP_ID", raising=False)
    web._hosted_app = None
    status, body = _call("/", host="review.example")
    assert status.startswith("403")
    assert b"only on this computer" in body


def test_root_app_module_delegates_to_the_review_page(monkeypatch):
    monkeypatch.setenv("VERCEL", "1")
    web._hosted_app = None
    from app import app as root_app

    status, body = _call("/", entry=root_app)
    assert status.startswith("200")
    assert b"ApplyApp" in body


def _call(path, method="GET", host="review.example", body=b"", content_type="", origin="", fetch_site="", entry=None):
    environ = {
        "REQUEST_METHOD": method,
        "PATH_INFO": path,
        "QUERY_STRING": "",
        "SERVER_NAME": host,
        "SERVER_PORT": "443",
        "CONTENT_LENGTH": str(len(body)),
        "wsgi.input": io.BytesIO(body),
        "wsgi.url_scheme": "https",
        "HTTP_HOST": host,
    }
    if content_type:
        environ["CONTENT_TYPE"] = content_type
    if origin:
        environ["HTTP_ORIGIN"] = origin
    if fetch_site:
        environ["HTTP_SEC_FETCH_SITE"] = fetch_site
    captured = {}

    def start_response(status, headers):
        captured["status"] = status
        captured["headers"] = headers

    chunks = (entry or web.app)(environ, start_response)
    return captured["status"], b"".join(chunks)
