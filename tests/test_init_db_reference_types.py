from __future__ import annotations

import sqlite3

from market_data_engine.db import init_db


def test_init_db_migrates_legacy_reference_instruments_check(tmp_path) -> None:
    db = tmp_path / "legacy.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE reference_instruments (
            symbol TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            reference_type TEXT NOT NULL CHECK(reference_type IN ('SECTOR_ETF','INDUSTRY_ETF','FUTURES_REFERENCE')),
            canonical_sector TEXT,
            industry_group TEXT,
            provider TEXT NOT NULL DEFAULT 'YAHOO',
            options_enabled INTEGER NOT NULL DEFAULT 0,
            is_active INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        INSERT INTO reference_instruments(symbol, name, reference_type)
        VALUES ('XLK', 'Technology Select Sector SPDR', 'SECTOR_ETF');
        """
    )
    conn.commit()
    conn.close()

    init_db(db)

    with sqlite3.connect(db) as conn:
        row = conn.execute(
            "SELECT reference_type FROM reference_instruments WHERE symbol='QQQ'"
        ).fetchone()
    assert row == ("INDEX_ETF",)
