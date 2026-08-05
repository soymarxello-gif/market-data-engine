from __future__ import annotations

import sqlite3

import pandas as pd

from market_data_engine.db import init_db
from market_data_engine.pipeline import _store_universe_snapshot, upsert_assets
from market_data_engine.universe import filter_universe


def _asset(ticker: str, name: str, currency: str = "USD") -> dict:
    return {
        "ticker": ticker,
        "name": name,
        "asset_type": "stock",
        "exchange": "NASDAQ",
        "sector": "Financials",
        "industry": "Banks",
        "market_cap": 5_000_000_000,
        "country": "US",
        "currency": currency,
        "is_active": True,
    }


def test_complete_snapshot_deactivates_absent_source_assets(tmp_path) -> None:
    db = tmp_path / "market.db"
    init_db(db)
    upsert_assets(db, pd.DataFrame([_asset("OLD", "Old Corp")]), source="tradingview_screener")
    current = pd.DataFrame([_asset("NEW", "New Corp")])
    upsert_assets(db, current, source="tradingview_screener")

    _store_universe_snapshot(
        db,
        pd.DataFrame([_asset("OLD", "Old Corp")]),
        source="tradingview_screener",
        rows_received=1,
        is_complete=True,
        as_of_date="2026-08-01",
    )
    first_missing_run = _store_universe_snapshot(
        db,
        current,
        source="tradingview_screener",
        rows_received=1,
        is_complete=True,
        as_of_date="2026-08-03",
    )

    with sqlite3.connect(db) as conn:
        states = dict(conn.execute("SELECT ticker, is_active FROM assets"))
        assert states == {"NEW": 1, "OLD": 1}

    run_id = _store_universe_snapshot(
        db,
        current,
        source="tradingview_screener",
        rows_received=1,
        is_complete=True,
        as_of_date="2026-08-04",
    )

    with sqlite3.connect(db) as conn:
        states = dict(conn.execute("SELECT ticker, is_active FROM assets"))
        assert states == {"NEW": 1, "OLD": 0}
        assert conn.execute(
            "SELECT COUNT(*) FROM universe_snapshots WHERE run_id=?", (first_missing_run,)
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM universe_snapshots WHERE run_id=?", (run_id,)
        ).fetchone()[0] == 1


def test_universe_does_not_invent_usd_or_exclude_operating_trust_names() -> None:
    assets = pd.DataFrame(
        [
            _asset("NTRS", "Northern Trust Corporation", "USD"),
            _asset("FOREIGN", "Foreign Listed Common", "CAD"),
        ]
    )

    filtered = filter_universe(assets)

    assert set(filtered["ticker"]) == {"NTRS", "FOREIGN"}


def test_universe_excludes_provider_incompatible_symbols() -> None:
    assets = pd.DataFrame(
        [
            _asset("AAPL", "Apple Inc"),
            _asset("AXIA/PC", "Unsupported Preferred Symbol"),
        ]
    )

    filtered = filter_universe(assets)

    assert filtered["ticker"].tolist() == ["AAPL"]
