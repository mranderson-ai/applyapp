from datetime import datetime

from applyapp.daily import claim_daily_run


def test_before_7_does_not_claim(tmp_path):
    stamp = tmp_path / "last-daily.txt"
    assert claim_daily_run(datetime(2026, 12, 4, 6, 59), stamp) is False
    assert not stamp.exists()


def test_7am_claims_once(tmp_path):
    stamp = tmp_path / "logs" / "last-daily.txt"
    morning = datetime(2026, 12, 4, 7, 0)
    assert claim_daily_run(morning, stamp) is True
    assert stamp.read_text(encoding="utf-8").strip() == "2026-12-04"
    assert claim_daily_run(datetime(2026, 12, 4, 11, 20), stamp) is False


def test_a_missed_morning_runs_on_the_later_check(tmp_path):
    stamp = tmp_path / "last-daily.txt"
    assert claim_daily_run(datetime(2026, 12, 4, 11, 20), stamp) is True
    assert claim_daily_run(datetime(2026, 12, 4, 15, 0), stamp) is False


def test_the_next_day_can_run_again(tmp_path):
    stamp = tmp_path / "last-daily.txt"
    assert claim_daily_run(datetime(2026, 12, 4, 7, 5), stamp) is True
    assert claim_daily_run(datetime(2026, 12, 5, 8, 0), stamp) is True
    assert stamp.read_text(encoding="utf-8").strip() == "2026-12-05"
