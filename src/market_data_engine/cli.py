from __future__ import annotations

import argparse
import json

from .db import init_db
from .pipeline import (
    backfill_history,
    compute_and_store_indicators,
    fetch_and_store_universe,
    generate_sample,
    load_assets,
    load_daily_bars,
    summarize,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="market-data-engine")
    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser("init-db")
    init.add_argument("--db", required=True)

    assets = sub.add_parser("load-assets")
    assets.add_argument("--db", required=True)
    assets.add_argument("--csv", required=True)

    bars = sub.add_parser("load-bars")
    bars.add_argument("--db", required=True)
    bars.add_argument("--csv", required=True)
    bars.add_argument("--source", default="csv")

    universe = sub.add_parser("fetch-universe")
    universe.add_argument("--db", required=True)
    universe.add_argument("--source", default="tradingview")
    universe.add_argument("--min-market-cap", type=float, default=2_500_000_000)
    universe.add_argument("--max-rows", type=int, default=8000)

    backfill = sub.add_parser("backfill-history")
    backfill.add_argument("--db", required=True)
    backfill.add_argument("--source", default="yahoo")
    backfill.add_argument("--fallback-source", default="stooq")
    backfill.add_argument("--lookback-years", type=int, default=5)
    backfill.add_argument("--lookback-days", type=int)
    backfill.add_argument("--end-date")
    backfill.add_argument("--ticker-limit", type=int)
    backfill.add_argument("--tickers")
    backfill.add_argument("--workers", type=int, default=4)
    backfill.add_argument("--progress-every", type=int, default=50)
    backfill.add_argument("--include-existing", action="store_true")

    indicators = sub.add_parser("compute-indicators")
    indicators.add_argument("--db", required=True)
    indicators.add_argument("--source")
    indicators.add_argument(
        "--incremental-days",
        type=int,
        help="Recompute only the latest overlap while retaining 420 bars of warm-up history.",
    )

    sample = sub.add_parser("run-sample")
    sample.add_argument("--db", required=True)

    summary = sub.add_parser("summarize")
    summary.add_argument("--db", required=True)

    return parser


def main() -> None:
    args = build_parser().parse_args()
    if args.command == "init-db":
        init_db(args.db)
        print(json.dumps({"status": "ok", "db": args.db}, indent=2))
    elif args.command == "load-assets":
        print(json.dumps({"assets_loaded": load_assets(args.db, args.csv)}, indent=2))
    elif args.command == "load-bars":
        print(json.dumps({"daily_bars_loaded": load_daily_bars(args.db, args.csv, args.source)}, indent=2))
    elif args.command == "fetch-universe":
        print(
            json.dumps(
                {
                    "assets_loaded": fetch_and_store_universe(
                        args.db,
                        source=args.source,
                        min_market_cap=args.min_market_cap,
                        max_rows=args.max_rows,
                    )
                },
                indent=2,
            )
        )
    elif args.command == "backfill-history":
        tickers = None
        if args.tickers:
            tickers = [ticker.strip().upper() for ticker in args.tickers.split(",") if ticker.strip()]
        print(
            json.dumps(
                backfill_history(
                    args.db,
                        source=args.source,
                        fallback_source=args.fallback_source,
                        lookback_years=args.lookback_years,
                        lookback_days=args.lookback_days,
                        end_date=args.end_date,
                    ticker_limit=args.ticker_limit,
                    tickers=tickers,
                    workers=args.workers,
                    progress_every=args.progress_every,
                    skip_existing=not args.include_existing,
                ),
                indent=2,
            )
        )
    elif args.command == "compute-indicators":
        print(
            json.dumps(
                {
                    "daily_indicators_written": compute_and_store_indicators(
                        args.db,
                        args.source,
                        incremental_days=args.incremental_days,
                    )
                },
                indent=2,
            )
        )
    elif args.command == "run-sample":
        print(json.dumps(generate_sample(args.db), indent=2))
    elif args.command == "summarize":
        print(json.dumps(summarize(args.db), indent=2))


if __name__ == "__main__":
    main()
