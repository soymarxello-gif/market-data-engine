from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import exchange_calendars as xcals
import numpy as np
import pandas as pd


SCHEMA_VERSION = 1
MARKET_FILE = "latest_market_snapshot.csv"
OPTIONS_FILE = "latest_webull_options_snapshot.csv"
FUTURES_FILE = "latest_webull_futures_snapshot.csv"
MAX_MARKET_SIZE_BYTES = 25 * 1024 * 1024


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def normalize_timestamp(value: Any) -> str | None:
    if value is None or pd.isna(value):
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        numeric = float(text)
    except ValueError:
        numeric = None
    if numeric is not None:
        unit = "ms" if abs(numeric) >= 100_000_000_000 else "s"
        parsed = pd.to_datetime(numeric, unit=unit, utc=True, errors="coerce")
    else:
        parsed = pd.to_datetime(text, utc=True, errors="coerce")
    if pd.isna(parsed):
        return text
    return parsed.isoformat().replace("+00:00", "Z")


def last_completed_week_end(latest_market_date: str) -> pd.Timestamp:
    """Return the Friday label for the latest fully completed XNYS week."""
    latest = pd.Timestamp(latest_market_date).normalize()
    period = latest.to_period("W-FRI")
    calendar = xcals.get_calendar("XNYS")
    sessions = calendar.sessions_in_range(period.start_time.normalize(), period.end_time.normalize())
    if len(sessions):
        final_session = pd.Timestamp(sessions[-1]).tz_localize(None).normalize()
        if latest >= final_session:
            return period.end_time.normalize()
    return (period - 1).end_time.normalize()


def weekly_macd(bars: pd.DataFrame, latest_market_date: str) -> pd.DataFrame:
    columns = [
        "ticker",
        "weekly_period_end",
        "weekly_macd_line",
        "weekly_macd_signal",
        "weekly_macd_hist",
        "weekly_macd_hist_delta",
    ]
    if bars.empty:
        return pd.DataFrame(columns=columns)

    frame = bars.copy()
    frame["date"] = pd.to_datetime(frame["date"])
    raw_close = pd.to_numeric(frame["close"], errors="coerce")
    adjusted = pd.to_numeric(frame["adjusted_close"], errors="coerce")
    frame["analysis_close"] = adjusted.where(adjusted.gt(0), raw_close)
    frame["weekly_period_end"] = frame["date"].dt.to_period("W-FRI").dt.end_time.dt.normalize()
    cutoff = last_completed_week_end(latest_market_date)
    frame = frame.loc[frame["weekly_period_end"] <= cutoff]
    if frame.empty:
        return pd.DataFrame(columns=columns)
    weekly = (
        frame.sort_values(["ticker", "date"])
        .groupby(["ticker", "weekly_period_end"], as_index=False)
        .tail(1)
        .sort_values(["ticker", "weekly_period_end"])
    )

    outputs: list[pd.DataFrame] = []
    for ticker, group in weekly.groupby("ticker", sort=False):
        close = group["analysis_close"].astype(float)
        line = close.ewm(span=12, adjust=False, min_periods=12).mean() - close.ewm(
            span=26, adjust=False, min_periods=26
        ).mean()
        signal = line.ewm(span=9, adjust=False, min_periods=9).mean()
        result = pd.DataFrame(
            {
                "ticker": ticker,
                "weekly_period_end": group["weekly_period_end"].dt.strftime("%Y-%m-%d"),
                "weekly_macd_line": line,
                "weekly_macd_signal": signal,
                "weekly_macd_hist": line - signal,
                "weekly_macd_hist_delta": (line - signal).diff(),
            }
        )
        outputs.append(result.tail(1))
    if not outputs:
        return pd.DataFrame(columns=columns)
    return pd.concat(outputs, ignore_index=True)[columns].replace({np.inf: np.nan, -np.inf: np.nan})


