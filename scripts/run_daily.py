#!/usr/bin/env python3
"""LaunchAgent entry: run today's job once, at 7:00 or when the Mac is next awake.

This file stays light. It does not import the pipeline unless today's run is due.
"""

import os
import sys
from datetime import datetime
from pathlib import Path

from applyapp.daily import claim_daily_run

ROOT = Path(__file__).resolve().parents[1]
STAMP = ROOT / "logs" / "last-daily.txt"


def main() -> int:
    if not claim_daily_run(datetime.now().astimezone(), STAMP):
        return 0
    os.execv(sys.executable, [sys.executable, "-m", "applyapp", "run"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
