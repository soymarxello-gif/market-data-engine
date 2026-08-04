from __future__ import annotations

import sqlite3

import pandas as pd

from market_data_engine.db import init_db
from market_data_engine.pipeline import compute_and_store_indicators, store_daily_bars, upsert_assets


def test_incremental_indicator_refresh_keeps_full_history(tmp_path) -> None:
    db = tmp_path / "market.db"
    init_db(db)
    asset = pd.DataFrame(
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
    upsert_assets(db, asset)
    rows = []
    for index, bar_date in enumerate(pd.bdate_range("2024-01-02", periods=500)):
        close = 100.0 + index * 0.05
        rows.append(
            {
                "ticker": "TEST",
                "date": bar_date,
                "open": close - 0.2,
                "high": close + 1.0,
                "low": close - 1.0,
                "close": close,
                "adjusted_close": close,
                "volume": 1_000_000,
            }
        )
    store_daily_bars(db, pd.DataFrame(rows), source="fixture")
    assert compute_and_store_indicators(db) == 500

    refreshed = compute_and_store_indicators(db, incremental_days=10)

    assert 1 <= refreshed < 20
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM daily_indicators").fetchone()[0] == 500
