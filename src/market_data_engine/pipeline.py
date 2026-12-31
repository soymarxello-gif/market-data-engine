from __future__ import annotations

import json
import re
import sqlite3
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from .db import connect, init_db
from .quality import DataQualityError, validate_bars
from .sources import SourceError, fetch_daily_bars, fetch_tradingview_universe
from .universe import filter_universe

UNADJUSTED_BAR_SOURCES = ("stooq",)


def _run_id() -> str:
    return uuid.uuid4().hex[:16]


def upsert_assets(
    db_path: str | Path,
    assets: pd.DataFrame,
    *,
    source: str = "dataframe",
    min_market_cap: float = 2_500_000_000,
) -> int:
    df = filter_universe(assets, min_market_cap=min_market_cap)
    records = [
        (
            row.ticker,
            row.name,
            row.asset_type,
            row.exchange,
            row.sector,
            row.industry,
            row.country,
            row.currency,
            int(bool(row.is_active)),
        )
        for row in df.itertuples(index=False)
    ]
    with connect(db_path) as conn:
        conn.executemany(
            """
            INSERT INTO assets (
                ticker, name, asset_type, exchange, sector, industry,
                country, currency, is_active, universe_source, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(ticker) DO UPDATE SET
                name=excluded.name,
                asset_type=excluded.asset_type,
                exchange=excluded.exchange,
                sector=excluded.sector,
                industry=excluded.industry,
                country=excluded.country,
                currency=excluded.currency,
                is_active=excluded.is_active,
                universe_source=excluded.universe_source,
                updated_at=CURRENT_TIMESTAMP
            """,
            [record + (source,) for record in records],
        )
        if "market_cap" in df.columns:
            as_of_date = datetime.now(UTC).strftime("%Y-%m-%d")
            fundamentals = [
                (row.ticker, as_of_date, row.market_cap, source)
                for row in df.itertuples(index=False)
                if pd.notna(row.market_cap)
            ]
            conn.executemany(
                """
                INSERT OR REPLACE INTO fundamentals_snapshot
                    (ticker, as_of_date, market_cap, source)
                VALUES (?, ?, ?, ?)
                """,
                fundamentals,
            )
    return len(records)


def load_assets(db_path: str | Path, assets_csv: str | Path) -> int:
    df = pd.read_csv(assets_csv)
    return upsert_assets(db_path, df, source="csv")


def _delete_unadjusted_overlaps(conn) -> int:
    """Delete unadjusted fallback rows for any ticker that already has adjusted history."""
    placeholders = ",".join("?" for _ in UNADJUSTED_BAR_SOURCES)
    cursor = conn.execute(
        f"""
        DELETE FROM daily_bars
        WHERE source IN ({placeholders})
          AND EXISTS (
              SELECT 1 FROM daily_bars AS preferred
              WHERE preferred.ticker = daily_bars.ticker
                AND preferred.source <> daily_bars.source
                AND preferred.adjusted_close IS NOT NULL
          )
        """,
        UNADJUSTED_BAR_SOURCES,
    )
    return cursor.rowcount


def purge_unadjusted_overlaps(db_path: str | Path) -> int:
    """H4: remove unadjusted fallback rows that coexist with adjusted history."""
    with connect(db_path) as conn:
        return _delete_unadjusted_overlaps(conn)


