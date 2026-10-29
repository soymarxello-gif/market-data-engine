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


def publication_v5(date):
    p=publication(date);p['schema_version']=5
    p['query_exports']=[dict(file=n,schema_version=1,size_bytes=100,rows=1,sha256='b'*64) for n in ('latest_market_snapshot.csv','latest_webull_options_snapshot.csv','latest_webull_futures_snapshot.csv')]
    return p


def test_schema5_closed_session_is_accepted_without_safety_bypass():
    r=evaluate_update_window(datetime(2026,10,29,21,0,tzinfo=timezone.utc),manifest=publication_v5('2026-10-28'))
    assert r['should_run'] is True
    assert r['target_session']=='2026-10-29'


def test_schema5_already_published_is_still_skipped():
    r=evaluate_update_window(datetime(2026,10,29,23,0,tzinfo=timezone.utc),manifest=publication_v5('2026-10-29'))
    assert r['should_run'] is False and r['reason']=='already_published'


def test_schema5_incomplete_or_unsupported_remains_closed():
    for version in (5,6):
        p=publication('2026-10-28');p['schema_version']=version
        r=evaluate_update_window(datetime(2026,10,29,21,0,tzinfo=timezone.utc),manifest=p,force=True)
        assert r['should_run'] is False and r['reason']=='publication_state_unknown'


def test_schema5_invalid_export_hash_is_not_accepted():
    p=publication_v5('2026-10-28');p['query_exports'][0]['sha256']='broken'
    r=evaluate_update_window(datetime(2026,10,29,21,0,tzinfo=timezone.utc),manifest=p)
    assert r['should_run'] is False and r['reason']=='publication_state_unknown'


def test_schema5_boolean_export_version_is_unknown():
    p=publication_v5('2026-10-28');p['query_exports'][0]['schema_version']=True
    r=evaluate_update_window(datetime(2026,10,29,21,0,tzinfo=timezone.utc),manifest=p)
    assert r['should_run'] is False and r['reason']=='publication_state_unknown'