def _market_snapshot(conn: sqlite3.Connection) -> pd.DataFrame:
    latest_market_date = conn.execute("SELECT MAX(date) FROM daily_bars").fetchone()[0]
    if not latest_market_date:
        raise RuntimeError("daily_bars is empty")

    market = pd.read_sql_query(
        """
        WITH ranked_bars AS (
            SELECT b.*,
                   ROW_NUMBER() OVER (
                       PARTITION BY b.ticker
                       ORDER BY b.date DESC,
                                CASE UPPER(b.source) WHEN 'YAHOO' THEN 0 WHEN 'STOOQ' THEN 1 ELSE 2 END,
                                b.updated_at DESC
                   ) AS rn
            FROM daily_bars b
        )
        SELECT
            a.ticker,a.name,a.asset_type,a.exchange,a.sector,a.industry,a.country,a.currency,
            a.data_status,a.universe_source,a.historical_source,a.last_bar_date,
            CASE WHEN r.symbol IS NULL THEN 0 ELSE 1 END AS is_reference,
            r.reference_type,r.canonical_sector,r.industry_group,
            b.date AS as_of_date,b.open,b.high,b.low,b.close,b.adjusted_close,b.volume,b.vwap,
            b.source AS bar_source,
            i.dollar_volume,i.return_1d,i.return_5d,i.return_21d,i.return_63d,i.return_126d,i.return_252d,
            i.sma_20,i.sma_50,i.sma_150,i.sma_200,i.ema_20,i.rsi_14,
            i.macd_line,i.macd_signal,i.macd_hist,i.obv,i.atr_14,i.atr_pct_14,
            i.mom_10,i.mom_20,i.mom_63,i.mom_126,i.mom_252,
            i.rel_volume_20,i.range_pct,i.close_position_in_range,i.adjustment_factor,i.price_basis
        FROM assets a
        LEFT JOIN ranked_bars b ON b.ticker=a.ticker AND b.rn=1
        LEFT JOIN daily_indicators i ON i.ticker=b.ticker AND i.date=b.date
        LEFT JOIN reference_instruments r ON r.symbol=a.ticker AND r.is_active=1
        WHERE a.is_active=1
        ORDER BY a.ticker
        """,
        conn,
    )
    history = pd.read_sql_query(
        """
        WITH ranked AS (
            SELECT ticker,date,close,adjusted_close,
                   ROW_NUMBER() OVER (
                       PARTITION BY ticker,date
                       ORDER BY CASE UPPER(source) WHEN 'YAHOO' THEN 0 WHEN 'STOOQ' THEN 1 ELSE 2 END,
                                updated_at DESC
                   ) rn
            FROM daily_bars
        )
        SELECT ticker,date,close,adjusted_close FROM ranked WHERE rn=1 ORDER BY ticker,date
        """,
        conn,
    )
    weekly = weekly_macd(history, str(latest_market_date))
    market = market.merge(weekly, how="left", on="ticker", validate="one_to_one")
    as_of = pd.to_datetime(market["as_of_date"], errors="coerce")
    latest = pd.Timestamp(latest_market_date)
    market["stale_days"] = (latest - as_of).dt.days.astype("Int64")
    market["is_latest_market_session"] = (as_of == latest).astype(int)
    indicator_columns = ["rsi_14", "macd_hist", "obv", "atr_14", "sma_50", "sma_200"]
    market["missing_core_indicators"] = market[indicator_columns].isna().any(axis=1).astype(int)
    market["quality_status"] = np.select(
        [
            market["as_of_date"].isna(),
            market["missing_core_indicators"].eq(1),
            market["stale_days"].gt(7).fillna(False),
        ],
        ["MISSING_BAR", "MISSING_INDICATORS", "STALE"],
        default="OK",
    )
    invalid = _invalid_ohlcv_mask(market)
    market.loc[invalid, "quality_status"] = "INVALID_OHLCV"
    market["quality_issues"] = np.where(invalid, "incoherent_or_nonfinite_ohlcv", "")
    return market