def store_daily_bars(db_path: str | Path, bars: pd.DataFrame, source: str = "csv") -> int:
    df = bars.copy()
    issues = validate_bars(df)
    blocking_issues = [issue for issue in issues if issue.get("severity") == "error"]
    run_id = _run_id()

    # H7: quarantine offending rows instead of rejecting the whole ticker batch.
    quarantined = {
        (str(issue.get("ticker") or ""), str(issue.get("date") or "")[:10])
        for issue in blocking_issues
        if issue.get("ticker") and issue.get("date")
    }
    global_errors = [
        issue for issue in blocking_issues if not (issue.get("ticker") and issue.get("date"))
    ]

    with connect(db_path) as conn:
        conn.execute(
            "INSERT INTO etl_runs(run_id, job_name, source, rows_read) VALUES (?, ?, ?, ?)",
            (run_id, "store_daily_bars", source, len(df)),
        )
        for issue in issues:
            conn.execute(
                """
                INSERT INTO quality_events(run_id, ticker, date, severity, code, message)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    issue.get("ticker"),
                    issue.get("date"),
                    issue["severity"],
                    issue["code"],
                    issue["message"],
                ),
            )
        if global_errors:
            conn.execute(
                """
                UPDATE etl_runs
                SET finished_at=CURRENT_TIMESTAMP, status='rejected_quality', rows_written=0, notes=?
                WHERE run_id=?
                """,
                (f"blocking_quality_events={len(global_errors)}", run_id),
            )

    if global_errors:
        raise DataQualityError(global_errors)

    if quarantined:
        keys = list(zip(df["ticker"].astype(str), df["date"].astype(str).str[:10]))
        keep = [key not in quarantined for key in keys]
        df = df.loc[keep].reset_index(drop=True)
        if df.empty:
            with connect(db_path) as conn:
                conn.execute(
                    """
                    UPDATE etl_runs
                    SET finished_at=CURRENT_TIMESTAMP, status='rejected_quality', rows_written=0, notes=?
                    WHERE run_id=?
                    """,
                    (f"quarantined_bars={len(quarantined)}", run_id),
                )
            raise DataQualityError(blocking_issues)

    records = []
    for row in df.itertuples(index=False):
        records.append(
            (
                row.ticker,
                str(row.date)[:10],
                float(row.open),
                float(row.high),
                float(row.low),
                float(row.close),
                float(row.adjusted_close) if hasattr(row, "adjusted_close") and pd.notna(row.adjusted_close) else None,
                float(row.volume),
                float(row.vwap) if hasattr(row, "vwap") and pd.notna(row.vwap) else None,
                source,
            )
        )
    with connect(db_path) as conn:
        conn.executemany(
            """
            INSERT INTO daily_bars (
                ticker, date, open, high, low, close, adjusted_close,
                volume, vwap, source, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(ticker, date, source) DO UPDATE SET
                open=excluded.open,
                high=excluded.high,
                low=excluded.low,
                close=excluded.close,
                adjusted_close=excluded.adjusted_close,
                volume=excluded.volume,
                vwap=excluded.vwap,
                updated_at=CURRENT_TIMESTAMP
            """,
            records,
        )
        # H4: unadjusted fallback rows must never coexist with adjusted history.
        _delete_unadjusted_overlaps(conn)
        latest_by_ticker = (
            df.assign(date=df["date"].astype(str).str[:10])
            .groupby("ticker", as_index=False)["date"]
            .max()
        )
        conn.executemany(
            """
            UPDATE assets
            SET data_status='ok', historical_source=?, last_bar_date=?, updated_at=CURRENT_TIMESTAMP
            WHERE ticker=?
            """,
            [
                (source, str(row.date)[:10], str(row.ticker).upper())
                for row in latest_by_ticker.itertuples(index=False)
            ],
        )
        actions = bars.attrs.get("corporate_actions", [])
        conn.executemany(
            """
            INSERT INTO corporate_actions (
                ticker, action_date, action_type, value, numerator, denominator, source
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(ticker, action_date, action_type, source) DO UPDATE SET
                value=excluded.value,
                numerator=excluded.numerator,
                denominator=excluded.denominator
            """,
            [
                (
                    action["ticker"],
                    action["action_date"],
                    action["action_type"],
                    action.get("value"),
                    action.get("numerator"),
                    action.get("denominator"),
                    action.get("source", source),
                )
                for action in actions
            ],
        )
        conn.execute(
            """
            UPDATE etl_runs
            SET finished_at=CURRENT_TIMESTAMP, status='finished', rows_written=?, notes=?
            WHERE run_id=?
            """,
            (len(records), f"quality_events={len(issues)}; quarantined={len(quarantined)}", run_id),
        )
    return len(records)


def load_daily_bars(db_path: str | Path, bars_csv: str | Path, source: str = "csv") -> int:
    df = pd.read_csv(bars_csv)
    return store_daily_bars(db_path, df, source=source)


def fetch_and_store_universe(
    db_path: str | Path,
    *,
    source: str = "tradingview",
    min_market_cap: float = 2_500_000_000,
    max_rows: int = 8000,
) -> int:
    init_db(db_path)
    normalized = source.lower().strip()
    if normalized not in {"tradingview", "tradingview_screener"}:
        raise ValueError(f"Unsupported universe source: {source}")
    assets = fetch_tradingview_universe(min_market_cap=min_market_cap, max_rows=max_rows)
    rows_received = int(assets.attrs.get("rows_received", len(assets)))
    is_complete = bool(assets.attrs.get("is_complete", False))
    eligible = filter_universe(assets, min_market_cap=min_market_cap)
    loaded = upsert_assets(
        db_path,
        eligible,
        source="tradingview_screener",
        min_market_cap=min_market_cap,
    )
    snapshot_run_id = _store_universe_snapshot(
        db_path,
        eligible,
        source="tradingview_screener",
        rows_received=rows_received,
        is_complete=is_complete,
    )
    eligible_tickers = set(eligible["ticker"].astype(str))
    for ticker in assets.loc[~assets["ticker"].astype(str).isin(eligible_tickers), "ticker"].astype(str):
        if "/" in ticker or not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]*", ticker):
            _log_quality_event(
                db_path,
                snapshot_run_id,
                ticker,
                None,
                "warning",
                "unsupported_provider_symbol",
                "Excluded from provider downloads: symbol contains unsupported characters.",
            )
    return loaded


def _store_universe_snapshot(
    db_path: str | Path,
    assets: pd.DataFrame,
    *,
    source: str,
    rows_received: int,
    is_complete: bool,
    as_of_date: str | None = None,
) -> str:
    run_id = _run_id()
    snapshot_date = as_of_date or datetime.now(UTC).strftime("%Y-%m-%d")
    records = [
        (
            run_id,
            str(row.ticker),
            snapshot_date,
            None if pd.isna(row.market_cap) else float(row.market_cap),
            source,
        )
        for row in assets.itertuples(index=False)
    ]
    with connect(db_path) as conn:
        previous_complete = conn.execute(
            """
            SELECT run_id
            FROM universe_runs
            WHERE source=? AND is_complete=1
            ORDER BY as_of_date DESC, created_at DESC, run_id DESC
            LIMIT 1
            """,
            (source,),
        ).fetchone()
        conn.execute(
            """
            INSERT INTO universe_runs (
                run_id, as_of_date, source, rows_received, rows_eligible, is_complete
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (run_id, snapshot_date, source, rows_received, len(records), int(is_complete)),
        )
        conn.executemany(
            """
            INSERT INTO universe_snapshots (run_id, ticker, as_of_date, market_cap, source)
            VALUES (?, ?, ?, ?, ?)
            """,
            records,
        )
        if is_complete and previous_complete:
            snapshot_tickers = [record[1] for record in records]
            if snapshot_tickers:
                placeholders = ",".join("?" for _ in snapshot_tickers)
                conn.execute(
                    f"""
                    UPDATE assets
                    SET is_active=0, updated_at=CURRENT_TIMESTAMP
                    WHERE universe_source=?
                      AND ticker NOT IN ({placeholders})
                      AND ticker NOT IN (
                          SELECT ticker FROM universe_snapshots WHERE run_id=?
                      )
                    """,
                    (source, *snapshot_tickers, previous_complete["run_id"]),
                )
            else:
                conn.execute(
                    """
                    UPDATE assets
                    SET is_active=0, updated_at=CURRENT_TIMESTAMP
                    WHERE universe_source=?
                      AND ticker NOT IN (
                          SELECT ticker FROM universe_snapshots WHERE run_id=?
                      )
                    """,
                    (source, previous_complete["run_id"]),
                )
    return run_id


def backfill_history(
    db_path: str | Path,
    *,
    source: str = "yahoo",
    fallback_source: str | None = "stooq",
    lookback_years: int = 5,
    lookback_days: int | None = None,
    end_date: str | None = None,
    ticker_limit: int | None = None,
    tickers: list[str] | None = None,
    workers: int = 4,
    progress_every: int = 0,
    skip_existing: bool = True,
) -> dict[str, int]:
    init_db(db_path)
    end = date.fromisoformat(end_date) if end_date else datetime.now(UTC).date()
    window_days = lookback_days if lookback_days is not None else round(lookback_years * 365.25) + 30
    start = end - timedelta(days=window_days)
    selected = _select_active_tickers(
        db_path,
        tickers=tickers,
        limit=ticker_limit,
        skip_existing=skip_existing,
    )
    run_id = _run_id()
    stats = {
        "tickers_selected": len(selected),
        "tickers_loaded": 0,
        "tickers_failed": 0,
        "rows_written": 0,
        "fallback_used": 0,
        "corporate_action_full_refreshes": 
