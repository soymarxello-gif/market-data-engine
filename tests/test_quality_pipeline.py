from __future__ import annotations

import sqlite3

from datetime import datetime, timezone

import pandas as pd
import pytest

from market_data_engine.db import init_db
from market_data_engine.pipeline import (
    _contains_unrecorded_split,
    store_daily_bars,
    target_session_date,
    upsert_assets,
)
from market_data_engine.quality import DataQualityError


def _asset() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "ticker": "TEST",
                "name": "Test Corp",
                "asset_type": "stock",
                "exchange": "NASDAQ",
                "sector": "Technology",
                "industry": "Software",
                "market_cap": 5_000_000_000,
                "country": "US",
                "currency": "USD",
                "is_active": True,
            }
        ]
    )


def test_invalid_bar_batch_is_quarantined(tmp_path) -> None:
    db = tmp_path / "market.db"
    init_db(db)
    upsert_assets(db, _asset())
    invalid = pd.DataFrame(
        [
            {
                "ticker": "TEST",
                "date": "2026-08-03",
                "open": 100.0,
                "high": 99.0,
                "low": 98.0,
                "close": 101.0,
                "adjusted_close": 101.0,
                "volume": 1_000_000,
            }
        ]
    )

    with pytest.raises(DataQualityError):
        store_daily_bars(db, invalid, source="fixture")

    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM daily_bars").fetchone()[0] == 0
        assert conn.execute("SELECT status FROM etl_runs").fetchone()[0] == "rejected_quality"
        assert conn.execute("SELECT COUNT(*) FROM quality_events").fetchone()[0] >= 1


def test_duplicate_bar_batch_is_rejected(tmp_path) -> None:
    db = tmp_path / "market.db"
    init_db(db)
    upsert_assets(db, _asset())
    row = {
        "ticker": "TEST",
        "date": "2026-08-03",
        "open": 100.0,
        "high": 102.0,
        "low": 99.0,
        "close": 101.0,
        "adjusted_close": 101.0,
        "volume": 1_000_000,
    }

    with pytest.raises(DataQualityError, match="duplicate_bar"):
        store_daily_bars(db, pd.DataFrame([row, row]), source="fixture")


def test_minor_vendor_rounding_difference_is_accepted(tmp_path) -> None:
    db = tmp_path / "market.db"
    init_db(db)
    upsert_assets(db, _asset())
    row = {
        "ticker": "TEST",
        "date": "2026-08-03",
        "open": 141.01,
        "high": 148.70,
        "low": 141.03,
        "close": 145.81,
        "adjusted_close": 145.81,
        "volume": 1_000_000,
    }

    assert store_daily_bars(db, pd.DataFrame([row]), source="fixture") == 1
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM daily_bars").fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM quality_events WHERE code='ohlc_rounding_tolerance'"
        ).fetchone()[0] == 1


def test_split_full_refresh_is_requested_only_once(tmp_path) -> None:
    db = tmp_path / "market.db"
    init_db(db)
    upsert_assets(db, _asset())
    bars = pd.DataFrame(
        [
            {
                "ticker": "TEST",
                "date": "2026-08-03",
                "open": 100.0,
                "high": 102.0,
                "low": 99.0,
                "close": 101.0,
                "adjusted_close": 101.0,
                "volume": 1_000_000,
            }
        ]
    )
    bars.attrs["corporate_actions"] = [
        {
            "ticker": "TEST",
            "action_date": "2026-08-03",
            "action_type": "split",
            "value": 2.0,
            "numerator": 2.0,
            "denominator": 1.0,
            "source": "yahoo",
        }
    ]

    assert _contains_unrecorded_split(db, "TEST", bars) is True
    store_daily_bars(db, bars, source="yahoo")
    assert _contains_unrecorded_split(db, "TEST", bars) is False


def test_target_session_date_uses_last_completed_xnys_session():
    from market_data_engine.pipeline import target_session_date

    # 00:30 UTC del 31/12 = 19:30 ET del 30/12 -> sesión 2026-12-30
    assert target_session_date(datetime(2026, 12, 31, 0, 30, tzinfo=timezone.utc)) == "2026-12-30"
    # 16:10 ET del 31/12 (antes de close+20) -> 2026-12-30
    assert target_session_date(datetime(2026, 12, 31, 21, 10, tzinfo=timezone.utc)) == "2026-12-30"
    # 16:30 ET del 31/12 -> 2026-12-31
    assert target_session_date(datetime(2026, 12, 31, 21, 30, tzinfo=timezone.utc)) == "2026-12-31"
