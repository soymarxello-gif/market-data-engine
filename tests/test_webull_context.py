from __future__ import annotations

import sqlite3
from datetime import date

import pytest

from market_data_engine.db import connect, init_db
from market_data_engine.reference_instruments import seed_reference_assets
from market_data_engine.webull_context import aggregate_option_metrics, prune_option_metrics, upsert_option_metrics
from scripts.update_webull_context import chunks


def test_reference_universe_is_seeded_and_bounded(tmp_path) -> None:
    db = tmp_path / "market.db"
    init_db(db)
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM reference_instruments WHERE reference_type='SECTOR_ETF'").fetchone()[0] == 11
        assert conn.execute("SELECT COUNT(*) FROM reference_instruments WHERE reference_type='INDUSTRY_ETF'").fetchone()[0] == 15
        assert conn.execute("SELECT COUNT(*) FROM reference_instruments WHERE reference_type='INDEX_ETF'").fetchone()[0] == 2
        assert conn.execute("SELECT options_enabled FROM reference_instruments WHERE symbol='MESmain'").fetchone()[0] == 0
        assert conn.execute("SELECT provider FROM reference_instruments WHERE symbol='MESmain'").fetchone()[0] == "WEBULL_OPENAPI"
        assert conn.execute("SELECT COUNT(*) FROM assets WHERE ticker='MESmain'").fetchone()[0] == 0
    with connect(db) as conn:
        assert seed_reference_assets(conn) == 28
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM assets WHERE universe_source='reference_etf'").fetchone()[0] == 28


def test_option_aggregation_and_daily_upsert(tmp_path) -> None:
    db = tmp_path / "market.db"
    init_db(db)
    contracts = [
        {"symbol": "XLK261016C00100000", "option_type": "CALL", "expiration_date": "2026-10-16", "strike_price": "100", "multiplier": "100", "status": "LISTING"},
        {"symbol": "XLK261016P00095000", "option_type": "PUT", "expiration_date": "2026-10-16", "strike_price": "95", "multiplier": "100", "status": "LISTING"},
    ]
    snapshots = [
        {"symbol": "XLK261016C00100000", "volume": "20", "open_interest": "100", "gamma": "0.04", "imp_vol": "0.22", "delay_minutes": "15", "quote_time": "2026-10-04T20:00:00Z"},
        {"symbol": "XLK261016P00095000", "volume": "30", "open_interest": "200", "gamma": "0.03", "imp_vol": "0.24", "delay_minutes": "15", "quote_time": "2026-10-04T20:00:00Z"},
    ]
    metric = aggregate_option_metrics("XLK", 100.0, contracts, snapshots, as_of=date(2026, 10, 4))
    assert metric["put_call_volume_ratio"] == 1.5
    assert metric["put_call_oi_ratio"] == 2.0
    assert metric["near_put_call_oi_ratio"] == 2.0
    assert metric["atm_implied_volatility"] == pytest.approx(0.23)
    assert metric["gamma_exposure_proxy"] == -20000.0
    assert "heuristic" in metric["notes"]
    with sqlite3.connect(db) as conn:
        upsert_option_metrics(conn, metric)
        metric["put_volume"] = 31.0
        upsert_option_metrics(conn, metric)
        assert conn.execute("SELECT COUNT(*) FROM webull_option_metrics").fetchone()[0] == 1
        assert conn.execute("SELECT put_volume FROM webull_option_metrics").fetchone()[0] == 31.0


def test_option_retention_is_bounded(tmp_path) -> None:
    db = tmp_path / "market.db"
    init_db(db)
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO webull_option_metrics(underlying_symbol,as_of_date,data_status) VALUES('SPY','2020-01-01','ok')")
        assert prune_option_metrics(conn, 180) == 1


def test_webull_snapshot_batches_respect_provider_limit() -> None:
    batches = list(chunks([str(index) for index in range(45)]))
    assert [len(batch) for batch in batches] == [20, 20, 5]
