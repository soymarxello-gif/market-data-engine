from __future__ import annotations

import argparse
import json
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import exchange_calendars as xcals
import pandas as pd

CALENDAR = "XNYS"
MINIMUM_AFTER_CLOSE = 45
MAXIMUM_AFTER_CLOSE = 360
MAX_BACKLOG_SESSIONS = 20  # Runner refreshes 30 calendar days; larger gaps need separate review.
MAX_BACKLOG_CALENDAR_DAYS = 28  # Conservative margin for runner UTC end date and inclusive boundaries.


def evaluate_update_window(now: datetime | None = None, *, manifest: dict | None = None, force: bool = False) -> dict[str, Any]:
    current = now or datetime.now(timezone.utc)
    result = {"should_run": False, "market_calendar": CALENDAR, "force_requested": force}
    if current.tzinfo is None:
        return dict(result, reason="timezone_required")
    current = current.astimezone(timezone.utc)
    result["now_utc"] = current.isoformat()
    calendar = xcals.get_calendar(CALENDAR)
    local_date = pd.Timestamp(current).tz_convert("America/New_York").date()
    session = pd.Timestamp(local_date)
    result["market_date_et"] = local_date.isoformat()
    if not calendar.is_session(session):
        return dict(result, reason="not_a_market_session")
    close = pd.Timestamp(calendar.session_close(session)).to_pydatetime()
    elapsed = (current-close).total_seconds()/60
    result.update(target_session=local_date.isoformat(), official_close_utc=close.isoformat(), elapsed_minutes_after_close=round(elapsed, 2))
    if elapsed < MINIMUM_AFTER_CLOSE:
        return dict(result, reason="before_minimum_delay")
    if elapsed >= MAXIMUM_AFTER_CLOSE:
        return dict(result, reason="late_recovery_bound_exceeded")
    # No manual bypass: unknown state/open sessions must fail closed, too.
    try:
        if not isinstance(manifest, dict) or type(manifest.get("schema_version")) is not int or manifest["schema_version"] not in (4, 5):
            raise ValueError("supported schema_version=4 or5 required")
        if manifest["schema_version"] == 5:
            exports = manifest.get("query_exports")
            required = {"latest_market_snapshot.csv", "latest_webull_options_snapshot.csv", "latest_webull_futures_snapshot.csv"}
            if not isinstance(exports, list) or len(exports) != 3 or {item.get("file") for item in exports if isinstance(item, dict)} != required:
                raise ValueError("schema5 query exports absent or ambiguous")
            import re
            for item in exports:
                if type(item.get("schema_version")) is not int or item["schema_version"] != 1 or type(item.get("size_bytes")) is not int or item["size_bytes"] <= 0 or type(item.get("rows")) is not int or item["rows"] <= 0 or not re.fullmatch(r"[a-fA-F0-9]{64}", str(item.get("sha256", ""))):
                    raise ValueError("invalid query export declaration")
        if manifest.get("validation_status") != "ok" or manifest.get("validation_errors") != []:
            raise ValueError("published validation not successful")
        published = []
        for key in ("latest_bar_date", "latest_indicator_date"):
            value = manifest[key]
            parsed = date.fromisoformat(value)
            if value != parsed.isoformat() or not calendar.is_session(pd.Timestamp(parsed)):
                raise ValueError("published date is not an XNYS session")
            if parsed > local_date:
                raise ValueError("published date ahead of closed target")
            published.append(parsed)
        generated = datetime.fromisoformat(manifest["generated_at"].replace("Z", "+00:00"))
        if generated.tzinfo is None or (generated-current).total_seconds() > 300:
            raise ValueError("invalid publication timestamp")
        parts = manifest["archive_parts"]
        if not isinstance(parts, list) or not parts:
            raise ValueError("archive parts absent")
        import re
        for part in parts:
            if not isinstance(part, dict) or not re.fullmatch(r"us_market_5y\.db\.zip\.part\d{3}", part.get("file", "")) or not re.fullmatch(r"[0-9a-fA-F]{64}", part.get("sha256", "")) or not isinstance(part.get("size_bytes"), int) or part["size_bytes"] <= 0:
                raise ValueError("invalid archive part declaration")
        if len({p["file"] for p in parts}) != len(parts):
            raise ValueError("duplicate archive part declaration")
        backlog = len(calendar.sessions_in_range(pd.Timestamp(min(published)), session))-1
        backlog_days = (local_date-min(published)).days
        if backlog > MAX_BACKLOG_SESSIONS or backlog_days > MAX_BACKLOG_CALENDAR_DAYS:
            return dict(result, reason="backlog_requires_separate_rebuild", backlog_sessions=backlog, backlog_calendar_days=backlog_days)
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        return dict(result, reason="publication_state_unknown", detail=str(exc))
    result.update(latest_bar_date=published[0].isoformat(), latest_indicator_date=published[1].isoformat(), backlog_sessions=backlog)
    if all(value == local_date for value in published):
        return dict(result, reason="already_published")
    return dict(result, should_run=True, reason="closed_session_pending" if elapsed < 115 else "bounded_late_recovery")


def _write_github_output(path: str, result: dict[str, Any]) -> None:
    with Path(path).open("a", encoding="utf-8") as handle:
        for key in ("should_run", "reason", "target_session"):
            value = result.get(key, "")
            if isinstance(value, bool): value = str(value).lower()
            handle.write(f"{key}={value}\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only manifest-aware XNYS recovery gate; no manual safety bypass.")
    parser.add_argument("--now")
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--force", action="store_true", help="Compatibility flag only; never bypasses safety checks")
    parser.add_argument("--github-output")
    args = parser.parse_args()
    try:
        manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        manifest = None
    parsed = datetime.fromisoformat(args.now.replace("Z", "+00:00")) if args.now else None
    result = evaluate_update_window(parsed, manifest=manifest, force=args.force)
    if args.github_output: _write_github_output(args.github_output, result)
    print(json.dumps(result, indent=2))
    if result["reason"] in ("publication_state_unknown", "backlog_requires_separate_rebuild", "timezone_required"):
        raise SystemExit(2)


if __name__ == "__main__":
    main()
