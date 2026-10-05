from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterator


REQUIRED_TABLES = {
    "assets": {"ticker", "name", "asset_type", "sector", "industry", "data_status", "last_bar_date"},
    "daily_bars": {"ticker", "date", "open", "high", "low", "close", "adjusted_close", "volume", "source"},
    "daily_indicators": {
        "ticker", "date", "close", "rsi_14", "macd_line", "macd_signal",
        "atr_14", "rel_volume_20", "adjustment_factor", "price_basis",
    },
    "fundamentals_snapshot": {"ticker", "as_of_date", "market_cap", "source"},
    "quality_events": {"id", "severity", "code", "message"},
    "corporate_actions": {"ticker", "action_date", "action_type", "source"},
    "universe_runs": {"run_id", "as_of_date", "source", "is_complete"},
    "universe_snapshots": {"run_id", "ticker", "as_of_date", "market_cap", "source"},
    "reference_instruments": {"symbol", "reference_type", "canonical_sector", "industry_group", "options_enabled"},
    "webull_option_metrics": {"underlying_symbol", "as_of_date", "put_call_oi_ratio", "data_status", "source"},
    "webull_futures_snapshots": {"symbol", "quote_time", "price", "data_status", "source"},
    "provider_health": {"provider", "checked_at", "status", "mode"},
}

OPTIONAL_TABLES = {
    "etl_runs": {"run_id", "started_at", "job_name", "status"},
}


@contextmanager
def connect(db_path: Path) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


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