def _options_snapshot(conn: sqlite3.Connection) -> pd.DataFrame:
    frame = pd.read_sql_query(
        """
        WITH ranked AS (
            SELECT m.*,ROW_NUMBER() OVER(PARTITION BY underlying_symbol ORDER BY as_of_date DESC,updated_at DESC) rn
            FROM webull_option_metrics m
        ), health AS (
            SELECT status AS provider_status,message AS provider_message FROM provider_health
            WHERE provider='WEBULL_OPENAPI'
        )
        SELECT r.symbol AS underlying_symbol,r.name,r.reference_type,r.canonical_sector,r.industry_group,
               m.as_of_date,m.quote_time,m.delayed_minutes,m.spot,m.expiration_count,m.contract_count,
               m.call_volume,m.put_volume,m.put_call_volume_ratio,m.call_open_interest,m.put_open_interest,
               m.put_call_oi_ratio,m.near_call_open_interest,m.near_put_open_interest,m.near_put_call_oi_ratio,
               m.atm_implied_volatility,m.max_call_oi_strike,m.max_put_oi_strike,m.gamma_exposure_proxy,
               m.source,COALESCE(m.data_status,'missing') AS data_status,
               COALESCE(m.notes,h.provider_message,'no snapshot available') AS notes,
               h.provider_status,h.provider_message
        FROM reference_instruments r
        LEFT JOIN ranked m ON m.underlying_symbol=r.symbol AND m.rn=1
        LEFT JOIN health h ON 1=1
        WHERE r.is_active=1 AND r.options_enabled=1
        ORDER BY r.symbol
        """,
        conn,
    )
    frame["quote_time"] = frame["quote_time"].map(normalize_timestamp)
    return frame


def _futures_snapshot(conn: sqlite3.Connection) -> pd.DataFrame:
    frame = pd.read_sql_query(
        """
        WITH health AS (
            SELECT status AS provider_status,message AS provider_message FROM provider_health
            WHERE provider='WEBULL_OPENAPI'
        )
        SELECT r.symbol,r.name,r.industry_group,f.quote_time,f.price,f.open,f.high,f.low,f.pre_close,
               f.change,f.change_ratio,f.volume,f.open_interest,f.delayed_minutes,f.source,
               COALESCE(f.data_status,'missing') AS data_status,
               CASE WHEN f.symbol IS NULL THEN COALESCE(h.provider_message,'no snapshot available') ELSE NULL END AS notes,
               h.provider_status,h.provider_message
        FROM reference_instruments r
        LEFT JOIN webull_futures_snapshots f ON f.symbol=r.symbol
        LEFT JOIN health h ON 1=1
        WHERE r.is_active=1 AND r.reference_type='FUTURES_REFERENCE'
        ORDER BY r.symbol
        """,
        conn,
    )
    frame["quote_time"] = frame["quote_time"].map(normalize_timestamp)
    return frame


def _invalid_ohlcv_mask(frame: pd.DataFrame) -> pd.Series:
    dated = frame["as_of_date"].notna()
    prices = frame[["open", "high", "low", "close"]].apply(pd.to_numeric, errors="coerce")
    volume = pd.to_numeric(frame["volume"], errors="coerce")
    close = prices["close"]
    envelope_tolerance = close.abs().mul(0.001).clip(lower=0.01)
    envelope_upper = prices[["open", "close"]].max(axis=1)
    envelope_lower = prices[["open", "close"]].min(axis=1)
    return dated & (
        ~np.isfinite(prices).all(axis=1)
        | ~np.isfinite(volume)
        | prices.le(0).any(axis=1)
        | volume.lt(0)
        | prices["low"].gt(prices["high"])
        | prices["high"].add(envelope_tolerance).lt(envelope_upper)
        | prices["low"].sub(envelope_tolerance).gt(envelope_lower)
    )


