"""Account snapshot for the review page: sign-ins and the model on each step.

The page never receives an API key or a Google token. Workflow errors that are
about a sign-in are attached to that sign-in. Model changes are written into
`.env` so the next run, including the 7:00 job, uses them.
"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlparse

from applyapp.config import Settings, write_private_text
from applyapp.errors import redact_secrets
from applyapp.llm import CHAT_STEP, STEPS, ModelConfigError, resolve_model
from applyapp.queue import fetch_all_jobs, needs_google

STEP_LABELS = {
    "analyze": "Analyze",
    "resume": "Resume",
    "cover": "Cover letter",
    "format": "Format",
    "critique": "Critique",
    "chat": "Job chat",
}
_AUTH_NAMES = {
    "anthropic_api_key": "Anthropic",
    "openai_api_key": "OpenAI-compatible API",
    "llm_api_key": "Shared model key",
}
_GOOGLE_AUTH = re.compile(
    r"invalid_grant|refresh token|token refresh|credentials\.json|google token|RefreshError|invalid_client",
    re.IGNORECASE,
)
_LLM_AUTH = re.compile(
    r"invalid[_ ]api[_ ]key|authentication_error|incorrect api key|api key missing|"
    r"error code: 401|permission_error|\bunauthorized\b",
    re.IGNORECASE,
)
_MODEL = re.compile(r"^[A-Za-z0-9._:/+-]{1,200}$")
_ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,40}$")


def build_account(settings: Settings, notices: list[str] | None = None, *, sample: bool = False) -> dict:
    """Public account view. `sample` is the demo page and cannot change anything."""
    if sample:
        return _sample_account()
    notes = [redact_secrets(item).strip() for item in (notices or []) if str(item).strip()]
    steps = [_step_view(settings, step) for step in STEPS]
    chat = _step_view(settings, CHAT_STEP)
    auths = _auth_views(settings, [*steps, chat], notes)
    return {
        "sample": False,
        "updates_enabled": True,
        "auths": auths,
        "steps": steps,
        "chat": chat,
        "attention": sum(1 for item in auths if item["status"] in {"error", "needs_update"}),
    }


def collect_notices(settings: Settings, last_message: str = "") -> list[str]:
    """Queue errors and the last run line. A queue that cannot be read is itself a notice."""
    notices: list[str] = []
    if last_message.strip():
        notices.append(last_message.strip())
    try:
        for job in fetch_all_jobs(settings):
            text = (job.error or "").strip()
            if text:
                notices.append(text)
    except Exception as exc:
        notices.append(redact_secrets(str(exc))[:500] or "The queue could not be read.")
    return notices


def apply_step(settings: Settings, env_path: Path, step: str, fields: dict) -> Settings:
    """Save one step's provider, model, and optional base URL and key."""
    if step not in (*STEPS, CHAT_STEP):
        raise ValueError("Unknown workflow step.")
    provider = str(fields.get("provider") or "").strip().lower()
    model = str(fields.get("model") or "").strip()
    base_url = str(fields.get("base_url") or "").strip()
    api_key = fields.get("api_key")
    if provider not in {"anthropic", "openai"}:
        raise ValueError("Provider must be anthropic or openai.")
    if not _MODEL.fullmatch(model):
        raise ValueError("Model name must be letters, numbers, and . _ : / + -.")
    if base_url:
        _check_base_url(base_url)
    updates = {
        f"{step.upper()}_PROVIDER": provider,
        f"{step.upper()}_MODEL": model,
        f"{step.upper()}_BASE_URL": base_url,
    }
    changes = {
        f"{step}_provider": provider,
        f"{step}_model": model,
        f"{step}_base_url": base_url,
    }
    if api_key not in (None, ""):
        secret = _secret(api_key)
        updates[f"{step.upper()}_API_KEY"] = secret
        changes[f"{step}_api_key"] = secret
    _write_env(env_path, updates)
    return _replace(settings, **changes)


def apply_api_key(settings: Settings, env_path: Path, auth_id: str, api_key: object) -> Settings:
    """Replace the key for one sign-in. A blank value is refused."""
    env_name = _auth_env_name(auth_id)
    if not env_name:
        raise ValueError("That sign-in has no key to replace.")
    secret = _secret(api_key)
    _write_env(env_path, {env_name: secret})
    field = env_name.lower()
    return _replace(settings, **{field: secret})


