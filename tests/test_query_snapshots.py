from __future__ import annotations

import json
import sqlite3

import pandas as pd

from market_data_engine.db import init_db
from market_data_engine.reference_instruments import seed_reference_assets
from scripts.build_query_snapshots import (
    FUTURES_FILE,
    MARKET_FILE,
    OPTIONS_FILE,
    build_snapshots,
    last_completed_week_end,
    normalize_timestamp,
)


def _fixture_db(path) -> None:
    init_db(path)
    dates = pd.date_range(end="2026-08-07", periods=60, freq="W-FRI")
    with sqlite3.connect(path) as conn:
        seed_reference_assets(conn)
        conn.executemany(
            "INSERT INTO assets(ticker,name,asset_type,is_active,data_status,sector,industry) VALUES(?,?,?,?,?,?,?)",
            [
                ("AAA", "Alpha", "stock", 1, "ok", "Technology", "Software"),
                ("BBB", "No Bars", "stock", 1, "missing", "Finance", "Banks"),
            ],
        )
        for ticker, offset in (("AAA", 0.0), ("XLF", 10.0)):
            for index, date in enumerate(dates):
                close = 100.0 + offset + index
                conn.execute(
                    """INSERT INTO daily_bars(
                           ticker,date,open,high,low,close,adjusted_close,volume,vwap,source
                       ) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                    (ticker, date.date().isoformat(), close - 1, close + 1, close - 2, close, close, 1000, close, "YAHOO"),
                )
            close = 100.0 + offset + len(dates) - 1
            conn.execute(
                """INSERT INTO daily_indicators(
                       ticker,date,close,adjusted_close,dollar_volume,return_1d,return_5d,return_21d,
                       return_63d,sma_20,sma_50,sma_200,ema_20,rsi_14,macd_line,macd_signal,
                       macd_hist,obv,atr_14,atr_pct_14,mom_10,mom_20,mom_63,rel_volume_20,
                       range_pct,close_position_in_range,adjustment_factor,price_basis
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    ticker, "2026-08-07", close, close, close * 1000, 0.01, 0.02, 0.03,
                    0.04, close - 5, close - 10, close - 20, close - 4, 55, 2, 1.5,
                    0.5, 50000, 3, 0.02, 4, 8, 12, 1.2, 0.02, 0.75, 1.0, "adjusted_close",
                ),
            )
        conn.execute(
            """INSERT INTO webull_option_metrics(
                   underlying_symbol,as_of_date,spot,contract_count,data_status,notes
               ) VALUES('XLF','2026-08-07',55,12,'ok','fixture')"""
        )
        conn.execute(
            """INSERT INTO webull_futures_snapshots(
                   symbol,quote_time,price,data_status
               ) VALUES('MESmain','2026-08-07T20:00:00Z',6500,'ok')"""
        )
        conn.execute(
            """INSERT INTO provider_health(
                   provider,checked_at,status,mode,message
               ) VALUES('WEBULL_OPENAPI','2026-08-07T20:00:00Z','WARN','READ_ONLY','one symbol missing')"""
        )


def test_completed_week_uses_xnys_sessions_for_partial_holiday_and_year_boundary() -> None:
    assert last_completed_week_end("2026-08-05") == pd.Timestamp("2026-07-31")
    assert last_completed_week_end("2026-04-02") == pd.Timestamp("2026-04-03")
    assert last_completed_week_end("2026-12-31") == pd.Timestamp("2027-01-01")


def test_webull_epoch_milliseconds_are_normalized_to_iso_utc() -> None:
    assert normalize_timestamp("1791202323108") == "2026-10-05T12:12:03.108000Z"
    assert normalize_timestamp("2026-10-05T13:32:03Z") == "2026-10-05T13:32:03Z"


def test_build_query_snapshots_preserves_missing_assets_and_exports_derivatives(tmp_path) -> None:
    db = tmp_path / "market.db"
    _fixture_db(db)
    output = tmp_path / "snapshots"
    report = build_snapshots(db, output)

    market = pd.read_csv(output / MARKET_FILE)
    options = pd.read_csv(output / OPTIONS_FILE)
    futures = pd.read_csv(output / FUTURES_FILE)

    assert report["status"] == "ok"
    assert len(market) == 27
    assert market["ticker"].is_unique
    assert market.loc[market.ticker == "BBB", "quality_status"].item() == "MISSING_BAR"
    assert market.loc[market.ticker == "AAA", "weekly_macd_hist"].notna().item()
    assert market.loc[market.ticker == "AAA", "weekly_period_end"].item() == "2026-08-07"
    assert len(options) == 25
    assert options["underlying_symbol"].is_unique
    assert options.loc[options.underlying_symbol == "SPY", "data_status"].item() == "missing"
    assert futures.loc[futures.symbol == "MESmain", "data_status"].item() == "ok"
    assert futures.loc[futures.symbol == "MESmain", "quote_time"].item() == "2026-08-07T20:00:00Z"
    assert {item["file"] for item in report["exports"]} == {MARKET_FILE, OPTIONS_FILE, FUTURES_FILE}
    assert all(len(item["sha256"]) == 64 for item in report["exports"])


def test_report_is_json_serializable(tmp_path) -> None:
    db = tmp_path / "market.db"
    _fixture_db(db)
    report = build_snapshots(db, tmp_path / "snapshots")
    assert json.loads(json.dumps(report))["active_assets"] == 27


def test_invalid_raw_bar_is_visible_and_blocks_publication(tmp_path):
    import pytest
    db=tmp_path/'market.db';_fixture_db(db)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE daily_bars SET open=high+1 WHERE ticker='AAA'")
    output=tmp_path/'snapshots'
    with pytest.raises(RuntimeError,match='invalid OHLCV'):
        build_snapshots(db,output)
    market=pd.read_csv(output/MARKET_FILE)
    row=market.loc[market.ticker=='AAA'].iloc[0]
    assert row['quality_status']=='INVALID_OHLCV'
    assert row['quality_issues']=='incoherent_or_nonfinite_ohlcv'
    assert row['open']>row['high']  # raw values retained, never clamped


def test_nonfinite_values_are_never_ohlcv_valid():
    from scripts.build_query_snapshots import _invalid_ohlcv_mask
    frame=pd.DataFrame([dict(as_of_date='2026-08-07',open=10.,high=11.,low=9.,close=10.,volume=100.),
                        dict(as_of_date='2026-08-07',open=float('inf'),high=11.,low=9.,close=10.,volume=100.),
                        dict(as_of_date='2026-08-07',open=10.,high=11.,low=9.,close=10.,volume=float('nan'))])
    assert _invalid_ohlcv_mask(frame).tolist()==[False,True,True]


def test_ohlcv_envelope_within_tolerance_is_valid():
    from scripts.build_query_snapshots import _invalid_ohlcv_mask
    # close=100 => tolerance max(0.01, 100*0.001)=0.1; high=100.05 stays within open=100.10
    frame = pd.DataFrame(
        [dict(as_of_date="2026-08-07", open=100.10, high=100.05, low=99.90, close=100.00, volume=100.0)]
    )
    assert not _invalid_ohlcv_mask(frame).item()


def test_ohlcv_envelope_outside_tolerance_is_invalid():
    from scripts.build_query_snapshots import _invalid_ohlcv_mask
    # close=100 => tolerance=0.1; high=99.80 is 0.30 below open=100.10, beyond tolerance
    frame = pd.DataFrame(
        [dict(as_of_date="2026-08-07", open=100.10, high=99.80, low=99.00, close=100.00, volume=100.0)]
    )
    assert _invalid_ohlcv_mask(frame).item()
