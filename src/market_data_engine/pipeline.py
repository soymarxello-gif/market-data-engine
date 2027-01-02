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


def target_session_date(now_utc: datetime | None = None) -> str:
    """Latest XNYS session whose daily bar is final (close + 20 min grace)."""
    from zoneinfo import ZoneInfo

    import exchange_calendars as xcals

    now = now_utc or datetime.now(UTC)
    calendar = xcals.get_calendar("XNYS")
    local_date = now.astimezone(ZoneInfo("America/New_York")).date()
    stamp = pd.Timestamp(local_date)
    if calendar.is_session(stamp):
        close = calendar.session_close(stamp).to_pydatetime()
        if now >= close + timedelta(minutes=20):
            return local_date.isoformat()
        return calendar.previous_session(stamp).date().isoformat()
    return calendar.date_to_session(stamp, direction="previous").date().isoformat()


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
            as_of_date = target_session_date()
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
    """H4: drop an unadjusted fallback bar only when that same ticker+date has an adjusted bar.

    Never removes history wholesale: a Stooq bar survives unless an adjusted bar
    exists for the exact same session.
    """
    placeholders = ",".join("?" for _ in UNADJUSTED_BAR_SOURCES)
    cursor = conn.execute(
        f"""
        DELETE FROM daily_bars
        WHERE source IN ({placeholders})
          AND EXISTS (
              SELECT 1 FROM daily_bars AS preferred
              WHERE preferred.ticker = daily_bars.ticker
                AND preferred.date = daily_bars.date
                AND preferred.source <> daily_bars.source
                AND preferred.adjusted_close IS NOT NULL
          )
        """,
        UNADJUSTED_BAR_SOURCES,
    )
    return cursor.rowcount


def purge_unadjusted_overlaps(db_path: str | Path) -> int:
    """H4: remove unadjusted fallback bars that duplicate an adjusted bar (same ticker+date)."""
    with connect(db_path) as conn:
        return _delete_unadjusted_overlaps(conn)


