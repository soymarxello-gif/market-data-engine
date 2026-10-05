from __future__ import annotations

import argparse
import csv
import json
import sqlite3
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


DEFAULT_MIN_DOLLAR_VOLUME = 20_000_000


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


def latest_date(conn: sqlite3.Connection) -> str:
    date_value = scalar(conn, "SELECT MAX(date) FROM daily_indicators")
    if not date_value:
        raise RuntimeError("daily_indicators has no rows")
    return str(date_value)


def parse_list(value: str | None) -> list[str]:
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


def placeholders(items: list[str]) -> str:
    return ", ".join("?" for _ in items)


def build_scope_clause(
    sectors: list[str],
    tickers: list[str],
    *,
    sector_column: str = "a.sector",
    ticker_column: str = "a.ticker",
) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if sectors:
        clauses.append(f"{sector_column} IN ({placeholders(sectors)})")
        params.extend(sectors)
    if tickers:
        clauses.append(f"{ticker_column} IN ({placeholders([ticker.upper() for ticker in tickers])})")
        params.extend([ticker.upper() for ticker in tickers])
    if not clauses:
        return "", []
    return " AND " + " AND ".join(clauses), params


def market_summary(conn: sqlite3.Connection) -> dict[str, Any]:
    last_date = latest_date(conn)
    return {
        "latest_date": last_date,
        "assets": scalar(conn, "SELECT COUNT(*) FROM assets"),
        "assets_with_history": scalar(conn, "SELECT COUNT(*) FROM assets WHERE data_status = 'ok'"),
        "daily_bars": scalar(conn, "SELECT COUNT(*) FROM daily_bars"),
        "daily_indicators": scalar(conn, "SELECT COUNT(*) FROM daily_indicators"),
        "sectors": scalar(conn, "SELECT COUNT(DISTINCT sector) FROM assets WHERE sector IS NOT NULL"),
        "latest_rows": scalar(conn, "SELECT COUNT(*) FROM daily_indicators WHERE date = ?", (last_date,)),
    }


def history_status_clause(conn: sqlite3.Connection, column: str = "a.data_status") -> str:
    ok_assets = scalar(conn, "SELECT COUNT(*) FROM assets WHERE data_status = 'ok'")
    if ok_assets:
        return f"AND {column} = 'ok'"
    return ""


def sector_rotation(conn: sqlite3.Connection, limit: int) -> list[dict[str, Any]]:
    last_date = latest_date(conn)
    status_clause = history_status_clause(conn, "a.data_status")
    rows = conn.execute(
        f"""
        SELECT
            COALESCE(a.sector, 'Unknown') AS sector,
            COUNT(*) AS assets,
            ROUND(AVG(i.return_5d), 4) AS avg_return_5d,
            ROUND(AVG(i.return_21d), 4) AS avg_return_21d,
            ROUND(AVG(i.return_63d), 4) AS avg_return_63d,
            ROUND(AVG(i.rel_volume_20), 3) AS avg_rel_volume_20,
            ROUND(AVG(CASE WHEN i.close > i.sma_50 THEN 1.0 ELSE 0.0 END), 3) AS pct_above_sma50,
            ROUND(AVG(CASE WHEN i.close > i.sma_200 THEN 1.0 ELSE 0.0 END), 3) AS pct_above_sma200,
            ROUND(AVG(CASE WHEN i.macd_hist > 0 THEN 1.0 ELSE 0.0 END), 3) AS pct_macd_hist_positive
        FROM daily_indicators i
        JOIN assets a ON a.ticker = i.ticker
        WHERE i.date = ?
          {status_clause}
        GROUP BY COALESCE(a.sector, 'Unknown')
        ORDER BY
            avg_return_21d DESC,
            pct_above_sma50 DESC,
            avg_return_63d DESC
        LIMIT ?
        """,
        (last_date, limit),
    ).fetchall()
    return [dict(row) for row in rows]


def reference_instruments(conn: sqlite3.Connection, limit: int) -> list[dict[str, Any]]:
    return [dict(row) for row in conn.execute(
        """SELECT symbol,name,reference_type,canonical_sector,industry_group,provider,options_enabled,updated_at
        FROM reference_instruments WHERE is_active=1
        ORDER BY reference_type,canonical_sector,industry_group,symbol LIMIT ?""",
        (limit,),
    ).fetchall()]


