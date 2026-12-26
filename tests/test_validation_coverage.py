from __future__ import annotations

import sqlite3

import pandas as pd

from market_data_engine.db import init_db
from market_data_engine.pipeline import store_daily_bars, upsert_assets
from scripts.validate_market_db import validate


def _assets(tickers: list[str]) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "ticker": ticker,
                "name": f"{ticker} Corp",
                "asset_type": "stock",
                "exchange": "NASDAQ",
                "sector": "Technology",
                "industry": "Software",
                "market_cap": 5_000_000_000,
                "country": "US",
                "currency": "USD",
                "is_active": True,
            }
            for ticker in tickers
        ]
    )


def _bars(ticker: str, periods: int = 50) -> pd.DataFrame:
    rows = []
    for index, bar_date in enumerate(pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=periods)):
        close = 100.0 + index * 0.1
        rows.append(
            {
                "ticker": ticker,
                "date": bar_date,
                "open": close - 0.2,
                "high": close + 1.0,
                "low": close - 1.0,
                "close": close,
                "adjusted_close": close,
                "volume": 1_000_000,
            }
        )
    return pd.DataFrame(rows)


def test_incomplete_active_universe_fails_validation(tmp_path) -> None:
    db = tmp_path / "market.db"
    init_db(db)
    upsert_assets(db, _assets(["ONE", "TWO"]))
    bars = _bars("ONE")
    store_daily_bars(db, bars, source="fixture")
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE assets SET data_status='ok', historical_source='fixture', last_bar_date=? WHERE ticker='ONE'",
            (str(bars.iloc[-1]["date"])[:10],),
        )

    report, errors = validate(db, 7, [], 0.98, 0.95)

    assert report["coverage"]["history_coverage"] == 0.5
    assert any("history coverage is insufficient" in error for error in errors)
    assert any("Fresh bar coverage is insufficient" in error for error in errors)


def test_history_coverage_uses_stored_bars_not_transient_status(tmp_path) -> None:
    db = tmp_path / "market.db"
    init_db(db)
    upsert_assets(db, _assets(["ONE"]))
    store_daily_bars(db, _bars("ONE"), source="fixture")
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE assets SET data_status='fetch_failed' WHERE ticker='ONE'")

    report, errors = validate(db, 7, [], 0.98, 0.95)

    assert report["coverage"]["history_coverage"] == 1.0
    assert not any("history coverage is insufficient" in error for error in errors)
