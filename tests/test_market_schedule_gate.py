from datetime import datetime, timezone
from scripts.market_schedule_gate import evaluate_update_window


def publication(date):
    return {"schema_version": 4, "generated_at": date+"T22:00:00+00:00", "latest_bar_date": date,
            "latest_indicator_date": date, "validation_status": "ok", "validation_errors": [],
            "archive_parts": [{"file": "us_market_5y.db.zip.part000", "size_bytes": 10, "sha256": "a"*64}]}


def test_regular_session_runs_one_hour_after_close_in_summer():
    result = evaluate_update_window(datetime(2026, 7, 6, 21, 0, tzinfo=timezone.utc), manifest=publication("2026-07-02"))
    assert result["should_run"] is True
    assert result["reason"] == "closed_session_pending"


def test_regular_session_runs_one_hour_after_close_in_winter():
    assert evaluate_update_window(datetime(2026, 1, 5, 22, 0, tzinfo=timezone.utc), manifest=publication("2026-01-02"))["should_run"] is True


def test_early_close_uses_official_exchange_close():
    result = evaluate_update_window(datetime(2026, 11, 27, 19, 0, tzinfo=timezone.utc), manifest=publication("2026-11-25"))
    assert result["should_run"] is True
    assert result["elapsed_minutes_after_close"] == 60.0


def test_holiday_and_wrong_hour_are_skipped():
    holiday = evaluate_update_window(datetime(2026, 12, 25, 19, 0, tzinfo=timezone.utc), manifest=publication("2026-12-24"))
    too_early = evaluate_update_window(datetime(2026, 7, 6, 20, 0, tzinfo=timezone.utc), manifest=publication("2026-07-02"))
    assert holiday["should_run"] is False
    assert holiday["reason"] == "not_a_market_session"
    assert too_early["should_run"] is False


def test_manual_dispatch_cannot_force_open_or_holiday_run():
    result = evaluate_update_window(datetime(2026, 12, 25, 19, 0, tzinfo=timezone.utc), manifest=publication("2026-12-24"), force=True)
    assert result["should_run"] is False
    assert result["reason"] == "not_a_market_session"


def test_missing_publication_cannot_be_forced():
    result = evaluate_update_window(datetime(2026, 7, 6, 21, 0, tzinfo=timezone.utc), force=True)
    assert result["should_run"] is False
    assert result["reason"] == "publication_state_unknown"