def validate(
    db_path: Path,
    max_stale_days: int,
    sample_tickers: list[str],
    min_history_coverage: float = 0.98,
    min_latest_coverage: float = 0.95,
    indicator_retention_days: int | None = None,
    as_of_date: date | None = None,
) -> tuple[dict[str, Any], list[str]]:
    reference_date = as_of_date or date.today()
    errors: list[str] = []
    warnings: list[str] = []
    report: dict[str, Any] = {
        "db_path": str(db_path),
        "size_bytes": db_path.stat().st_size,
        "as_of_date": reference_date.isoformat(),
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
            "assets_with_history": scalar(
                conn,
                """
                SELECT COUNT(*)
                FROM assets a
                WHERE a.is_active = 1
                  AND EXISTS (SELECT 1 FROM daily_bars b WHERE b.ticker = a.ticker)
                """,
            ),
            "daily_bars": scalar(conn, "SELECT COUNT(*) FROM daily_bars"),
            "daily_indicators": scalar(conn, "SELECT COUNT(*) FROM daily_indicators"),
            "fundamentals_snapshot": scalar(conn, "SELECT COUNT(*) FROM fundamentals_snapshot"),
            "quality_events": scalar(conn, "SELECT COUNT(*) FROM quality_events"),
            "sectors": scalar(conn, "SELECT COUNT(DISTINCT sector) FROM assets WHERE sector IS NOT NULL"),
            "universe_runs": scalar(conn, "SELECT COUNT(*) FROM universe_runs"),
            "corporate_actions": scalar(conn, "SELECT COUNT(*) FROM corporate_actions"),
            "reference_instruments": scalar(conn, "SELECT COUNT(*) FROM reference_instruments WHERE is_active=1"),
            "sector_reference_etfs": scalar(conn, "SELECT COUNT(*) FROM reference_instruments WHERE is_active=1 AND reference_type='SECTOR_ETF'"),
            "industry_reference_etfs": scalar(conn, "SELECT COUNT(*) FROM reference_instruments WHERE is_active=1 AND reference_type='INDUSTRY_ETF'"),
            "webull_option_metrics": scalar(conn, "SELECT COUNT(*) FROM webull_option_metrics"),
            "webull_futures_snapshots": scalar(conn, "SELECT COUNT(*) FROM webull_futures_snapshots"),
        }
        report["counts"] = counts

        active_assets = counts["assets_active"]
        history_coverage = counts["assets_with_history"] / active_assets if active_assets else 1.0
        report["coverage"] = {
            "history_coverage": round(history_coverage, 6),
            "minimum_history_coverage": min_history_coverage,
        }
        if history_coverage < min_history_coverage:
            errors.append(
                "Active-asset history coverage is insufficient: "
                f"{history_coverage:.2%} < {min_history_coverage:.2%}"
            )

        date_range = conn.execute("SELECT MIN(date), MAX(date) FROM daily_bars").fetchone()
        first_bar_date = date_range[0]
        last_bar_date = date_range[1]
        report["date_range"] = {"first_bar_date": first_bar_date, "last_bar_date": last_bar_date}

        last_dt = parse_iso_date(last_bar_date)
        if last_dt:
            stale_days = (reference_date - last_dt).days
            report["date_range"]["stale_calendar_days"] = stale_days
            if stale_days > max_stale_days:
                errors.append(f"Last bar date is stale: {last_bar_date} ({stale_days} calendar days old)")
            cutoff = (reference_date - timedelta(days=max_stale_days)).isoformat()
            latest_assets = scalar(
                conn,
                """
                SELECT COUNT(*)
                FROM assets a
                WHERE a.is_active = 1
                  AND EXISTS (
                      SELECT 1 FROM daily_bars b
                      WHERE b.ticker = a.ticker AND b.date >= ?
                  )
                  AND EXISTS (
                      SELECT 1 FROM daily_indicators i
                      WHERE i.ticker = a.ticker AND i.date >= ?
                  )
                """,
                (cutoff, cutoff),
            )
            latest_coverage = latest_assets / active_assets if active_assets else 1.0
            report["coverage"].update(
                {
                    "latest_assets": latest_assets,
                    "latest_coverage": round(latest_coverage, 6),
                    "minimum_latest_coverage": min_latest_coverage,
                    "freshness_cutoff": cutoff,
                }
            )
            if latest_coverage < min_latest_coverage:
                errors.append(
                    "Fresh bar/indicator coverage is insufficient: "
                    f"{latest_coverage:.2%} < {min_latest_coverage:.2%}"
                )
        else:
            errors.append("Could not parse last bar date")

        if indicator_retention_days is not None:
            indicator_cutoff = scalar(
                conn,
                "SELECT date(MAX(date), ?) FROM daily_indicators",
                (f"-{indicator_retention_days} days",),
            )
            report["indicator_retention"] = {
                "mode": "BOUNDED_RECENT_HISTORY",
                "days": indicator_retention_days,
                "cutoff": indicator_cutoff,
                "historical_indicators_recomputable": True,
            }
            missing_indicator_sql = """
                SELECT COUNT(*)
                FROM daily_bars b
                LEFT JOIN daily_indicators i
                  ON i.ticker = b.ticker
                 AND i.date = b.date
                WHERE b.date >= ? AND i.ticker IS NULL
            """
            missing_indicator_params = (indicator_cutoff,)
        else:
            missing_indicator_sql = """
                SELECT COUNT(*)
                FROM daily_bars b
                LEFT JOIN daily_indicators i
                  ON i.ticker = b.ticker
                 AND i.date = b.date
                WHERE i.ticker IS NULL
            """
            missing_indicator_params = ()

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
                conn, missing_indicator_sql, missing_indicator_params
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
            "latest_raw_price_basis": scalar(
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
                  ON i.ticker = l.ticker AND i.date = l.date
                WHERE i.price_basis != 'adjusted_close'
                """,
            ),
        }
        report["quality"] = quality

        if counts["sector_reference_etfs"] != 11:
            errors.append(f"Expected 11 sector reference ETFs, found {counts['sector_reference_etfs']}")
        if counts["industry_reference_etfs"] < 10:
            errors.append(f"Industry reference ETF coverage is insufficient: {counts['industry_reference_etfs']}")
        webull_health = conn.execute(
            "SELECT checked_at,status,mode,environment,successful_symbols,failed_symbols,message "
            "FROM provider_health WHERE provider='WEBULL_OPENAPI'"
        ).fetchone()
        report["webull_provider_health"] = dict(webull_health) if webull_health else None
        if not webull_health:
            warnings.append("Webull provider has not been checked")
        elif webull_health["mode"] != "READ_ONLY":
            errors.append("Webull provider mode must be READ_ONLY")
        elif webull_health["status"] != "PASS":
            warnings.append(f"Webull provider status is {webull_health['status']}")

        if quality["bad_ohlc_rows"]:
            errors.append(f"Bad OHLC/volume rows: {quality['bad_ohlc_rows']}")
        if quality["bars_without_indicator_row"]:
            errors.append(f"Bars without indicator rows: {quality['bars_without_indicator_row']}")
        if quality["latest_assets_without_bars"]:
            errors.append(f"Assets marked ok but without bars: {quality['latest_assets_without_bars']}")
        if quality["latest_indicator_nulls"]:
            warnings.append(f"Latest indicator rows with missing core indicators: {quality['latest_indicator_nulls']}")
        if quality["latest_raw_price_basis"]:
            warnings.append(
                "Latest indicator rows using raw-close fallback: "
                f"{quality['latest_raw_price_basis']}"
            )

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
    parser.add_argument("--min-history-coverage", type=float, default=0.98)
    parser.add_argument("--min-latest-coverage", type=float, default=0.95)
    parser.add_argument("--indicator-retention-days", type=int)
    parser.add_argument(
        "--as-of-date",
        help="Reference date in YYYY-MM-DD format. Defaults to today's date.",
    )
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
    as_of_date = parse_iso_date(args.as_of_date)
    if args.as_of_date and as_of_date is None:
        print(json.dumps({"status": "error", "error": "Invalid --as-of-date; expected YYYY-MM-DD"}, indent=2))
        sys.exit(2)
    report, errors = validate(
        db_path,
        args.max_stale_days,
        sample_tickers,
        args.min_history_coverage,
        args.min_latest_coverage,
        args.indicator_retention_days,
        as_of_date,
    )
    report["status"] = "error" if errors else "ok"
    print(json.dumps(report, indent=2, default=str))
    sys.exit(2 if errors else 0)


if __name__ == "__main__":
    main()
