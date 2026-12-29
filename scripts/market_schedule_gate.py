from __future__ import annotations

import argparse
import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import exchange_calendars as xcals
import pandas as pd

CALENDAR = "XNYS"
MINIMUM_AFTER_CLOSE = 45
MAXIMUM_AFTER_CLOSE = 360
MAX_BACKLOG_SESSIONS = 20  # Runner refreshes 30 calendar days; larger gaps need separate review.
MAX_BACKLOG_CALENDAR_DAYS = 28  # Conservative margin for runner UTC end date and inclusive boundaries.

SUPPORTED_SCHEMA_VERSIONS = (4, 5, 6)
QUERY_EXPORT_FILES_V5 = {
    "latest_market_snapshot.csv",
    "latest_webull_options_snapshot.csv",
    "latest_webull_futures_snapshot.csv",
}
QUERY_EXPORT_FILES_V6 = {
    "latest_webull_options_snapshot.csv",
    "latest_webull_futures_snapshot.csv",
}
QUERY_EXPORT_SCHEMA_VERSION_V5 = 1
QUERY_EXPORT_SCHEMA_VERSION_V6 = 2


def _latest_session_on_or_before(calendar, local_date: date) -> pd.Timestamp:
    return calendar.date_to_session(pd.Timestamp(local_date), direction="previous")


