from __future__ import annotations

import pandas as pd
import pytest

from market_data_engine.db import connect, init_db
from market_data_engine.pipeline import (
    _contains_unrecorded_corporate_action,
    purge_unadjusted_overlaps,
    replace_daily_bars,
    store_daily_bars,
)
from market_data_engine.quality import DataQualityError


def _bars(rows, *, adjusted=True):
    frame = pd.DataFrame(rows)
    if "adjusted_close" not in frame.columns:
        frame["adjusted_close"] = frame["close"] if adjusted else None
    frame["vwap"] = None
    return frame


def _seed_asset(db, ticker: str = "AAA") -> None:
    with connect(db) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO assets(ticker, name, asset_type, exchange, currency, is_active) "
            "VALUES (?, ?, 'stock', 'NASDAQ', 'USD', 1)",
            (ticker, ticker),
        )


GOOD = {"ticker": "AAA", "date": "2026-12-29", "open": 10.0, "high": 11.0, "low": 9.0, "close": 10.5, "volume": 1000}
BAD = {"ticker": "AAA", "date": "2026-12-30", "open": 10.0, "high": 5.0, "low": 9.0, "close": 10.5, "volume": 1000}


def test_quarantines_bad_bar_instead_of_rejecting_the_batch(tmp_path):
    db = tmp_path / "m.db"
    init_db(db)
    _seed_asset(db)
    written = store_daily_bars(db, _bars([GOOD, BAD]), source="yahoo")
    assert written == 1
    with connect(db) as conn:
        dates = [row[0] for row in conn.execute("SELECT date FROM daily_bars WHERE ticker='AAA' ORDER BY date")]
    assert dates == ["2026-12-29"]


def test_stooq_rows_never_coexist_with_adjusted_history(tmp_path):
    db = tmp_path / "m.db"
    init_db(db)
    _seed_asset(db)
    store_daily_bars(db, _bars([GOOD], adjusted=False), source="stooq")
    store_daily_bars(db, _bars([GOOD]), source="yahoo")
    with connect(db) as conn:
        sources = [row[0] for row in conn.execute("SELECT source FROM daily_bars WHERE ticker='AAA'")]
    assert sources == ["yahoo"]
    assert purge_unadjusted_overlaps(db) == 0


def test_stooq_fallback_keeps_non_overlapping_history(tmp_path):
    db = tmp_path / "m.db"
    init_db(db)
    _seed_asset(db)
    stooq_rows = [
        {**GOOD, "date": day} for day in ("2026-12-22", "2026-12-23", "2026-12-24", "2026-12-28", "2026-12-29")
    ]
    store_daily_bars(db, _bars(stooq_rows, adjusted=False), source="stooq")
    store_daily_bars(db, _bars([GOOD]), source="yahoo")
    with connect(db) as conn:
        rows = conn.execute(
            "SELECT date, source FROM daily_bars WHERE ticker='AAA' ORDER BY date"
        ).fetchall()
        last = conn.execute("SELECT last_bar_date FROM assets WHERE ticker='AAA'").fetchone()[0]
    assert [tuple(row) for row in rows] == [
        ("2026-12-22", "stooq"),
        ("2026-12-23", "stooq"),
        ("2026-12-24", "stooq"),
        ("2026-12-28", "stooq"),
        ("2026-12-29", "yahoo"),
    ]
    assert last == "2026-12-29"


def test_unrecorded_dividend_is_detected(tmp_path):
    db = tmp_path / "m.db"
    init_db(db)
    _seed_asset(db)
    bars = _bars([GOOD])
    bars.attrs["corporate_actions"] = [
        {"ticker": "AAA", "action_date": "2026-12-15", "action_type": "dividend", "value": 0.25, "source": "yahoo"}
    ]
    assert _contains_unrecorded_corporate_action(db, "AAA", bars) is True
    with connect(db) as conn:
        conn.execute(
            "INSERT INTO corporate_actions(ticker, action_date, action_type, value, source) "
            "VALUES ('AAA', '2026-12-15', 'dividend', 0.25, 'yahoo')"
        )
    assert _contains_unrecorded_corporate_action(db, "AAA", bars) is False


def test_replace_daily_bars_rejects_invalid_batch_and_keeps_previous_series(tmp_path):
    db = tmp_path / "m.db"
    init_db(db)
    _seed_asset(db)
    store_daily_bars(db, _bars([GOOD]), source="yahoo")
    bad = _bars([{**GOOD, "date": "2026-12-30", "high": 5.0, "low": 9.0}])
    with pytest.raises(DataQualityError):
        replace_daily_bars(db, bad, source="yahoo")
    with connect(db) as conn:
        rows = conn.execute("SELECT date, close FROM daily_bars ORDER BY date").fetchall()
    assert [tuple(row) for row in rows] == [("2026-12-29", 10.5)]


def test_replace_daily_bars_swaps_the_whole_series(tmp_path):
    db = tmp_path / "m.db"
    init_db(db)
    _seed_asset(db)
    store_daily_bars(db, _bars([GOOD]), source="yahoo")
    new = _bars([{**GOOD, "open": 5.0, "high": 5.5, "low": 4.9, "close": 5.25, "adjusted_close": 5.25}])
    written = replace_daily_bars(db, new, source="yahoo")
    assert written == 1
    with connect(db) as conn:
        rows = conn.execute("SELECT date, close FROM daily_bars WHERE ticker='AAA'").fetchall()
    assert [tuple(row) for row in rows] == [("2026-12-29", 5.25)]