def _step_view(settings: Settings, step: str) -> dict:
    slot, env_name, local = _key_slot(settings, step)
    try:
        spec = resolve_model(settings, step)
    except ModelConfigError as exc:
        return {
            "step": step,
            "label": STEP_LABELS[step],
            "provider": "",
            "model": "",
            "base_url": "",
            "label_line": "Not configured",
            "status": "needs_update",
            "detail": str(exc),
            "auth_id": slot,
            "key_env": env_name,
            "local": local,
        }
    where = f" @ {spec.base_url}" if spec.base_url else ""
    return {
        "step": step,
        "label": STEP_LABELS[step],
        "provider": spec.provider,
        "model": spec.model,
        "base_url": spec.base_url,
        "label_line": f"{spec.provider} / {spec.model}{where}",
        "status": "ok",
        "detail": "",
        "auth_id": slot,
        "key_env": env_name,
        "local": local or (spec.api_key == "ollama"),
    }


def _auth_views(settings: Settings, steps: list[dict], notices: list[str]) -> list[dict]:
    auths: list[dict] = []
    google = _google_auth(settings, notices)
    if google:
        auths.append(google)
    grouped: dict[str, list[dict]] = {}
    for step in steps:
        grouped.setdefault(step["auth_id"], []).append(step)
    for auth_id, group in grouped.items():
        auths.append(_model_auth(auth_id, group, notices))
    return auths


def _google_auth(settings: Settings, notices: list[str]) -> dict | None:
    errors = [item for item in notices if _GOOGLE_AUTH.search(item)]
    if not needs_google(settings) and not errors:
        return None
    if needs_google(settings):
        from applyapp.google.auth import token_health

        code, detail = token_health(settings)
    else:
        code, detail = "unused", "Google is not used for the queue or the files."
    status = _google_status(code, errors)
    return {
        "id": "google",
        "name": "Google",
        "kind": "google",
        "status": status,
        "detail": redact_secrets(detail),
        "steps": [],
        "workflow_errors": errors[:5],
        "can_update": needs_google(settings),
        "update_label": "Update Google sign-in",
        "key_env": "",
    }


def _model_auth(auth_id: str, steps: list[dict], notices: list[str]) -> dict:
    local = all(step["local"] for step in steps)
    names = [step["label"] for step in steps]
    step_ids = [step["step"] for step in steps]
    errors = [] if local else [item for item in notices if _llm_error_for(item, step_ids, auth_id)]
    missing = [step["detail"] for step in steps if step["status"] != "ok" and step["detail"]]
    if errors:
        status = "error"
    elif missing or (not local and not any(step["status"] == "ok" for step in steps)):
        status = "needs_update"
    else:
        status = "ok"
    if local:
        detail = "No API key. These steps call a server on this computer."
        name = "Local model server"
    elif missing and not errors:
        detail = missing[0]
        name = _auth_name(auth_id)
    else:
        detail = "Key is set."
        name = _auth_name(auth_id)
    return {
        "id": auth_id,
        "name": name,
        "kind": "local" if local else "api_key",
        "status": status,
        "detail": detail,
        "steps": names,
        "workflow_errors": errors[:5],
        "can_update": not local,
        "update_label": "Replace key",
        "key_env": "" if local else steps[0]["key_env"],
    }


def _llm_error_for(message: str, step_ids: list[str], auth_id: str) -> bool:
    if not _LLM_AUTH.search(message):
        return False
    named = _mentioned_steps(message)
    if named:
        return any(step in named for step in step_ids)
    if "anthropic" in message.lower() and not auth_id.startswith("anthropic"):
        return False
    if re.search(r"\bopenai\b", message, re.I) and auth_id.startswith("anthropic"):
        return False
    return True


def _mentioned_steps(message: str) -> list[str]:
    return [step for step in STEPS if re.search(rf"\b{step}\b", message, re.I)]


def _google_status(code: str, errors: list[str]) -> str:
    if errors:
        return "error"
    if code == "ok":
        return "ok"
    if code == "unused":
        return "unused"
    return "needs_update"


def _key_slot(settings: Settings, step: str) -> tuple[str, str, bool]:
    """Which sign-in a step uses: id, env var, and whether it is a local server with no key."""
    step_key = str(getattr(settings, f"{step}_api_key") or "").strip()
    if step_key:
        return f"step:{step}", f"{step.upper()}_API_KEY", False
    if settings.llm_api_key.strip():
        return "llm_api_key", "LLM_API_KEY", False
    provider, base_url = _provider_and_base(settings, step)
    own_openai = settings.openai_api_key.strip()
    if provider == "openai" and _local_host(base_url) and not own_openai:
        return "local", "", True
    if provider == "anthropic":
        return "anthropic_api_key", "ANTHROPIC_API_KEY", False
    return "openai_api_key", "OPENAI_API_KEY", False


