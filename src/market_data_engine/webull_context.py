from __future__ import annotations

import json
import math
import sqlite3
from datetime import UTC, date, datetime, timedelta
from typing import Any, Iterable


def rows_from_payload(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if isinstance(payload, dict):
        for key in ("data", "items", "result", "results", "contracts", "instruments"):
            value = payload.get(key)
            if isinstance(value, list):
                return [row for row in value if isinstance(row, dict)]
    return []


def number(value: Any) -> float | None:
    try:
        output = float(value)
        return output if math.isfinite(output) else None
    except (TypeError, ValueError):
        return None


def select_contracts(
    contracts: Iterable[dict[str, Any]], *, as_of: date, min_dte: int = 3, max_dte: int = 45
) -> list[dict[str, Any]]:
    selected: list[dict[str, Any]] = []
    last_date = as_of + timedelta(days=max_dte)
    first_date = as_of + timedelta(days=min_dte)
    for row in contracts:
        try:
            expiration = date.fromisoformat(str(row.get("expiration_date", ""))[:10])
        except ValueError:
            continue
        if first_date <= expiration <= last_date and str(row.get("status", "")).upper() == "LISTING":
            selected.append(dict(row))
    return selected


def aggregate_option_metrics(
    underlying: str,
    spot: float,
    contracts: Iterable[dict[str, Any]],
    snapshots: Iterable[dict[str, Any]],
    *,
    as_of: date,
    near_moneyness_pct: float = 0.08,
) -> dict[str, Any]:
    contract_by_symbol = {str(row.get("symbol", "")): row for row in contracts if row.get("symbol")}
    merged: list[dict[str, Any]] = []
    for snapshot in snapshots:
        symbol = str(snapshot.get("symbol", ""))
        contract = contract_by_symbol.get(symbol)
        if not contract:
            continue
        merged.append({**contract, **snapshot})

    def total(rows: Iterable[dict[str, Any]], field: str) -> float:
        return sum(number(row.get(field)) or 0.0 for row in rows)

    calls = [row for row in merged if str(row.get("option_type", "")).upper() == "CALL"]
    puts = [row for row in merged if str(row.get("option_type", "")).upper() == "PUT"]
    near_calls = [row for row in calls if spot <= (number(row.get("strike_price")) or -1) <= spot * (1 + near_moneyness_pct)]
    near_puts = [row for row in puts if spot * (1 - near_moneyness_pct) <= (number(row.get("strike_price")) or -1) <= spot]
    call_volume, put_volume = total(calls, "volume"), total(puts, "volume")
    call_oi, put_oi = total(calls, "open_interest"), total(puts, "open_interest")
    near_call_oi, near_put_oi = total(near_calls, "open_interest"), total(near_puts, "open_interest")

    def max_oi_strike(rows: list[dict[str, Any]]) -> float | None:
        if not rows:
            return None
        best = max(rows, key=lambda row: number(row.get("open_interest")) or 0.0)
        return number(best.get("strike_price"))

    atm_rows = sorted(
        (row for row in merged if number(row.get("strike_price")) is not None),
        key=lambda row: abs((number(row.get("strike_price")) or 0.0) - spot),
    )[:2]
    atm_ivs = [number(row.get("imp_vol")) for row in atm_rows]
    atm_ivs = [value for value in atm_ivs if value is not None]
    gamma_proxy = 0.0
    for row in merged:
        gamma = number(row.get("gamma")) or 0.0
        oi = number(row.get("open_interest")) or 0.0
        multiplier = number(row.get("multiplier")) or 100.0
        sign = -1.0 if str(row.get("option_type", "")).upper() == "PUT" else 1.0
        gamma_proxy += sign * gamma * oi * multiplier * spot * spot * 0.01
    quote_times = [str(row.get("quote_time")) for row in merged if row.get("quote_time")]
    delays = [number(row.get("delay_minutes")) for row in merged]
    delays = [int(value) for value in delays if value is not None]
    expirations = {str(row.get("expiration_date")) for row in merged if row.get("expiration_date")}
    return {
        "underlying_symbol": underlying,
        "as_of_date": as_of.isoformat(),
        "quote_time": max(quote_times) if quote_times else None,
        "delayed_minutes": max(delays) if delays else None,
        "spot": spot,
        "expiration_count": len(expirations),
        "contract_count": len(merged),
        "call_volume": call_volume,
        "put_volume": put_volume,
        "put_call_volume_ratio": put_volume / call_volume if call_volume else None,
        "call_open_interest": call_oi,
        "put_open_interest": put_oi,
        "put_call_oi_ratio": put_oi / call_oi if call_oi else None,
        "near_call_open_interest": near_call_oi,
        "near_put_open_interest": near_put_oi,
        "near_put_call_oi_ratio": near_put_oi / near_call_oi if near_call_oi else None,
        "atm_implied_volatility": sum(atm_ivs) / len(atm_ivs) if atm_ivs else None,
        "max_call_oi_strike": max_oi_strike(calls),
        "max_put_oi_strike": max_oi_strike(puts),
        "gamma_exposure_proxy": gamma_proxy,
        "data_status": "ok" if merged else "no_snapshots",
        "notes": "gamma_exposure_proxy is a heuristic; dealer position sign is not observable",
    }


def upsert_option_metrics(conn: sqlite3.Connection, metric: dict[str, Any]) -> None:
    columns = tuple(metric)
    assignments = ",".join(f"{name}=excluded.{name}" for name in columns if name not in {"underlying_symbol", "as_of_date"})
    conn.execute(
        f"""INSERT INTO webull_option_metrics({','.join(columns)})
        VALUES({','.join('?' for _ in columns)})
        ON CONFLICT(underlying_symbol,as_of_date) DO UPDATE SET {assignments},updated_at=CURRENT_TIMESTAMP""",
        tuple(metric[name] for name in columns),
    )


def upsert_futures_snapshot(conn: sqlite3.Connection, symbol: str, row: dict[str, Any]) -> None:
    conn.execute(
        """
        INSERT INTO webull_futures_snapshots(
            symbol,quote_time,price,open,high,low,pre_close,change,change_ratio,volume,open_interest,
            delayed_minutes,data_status,raw_json,updated_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,CURRENT_TIMESTAMP)
        ON CONFLICT(symbol) DO UPDATE SET
            quote_time=excluded.quote_time,price=excluded.price,open=excluded.open,high=excluded.high,
            low=excluded.low,pre_close=excluded.pre_close,change=excluded.change,
            change_ratio=excluded.change_ratio,volume=excluded.volume,open_interest=excluded.open_interest,
            delayed_minutes=excluded.delayed_minutes,data_status=excluded.data_status,
            raw_json=excluded.raw_json,updated_at=CURRENT_TIMESTAMP
        """,
        (
            symbol, row.get("quote_time"), number(row.get("price")), number(row.get("open")),
            number(row.get("high")), number(row.get("low")), number(row.get("pre_close")),
            number(row.get("change")), number(row.get("change_ratio")), number(row.get("volume")),
            number(row.get("open_interest")), int(number(row.get("delay_minutes")) or 0),
            "ok", json.dumps(row, separators=(",", ":"), ensure_ascii=False),
        ),
    )


def record_provider_health(
    conn: sqlite3.Connection, *, status: str, environment: str, successful: int, failed: int, message: str
) -> None:
    now = datetime.now(UTC).isoformat()
    conn.execute(
        """INSERT INTO provider_health(provider,checked_at,status,mode,environment,successful_symbols,failed_symbols,message)
        VALUES('WEBULL_OPENAPI',? ,?,'READ_ONLY',?,?,?,?)
        ON CONFLICT(provider) DO UPDATE SET checked_at=excluded.checked_at,status=excluded.status,
        mode=excluded.mode,environment=excluded.environment,successful_symbols=excluded.successful_symbols,
        failed_symbols=excluded.failed_symbols,message=excluded.message,updated_at=CURRENT_TIMESTAMP""",
        (now, status, environment, successful, failed, message[:1000]),
    )


def prune_option_metrics(conn: sqlite3.Connection, retention_days: int = 180) -> int:
    cursor = conn.execute(
        "DELETE FROM webull_option_metrics WHERE as_of_date < date('now', ?)",
        (f"-{retention_days} days",),
    )
    return max(cursor.rowcount, 0)