def replace_daily_bars(db_path: str | Path, bars: pd.DataFrame, source: str = "yahoo") -> int:
    """Full refresh: validate everything first, then replace the ticker's series.

    N3: never mixes adjustment bases. If the batch carries any blocking quality issue
    it raises DataQualityError and the previous series is kept untouched.
    """
    df = bars.copy()
    blocking = [issue for issue in validate_bars(df) if issue.get("severity") == "error"]
    if blocking:
        raise DataQualityError(blocking)
    tickers = sorted(set(df["ticker"].astype(str)))
    placeholders = ",".join("?" for _ in tickers)
    with connect(db_path) as conn:
        conn.execute(
            f"DELETE FROM daily_bars WHERE source=? AND ticker IN ({placeholders})",  # nosec B608
            (source, *tickers),
        )
    return store_daily_bars(db_path, df, source=source)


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
        # H4: unadjusted fallback bars never duplicate an adjusted bar of the same session.
        removed = _delete_unadjusted_overlaps(conn)
        tickers = sorted({str(record[0]) for record in records})
        placeholders = ",".join("?" for _ in tickers)
        stored = {
            str(row[0]): str(row[1])[:10]
            for row in conn.execute(
                f"SELECT ticker, MAX(date) FROM daily_bars WHERE ticker IN ({placeholders}) GROUP BY ticker",  # nosec B608
                tickers,
            )
        }
        # N2: last_bar_date reflects what is actually stored, not what the batch claimed.
        conn.executemany(
            """
            UPDATE assets
            SET data_status=?, historical_source=?, last_bar_date=?, updated_at=CURRENT_TIMESTAMP
            WHERE ticker=?
            """,
            [
                ("ok" if stored.get(ticker) else "no_bars", source, stored.get(ticker), ticker.upper())
                for ticker in tickers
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
        written = len(records) - (removed if source in UNADJUSTED_BAR_SOURCES else 0)
        conn.execute(
            """
            UPDATE etl_runs
            SET finished_at=CURRENT_TIMESTAMP, status='finished', rows_written=?, notes=?
            WHERE run_id=?
            """,
            (
                written,
                f"quality_events={len(issues)}; quarantined={len(quarantined)}; overlap_removed={removed}",
                run_id,
            ),
        )
    return written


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
    replace_series: bool = False,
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
        "corporate_action_full_refreshes": 0,
        "source_recovery_full_refreshes": 0,
        "series_replaced": 0,
    }
    with connect(db_path) as conn:
        conn.execute(
            "INSERT INTO etl_runs(run_id, job_name, source, rows_read, notes) VALUES (?, ?, ?, ?, ?)",
            (
                run_id,
                "backfill_history",
                source,
                len(selected),
                f"start={start.isoformat()}, end={end.isoformat()}, fallback={fallback_source}, "
                f"replace_series={replace_series}",
            ),
        )

    with ThreadPoolExecutor(max_workers=max(1, workers)) as executor:
        futures = {
            executor.submit(_fetch_history_with_fallback, ticker, source, fallback_source, start, end): ticker
            for ticker in selected
        }
        processed = 0
        for future in as_completed(futures):
            ticker = futures[future]
            processed += 1
            try:
                effective_source, bars, fallback_used, error = future.result()
                if fallback_used:
                    stats["fallback_used"] += 1
                if error:
                    _log_quality_event(db_path, run_id, ticker, None, "error", "fetch_failed", error)
                    _mark_asset_data_status(db_path, ticker, "fetch_failed", None, None)
                    stats["tickers_failed"] += 1
                    continue
                if bars.empty:
                    _log_quality_event(db_path, run_id, ticker, None, "warning", "no_bars", "No daily bars returned.")
                    _mark_asset_data_status(db_path, ticker, "no_bars", None, None)
                    stats["tickers_failed"] += 1
                    continue

                # N2: recovering the primary (adjusted) source after a fallback rebuilds 5y.
                previous_source = _asset_historical_source(db_path, ticker)
                recovered = (
                    effective_source == source
                    and previous_source in UNADJUSTED_BAR_SOURCES
                    and not fallback_used
                )
                has_new_action = lookback_days is not None and _contains_unrecorded_corporate_action(
                    db_path, ticker, bars
                )
                if not replace_series and (recovered or has_new_action):
                    full_start = end - timedelta(days=round(lookback_years * 365.25) + 30)
                    (
                        effective_source,
                        bars,
                        full_fallback_used,
                        full_error,
                    ) = _fetch_history_with_fallback(
                        ticker,
                        source,
                        fallback_source,
                        full_start,
                        end,
                    )
                    if full_fallback_used and not fallback_used:
                        stats["fallback_used"] += 1
                    if full_error or bars.empty:
                        message = full_error or "Full refresh after corporate action returned no bars."
                        _log_quality_event(
                            db_path,
                            run_id,
                            ticker,
                            None,
                            "error",
                            "corporate_action_refresh_failed",
                            message,
                        )
                        _mark_asset_data_status(db_path, ticker, "fetch_failed", None, None)
                        stats["tickers_failed"] += 1
                        continue
                    try:
                        written = replace_daily_bars(db_path, bars, source=effective_source)
                    except DataQualityError as exc:
                        # N3: invalid full refresh -> keep the previous series, flag the ticker.
                        _log_quality_event(
                            db_path,
                            run_id,
                            ticker,
                            None,
                            "error",
                            "corporate_action_refresh_failed",
                            f"invalid_full_refresh_bars: {exc}",
                        )
                        _mark_asset_data_status(db_path, ticker, "fetch_failed", None, None)
                        stats["tickers_failed"] += 1
                        continue
                    if recovered:
                        stats["source_recovery_full_refreshes"] += 1
                    else:
                        stats["corporate_action_full_refreshes"] += 1
                    last_bar = _asset_last_bar_date(db_path, ticker)
                    _mark_asset_data_status(
                        db_path, ticker, "ok" if last_bar else "no_bars", effective_source, last_bar
                    )
                    stats["rows_written"] += written
                    stats["tickers_loaded"] += 1
                    continue

                if replace_series:
                    # One-off repair (N2/N3): validate first and swap the whole series.
                    try:
                        written = replace_daily_bars(db_path, bars, source=effective_source)
                    except DataQualityError as exc:
                        _log_quality_event(
                            db_path,
                            run_id,
                            ticker,
                            None,
                            "error",
                            "replace_series_rejected",
                            f"invalid_bars: {exc}",
                        )
                        _mark_asset_data_status(db_path, ticker, "fetch_failed", None, None)
                        stats["tickers_failed"] += 1
                        continue
                    stats["series_replaced"] += 1
                else:
                    written = store_daily_bars(db_path, bars, source=effective_source)
                last_bar = _asset_last_bar_date(db_path, ticker)
                _mark_asset_data_status(
                    db_path, ticker, "ok" if last_bar else "no_bars", effective_source, last_bar
                )
                stats["rows_written"] += written
                stats["tickers_loaded"] += 1
            except Exception as exc:  # Defensive ETL logging for one-symbol failures.
                _log_quality_event(db_path, run_id, ticker, None, "error", "backfill_unhandled", str(exc))
                _mark_asset_data_status(db_path, ticker, "fetch_failed", None, None)
                stats["tickers_failed"] += 1
            if progress_every and processed % progress_every == 0:
                print(
                    (
                        f"backfill progress {processed}/{len(selected)} "
                        f"loaded={stats['tickers_loaded']} failed={stats['tickers_failed']} "
                        f"rows={stats['rows_written']}"
                    ),
                    file=sys.stderr,
                    flush=True,
                )

    with connect(db_path) as conn:
        conn.execute(
            """
            UPDATE etl_runs
            SET finished_at=CURRENT_TIMESTAMP, status=?, rows_written=?, notes=?
            WHERE run_id=?
            """,
            (
                "finished_with_errors" if stats["tickers_failed"] else "finished",
                stats["rows_written"],
                json_dumps_compact(stats),
                run_id,
            ),
        )
    return stats


def summarize(db_path: str | Path) -> dict[str, int]:
    with connect(db_path) as conn:
        return {
            "assets": conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0],
            "assets_with_history": conn.execute("SELECT COUNT(*) FROM assets WHERE data_status = 'ok'").fetchone()[0],
            "daily_bars": conn.execute("SELECT COUNT(*) FROM daily_bars").fetchone()[0],
            "quality_events": conn.execute("SELECT COUNT(*) FROM quality_events").fetchone()[0],
            "corporate_actions": conn.execute("SELECT COUNT(*) FROM corporate_actions").fetchone()[0],
            "universe_snapshots": conn.execute("SELECT COUNT(*) FROM universe_runs").fetchone()[0],
        }