def _validate_query_exports(exports, schema_version):
    files = QUERY_EXPORT_FILES_V5 if schema_version == 5 else QUERY_EXPORT_FILES_V6
    expected_version = QUERY_EXPORT_SCHEMA_VERSION_V5 if schema_version == 5 else QUERY_EXPORT_SCHEMA_VERSION_V6
    if not isinstance(exports, list) or len(exports) != len(files):
        raise ValueError(f"schema_version={schema_version} requires exactly {len(files)} query_exports")
    declared = []
    for item in exports:
        if not isinstance(item, dict):
            raise ValueError("invalid query export declaration")
        if item.get("file") not in files:
            raise ValueError("invalid query export file")
        if type(item.get("schema_version")) is not int or item["schema_version"] != expected_version:
            raise ValueError("invalid query export schema_version")
        if not isinstance(item.get("size_bytes"), int) or item["size_bytes"] <= 0:
            raise ValueError("invalid query export size")
        if not isinstance(item.get("rows"), int) or item["rows"] <= 0:
            raise ValueError("invalid query export rows")
        sha256 = item.get("sha256")
        if not isinstance(sha256, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", sha256):
            raise ValueError("invalid query export sha256")
        declared.append(item["file"])
    if set(declared) != files:
        raise ValueError("query_exports do not match stable snapshot files")


def _validate_manifest(calendar, manifest, current, target_session):
    if not isinstance(manifest, dict):
        raise ValueError("manifest must be an object")
    schema_version = manifest.get("schema_version")
    if type(schema_version) is not int or schema_version not in SUPPORTED_SCHEMA_VERSIONS:
        raise ValueError("supported schema_version=4, 5 or 6 required")
    if schema_version in (5, 6):
        _validate_query_exports(manifest.get("query_exports"), schema_version)
    if manifest.get("validation_status") != "ok" or manifest.get("validation_errors") != []:
        raise ValueError("published validation not successful")
    published = []
    date_keys = ("latest_bar_date",) if schema_version == 6 else ("latest_bar_date", "latest_indicator_date")
    for key in date_keys:
        value = manifest[key]
        parsed = date.fromisoformat(value)
        if value != parsed.isoformat() or not calendar.is_session(pd.Timestamp(parsed)):
            raise ValueError("published date is not an XNYS session")
        if parsed > target_session.date():
            raise ValueError("published date ahead of closed target")
        published.append(parsed)
    generated = datetime.fromisoformat(manifest["generated_at"].replace("Z", "+00:00"))
    if generated.tzinfo is None or (generated - current).total_seconds() > 300:
        raise ValueError("invalid publication timestamp")
    parts = manifest["archive_parts"]
    if not isinstance(parts, list) or not parts:
        raise ValueError("archive parts absent")
    for part in parts:
        if (
            not isinstance(part, dict)
            or not re.fullmatch(r"us_market_5y\.db\.zip\.part\d{3}", part.get("file", ""))
            or not re.fullmatch(r"[0-9a-fA-F]{64}", part.get("sha256", ""))
            or not isinstance(part.get("size_bytes"), int)
            or part["size_bytes"] <= 0
        ):
            raise ValueError("invalid archive part declaration")
    if len({p["file"] for p in parts}) != len(parts):
        raise ValueError("duplicate archive part declaration")
    backlog = len(calendar.sessions_in_range(pd.Timestamp(min(published)), target_session)) - 1
    backlog_days = (target_session.date() - min(published)).days
    return published, backlog, backlog_days


def evaluate_update_window(
    now: datetime | None = None,
    *,
    manifest: dict | None = None,
    force: bool = False,
) -> dict[str, Any]:
    current = now or datetime.now(timezone.utc)
    result = {"should_run": False, "market_calendar": CALENDAR, "force_requested": force}
    if current.tzinfo is None:
        return dict(result, reason="timezone_required")
    current = current.astimezone(timezone.utc)
    result["now_utc"] = current.isoformat()
    calendar = xcals.get_calendar(CALENDAR)
    local_date = pd.Timestamp(current).tz_convert("America/New_York").date()
    result["market_date_et"] = local_date.isoformat()

    if calendar.is_session(pd.Timestamp(local_date)):
        session_today = pd.Timestamp(local_date)
        session_close = pd.Timestamp(calendar.session_close(session_today)).to_pydatetime()
        if force and current < session_close + timedelta(minutes=20):
            # Sesión en curso (o grace de cierre): la barra del día aún no es final
            # (MDE la excluye: CLOSED_DAILY_ONLY). Objetivo = última sesión cerrada.
            target_session = calendar.previous_session(session_today)
        else:
            target_session = session_today
    elif force:
        # A forced manual dispatch may run on weekends/holidays. In that case
        # the pending official session is the most recent completed one.
        target_session = _latest_session_on_or_before(calendar, local_date)
    else:
        return dict(result, reason="not_a_market_session")

    close = pd.Timestamp(calendar.session_close(target_session)).to_pydatetime()
    elapsed = (current - close).total_seconds() / 60
    result.update(
        target_session=target_session.date().isoformat(),
        official_close_utc=close.isoformat(),
        elapsed_minutes_after_close=round(elapsed, 2),
    )

    if not force:
        if elapsed < MINIMUM_AFTER_CLOSE:
            return dict(result, reason="before_minimum_delay")
        if elapsed >= MAXIMUM_AFTER_CLOSE:
            return dict(result, reason="late_recovery_bound_exceeded")

    # A forced manual dispatch may bypass the post-close window, the current-day
    # session gate and the already-published re-run guard. Publication state and
    # backlog checks still apply: we must be able to read a valid manifest for
    # rollback and refuse to silently recover a stale publication.
    try:
        published, backlog, backlog_days = _validate_manifest(calendar, manifest, current, target_session)
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        return dict(result, reason="publication_state_unknown", detail=str(exc))

    result.update(
        latest_bar_date=published[0].isoformat(),
        latest_indicator_date=published[1].isoformat() if len(published) > 1 else None,
        backlog_sessions=backlog,
    )
    if backlog > MAX_BACKLOG_SESSIONS or backlog_days > MAX_BACKLOG_CALENDAR_DAYS:
        return dict(result, reason="backlog_requires_separate_rebuild", backlog_sessions=backlog, backlog_calendar_days=backlog_days)

    if not force and all(value == target_session.date() for value in published):
        return dict(result, reason="already_published")
    if force:
        return dict(result, should_run=True, reason="forced_manual_dispatch")
    return dict(result, should_run=True, reason="closed_session_pending" if elapsed < 115 else "bounded_late_recovery")


def _write_github_output(path: str, result: dict[str, Any]) -> None:
    with Path(path).open("a", encoding="utf-8") as handle:
        for key in ("should_run", "reason", "target_session"):
            value = result.get(key, "")
            if isinstance(value, bool):
                value = str(value).lower()
            handle.write(f"{key}={value}\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only manifest-aware XNYS recovery gate; forced manual dispatch may bypass the post-close window, non-session days and the already-published guard.")
    parser.add_argument("--now")
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--force", action="store_true", help="Manual force: bypass the post-close window, non-session days and the already-published re-run guard; publication state and backlog checks still apply")
    parser.add_argument("--ignore-window", dest="force", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--github-output")
    args = parser.parse_args()
    try:
        manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        manifest = None
    parsed = datetime.fromisoformat(args.now.replace("Z", "+00:00")) if args.now else None
    result = evaluate_update_window(parsed, manifest=manifest, force=args.force)
    if args.github_output:
        _write_github_output(args.github_output, result)
    print(json.dumps(result, indent=2))
    if result["reason"] in ("publication_state_unknown", "backlog_requires_separate_rebuild", "timezone_required"):
        raise SystemExit(2)


if __name__ == "__main__":
    main()
