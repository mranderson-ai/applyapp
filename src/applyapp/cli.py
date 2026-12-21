"""CLI for the unattended worker: `run`, `ui`, `auth`, `doctor`.

`run` is what LaunchAgent calls at 7am. It takes a file lock, loads pending
(and stuck `processing`) rows from the Sheet or jobs.xlsx, optionally `--limit`s
them, and invokes the graph per row. Failures write a real exception into the
Error column.

`doctor` is the preflight: per-step models, queue, document store, OAuth when
Google is in use, and whether the 7am LaunchAgent plist exists. A missing
scheduler is a warning, not a hard fail, so first-time setup can still pass.
"""

import argparse
import logging
import sys
from pathlib import Path

from applyapp.config import PROJECT_ROOT, Settings, get_settings
from applyapp.documents import storage_checks
from applyapp.queue import needs_google, queue_checks
from applyapp.errors import redact_secrets
from applyapp.google.auth import credentials, token_health
from applyapp.llm import CHAT_STEP, ModelConfigError, resolve_model
from applyapp.runner import execute_run, model_checks
from applyapp.sample import sample_settings
from applyapp.setup_home import ensure_configured, init_home, needs_interview
from applyapp.web import hosted_review, serve

logger = logging.getLogger("applyapp")


class _RedactingFormatter(logging.Formatter):
    """Logs can include provider exceptions. Strip keys before they hit daily.log."""

    def format(self, record: logging.LogRecord) -> str:
        return redact_secrets(super().format(record))
LAUNCH_AGENT = Path.home() / "Library/LaunchAgents/com.applyapp.daily.plist"


def main(argv: list[str] | None = None) -> int:
    """Entry point for `applyapp` and `python -m applyapp`. Returns a process exit code."""
    parser = argparse.ArgumentParser(prog="applyapp", description="ApplyApp daily application agent")
    sub = parser.add_subparsers(dest="command", required=True)
    ui = sub.add_parser("ui", help="Open the local review page")
    ui.add_argument("--port", type=int, default=8765)
    ui.add_argument(
        "--no-browser",
        action="store_true",
        help="Serve the page without opening a browser",
    )
    ui.add_argument(
        "--demo",
        action="store_true",
        help="Open a sample queue instead of the Sheet or jobs.xlsx",
    )
    run = sub.add_parser("run", help="Process new queue rows (Sheet or local xlsx)")
    run.add_argument(
        "--limit",
        type=int,
        metavar="N",
        default=None,
        help="Process only the first N pending rows (sheet order). Default: all.",
    )
    sub.add_parser("auth", help="Sign in to Google, when the queue or documents use it")
    init = sub.add_parser("init", help="Create a local home with seeds, agent project docs, and an empty queue")
    init.add_argument(
        "--home",
        type=Path,
        default=Path.home() / "ApplyApp",
        help="Folder for seeds, Agent Project Docs (including Job Roles), and output. Default: ~/ApplyApp",
    )
    init.add_argument(
        "--env-file",
        type=Path,
        default=None,
        help="Env file to write when it does not already exist. Default: the project .env",
    )
    sub.add_parser("doctor", help="Check models, queue, document store, and credentials")
    args = parser.parse_args(argv)

    handler = logging.StreamHandler()
    handler.setFormatter(_RedactingFormatter("%(asctime)s %(levelname)s %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    if args.command == "init":
        for line in init_home(args.home, env_file=args.env_file):
            print(line)
        return 0
    if args.command == "ui":
        if args.port < 1 or args.port > 65535:
            parser.error("--port must be between 1 and 65535")
        return _open_ui(args)
    if args.command in {"run", "doctor"} and not ensure_configured():
        return 1
    settings = get_settings()

    if args.command == "auth":
        credentials(settings, interactive=True)
        print(f"Google token saved to {settings.google_token_path}")
        return 0
    if args.command == "doctor":
        return _doctor(settings)
    if args.command == "run":
        if args.limit is not None and args.limit < 1:
            parser.error("--limit must be at least 1")
        return execute_run(settings, limit=args.limit).exit_code
    return 1


def _open_ui(args: argparse.Namespace) -> int:
    """Serve the review page. An unfinished setup opens sample jobs instead of exiting."""
    if hosted_review():
        print("Hosted review uses sample jobs. Your Sheet and jobs.xlsx are not used.")
        return serve(sample_settings(), port=args.port, open_browser=False, sample=True)
    sample = bool(args.demo) or needs_interview(PROJECT_ROOT / ".env")
    if sample:
        if args.demo:
            print("Opening a sample queue. Your Sheet and jobs.xlsx are not used.")
        else:
            print("ApplyApp is not set up, so this opens a sample queue. Your files are not used.")
            print("Run `python -m applyapp init` once. After that, `python -m applyapp ui` opens your own queue.")
        settings = sample_settings()
    else:
        settings = get_settings()
    return serve(settings, port=args.port, open_browser=not args.no_browser, sample=sample)


def _doctor(settings: Settings) -> int:
    """Print ok/missing/warn lines. Exit 1 only when required runtime pieces are absent."""
    checks: list[tuple[str, bool, str]] = [
        *queue_checks(settings),
        *storage_checks(settings),
        (f".env ({PROJECT_ROOT / '.env'})", (PROJECT_ROOT / ".env").exists(), ""),
    ]
    token_code, token_detail = "ok", ""
    if needs_google(settings):
        checks.append(
            (
                f"OAuth client ({settings.google_credentials_path})",
                Path(settings.google_credentials_path).exists(),
                "",
            )
        )
        token_code, token_detail = token_health(settings)
        checks.append(("Google OAuth token", token_code == "ok", token_detail))
    else:
        checks.append(("Google OAuth", True, "not used; queue and documents are local"))
    for step, spec, error in model_checks(settings):
        if error:
            checks.append((f"model {step}", False, error))
        elif not spec.api_key:
            checks.append((f"model {step}", False, "API key missing"))
        else:
            checks.append((f"model {step}", True, spec.label()))
    try:
        chat_spec = resolve_model(settings, CHAT_STEP)
    except ModelConfigError as exc:
        checks.append(("model chat", False, str(exc)))
    else:
        if not chat_spec.api_key:
            checks.append(("model chat", False, "API key missing"))
        else:
            checks.append(("model chat", True, chat_spec.label()))

    ok = True
    for name, passed, detail in checks:
        mark = "ok" if passed else "missing"
        if not passed:
            ok = False
        line = f"{mark:7} {name}"
        if detail:
            line += f" — {detail}"
        print(line)

    if LAUNCH_AGENT.exists():
        print(f"ok      LaunchAgent (7am) — {LAUNCH_AGENT}")
    else:
        print("warn    LaunchAgent (7am) — not installed; run ./scripts/install_scheduler.sh")
        print("hint:    ./scripts/install_scheduler.sh  # 7:00 local time, logs/daily.log")
    if token_code == "refresh_failed":
        print(
            "hint:    publish the OAuth client (or keep Testing and re-auth every 7 days). "
            "Audience → test users must include the Google account you sign in with."
        )
    if Path(settings.google_credentials_path).exists() and token_code == "missing":
        print("hint:    run `python -m applyapp auth` after installing credentials.json")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
