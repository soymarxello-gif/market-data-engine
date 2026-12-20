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
    assert too_early["reason"] == "before_minimum_delay"


def test_manual_force_allows_before_minimum_delay():
    result = evaluate_update_window(datetime(2026, 7, 6, 20, 0, tzinfo=timezone.utc), manifest=publication("2026-07-02"), force=True)
    assert result["should_run"] is True
    assert result["reason"] == "forced_manual_dispatch"


def test_manual_force_allows_late_recovery():
    result = evaluate_update_window(datetime(2026, 7, 7, 2, 0, tzinfo=timezone.utc), manifest=publication("2026-07-02"), force=True)
    assert result["should_run"] is True
    assert result["reason"] == "forced_manual_dispatch"


def test_without_force_rejects_outside_window():
    too_early = evaluate_update_window(datetime(2026, 7, 6, 20, 0, tzinfo=timezone.utc), manifest=publication("2026-07-02"))
    too_late = evaluate_update_window(datetime(2026, 7, 7, 2, 0, tzinfo=timezone.utc), manifest=publication("2026-07-02"))
    assert too_early["should_run"] is False
    assert too_early["reason"] == "before_minimum_delay"
    assert too_late["should_run"] is False
    assert too_late["reason"] == "late_recovery_bound_exceeded"


def test_force_allows_weekend_dispatch_targeting_previous_session():
    result = evaluate_update_window(datetime(2026, 12, 20, 22, 12, tzinfo=timezone.utc), manifest=publication("2026-12-18"), force=True)
    assert result["should_run"] is True
    assert result["reason"] == "forced_manual_dispatch"
    assert result["target_session"] == "2026-12-18"


def test_force_allows_holiday_dispatch_targeting_previous_session():
    result = evaluate_update_window(datetime(2026, 11, 26, 19, 0, tzinfo=timezone.utc), manifest=publication("2026-11-25"), force=True)
    assert result["should_run"] is True
    assert result["reason"] == "forced_manual_dispatch"
    assert result["target_session"] == "2026-11-25"


def test_force_still_requires_publication_state():
    result = evaluate_update_window(datetime(2026, 7, 6, 21, 0, tzinfo=timezone.utc), force=True)
    assert result["should_run"] is False
    assert result["reason"] == "publication_state_unknown"


def test_force_allows_rerun_when_already_published():
    result = evaluate_update_window(datetime(2026, 7, 6, 22, 0, tzinfo=timezone.utc), manifest=publication("2026-07-06"), force=True)
    assert result["should_run"] is True
    assert result["reason"] == "forced_manual_dispatch"


def test_without_force_blocks_if_already_published():
    result = evaluate_update_window(datetime(2026, 7, 6, 22, 0, tzinfo=timezone.utc), manifest=publication("2026-07-06"))
    assert result["should_run"] is False
    assert result["reason"] == "already_published"
