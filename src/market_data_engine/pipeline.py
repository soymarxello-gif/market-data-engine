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
from .indicators import compute_indicators
from .quality import DataQualityError, validate_bars
from .sources import SourceError, fetch_daily_bars, fetch_tradingview_universe
from .universe import filter_universe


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


def store_daily_bars(db_path: str | Path, bars: pd.DataFrame, source: str = "csv") -> int:
    df = bars.copy()
    issues = validate_bars(df)
    blocking_issues = [issue for issue in issues if issue.get("severity") == "error"]
    run_id = _run_id()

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
        if blocking_issues:
            conn.execute(
                """
                UPDATE etl_runs
                SET finished_at=CURRENT_TIMESTAMP, status='rejected_quality', rows_written=0, notes=?
                WHERE run_id=?
                """,
                (f"blocking_quality_events={len(blocking_issues)}", run_id),
            )

    if blocking_issues:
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
            (len(records), f"quality_events={len(issues)}", run_id),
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
        "corporate_action_full_refreshes": 0,
    }
    with connect(db_path) as conn:
        conn.execute(
            "INSERT INTO etl_runs(run_id, job_name, source, rows_read, notes) VALUES (?, ?, ?, ?, ?)",
            (
                run_id,
                "backfill_history",
                source,
                len(selected),
                f"start={start.isoformat()}, end={end.isoformat()}, fallback={fallback_source}",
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
                if lookback_days is not None and _contains_unrecorded_split(db_path, ticker, bars):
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
                        message = full_error or "Full refresh after split returned no bars."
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
                    stats["corporate_action_full_refreshes"] += 1
                written = store_daily_bars(db_path, bars, source=effective_source)
                _mark_asset_data_status(db_path, ticker, "ok", effective_source, str(bars["date"].max())[:10])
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


def compute_and_store_indicators(
    db_path: str | Path,
    source: str | None = None,
    *,
    incremental_days: int | None = None,
    history_rows: int = 420,
) -> int:
    init_db(db_path)
    where = "WHERE a.is_active = 1"
    params: tuple[object, ...] = ()
    if source:
        where += " AND b.source = ?"
        params = (source,)
    ranked_query = f"""
        WITH ranked_bars AS (
            SELECT
                b.ticker, b.date, b.open, b.high, b.low, b.close,
                b.adjusted_close, b.volume, b.vwap,
                ROW_NUMBER() OVER (
                    PARTITION BY b.ticker, b.date
                    ORDER BY
                        CASE WHEN b.source = a.historical_source THEN 0 ELSE 1 END,
                        b.updated_at DESC,
                        b.source
                ) AS source_rank
            FROM daily_bars b
            JOIN assets a ON a.ticker = b.ticker
            {where}
        ), selected_bars AS (
            SELECT ticker, date, open, high, low, close, adjusted_close, volume, vwap
            FROM ranked_bars
            WHERE source_rank = 1
        )
    """
    if incremental_days is not None:
        query = ranked_query + """
            , bounded_bars AS (
                SELECT *, ROW_NUMBER() OVER (
                    PARTITION BY ticker ORDER BY date DESC
                ) AS history_rank
                FROM selected_bars
            )
            SELECT ticker, date, open, high, low, close, adjusted_close, volume, vwap
            FROM bounded_bars
            WHERE history_rank <= ?
            ORDER BY ticker, date
        """
        params = (*params, max(260, int(history_rows)))
    else:
        query = ranked_query + """
            SELECT ticker, date, open, high, low, close, adjusted_close, volume, vwap
            FROM selected_bars
            ORDER BY ticker, date
        """
    with connect(db_path) as conn:
        bars = pd.read_sql_query(query, conn, params=params)
    if bars.empty:
        return 0

    indicators = compute_indicators(bars)
    if incremental_days is not None and not indicators.empty:
        latest_date = pd.to_datetime(indicators["date"]).max()
        cutoff = latest_date - pd.Timedelta(days=max(1, int(incremental_days)))
        indicators = indicators.loc[pd.to_datetime(indicators["date"]) >= cutoff].copy()
    columns = [
        "ticker", "date", "close", "adjusted_close", "dollar_volume",
        "return_1d", "return_5d", "return_21d", "return_63d", "return_126d", "return_252d",
        "sma_20", "sma_50", "sma_150", "sma_200", "ema_20", "rsi_14",
        "macd_line", "macd_signal", "macd_hist", "obv", "atr_14", "atr_pct_14",
        "mom_10", "mom_20", "mom_63", "mom_126", "mom_252",
        "rel_volume_20", "range_pct", "close_position_in_range",
        "adjustment_factor", "price_basis",
        "stoch_k_14_3_3", "stoch_d_14_3_3",
    ]
    records = [tuple(None if pd.isna(v) else v for v in row) for row in indicators[columns].to_numpy()]

    placeholders = ",".join(["?"] * len(columns))
    update_cols = ", ".join([f"{c}=excluded.{c}" for c in columns[2:]])
    sql = f"""
        INSERT INTO daily_indicators ({",".join(columns)})
        VALUES ({placeholders})
        ON CONFLICT(ticker, date) DO UPDATE SET
            {update_cols},
            computed_at=CURRENT_TIMESTAMP
    """
    with connect(db_path) as conn:
        conn.executemany(sql, records)
    return len(records)


def summarize(db_path: str | Path) -> dict[str, int]:
    with connect(db_path) as conn:
        return {
            "assets": conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0],
            "assets_with_history": conn.execute("SELECT COUNT(*) FROM assets WHERE data_status = 'ok'").fetchone()[0],
            "daily_bars": conn.execute("SELECT COUNT(*) FROM daily_bars").fetchone()[0],
            "daily_indicators": conn.execute("SELECT COUNT(*) FROM daily_indicators").fetchone()[0],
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


def _contains_unrecorded_split(
    db_path: str | Path,
    ticker: str,
    bars: pd.DataFrame,
) -> bool:
    splits = [
        action
        for action in bars.attrs.get("corporate_actions", [])
        if str(action.get("action_type", "")).lower() == "split"
    ]
    if not splits:
        return False
    with connect(db_path) as conn:
        for action in splits:
            exists = conn.execute(
                """
                SELECT 1 FROM corporate_actions
                WHERE ticker=? AND action_date=? AND action_type='split' AND source=?
                LIMIT 1
                """,
                (
                    ticker.upper(),
                    action.get("action_date"),
                    action.get("source", "yahoo"),
                ),
            ).fetchone()
            if not exists:
                return True
    return False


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
    loaded_indicators = compute_and_store_indicators(db_path, source="sample")
    return {
        "assets": loaded_assets,
        "daily_bars": loaded_bars,
        "daily_indicators": loaded_indicators,
    }

