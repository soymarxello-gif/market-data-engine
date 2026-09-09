from __future__ import annotations

from datetime import datetime, timezone

from scripts.market_schedule_gate import evaluate_update_window


def test_regular_session_runs_one_hour_after_close_in_summer() -> None:
    result = evaluate_update_window(datetime(2026, 7, 6, 21, 0, tzinfo=timezone.utc))
    assert result["should_run"] is True
    assert result["reason"] == "one_hour_after_close"


def test_regular_session_runs_one_hour_after_close_in_winter() -> None:
    result = evaluate_update_window(datetime(2026, 1, 5, 22, 0, tzinfo=timezone.utc))
    assert result["should_run"] is True


def test_early_close_uses_official_exchange_close() -> None:
    result = evaluate_update_window(datetime(2026, 11, 27, 19, 0, tzinfo=timezone.utc))
    assert result["should_run"] is True
    assert result["elapsed_minutes_after_close"] == 60.0


def test_holiday_and_wrong_hour_are_skipped() -> None:
    holiday = evaluate_update_window(datetime(2026, 12, 25, 19, 0, tzinfo=timezone.utc))
    too_early = evaluate_update_window(datetime(2026, 7, 6, 20, 0, tzinfo=timezone.utc))
    assert holiday["should_run"] is False
    assert holiday["reason"] == "not_a_market_session"
    assert too_early["should_run"] is False


def test_manual_dispatch_can_force_a_run() -> None:
    result = evaluate_update_window(datetime(2026, 12, 25, 19, 0, tzinfo=timezone.utc), force=True)
    assert result["should_run"] is True
    assert result["reason"] == "manual_dispatch"
