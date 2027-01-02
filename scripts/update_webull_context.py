from __future__ import annotations

import argparse
import io
import json
import os
import sqlite3
import time
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from market_data_engine.db import init_db
from market_data_engine.webull_context import (
    aggregate_option_metrics,
    prune_option_metrics,
    record_provider_health,
    rows_from_payload,
    select_contracts,
    upsert_futures_snapshot,
    upsert_option_metrics,
)


def payload(response: Any) -> Any:
    status = int(getattr(response, "status_code", 0) or 0)
    if status != 200:
        raise RuntimeError(f"webull_http_{status}")
    return response.json()


def chunks(values: list[str], size: int = 20):
    for start in range(0, len(values), size):
        yield values[start : start + size]


def latest_spot(conn: sqlite3.Connection, symbol: str) -> float | None:
    row = conn.execute(
        "SELECT close FROM daily_bars WHERE ticker=? ORDER BY date DESC LIMIT 1", (symbol,)
    ).fetchone()
    return float(row[0]) if row and row[0] is not None else None


def main() -> int:
    parser = argparse.ArgumentParser(description="Store read-only Webull derivatives context in the shared DB.")
    parser.add_argument("--db", required=True)
    parser.add_argument("--endpoint", default=os.environ.get("WEBULL_ENDPOINT", "api.sandbox.webull.com"))
    parser.add_argument("--retention-days", type=int, default=180)
    parser.add_argument("--rate-delay-seconds", type=float, default=2.1)
    parser.add_argument("--report")
    args = parser.parse_args()
    db_path = Path(args.db)
    init_db(db_path)
    app_key = os.environ.get("WEBULL_APP_KEY", "").strip()
    app_secret = os.environ.get("WEBULL_APP_SECRET", "").strip()
    environment = "PAPERTRADE_SANDBOX" if "sandbox" in args.endpoint else "PRODUCTION_DATA"
    report: dict[str, Any] = {
        "captured_at": datetime.now(UTC).isoformat(), "mode": "READ_ONLY",
        "environment": environment, "execution_endpoint_called": False,
        "successful_symbols": [], "failed_symbols": {},
    }
    if not app_key or not app_secret:
        with sqlite3.connect(db_path) as conn:
            record_provider_health(conn, status="WARN", environment=environment, successful=0, failed=0, message="credentials_missing")
        report.update(status="WARN", issue="credentials_missing")
        if args.report:
            Path(args.report).write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report))
        return 0

    from webull.core.client import ApiClient
    from webull.data.common.category import Category
    from webull.data.data_client import DataClient

    client = ApiClient(app_key, app_secret, "us")
    client.add_endpoint("us", args.endpoint)
    client.set_stream_logger(stream=io.StringIO())
    data = DataClient(client)
    today = date.today()
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        symbols = [row[0] for row in conn.execute(
            "SELECT symbol FROM reference_instruments WHERE is_active=1 AND options_enabled=1 ORDER BY symbol"
        )]
        for symbol in symbols:
            try:
                spot = latest_spot(conn, symbol)
                if not spot:
                    raise RuntimeError("missing_primary_spot")
                contracts = rows_from_payload(payload(data.instrument.list_option_contracts(
                    category=Category.US_OPTION.name, underlying_symbols=symbol, status="LISTING",
                    strike_price_gte=str(round(spot * 0.85, 2)), strike_price_lte=str(round(spot * 1.15, 2)),
                )))
                selected = select_contracts(contracts, as_of=today)
                selected = sorted(
                    selected,
                    key=lambda row: (
                        str(row.get("expiration_date", "")),
                        abs(float(row.get("strike_price", 0) or 0) - spot),
                        str(row.get("option_type", "")),
                    ),
                )[:60]
                snapshots: list[dict[str, Any]] = []
                for batch in chunks([str(row["symbol"]) for row in selected]):
                    if batch:
                        snapshots.extend(rows_from_payload(payload(
                            data.option_market_data.get_option_snapshot(batch, Category.US_OPTION.name)
                        )))
                        time.sleep(args.rate_delay_seconds)
                metric = aggregate_option_metrics(symbol, spot, selected, snapshots, as_of=today)
                if environment != "PRODUCTION_DATA":
                    metric["notes"] = f"{metric.get('notes') or ''};environment={environment}".strip(";")
                upsert_option_metrics(conn, metric)
                if metric["data_status"] == "ok":
                    report["successful_symbols"].append(symbol)
                else:
                    report["failed_symbols"][symbol] = metric["data_status"]
            except Exception as exc:
                report["failed_symbols"][symbol] = f"{type(exc).__name__}:{exc}"[:300]
            conn.commit()
            time.sleep(args.rate_delay_seconds)

        try:
            futures = rows_from_payload(payload(data.futures_market_data.get_futures_snapshot(
                ["MESmain"], Category.US_FUTURES.name
            )))
            if futures:
                upsert_futures_snapshot(conn, "MESmain", futures[0])
                report["successful_symbols"].append("MESmain")
            else:
                report["failed_symbols"]["MESmain"] = "empty_snapshot"
        except Exception as exc:
            report["failed_symbols"]["MESmain"] = f"{type(exc).__name__}:{exc}"[:300]
        removed = prune_option_metrics(conn, args.retention_days)
        successful = len(report["successful_symbols"])
        failed = len(report["failed_symbols"])
        status = "PASS" if successful and not failed else ("WARN" if successful or failed else "WARN")
        record_provider_health(
            conn, status=status, environment=environment, successful=successful, failed=failed,
            message=f"retention_days={args.retention_days};pruned={removed}",
        )
        conn.commit()
    report.update(status=status, retention_days=args.retention_days, pruned_rows=removed)
    if args.report:
        output = Path(args.report)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