def _validate_market(frame: pd.DataFrame, active_assets: int, max_size: int, output: Path) -> list[str]:
    errors: list[str] = []
    if len(frame) != active_assets:
        errors.append(f"market row count {len(frame)} does not match active assets {active_assets}")
    if frame["ticker"].duplicated().any():
        errors.append("market snapshot has duplicate tickers")
    invalid_ohlc = frame.loc[_invalid_ohlcv_mask(frame)]
    if not invalid_ohlc.empty:
        errors.append(f"market snapshot has {len(invalid_ohlc)} invalid OHLCV rows")
    if output.stat().st_size > max_size:
        errors.append(f"market snapshot exceeds {max_size} bytes")
    reference_counts = frame.loc[frame["is_reference"].eq(1), "reference_type"].value_counts()
    if int(reference_counts.get("SECTOR_ETF", 0)) != 11:
        errors.append("market snapshot does not contain all 11 sector reference ETFs")
    if int(reference_counts.get("INDUSTRY_ETF", 0)) != 14:
        errors.append("market snapshot does not contain all 14 industry reference ETFs")
    return errors


def _metadata(path: Path, frame: pd.DataFrame, date_column: str) -> dict[str, Any]:
    latest = None
    if date_column in frame and frame[date_column].notna().any():
        latest = str(frame.loc[frame[date_column].notna(), date_column].max())
    return {
        "file": path.name,
        "schema_version": SCHEMA_VERSION,
        "rows": len(frame),
        "latest_date": latest,
        "size_bytes": path.stat().st_size,
        "sha256": sha256(path),
    }


def build_snapshots(db_path: Path, output_dir: Path, *, max_market_size: int = MAX_MARKET_SIZE_BYTES) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)) as conn:
        active_assets = int(conn.execute("SELECT COUNT(*) FROM assets WHERE is_active=1").fetchone()[0])
        market = _market_snapshot(conn)
        options = _options_snapshot(conn)
        futures = _futures_snapshot(conn)

    outputs = {
        MARKET_FILE: (market, "as_of_date"),
        OPTIONS_FILE: (options, "as_of_date"),
        FUTURES_FILE: (futures, "quote_time"),
    }
    for filename, (frame, _) in outputs.items():
        frame.to_csv(output_dir / filename, index=False, encoding="utf-8", lineterminator="\n")

    errors = _validate_market(market, active_assets, max_market_size, output_dir / MARKET_FILE)
    if options["underlying_symbol"].duplicated().any():
        errors.append("options snapshot has duplicate underlyings")
    if futures["symbol"].duplicated().any():
        errors.append("futures snapshot has duplicate symbols")
    missing_option_notes = options.loc[options["data_status"].ne("ok"), "notes"].isna().sum()
    missing_futures_notes = futures.loc[futures["data_status"].ne("ok"), "notes"].isna().sum()
    if missing_option_notes:
        errors.append(f"{missing_option_notes} failed option rows lack a reason")
    if missing_futures_notes:
        errors.append(f"{missing_futures_notes} failed futures rows lack a reason")
    report = {
        "status": "ok" if not errors else "error",
        "generated_at": datetime.now(UTC).isoformat(),
        "schema_version": SCHEMA_VERSION,
        "errors": errors,
        "active_assets": active_assets,
        "market_quality_counts": {str(k): int(v) for k, v in market["quality_status"].value_counts().items()},
        "exports": [_metadata(output_dir / filename, frame, date_column) for filename, (frame, date_column) in outputs.items()],
    }
    if errors:
        raise RuntimeError("; ".join(errors))
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Build directly queryable CSV snapshots from the market database.")
    parser.add_argument("--db", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--report", required=True)
    parser.add_argument("--max-market-size-bytes", type=int, default=MAX_MARKET_SIZE_BYTES)
    args = parser.parse_args()
    report = build_snapshots(Path(args.db), Path(args.out_dir), max_market_size=args.max_market_size_bytes)
    report_path = Path(args.report)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
