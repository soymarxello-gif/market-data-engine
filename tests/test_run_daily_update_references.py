from __future__ import annotations

import sqlite3

from market_data_engine.db import connect, init_db
from market_data_engine.reference_instruments import seed_reference_assets
from scripts.run_daily_update import reference_assets_needing_history


def test_reference_etfs_receive_full_warmup_only_when_needed(tmp_path) -> None:
    db = tmp_path / "market.db"
    init_db(db)
    with connect(db) as conn:
        seed_reference_assets(conn)
    assert "XLK" in reference_assets_needing_history(db)

    with sqlite3.connect(db) as conn:
        conn.executemany(
            """INSERT INTO daily_bars(
                ticker,date,open,high,low,close,adjusted_close,volume,source
            ) VALUES('XLK',?,1,1,1,1,1,1,'fixture')""",
            [(f"2025-{1 + (index // 28):02d}-{1 + (index % 28):02d}",) for index in range(300)],
        )
    assert "XLK" not in reference_assets_needing_history(db)
    assert "XLI" in reference_assets_needing_history(db)


def test_index_reference_etfs_seed_as_reference_assets_and_need_history(tmp_path) -> None:
    db = tmp_path / "market.db"
    init_db(db)
    with connect(db) as conn:
        seed_reference_assets(conn)
        tickers = {
            row[0]
            for row in conn.execute("SELECT ticker FROM assets WHERE universe_source = 'reference_etf'")
        }
    assert {"QQQ", "IWM", "XHS"} <= tickers
    assert "QQQ" in reference_assets_needing_history(db)
