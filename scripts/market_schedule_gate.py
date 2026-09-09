from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import exchange_calendars as xcals
import pandas as pd


CALENDAR = "XNYS"
MINUTES_AFTER_CLOSE = 60
EARLY_TOLERANCE_MINUTES = 15
LATE_TOLERANCE_MINUTES = 55


def evaluate_update_window(now: datetime | None = None, *, force: bool = False) -> dict[str, Any]:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    current = current.astimezone(timezone.utc)

    if force:
        return {
            "should_run": True,
            "reason": "manual_dispatch",
            "now_utc": current.isoformat(),
            "market_calendar": CALENDAR,
        }

    calendar = xcals.get_calendar(CALENDAR)
    now_et = pd.Timestamp(current).tz_convert("America/New_York")
    session = pd.Timestamp(now_et.date())
    if not calendar.is_session(session):
        return {
            "should_run": False,
            "reason": "not_a_market_session",
            "now_utc": current.isoformat(),
            "market_date_et": now_et.date().isoformat(),
            "market_calendar": CALENDAR,
        }

    close_utc = pd.Timestamp(calendar.session_close(session)).to_pydatetime()
    elapsed_minutes = (current - close_utc).total_seconds() / 60.0
    lower = MINUTES_AFTER_CLOSE - EARLY_TOLERANCE_MINUTES
    upper = MINUTES_AFTER_CLOSE + LATE_TOLERANCE_MINUTES
    should_run = lower <= elapsed_minutes < upper
    return {
        "should_run": should_run,
        "reason": "one_hour_after_close" if should_run else "outside_update_window",
        "now_utc": current.isoformat(),
        "market_date_et": now_et.date().isoformat(),
        "official_close_utc": close_utc.isoformat(),
        "elapsed_minutes_after_close": round(elapsed_minutes, 2),
        "target_minutes_after_close": MINUTES_AFTER_CLOSE,
        "market_calendar": CALENDAR,
    }


def _write_github_output(path: str, result: dict[str, Any]) -> None:
    with Path(path).open("a", encoding="utf-8") as handle:
        handle.write(f"should_run={'true' if result['should_run'] else 'false'}\n")
        handle.write(f"reason={result['reason']}\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Gate scheduled updates using the official XNYS close.")
    parser.add_argument("--now", help="Optional ISO-8601 timestamp for deterministic checks.")
    parser.add_argument("--force", action="store_true", help="Allow a manual update outside the schedule.")
    parser.add_argument("--github-output", help="Optional path supplied by GitHub Actions.")
    args = parser.parse_args()

    parsed_now = datetime.fromisoformat(args.now.replace("Z", "+00:00")) if args.now else None
    force = args.force or os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
    result = evaluate_update_window(parsed_now, force=force)
    if args.github_output:
        _write_github_output(args.github_output, result)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