def _select_active_tickers(
    db_path: str | Path,
    *,
    tickers: list[str] | None = None,
    limit: int | None = None,
    skip_existing: bool = False,
) -> list[str]:
    params: list[object] = []
    where = "WHERE is_active = 1"
    if skip_existing:
        where += " AND COALESCE(data_status, 'unknown') != 'ok'"
    if tickers:
        placeholders = ",".join(["?"] * len(tickers))
        where += f" AND ticker IN ({placeholders})"
        params.extend(ticker.upper().strip() for ticker in tickers)
    query = f"SELECT ticker FROM assets {where} ORDER BY ticker"
    if limit:
        query += " LIMIT ?"
        params.append(limit)
    with connect(db_path) as conn:
        return [row[0] for row in conn.execute(query, params).fetchall()]


def _fetch_history_with_fallback(
    ticker: str,
    source: str,
    fallback_source: str | None,
    start: date,
    end: date,
) -> tuple[str, pd.DataFrame, bool, str | None]:
    try:
        bars = fetch_daily_bars(ticker, source=source, start=start, end=end)
        if not bars.empty or not fallback_source:
            return source, bars, False, None
    except (SourceError, ValueError) as exc:
        if not fallback_source:
            return source, pd.DataFrame(), False, str(exc)

    try:
        fallback_bars = fetch_daily_bars(ticker, source=fallback_source, start=start, end=end)
        return fallback_source, fallback_bars, True, None
    except (SourceError, ValueError) as fallback_exc:
        return fallback_source, pd.DataFrame(), True, str(fallback_exc)


def _asset_historical_source(db_path: str | Path, ticker: str) -> str | None:
    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT historical_source FROM assets WHERE ticker=?", (ticker.upper(),)
        ).fetchone()
    return row[0] if row else None


def _asset_last_bar_date(db_path: str | Path, ticker: str) -> str | None:
    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT last_bar_date FROM assets WHERE ticker=?", (ticker.upper(),)
        ).fetchone()
    return row[0] if row else None


