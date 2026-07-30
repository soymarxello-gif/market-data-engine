from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any


REQUIRED_TABLES = {
    "assets": {"ticker", "name", "asset_type", "sector", "industry", "data_status", "last_bar_date"},
    "daily_bars": {"ticker", "date", "open", "high", "low", "close", "adjusted_close", "volume", "source"},
    "daily_indicators": {"ticker", "date", "close", "rsi_14", "macd_line", "macd_signal", "atr_14", "rel_volume_20"},
    "fundamentals_snapshot": {"ticker", "as_of_date", "market_cap", "source"},
    "quality_events": {"id", "severity", "code", "message"},
}

OPTIONAL_TABLES = {
    "etl_runs": {"run_id", "started_at", "job_name", "status"},
}


def connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def scalar(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> Any:
    return conn.execute(sql, params).fetchone()[0]


def table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f'PRAGMA table_info("{table}")').fetchall()}


def parse_iso_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.strptime(value[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def latest_ticker_snapshot(conn: sqlite3.Connection, tickers: list[str]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for ticker in tickers:
        row = conn.execute(
            """
            SELECT
                a.ticker,
                a.name,
                a.sector,
                a.industry,
                b.date,
                b.close,
                b.volume,
                i.rsi_14,
                i.macd_line,
                i.macd_signal,
                i.atr_pct_14,
                i.rel_volume_20
            FROM assets a
            LEFT JOIN daily_bars b
                ON b.ticker = a.ticker
               AND b.date = (SELECT MAX(date) FROM daily_bars WHERE ticker = a.ticker)
            LEFT JOIN daily_indicators i
                ON i.ticker = b.ticker
               AND i.date = b.date
            WHERE a.ticker = ?
            """,
            (ticker.upper(),),
        ).fetchone()
        if row:
            rows.append(dict(row))
    return rows


def validate(db_path: Path, max_stale_days: int, sample_tickers: list[str]) -> tuple[dict[str, Any], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    report: dict[str, Any] = {
        "db_path": str(db_path),
        "size_bytes": db_path.stat().st_size,
        "errors": errors,
        "warnings": warnings,
    }

    with connect(db_path) as conn:
        integrity = scalar(conn, "PRAGMA integrity_check")
        report["integrity_check"] = integrity
        if integrity != "ok":
            errors.append(f"SQLite integrity_check failed: {integrity}")

        tables = {
            row["name"]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        }
        report["tables"] = sorted(tables)
        for table, required_columns in REQUIRED_TABLES.items():
            if table not in tables:
                errors.append(f"Missing table: {table}")
                continue
            missing_columns = sorted(required_columns - table_columns(conn, table))
            if missing_columns:
                errors.append(f"Missing columns in {table}: {', '.join(missing_columns)}")
        for table, required_columns in OPTIONAL_TABLES.items():
            if table not in tables:
                warnings.append(f"Optional table not present: {table}")
                continue
            missing_columns = sorted(required_columns - table_columns(conn, table))
            if missing_columns:
                warnings.append(f"Missing optional columns in {table}: {', '.join(missing_columns)}")

        if errors:
            return report, errors

        counts = {
            "assets": scalar(conn, "SELECT COUNT(*) FROM assets"),
            "assets_active": scalar(conn, "SELECT COUNT(*) FROM assets WHERE is_active = 1"),
            "assets_with_history": scalar(conn, "SELECT COUNT(*) FROM assets WHERE data_status = 'ok'"),
            "daily_bars": scalar(conn, "SELECT COUNT(*) FROM daily_bars"),
            "daily_indicators": scalar(conn, "SELECT COUNT(*) FROM daily_indicators"),
            "fundamentals_snapshot": scalar(conn, "SELECT COUNT(*) FROM fundamentals_snapshot"),
            "quality_events": scalar(conn, "SELECT COUNT(*) FROM quality_events"),
            "sectors": scalar(conn, "SELECT COUNT(DISTINCT sector) FROM assets WHERE sector IS NOT NULL"),
        }
        report["counts"] = counts

        date_range = conn.execute("SELECT MIN(date), MAX(date) FROM daily_bars").fetchone()
        first_bar_date = date_range[0]
        last_bar_date = date_range[1]
        report["date_range"] = {"first_bar_date": first_bar_date, "last_bar_date": last_bar_date}

        last_dt = parse_iso_date(last_bar_date)
        if last_dt:
            stale_days = (date.today() - last_dt).days
            report["date_range"]["stale_calendar_days"] = stale_days
            if stale_days > max_stale_days:
                errors.append(f"Last bar date is stale: {last_bar_date} ({stale_days} calendar days old)")
        else:
            errors.append("Could not parse last bar date")

        quality = {
            "bad_ohlc_rows": scalar(
                conn,
                """
                SELECT COUNT(*)
                FROM daily_bars
                WHERE low > high
                   OR open <= 0
                   OR high <= 0
                   OR low <= 0
                   OR close <= 0
                   OR volume < 0
                """,
            ),
            "bars_without_indicator_row": scalar(
                conn,
                """
                SELECT COUNT(*)
                FROM daily_bars b
                LEFT JOIN daily_indicators i
                  ON i.ticker = b.ticker
                 AND i.date = b.date
                WHERE i.ticker IS NULL
                """,
            ),
            "latest_assets_without_bars": scalar(
                conn,
                """
                SELECT COUNT(*)
                FROM assets a
                WHERE a.data_status = 'ok'
                  AND NOT EXISTS (
                      SELECT 1
                      FROM daily_bars b
                      WHERE b.ticker = a.ticker
                  )
                """,
            ),
            "latest_indicator_nulls": scalar(
                conn,
                """
                WITH latest AS (
                    SELECT ticker, MAX(date) AS date
                    FROM daily_indicators
                    GROUP BY ticker
                )
                SELECT COUNT(*)
                FROM latest l
                JOIN daily_indicators i
                  ON i.ticker = l.ticker
                 AND i.date = l.date
                WHERE i.rsi_14 IS NULL
                   OR i.macd_line IS NULL
                   OR i.macd_signal IS NULL
                   OR i.atr_14 IS NULL
                """,
            ),
        }
        report["quality"] = quality

        if quality["bad_ohlc_rows"]:
            errors.append(f"Bad OHLC/volume rows: {quality['bad_ohlc_rows']}")
        if quality["bars_without_indicator_row"]:
            errors.append(f"Bars without indicator rows: {quality['bars_without_indicator_row']}")
        if quality["latest_assets_without_bars"]:
            errors.append(f"Assets marked ok but without bars: {quality['latest_assets_without_bars']}")
        if quality["latest_indicator_nulls"]:
            warnings.append(f"Latest indicator rows with missing core indicators: {quality['latest_indicator_nulls']}")

        top_sectors = conn.execute(
            """
            SELECT sector, COUNT(*) AS assets
            FROM assets
            WHERE sector IS NOT NULL
            GROUP BY sector
            ORDER BY assets DESC, sector
            """
        ).fetchall()
        report["sector_asset_counts"] = [dict(row) for row in top_sectors]

        if sample_tickers:
            report["sample_tickers"] = latest_ticker_snapshot(conn, sample_tickers)

    return report, errors


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Validate a downloaded US market SQLite database.")
    parser.add_argument("--db", required=True, help="Path to us_market_5y.db or a sector database.")
    parser.add_argument("--max-stale-days", type=int, default=7)
    parser.add_argument(
        "--sample-tickers",
        default="AAPL,MSFT,NVDA,META,GOOGL,TSLA",
        help="Comma-separated tickers to print latest bars/indicators for if present.",
    )
    return parser


def main() -> None:
    args = build_parser().parse_args()
    db_path = Path(args.db)
    if not db_path.exists():
        print(json.dumps({"status": "error", "error": f"DB not found: {db_path}"}, indent=2))
        sys.exit(2)
    sample_tickers = [ticker.strip().upper() for ticker in args.sample_tickers.split(",") if ticker.strip()]
    report, errors = validate(db_path, args.max_stale_days, sample_tickers)
    report["status"] = "error" if errors else "ok"
    print(json.dumps(report, indent=2, default=str))
    sys.exit(2 if errors else 0)


if __name__ == "__main__":
    main()
