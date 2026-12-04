"""Decide whether the 7:00 job should start now.

LaunchAgent calls this when the Mac is awake. The calendar alarm is 7:00.
If the Mac was asleep or logged out then, a later check the same day still
starts the run once. A manual `applyapp run` does not go through this gate.
"""

from datetime import datetime
from pathlib import Path

DAILY_HOUR = 7


def claim_daily_run(now: datetime, stamp: Path, hour: int = DAILY_HOUR) -> bool:
    """Return True once per local day, at `hour` or the first check after it.

    `now` is the machine's local time. The stamp records the date we claimed
    so a wake-up check and the 7:00 alarm cannot both start a run.
    """
    if (now.hour, now.minute) < (hour, 0):
        return False
    day = now.date().isoformat()
    if stamp.exists() and stamp.read_text(encoding="utf-8").strip() == day:
        return False
    stamp.parent.mkdir(parents=True, exist_ok=True)
    stamp.write_text(day + "\n", encoding="utf-8")
    return True
