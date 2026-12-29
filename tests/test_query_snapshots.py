from __future__ import annotations

import json
import sqlite3

import pandas as pd

from market_data_engine.db import init_db
from market_data_engine.reference_instruments import REFERENCE_INSTRUMENTS
from scripts.build_query_snapshots import (
    FUTURES_FILE,
    OPTIONS_FILE,
    build_snapshots,
    normalize_timestamp,
)

EXPECTED_OPTION_ROWS = sum(
    1 for row in REFERENCE_INSTRUMENTS if row[5] == 1
)


def _fixture_db(path) -> None:
    init_db(path)

    with sqlite3.connect(path) as conn:
        etfs = [
            row for row in REFERENCE_INSTRUMENTS
            if row[2] in {"SECTOR_ETF", "INDUSTRY_ETF", "INDEX_ETF"}
        ]

        conn.executemany(
            """
            INSERT INTO assets(
                ticker, name, asset_type, exchange, sector, industry,
                country, currency, is_active, data_status,
                universe_source, updated_at
            )
            VALUES(?, ?, 'ETF', 'ARCA', ?, ?, 'USA', 'USD', 1,
                   'unknown', 'reference_etf', CURRENT_TIMESTAMP)
            ON CONFLICT(ticker) DO UPDATE SET
                name=excluded.name,
                asset_type='ETF',
                sector=excluded.sector,
                industry=excluded.industry,
                is_active=1,
                universe_source='reference_etf',
                updated_at=CURRENT_TIMESTAMP
            """,
            [
                (symbol, name, sector, industry)
                for symbol, name, _, sector, industry, _ in etfs
            ],
        )

        conn.execute(
            """
            INSERT INTO webull_option_metrics(
                underlying_symbol, as_of_date, spot, contract_count,
                data_status, notes
            )
            VALUES('XLF', '2026-08-07', 55, 12, 'ok', 'fixture')
            """
        )
        conn.execute(
            """
            INSERT INTO webull_futures_snapshots(
                symbol, quote_time, price, data_status
            )
            VALUES('MESmain', '2026-08-07T20:00:00Z', 6500, 'ok')
            """
        )
        conn.execute(
            """
            INSERT INTO provider_health(
                provider, checked_at, status, mode, message
            )
            VALUES(
                'WEBULL_OPENAPI', '2026-08-07T20:00:00Z',
                'WARN', 'READ_ONLY', 'one symbol missing'
            )
            """
        )

def test_webull_epoch_milliseconds_are_normalized_to_iso_utc() -> None:
    assert normalize_timestamp("1791202323108") == "2026-10-05T12:12:03.108000Z"
    assert normalize_timestamp("2026-10-05T13:32:03Z") == "2026-10-05T13:32:03Z"


def test_build_query_snapshots_exports_webull_context_only(tmp_path) -> None:
    db = tmp_path / "market.db"
    _fixture_db(db)
    output = tmp_path / "snapshots"
    report = build_snapshots(db, output)

    options = pd.read_csv(output / OPTIONS_FILE)
    futures = pd.read_csv(output / FUTURES_FILE)

    assert report["status"] == "ok"
    assert report["schema_version"] == 2
    assert {item["file"] for item in report["exports"]} == {OPTIONS_FILE, FUTURES_FILE}
    assert all(len(item["sha256"]) == 64 for item in report["exports"])
    assert len(options) == EXPECTED_OPTION_ROWS
    assert options["underlying_symbol"].is_unique
    assert options.loc[options.underlying_symbol == "SPY", "data_status"].item() == "missing"
    assert futures.loc[futures.symbol == "MESmain", "data_status"].item() == "ok"
    assert futures.loc[futures.symbol == "MESmain", "quote_time"].item() == "2026-08-07T20:00:00Z"
    assert not (output / "latest_market_snapshot.csv").exists()


def test_report_is_json_serializable(tmp_path) -> None:
    db = tmp_path / "market.db"
    _fixture_db(db)
    report = build_snapshots(db, tmp_path / "snapshots")
    assert json.loads(json.dumps(report))["schema_version"] == 2
