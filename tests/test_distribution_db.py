from __future__ import annotations

import sqlite3
from datetime import date, timedelta

import pytest

from market_data_engine.db import init_db
from scripts.build_distribution_db import build_distribution_database
from scripts.validate_market_db import validate


def test_distribution_keeps_bars_and_prunes_only_old_indicators(tmp_path) -> None:
    source = tmp_path / "source.db"
    output = tmp_path / "distribution.db"
    init_db(source)
    end = date(2026, 8, 21)
    with sqlite3.connect(source) as conn:
        conn.execute(
            "INSERT INTO assets(ticker,name,asset_type,sector,is_active) "
            "VALUES('AAA','AAA','COMMON_STOCK','Technology Services',1)"
        )
        for offset in range(240):
            day = (end - timedelta(days=offset)).isoformat()
            conn.execute(
                "INSERT INTO daily_bars(ticker,date,open,high,low,close,adjusted_close,volume,source) "
                "VALUES('AAA',?,?,?,?,?,?,1000,'fixture')",
                (day, 10, 11, 9, 10, 10),
            )
            conn.execute(
                "INSERT INTO daily_indicators(ticker,date,close,adjusted_close,price_basis) "
                "VALUES('AAA',?,10,10,'adjusted_close')",
                (day,),
            )
        conn.commit()

    result = build_distribution_database(source, output, indicator_retention_days=180)

    with sqlite3.connect(output) as conn:
        assert conn.execute("SELECT COUNT(*) FROM daily_bars").fetchone()[0] == 240
        indicator_rows = conn.execute("SELECT COUNT(*) FROM daily_indicators").fetchone()[0]
        assert indicator_rows == 181
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    with sqlite3.connect(source) as conn:
        assert conn.execute("SELECT COUNT(*) FROM daily_indicators").fetchone()[0] == 240
    assert result["indicator_rows_removed"] == 59

    report, errors = validate(
        output,
        7,
        [],
        0.98,
        0.95,
        indicator_retention_days=180,
        as_of_date=end,
    )
    assert not errors
    assert report["indicator_retention"]["mode"] == "BOUNDED_RECENT_HISTORY"


def test_distribution_rejects_unsafe_indicator_retention(tmp_path) -> None:
    with pytest.raises(ValueError):
        build_distribution_database(
            tmp_path / "source.db",
            tmp_path / "distribution.db",
            indicator_retention_days=30,
        )
