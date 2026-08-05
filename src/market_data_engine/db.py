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

CREATE TABLE IF NOT EXISTS daily_indicators (
    ticker TEXT NOT NULL REFERENCES assets(ticker),
    date TEXT NOT NULL,
    close REAL NOT NULL,
    adjusted_close REAL,
    dollar_volume REAL,
    return_1d REAL,
    return_5d REAL,
    return_21d REAL,
    return_63d REAL,
    return_126d REAL,
    return_252d REAL,
    sma_20 REAL,
    sma_50 REAL,
    sma_150 REAL,
    sma_200 REAL,
    ema_20 REAL,
    rsi_14 REAL,
    macd_line REAL,
    macd_signal REAL,
    macd_hist REAL,
    obv REAL,
    atr_14 REAL,
    atr_pct_14 REAL,
    mom_10 REAL,
    mom_20 REAL,
    mom_63 REAL,
    mom_126 REAL,
    mom_252 REAL,
    rel_volume_20 REAL,
    range_pct REAL,
    close_position_in_range REAL,
    adjustment_factor REAL,
    price_basis TEXT NOT NULL DEFAULT 'adjusted_close',
    computed_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (ticker, date)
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

CREATE INDEX IF NOT EXISTS idx_daily_bars_ticker_date ON daily_bars(ticker, date);
CREATE INDEX IF NOT EXISTS idx_daily_indicators_date ON daily_indicators(date);
CREATE INDEX IF NOT EXISTS idx_fundamentals_market_cap ON fundamentals_snapshot(as_of_date, market_cap);
CREATE INDEX IF NOT EXISTS idx_universe_snapshots_date ON universe_snapshots(as_of_date, ticker);
CREATE INDEX IF NOT EXISTS idx_corporate_actions_ticker_date ON corporate_actions(ticker, action_date);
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
        _ensure_column(conn, "assets", "data_status", "TEXT DEFAULT 'unknown'")
        _ensure_column(conn, "assets", "universe_source", "TEXT")
        _ensure_column(conn, "assets", "historical_source", "TEXT")
        _ensure_column(conn, "assets", "last_bar_date", "TEXT")
        _ensure_column(conn, "daily_indicators", "adjustment_factor", "REAL")
        _ensure_column(conn, "daily_indicators", "price_basis", "TEXT NOT NULL DEFAULT 'adjusted_close'")


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in existing:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