def _contains_unrecorded_corporate_action(
    db_path: str | Path,
    ticker: str,
    bars: pd.DataFrame,
    *,
    action_types: tuple[str, ...] = ("split", "dividend"),
) -> bool:
    actions = [
        action
        for action in bars.attrs.get("corporate_actions", [])
        if str(action.get("action_type", "")).lower() in action_types
    ]
    if not actions:
        return False
    with connect(db_path) as conn:
        for action in actions:
            exists = conn.execute(
                """
                SELECT 1 FROM corporate_actions
                WHERE ticker=? AND action_date=? AND action_type=? AND source=?
                LIMIT 1
                """,
                (
                    ticker.upper(),
                    action.get("action_date"),
                    str(action.get("action_type", "")).lower(),
                    action.get("source", "yahoo"),
                ),
            ).fetchone()
            if not exists:
                return True
    return False


def _contains_unrecorded_split(db_path: str | Path, ticker: str, bars: pd.DataFrame) -> bool:
    return _contains_unrecorded_corporate_action(db_path, ticker, bars, action_types=("split",))


def _log_quality_event(
    db_path: str | Path,
    run_id: str,
    ticker: str | None,
    event_date: str | None,
    severity: str,
    code: str,
    message: str,
) -> None:
    with connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO quality_events(run_id, ticker, date, severity, code, message)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (run_id, ticker, event_date, severity, code, message[:500]),
        )


def _mark_asset_data_status(
    db_path: str | Path,
    ticker: str,
    status: str,
    source: str | None,
    last_bar_date: str | None,
) -> None:
    with connect(db_path) as conn:
        if status == "ok":
            conn.execute(
                """
                UPDATE assets
                SET data_status=?, historical_source=?, last_bar_date=?, updated_at=CURRENT_TIMESTAMP
                WHERE ticker=?
                """,
                (status, source, last_bar_date, ticker),
            )
        else:
            conn.execute(
                """
                UPDATE assets
                SET data_status=?,
                    historical_source=COALESCE(historical_source, ?),
                    last_bar_date=COALESCE(last_bar_date, ?),
                    updated_at=CURRENT_TIMESTAMP
                WHERE ticker=?
                """,
                (status, source, last_bar_date, ticker),
            )


def json_dumps_compact(value: dict) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def generate_sample(db_path: str | Path) -> dict[str, int]:
    init_db(db_path)
    dates = pd.bdate_range(end=pd.Timestamp("2026-07-24"), periods=320)
    assets = pd.DataFrame(
        [
            {
                "ticker": "AAPL",
                "name": "Apple Inc",
                "asset_type": "stock",
                "exchange": "NASDAQ",
                "sector": "Technology",
                "industry": "Consumer Electronics",
                "market_cap": 3_000_000_000_000,
                "country": "US",
                "currency": "USD",
                "is_active": True,
            },
            {
                "ticker": "ASML",
                "name": "ASML Holding NV ADR",
                "asset_type": "adr",
                "exchange": "NASDAQ",
                "sector": "Technology",
                "industry": "Semiconductor Equipment",
                "market_cap": 350_000_000_000,
                "country": "NL",
                "currency": "USD",
                "is_active": True,
            },
        ]
    )
    tmp = Path(db_path).with_suffix(".sample")
    tmp.mkdir(parents=True, exist_ok=True)
    assets_csv = tmp / "assets.csv"
    bars_csv = tmp / "bars.csv"
    assets.to_csv(assets_csv, index=False)

    rows = []
    for ticker, base in [("AAPL", 190.0), ("ASML", 720.0)]:
        for i, date in enumerate(dates):
            drift = i * (0.05 if ticker == "AAPL" else 0.11)
            wave = np.sin(i / 11) * (3 if ticker == "AAPL" else 12)
            close = base + drift + wave
            high = close * 1.012
            low = close * 0.988
            open_ = (high + low) / 2
            rows.append(
                {
                    "ticker": ticker,
                    "date": date.strftime("%Y-%m-%d"),
                    "open": round(open_, 2),
                    "high": round(high, 2),
                    "low": round(low, 2),
                    "close": round(close, 2),
                    "adjusted_close": round(close, 2),
                    "volume": 50_000_000 if ticker == "AAPL" else 900_000,
                    "vwap": round(close, 2),
                }
            )
    pd.DataFrame(rows).to_csv(bars_csv, index=False)

    loaded_assets = load_assets(db_path, assets_csv)
    loaded_bars = load_daily_bars(db_path, bars_csv, source="sample")
    return {
        "assets": loaded_assets,
        "daily_bars": loaded_bars,
    }
