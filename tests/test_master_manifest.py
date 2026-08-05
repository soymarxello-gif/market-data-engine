from __future__ import annotations

import sqlite3

from market_data_engine.db import init_db
from scripts.build_master_manifest import build_manifest


def test_master_manifest_contains_contract_and_checksum(tmp_path) -> None:
    db = tmp_path / "market.db"
    init_db(db)
    with sqlite3.connect(db) as conn:
        conn.execute(
            "INSERT INTO assets(ticker,name,asset_type,is_active,data_status,sector) VALUES('AAA','AAA','stock',1,'ok','Technology')"
        )
        conn.execute(
            "INSERT INTO daily_bars(ticker,date,open,high,low,close,adjusted_close,volume,source) VALUES('AAA','2026-08-03',10,11,9,10.5,10.5,1000,'fixture')"
        )
        conn.execute(
            "INSERT INTO daily_indicators(ticker,date,close,adjusted_close,price_basis) VALUES('AAA','2026-08-03',10.5,10.5,'adjusted_close')"
        )

    manifest = build_manifest(db)

    assert manifest["schema_version"] == 2
    assert manifest["latest_bar_date"] == "2026-08-03"
    assert manifest["latest_coverage"] == 1.0
    assert len(manifest["database_sha256"]) == 64
