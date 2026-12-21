import json
import threading

from applyapp.account import apply_api_key, apply_step, build_account, collect_notices
from applyapp.config import Settings
from applyapp.queue import append_job, update_job
from applyapp.web import ReviewApp, _start_google_sign_in, dispatch


def test_model_sign_in_shows_a_workflow_auth_error(tmp_path, monkeypatch):
    _allow_public(monkeypatch)
    settings = _settings(tmp_path)
    job = append_job(settings, job_url="https://jobs.example.com/a", company="Northwind", role="Engineer")
    update_job(settings, job, status="error", error="Error code: 401 - invalid_api_key")
    account = build_account(settings, collect_notices(settings))
    anthropic = _auth(account, "anthropic_api_key")
    assert anthropic["status"] == "error"
    assert anthropic["workflow_errors"] == ["Error code: 401 - invalid_api_key"]
    assert anthropic["can_update"] is True
    assert "test-key" not in json.dumps(account)
    assert [step["label_line"] for step in account["steps"]] == ["anthropic / claude-sonnet-5"] * 5


def test_a_posting_error_is_not_an_auth_failure(tmp_path, monkeypatch):
    _allow_public(monkeypatch)
    settings = _settings(tmp_path)
    job = append_job(settings, job_url="https://jobs.example.com/a")
    update_job(settings, job, status="error", error="The posting page returned no description.")
    account = build_account(settings, collect_notices(settings))
    assert _auth(account, "anthropic_api_key")["status"] == "ok"
    assert _auth(account, "anthropic_api_key")["workflow_errors"] == []


def test_google_refresh_failure_needs_an_update(monkeypatch):
    monkeypatch.setattr(
        "applyapp.google.auth.token_health",
        lambda _settings: ("refresh_failed", "Token refresh failed. (invalid_grant)"),
    )
    settings = _settings_google()
    account = build_account(settings, ["invalid_grant: Token has been expired or revoked."])
    google = _auth(account, "google")
    assert google["status"] == "error"
    assert google["can_update"] is True
    assert "invalid_grant" in google["workflow_errors"][0]
    assert google["update_label"] == "Update Google sign-in"


def test_a_step_key_is_its_own_sign_in():
    settings = _settings_google()
    settings = settings.model_copy(update={"resume_api_key": "resume-secret", "job_queue": "local", "document_store": "local"})
    account = build_account(settings, [])
    resume = _auth(account, "step:resume")
    assert resume["steps"] == ["Resume"]
    assert resume["status"] == "ok"
    assert "resume-secret" not in json.dumps(account)
    assert _auth(account, "anthropic_api_key")["steps"] == [
        "Analyze",
        "Cover letter",
        "Format",
        "Critique",
        "Job chat",
    ]


def test_saving_a_model_writes_env_and_changes_the_step(tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text("# keep\nANTHROPIC_API_KEY=test-key\n", encoding="utf-8")
    settings = _settings(tmp_path)
    updated = apply_step(
        settings,
        env_path,
        "critique",
        {
            "provider": "openai",
            "model": "llama3.1",
            "base_url": "http://127.0.0.1:11434/v1",
            "api_key": "",
        },
    )
    text = env_path.read_text(encoding="utf-8")
    assert text.startswith("# keep\n")
    assert "CRITIQUE_PROVIDER=openai" in text
    assert "CRITIQUE_MODEL=llama3.1" in text
    assert "CRITIQUE_BASE_URL=http://127.0.0.1:11434/v1" in text
    assert (env_path.stat().st_mode & 0o777) == 0o600
    account = build_account(updated, [])
    critique = next(step for step in account["steps"] if step["step"] == "critique")
    assert critique["label_line"] == "openai / llama3.1 @ http://127.0.0.1:11434/v1"
    assert _auth(account, "local")["kind"] == "local"
    assert _auth(account, "local")["can_update"] is False


def test_replacing_a_key_does_not_echo_it(tmp_path):
    env_path = tmp_path / ".env"
    settings = _settings(tmp_path)
    updated = apply_api_key(settings, env_path, "anthropic_api_key", "sk-new-secret-value")
    assert "ANTHROPIC_API_KEY=sk-new-secret-value" in env_path.read_text(encoding="utf-8")
    account = build_account(updated, [])
    assert "sk-new-secret-value" not in json.dumps(account)
    assert updated.anthropic_api_key == "sk-new-secret-value"


def test_account_page_refuses_a_bad_model_and_a_sample_change(tmp_path):
    settings = _settings(tmp_path)
    app = ReviewApp(settings, env_path=tmp_path / ".env")
    response = dispatch(
        app,
        "POST",
        "/api/account/step",
        {"Host": "127.0.0.1", "Content-Type": "application/json"},
        json.dumps({"step": "resume", "provider": "openai", "model": "bad model", "base_url": "", "api_key": ""}).encode(),
    )
    assert response.status == 400
    sample = ReviewApp(settings, sample=True, env_path=tmp_path / ".env")
    refused = dispatch(
        sample,
        "POST",
        "/api/account/key",
        {"Host": "127.0.0.1", "Content-Type": "application/json"},
        json.dumps({"id": "anthropic_api_key", "api_key": "secret"}).encode(),
    )
    assert refused.status == 400
    body = json.loads(dispatch(sample, "GET", "/api/account", {"Host": "127.0.0.1"}, b"").body)
    assert body["updates_enabled"] is False
    assert "secret" not in json.dumps(body)


def test_google_sign_in_from_the_page_uses_the_browser_flow(monkeypatch):
    seen = {}
    done = threading.Event()

    def fake_credentials(settings, interactive=False):
        seen["interactive"] = interactive
        done.set()

    monkeypatch.setattr("applyapp.web.credentials", fake_credentials)
    monkeypatch.setattr("applyapp.google.auth.token_health", lambda _settings: ("needs_auth", "Sign in."))
    app = ReviewApp(_settings_google())
    started = _start_google_sign_in(app)
    assert started["started"] is True
    assert done.wait(2)
    assert seen["interactive"] is True


def _auth(account: dict, auth_id: str) -> dict:
    return next(item for item in account["auths"] if item["id"] == auth_id)


def _settings(tmp_path) -> Settings:
    return Settings(
        job_queue="local",
        document_store="local",
        local_jobs_path=str(tmp_path / "jobs.xlsx"),
        local_seed_dir=str(tmp_path),
        local_output_dir=str(tmp_path),
        anthropic_api_key="test-key",
        anthropic_model="claude-sonnet-5",
    )


def _settings_google() -> Settings:
    return Settings(
        job_queue="google",
        document_store="local",
        google_sheet_id="sheet-id",
        local_seed_dir="/tmp",
        local_output_dir="/tmp",
        anthropic_api_key="test-key",
        anthropic_model="claude-sonnet-5",
    )


def _allow_public(monkeypatch) -> None:
    monkeypatch.setattr("applyapp.queue.validate_public_url", lambda url: url.strip())