def webull_options(conn: sqlite3.Connection, limit: int, tickers: list[str]) -> list[dict[str, Any]]:
    clauses = ["m.as_of_date=(SELECT MAX(as_of_date) FROM webull_option_metrics)"]
    params: list[Any] = []
    if tickers:
        clauses.append(f"m.underlying_symbol IN ({placeholders(tickers)})")
        params.extend(ticker.upper() for ticker in tickers)
    params.append(limit)
    return [dict(row) for row in conn.execute(
        f"""SELECT m.*,r.reference_type,r.canonical_sector,r.industry_group
        FROM webull_option_metrics m JOIN reference_instruments r ON r.symbol=m.underlying_symbol
        WHERE {' AND '.join(clauses)} ORDER BY m.underlying_symbol LIMIT ?""",
        params,
    ).fetchall()]


def webull_futures(conn: sqlite3.Connection, limit: int) -> list[dict[str, Any]]:
    return [dict(row) for row in conn.execute(
        """SELECT f.*,r.name,r.industry_group FROM webull_futures_snapshots f
        JOIN reference_instruments r ON r.symbol=f.symbol ORDER BY f.symbol LIMIT ?""",
        (limit,),
    ).fetchall()]


def candidates(
    conn: sqlite3.Connection,
    *,
    limit: int,
    sectors: list[str],
    tickers: list[str],
    min_dollar_volume: float,
    min_price: float,
    rsi_min: float,
    rsi_max: float,
    require_positive_macd_hist: bool,
) -> list[dict[str, Any]]:
    last_date = latest_date(conn)
    scope_clause, scope_params = build_scope_clause(
        sectors,
        tickers,
        sector_column="sector",
        ticker_column="ticker",
    )
    status_clause = history_status_clause(conn, "data_status")
    macd_clause = "AND macd_hist > 0" if require_positive_macd_hist else ""
    params: list[Any] = [
        last_date,
        min_price,
        min_dollar_volume,
        rsi_min,
        rsi_max,
        *scope_params,
        limit,
    ]
    rows = conn.execute(
        f"""
        WITH latest AS (
            SELECT
                a.ticker,
                a.name,
                a.sector,
                a.industry,
                a.data_status,
                i.date,
                i.close,
                i.dollar_volume,
                i.return_5d,
                i.return_21d,
                i.return_63d,
                i.sma_20,
                i.sma_50,
                i.sma_200,
                i.ema_20,
                i.rsi_14,
                i.macd_line,
                i.macd_signal,
                i.macd_hist,
                i.atr_pct_14,
                i.rel_volume_20,
                LAG(i.macd_hist, 1) OVER (PARTITION BY i.ticker ORDER BY i.date) AS prev_macd_hist,
                LAG(i.macd_hist, 2) OVER (PARTITION BY i.ticker ORDER BY i.date) AS prev2_macd_hist
            FROM daily_indicators i
            JOIN assets a ON a.ticker = i.ticker
        )
        SELECT
            ticker,
            name,
            sector,
            industry,
            date,
            ROUND(close, 2) AS close,
            CAST(dollar_volume AS INTEGER) AS dollar_volume,
            ROUND(return_5d, 4) AS return_5d,
            ROUND(return_21d, 4) AS return_21d,
            ROUND(return_63d, 4) AS return_63d,
            ROUND(rsi_14, 2) AS rsi_14,
            ROUND(macd_hist, 4) AS macd_hist,
            ROUND(macd_hist - COALESCE(prev_macd_hist, 0), 4) AS macd_hist_delta,
            ROUND(prev_macd_hist - COALESCE(prev2_macd_hist, prev_macd_hist), 4) AS prev_macd_hist_delta,
            ROUND(atr_pct_14, 4) AS atr_pct_14,
            ROUND(rel_volume_20, 3) AS rel_volume_20,
            ROUND((close / NULLIF(sma_50, 0)) - 1, 4) AS dist_sma50,
            ROUND((close / NULLIF(sma_200, 0)) - 1, 4) AS dist_sma200,
            ROUND((close / NULLIF(ema_20, 0)) - 1, 4) AS dist_ema20,
            CASE
                WHEN ((close / NULLIF(ema_20, 0)) - 1) > 0.08
                  OR (((close / NULLIF(ema_20, 0)) - 1) / NULLIF(atr_pct_14, 0)) > 2.0
                    THEN 'RESET_REQUIRED'
                WHEN macd_hist >= COALESCE(prev_macd_hist, macd_hist)
                 AND prev_macd_hist >= COALESCE(prev2_macd_hist, prev_macd_hist)
                    THEN 'MOMENTUM_RESEARCH'
                ELSE 'FORMING_RESEARCH'
            END AS opportunity_lane,
            ROUND(
                COALESCE(return_21d, 0) * 0.35
              + COALESCE(return_63d, 0) * 0.25
              + COALESCE(return_5d, 0) * 0.20
              + COALESCE(macd_hist - prev_macd_hist, 0) * 0.10
              + COALESCE((close / NULLIF(sma_50, 0)) - 1, 0) * 0.10
              - MAX(COALESCE((close / NULLIF(ema_20, 0)) - 1 - 0.04, 0), 0) * 1.50
              - MAX(COALESCE(atr_pct_14 - 0.05, 0), 0) * 0.50,
                4
            ) AS setup_score
        FROM latest
        WHERE date = ?
          {status_clause}
          AND close >= ?
          AND dollar_volume >= ?
          AND rsi_14 BETWEEN ? AND ?
          AND close > sma_50
          AND close > sma_200
          AND macd_hist >= COALESCE(prev_macd_hist, macd_hist)
          {macd_clause}
          {scope_clause}
        ORDER BY
            CASE
                WHEN ((close / NULLIF(ema_20, 0)) - 1) > 0.08
                  OR (((close / NULLIF(ema_20, 0)) - 1) / NULLIF(atr_pct_14, 0)) > 2.0
                    THEN 1
                ELSE 0
            END,
            setup_score DESC,
            dollar_volume DESC
        LIMIT ?
        """,
        params,
    ).fetchall()
    return [dict(row) for row in rows]


