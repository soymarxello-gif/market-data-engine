from __future__ import annotations

import pandas as pd

from market_data_engine.db import connect, init_db
from market_data_engine.pipeline import (
    _contains_unrecorded_corporate_action,
    purge_unadjusted_overlaps,
    store_daily_bars,
)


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