def _provider_and_base(settings: Settings, step: str) -> tuple[str, str]:
    raw_model = str(getattr(settings, f"{step}_model") or "").strip()
    provider_field = str(getattr(settings, f"{step}_provider") or "").strip().lower()
    prefix = ""
    if ":" in raw_model:
        head, _rest = raw_model.split(":", 1)
        if head.lower() in {"anthropic", "openai"}:
            prefix = head.lower()
    provider = provider_field or prefix or settings.llm_provider.strip().lower() or "anthropic"
    base_url = str(getattr(settings, f"{step}_base_url") or "").strip() or settings.llm_base_url.strip()
    return provider, base_url


def _auth_name(auth_id: str) -> str:
    if auth_id.startswith("step:"):
        step = auth_id.split(":", 1)[1]
        return f"{STEP_LABELS.get(step, step)} key"
    return _AUTH_NAMES.get(auth_id, "Model key")


def _auth_env_name(auth_id: str) -> str:
    if auth_id in _AUTH_NAMES:
        return auth_id.upper()
    if auth_id.startswith("step:") and auth_id.split(":", 1)[1] in (*STEPS, CHAT_STEP):
        return f"{auth_id.split(':', 1)[1].upper()}_API_KEY"
    return ""


def _local_host(base_url: str) -> bool:
    host = (urlparse(base_url).hostname or "").lower()
    return host in {"localhost", "127.0.0.1", "::1"}


def _check_base_url(base_url: str) -> None:
    if len(base_url) > 300 or any(ord(char) < 32 for char in base_url):
        raise ValueError("Base URL is not a usable address.")
    parsed = urlparse(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Base URL must be an http or https address with no password in it.")


def _secret(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Paste the key as text.")
    text = value.strip()
    if not text or any(ord(char) < 32 for char in text) or len(text) > 500:
        raise ValueError("That key is empty or not a single line.")
    return text


def _write_env(path: Path, updates: dict[str, str]) -> None:
    for key in updates:
        if not _ENV_NAME.fullmatch(key):
            raise ValueError("That setting cannot be saved.")
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    remaining = dict(updates)
    rewritten: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            rewritten.append(line)
            continue
        name = line.split("=", 1)[0].strip()
        if name in remaining:
            rewritten.append(f"{name}={remaining.pop(name)}")
        else:
            rewritten.append(line)
    for name, value in remaining.items():
        rewritten.append(f"{name}={value}")
    write_private_text(path, "\n".join(rewritten) + "\n")


def _replace(settings: Settings, **changes) -> Settings:
    data = settings.model_dump()
    data.update(changes)
    return Settings(**data)


def _sample_account() -> dict:
    steps = [
        {
            "step": step,
            "label": STEP_LABELS[step],
            "provider": "anthropic",
            "model": "claude-sonnet-5",
            "base_url": "",
            "label_line": "anthropic / claude-sonnet-5",
            "status": "ok",
            "detail": "",
            "auth_id": "anthropic_api_key",
            "key_env": "ANTHROPIC_API_KEY",
            "local": False,
        }
        for step in STEPS
    ]
    chat = {
        "step": CHAT_STEP,
        "label": STEP_LABELS[CHAT_STEP],
        "provider": "anthropic",
        "model": "claude-sonnet-5",
        "base_url": "",
        "label_line": "anthropic / claude-sonnet-5",
        "status": "ok",
        "detail": "",
        "auth_id": "anthropic_api_key",
        "key_env": "ANTHROPIC_API_KEY",
        "local": False,
    }
    return {
        "sample": True,
        "updates_enabled": False,
        "attention": 0,
        "auths": [
            {
                "id": "anthropic_api_key",
                "name": "Anthropic",
                "kind": "api_key",
                "status": "ok",
                "detail": "Sample page. Sign-ins and model changes stay off until you open your own queue.",
                "steps": [STEP_LABELS[step] for step in (*STEPS, CHAT_STEP)],
                "workflow_errors": [],
                "can_update": False,
                "update_label": "Replace key",
                "key_env": "ANTHROPIC_API_KEY",
            }
        ],
        "steps": steps,
        "chat": chat,
    }