def write_csv(rows: list[dict[str, Any]], output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = list(rows[0].keys()) if rows else []
    with output_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        if fieldnames:
            writer.writeheader()
            writer.writerows(rows)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Query an operational market DB for rotation and swing candidates.")
    parser.add_argument("--db", required=True, help="Path to us_market_5y.db or a sector database.")
    parser.add_argument(
        "--mode",
        choices=("summary", "sectors", "candidates", "references", "webull-options", "webull-futures"),
        default="candidates",
    )
    parser.add_argument("--limit", type=int, default=25)
    parser.add_argument("--sectors", help="Comma-separated sector names to include.")
    parser.add_argument("--tickers", help="Comma-separated tickers to include.")
    parser.add_argument("--min-dollar-volume", type=float, default=DEFAULT_MIN_DOLLAR_VOLUME)
    parser.add_argument("--min-price", type=float, default=10)
    parser.add_argument("--rsi-min", type=float, default=25)
    parser.add_argument("--rsi-max", type=float, default=65)
    parser.add_argument("--allow-negative-macd-hist", action="store_true")
    parser.add_argument("--csv-out", help="Optional CSV output path for sector/candidate rows.")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    db_path = Path(args.db)
    if not db_path.exists():
        print(json.dumps({"status": "error", "error": f"DB not found: {db_path}"}, indent=2))
        sys.exit(2)

    with connect(db_path) as conn:
        if args.mode == "summary":
            payload: dict[str, Any] = {"status": "ok", "summary": market_summary(conn)}
            rows: list[dict[str, Any]] = []
        elif args.mode == "sectors":
            rows = sector_rotation(conn, args.limit)
            payload = {"status": "ok", "summary": market_summary(conn), "sectors": rows}
        elif args.mode == "references":
            rows = reference_instruments(conn, args.limit)
            payload = {"status": "ok", "references": rows}
        elif args.mode == "webull-options":
            rows = webull_options(conn, args.limit, parse_list(args.tickers))
            payload = {"status": "ok", "webull_options": rows}
        elif args.mode == "webull-futures":
            rows = webull_futures(conn, args.limit)
            payload = {"status": "ok", "webull_futures": rows}
        else:
            rows = candidates(
                conn,
                limit=args.limit,
                sectors=parse_list(args.sectors),
                tickers=parse_list(args.tickers),
                min_dollar_volume=args.min_dollar_volume,
                min_price=args.min_price,
                rsi_min=args.rsi_min,
                rsi_max=args.rsi_max,
                require_positive_macd_hist=not args.allow_negative_macd_hist,
            )
            payload = {
                "status": "ok",
                "summary": market_summary(conn),
                "filters": {
                    "min_dollar_volume": args.min_dollar_volume,
                    "min_price": args.min_price,
                    "rsi_min": args.rsi_min,
                    "rsi_max": args.rsi_max,
                    "require_positive_macd_hist": not args.allow_negative_macd_hist,
                    "sectors": parse_list(args.sectors),
                    "tickers": parse_list(args.tickers),
                },
                "candidates": rows,
            }

    if args.csv_out and rows:
        write_csv(rows, Path(args.csv_out))
        payload["csv_out"] = args.csv_out
    print(json.dumps(payload, indent=2, default=str))


if __name__ == "__main__":
    main()
