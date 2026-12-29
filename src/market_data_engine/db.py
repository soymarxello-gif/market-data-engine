from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS assets (
    ticker TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    asset_type TEXT NOT NULL,
    exchange TEXT,
    sector TEXT,
    industry TEXT,
    country TEXT,
    currency TEXT DEFAULT 'USD',
    is_active INTEGER NOT NULL DEFAULT 1,
    data_status TEXT DEFAULT 'unknown',
    universe_source TEXT,
    historical_source TEXT,
    last_bar_date TEXT,
    first_seen_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS fundamentals_snapshot (
    ticker TEXT NOT NULL REFERENCES assets(ticker),
    as_of_date TEXT NOT NULL,
    market_cap REAL,
    shares_outstanding REAL,
    source TEXT NOT NULL,
    raw_quality TEXT DEFAULT 'ok',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (ticker, as_of_date, source)
);

CREATE TABLE IF NOT EXISTS daily_bars (
    ticker TEXT NOT NULL REFERENCES assets(ticker),
    date TEXT NOT NULL,
    open REAL NOT NULL,
    high REAL NOT NULL,
    low REAL NOT NULL,
    close REAL NOT NULL,
    adjusted_close REAL,
    volume REAL NOT NULL,
    vwap REAL,
    source TEXT NOT NULL DEFAULT 'unknown',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (ticker, date, source)
);

CREATE TABLE IF NOT EXISTS corporate_actions (
    ticker TEXT NOT NULL REFERENCES assets(ticker),
    action_date TEXT NOT NULL,
    action_type TEXT NOT NULL,
    value REAL,
    numerator REAL,
    denominator REAL,
    source TEXT NOT NULL,
    recorded_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (ticker, action_date, action_type, source)
);

CREATE TABLE IF NOT EXISTS universe_runs (
    run_id TEXT PRIMARY KEY,
    as_of_date TEXT NOT NULL,
    source TEXT NOT NULL,
    rows_received INTEGER NOT NULL,
    rows_eligible INTEGER NOT NULL,
    is_complete INTEGER NOT NULL DEFAULT 0,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS universe_snapshots (
    run_id TEXT NOT NULL REFERENCES universe_runs(run_id),
    ticker TEXT NOT NULL,
    as_of_date TEXT NOT NULL,
    market_cap REAL,
    source TEXT NOT NULL,
    PRIMARY KEY (run_id, ticker)
);

CREATE TABLE IF NOT EXISTS etl_runs (
    run_id TEXT PRIMARY KEY,
    started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at TEXT,
    job_name TEXT NOT NULL,
    source TEXT,
    status TEXT NOT NULL DEFAULT 'running',
    rows_read INTEGER DEFAULT 0,
    rows_written INTEGER DEFAULT 0,
    notes TEXT
);

CREATE TABLE IF NOT EXISTS quality_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT,
    ticker TEXT,
    date TEXT,
    severity TEXT NOT NULL,
    code TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS reference_instruments (
    symbol TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    reference_type TEXT NOT NULL CHECK(reference_type IN ('SECTOR_ETF','INDUSTRY_ETF','INDEX_ETF','FUTURES_REFERENCE')),
    canonical_sector TEXT,
    industry_group TEXT,
    provider TEXT NOT NULL DEFAULT 'YAHOO',
    options_enabled INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS webull_option_metrics (
    underlying_symbol TEXT NOT NULL REFERENCES reference_instruments(symbol),
    as_of_date TEXT NOT NULL,
    quote_time TEXT,
    delayed_minutes INTEGER,
    spot REAL,
    expiration_count INTEGER NOT NULL DEFAULT 0,
    contract_count INTEGER NOT NULL DEFAULT 0,
    call_volume REAL,
    put_volume REAL,
    put_call_volume_ratio REAL,
    call_open_interest REAL,
    put_open_interest REAL,
    put_call_oi_ratio REAL,
    near_call_open_interest REAL,
    near_put_open_interest REAL,
    near_put_call_oi_ratio REAL,
    atm_implied_volatility REAL,
    max_call_oi_strike REAL,
    max_put_oi_strike REAL,
    gamma_exposure_proxy REAL,
    source TEXT NOT NULL DEFAULT 'WEBULL_OPENAPI',
    data_status TEXT NOT NULL,
    notes TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (underlying_symbol, as_of_date)
);

CREATE TABLE IF NOT EXISTS webull_futures_snapshots (
    symbol TEXT PRIMARY KEY REFERENCES reference_instruments(symbol),
    quote_time TEXT,
    price REAL,
    open REAL,
    high REAL,
    low REAL,
    pre_close REAL,
    change REAL,
    change_ratio REAL,
    volume REAL,
    open_interest REAL,
    delayed_minutes INTEGER,
    source TEXT NOT NULL DEFAULT 'WEBULL_OPENAPI',
    data_status TEXT NOT NULL,
    raw_json TEXT,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS provider_health (
    provider TEXT PRIMARY KEY,
    checked_at TEXT NOT NULL,
    status TEXT NOT NULL,
    mode TEXT NOT NULL,
    environment TEXT,
    successful_symbols INTEGER NOT NULL DEFAULT 0,
    failed_symbols INTEGER NOT NULL DEFAULT 0,
    message TEXT,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_daily_bars_ticker_date ON daily_bars(ticker, date);
CREATE INDEX IF NOT EXISTS idx_fundamentals_market_cap ON fundamentals_snapshot(as_of_date, market_cap);
CREATE INDEX IF NOT EXISTS idx_universe_snapshots_date ON universe_snapshots(as_of_date, ticker);
CREATE INDEX IF NOT EXISTS idx_corporate_actions_ticker_date ON corporate_actions(ticker, action_date);
CREATE INDEX IF NOT EXISTS idx_webull_option_metrics_date ON webull_option_metrics(as_of_date, underlying_symbol);
"""


@contextmanager
def connect(db_path: str | Path) -> Iterator[sqlite3.Connection]:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: str | Path) -> None:
    with connect(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        _migrate_reference_instruments_check(conn)
        from market_data_engine.reference_instruments import seed_reference_instruments

        seed_reference_instruments(conn)
        ...
        _ensure_column(conn, "assets", "data_status", "TEXT DEFAULT 'unknown'")
        _ensure_column(conn, "assets", "universe_source", "TEXT")
        _ensure_column(conn, "assets", "historical_source", "TEXT")
        _ensure_column(conn, "assets", "last_bar_date", "TEXT")
       

def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in existing:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def _migrate_reference_instruments_check(conn: sqlite3.Connection) -> None:
    """Allow reference_type='INDEX_ETF' on databases created before it existed."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='reference_instruments'"
    ).fetchone()
    if row is None or "INDEX_ETF" in (row[0] or ""):
        return
    conn.executescript(
        """
        PRAGMA foreign_keys=OFF;
        BEGIN;
        CREATE TABLE reference_instruments_new (
            symbol TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            reference_type TEXT NOT NULL CHECK(reference_type IN ('SECTOR_ETF','INDUSTRY_ETF','INDEX_ETF','FUTURES_REFERENCE')),
            canonical_sector TEXT,
            industry_group TEXT,
            provider TEXT NOT NULL DEFAULT 'YAHOO',
            options_enabled INTEGER NOT NULL DEFAULT 0,
            is_active INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        INSERT INTO reference_instruments_new
            (symbol, name, reference_type, canonical_sector, industry_group, provider, options_enabled, is_active, updated_at)
            SELECT symbol, name, reference_type, canonical_sector, industry_group, provider, options_enabled, is_active, updated_at
            FROM reference_instruments;
        DROP TABLE reference_instruments;
        ALTER TABLE reference_instruments_new RENAME TO reference_instruments;
        COMMIT;
        PRAGMA foreign_keys=ON;
        """
    )

