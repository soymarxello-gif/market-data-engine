from __future__ import annotations

import csv
import io
import json
import random
import re
import socket
import time
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import pandas as pd


DEFAULT_TIMEOUT_SECONDS = 12
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36"
)


class SourceError(RuntimeError):
    pass


@dataclass(frozen=True)
class FetchStats:
    source: str
    rows: int
    notes: str = ""


def _request_bytes(
    url: str,
    *,
    method: str = "GET",
    payload: dict | None = None,
    headers: dict[str, str] | None = None,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    retries: int = 3,
) -> bytes:
    body: bytes | None = None
    request_headers = {"User-Agent": DEFAULT_USER_AGENT}
    if headers:
        request_headers.update(headers)
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        request_headers["Content-Type"] = "application/json"

    last_error: Exception | None = None
    for attempt in range(retries + 1):
        try:
            req = Request(url, data=body, headers=request_headers, method=method)
            with urlopen(req, timeout=timeout) as response:
                return response.read()
        except (HTTPError, URLError, TimeoutError, socket.timeout, ConnectionResetError) as exc:
            last_error = exc
            if attempt < retries:
                retry_after = 0.0
                if isinstance(exc, HTTPError) and exc.headers:
                    try:
                        retry_after = float(exc.headers.get("Retry-After", 0) or 0)
                    except (TypeError, ValueError):
                        retry_after = 0.0
                delay = max(retry_after, 0.75 * (2**attempt)) + random.uniform(0.0, 0.25)
                time.sleep(delay)
    raise SourceError(f"Fetch failed for {url}: {last_error}") from last_error


def _today_utc() -> date:
    return datetime.now(UTC).date()


def _date_to_epoch_seconds(value: date) -> int:
    return int(datetime(value.year, value.month, value.day, tzinfo=UTC).timestamp())


def _to_yahoo_symbol(ticker: str) -> str:
    return ticker.strip().upper().replace(".", "-")


def _to_stooq_symbol(ticker: str) -> str:
    return ticker.strip().lower().replace("-", ".") + ".us"


def fetch_tradingview_universe(
    *,
    min_market_cap: float = 2_500_000_000,
    max_rows: int = 8000,
    page_size: int = 1000,
) -> pd.DataFrame:
    """Fetch a US-listed stock/ADR universe from TradingView Screener.

    This uses TradingView's public scanner endpoint without an API key. It is a
    useful research fallback, not a contractual production data feed.
    """

    url = "https://scanner.tradingview.com/america/scan"
    columns = [
        "name",
        "description",
        "type",
        "subtype",
        "exchange",
        "typespecs",
        "is_primary",
        "sector",
        "industry",
        "market_cap_basic",
        "currency",
        "country",
    ]
    rows: list[dict] = []

    for offset in range(0, max_rows, page_size):
        payload = {
            "columns": columns,
            "filter": [
                {
                    "left": "market_cap_basic",
                    "operation": "egreater",
                    "right": float(min_market_cap),
                },
            ],
            "options": {"lang": "en"},
            "range": [offset, min(offset + page_size, max_rows)],
            "sort": {"sortBy": "market_cap_basic", "sortOrder": "desc"},
            "symbols": {"query": {"types": []}, "tickers": []},
        }
        raw = _request_bytes(url, method="POST", payload=payload)
        parsed = json.loads(raw.decode("utf-8"))
        data = parsed.get("data", [])
        if not data:
            break

        for item in data:
            symbol = str(item.get("s", ""))
            exchange_prefix, _, tv_ticker = symbol.partition(":")
            values = item.get("d", [])
            record = dict(zip(columns, values, strict=False))
            ticker = str(record.get("name") or tv_ticker).upper().strip()
            description = str(record.get("description") or ticker).strip()
            tv_type = str(record.get("type") or "").lower()
            tv_subtype = str(record.get("subtype") or "").lower()
            tv_typespecs = record.get("typespecs") or []
            classification_text = " ".join([tv_type, tv_subtype, description]).lower()
            is_adr = bool(
                re.search(r"\b(?:adr|depositary receipt|depositary|receipt)\b", classification_text)
            )
            rows.append(
                {
                    "ticker": ticker,
                    "name": description,
                    "asset_type": "adr" if is_adr else "stock",
                    "exchange": str(record.get("exchange") or exchange_prefix).upper(),
                    "sector": record.get("sector"),
                    "industry": record.get("industry"),
                    "market_cap": record.get("market_cap_basic"),
                    "country": record.get("country"),
                    "currency": record.get("currency") or "UNKNOWN",
                    "is_active": True,
                    "source": "tradingview_screener",
                    "source_type": tv_type,
                    "source_subtype": tv_subtype,
                    "source_typespecs": ",".join(str(v) for v in tv_typespecs),
                    "source_is_primary": record.get("is_primary"),
                }
            )

        if len(data) < page_size:
            break

    frame = pd.DataFrame(rows)
    total_count = parsed.get("totalCount") if "parsed" in locals() else None
    try:
        total_count = int(total_count) if total_count is not None else None
    except (TypeError, ValueError):
        total_count = None
    frame.attrs.update(
        {
            "source": "tradingview_screener",
            "rows_received": len(rows),
            "source_total_count": total_count,
            "is_complete": bool(total_count is not None and total_count <= max_rows and len(rows) >= total_count)
            or bool(total_count is None and len(rows) < max_rows),
        }
    )
    return frame


def _us_equity_current_session_close(now_utc: datetime) -> tuple[bool, str, str | None]:
    """Verify today's US close independently of Yahoo's possibly next-day period."""
    try:
        import exchange_calendars as xcals

        calendar = xcals.get_calendar("XNYS")
        market_date = now_utc.astimezone(ZoneInfo("America/New_York")).date()
        if not calendar.is_session(market_date):
            return False, "not_an_xnys_session", None
        closing = calendar.session_close(market_date).to_pydatetime()
        completed = now_utc >= closing + timedelta(minutes=20)
        return completed, "closed_after_grace" if completed else "not_closed_or_grace", closing.isoformat()
    except Exception:
        # Failure to verify a close must never admit today's row.
        return False, "calendar_unavailable", None


def fetch_yahoo_daily_bars(
    ticker: str,
    *,
    start: date,
    end: date | None = None,
) -> pd.DataFrame:
    end = end or _today_utc()
    period1 = _date_to_epoch_seconds(start)
    period2 = _date_to_epoch_seconds(end + timedelta(days=1))
    symbol = quote(_to_yahoo_symbol(ticker))
    query = urlencode(
        {
            "period1": period1,
            "period2": period2,
            "interval": "1d",
            "events": "history|div|split",
            "includeAdjustedClose": "true",
        }
    )
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?{query}"
    raw = _request_bytes(url)
    parsed = json.loads(raw.decode("utf-8"))
    result = parsed.get("chart", {}).get("result") or []
    if not result:
        error = parsed.get("chart", {}).get("error")
        raise SourceError(f"Yahoo returned no chart data for {ticker}: {error}")

    payload = result[0]
    timestamps = payload.get("timestamp") or []
    indicators = payload.get("indicators", {})
    quote_data = (indicators.get("quote") or [{}])[0]
    adj_data = (indicators.get("adjclose") or [{}])[0].get("adjclose") or []

    rows = []
    for idx, ts in enumerate(timestamps):
        open_ = _pick(quote_data.get("open"), idx)
        high = _pick(quote_data.get("high"), idx)
        low = _pick(quote_data.get("low"), idx)
        close = _pick(quote_data.get("close"), idx)
        volume = _pick(quote_data.get("volume"), idx)
        if any(value is None for value in [open_, high, low, close, volume]):
            continue
        rows.append(
            {
                "ticker": ticker.upper(),
                "date": datetime.fromtimestamp(ts, tz=UTC)
                .astimezone(ZoneInfo("America/New_York"))
                .strftime("%Y-%m-%d"),
                "open": open_,
                "high": high,
                "low": low,
                "close": close,
                "adjusted_close": _pick(adj_data, idx),
                "volume": volume,
                "vwap": None,
            }
        )
    frame = pd.DataFrame(rows)
    intraday_excluded = False
    meta = payload.get("meta") or {}
    regular_period = (meta.get("currentTradingPeriod") or {}).get("regular") or {}
    regular_end = regular_period.get("end")
    us_equity = (meta.get("instrumentType") in {"EQUITY", "ETF"}
                 and meta.get("exchangeTimezoneName") == "America/New_York")
    close_evidence = None
    if us_equity and not frame.empty:
        now_utc = datetime.now(UTC)
        current_ny_date = now_utc.astimezone(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
        completed, status, closing = _us_equity_current_session_close(now_utc)
        mask = frame["date"] > current_ny_date
        if not completed:
            mask |= frame["date"] == current_ny_date
        intraday_excluded = bool(mask.any())
        frame = frame.loc[~mask].reset_index(drop=True)
        close_evidence = {"current_session_close_policy": "XNYS_PLUS_20_MINUTES",
                          "current_session_close_status": status,
                          "official_current_close_utc": closing}
    elif regular_end and not frame.empty:
        now_utc = datetime.now(UTC)
        current_ny_date = now_utc.astimezone(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
        if now_utc.timestamp() < float(regular_end) + 20 * 60:
            mask = frame["date"] == current_ny_date
            intraday_excluded = bool(mask.any())
            frame = frame.loc[~mask].reset_index(drop=True)
    actions: list[dict] = []
    events = payload.get("events") or {}
    for event in (events.get("splits") or {}).values():
        event_ts = event.get("date")
        if event_ts is None:
            continue
        actions.append(
            {
                "ticker": ticker.upper(),
                "action_date": datetime.fromtimestamp(event_ts, tz=UTC).strftime("%Y-%m-%d"),
                "action_type": "split",
                "value": _split_ratio_value(event),
                "numerator": _float_or_none(event.get("numerator")),
                "denominator": _float_or_none(event.get("denominator")),
                "source": "yahoo",
            }
        )
    for event in (events.get("dividends") or {}).values():
        event_ts = event.get("date")
        if event_ts is None:
            continue
        actions.append(
            {
                "ticker": ticker.upper(),
                "action_date": datetime.fromtimestamp(event_ts, tz=UTC).strftime("%Y-%m-%d"),
                "action_type": "dividend",
                "value": _float_or_none(event.get("amount")),
                "numerator": None,
                "denominator": None,
                "source": "yahoo",
            }
        )
    frame.attrs["corporate_actions"] = actions
    frame.attrs["intraday_bar_excluded"] = intraday_excluded
    frame.attrs["bar_policy"] = "CLOSED_DAILY_ONLY"
    if close_evidence is not None:
        frame.attrs.update(close_evidence)
    return frame


def fetch_stooq_daily_bars(
    ticker: str,
    *,
    start: date,
    end: date | None = None,
) -> pd.DataFrame:
    end = end or _today_utc()
    query = urlencode(
        {
            "s": _to_stooq_symbol(ticker),
            "i": "d",
            "d1": start.strftime("%Y%m%d"),
            "d2": end.strftime("%Y%m%d"),
        }
    )
    url = f"https://stooq.com/q/d/l/?{query}"
    raw = _request_bytes(url)
    text = raw.decode("utf-8", errors="replace")
    if not text.strip() or text.lower().startswith("no data"):
        return pd.DataFrame()

    rows = []
    for row in csv.DictReader(io.StringIO(text)):
        if not row.get("Date"):
            continue
        rows.append(
            {
                "ticker": ticker.upper(),
                "date": row["Date"],
                "open": _float_or_none(row.get("Open")),
                "high": _float_or_none(row.get("High")),
                "low": _float_or_none(row.get("Low")),
                "close": _float_or_none(row.get("Close")),
                "adjusted_close": None,
                "volume": _float_or_none(row.get("Volume")),
                "vwap": None,
            }
        )
    frame = pd.DataFrame(rows).dropna(subset=["open", "high", "low", "close", "volume"])
    frame.attrs.update(
        {
            "corporate_actions": [],
            "adjustment_available": False,
            "notes": "Stooq CSV does not provide an independently verified adjusted-close series.",
        }
    )
    return frame


def fetch_daily_bars(
    ticker: str,
    *,
    source: str,
    start: date,
    end: date | None = None,
) -> pd.DataFrame:
    normalized = source.lower().strip()
    if normalized in {"yahoo", "yahoo_chart"}:
        return fetch_yahoo_daily_bars(ticker, start=start, end=end)
    if normalized == "stooq":
        return fetch_stooq_daily_bars(ticker, start=start, end=end)
    raise ValueError(f"Unsupported historical bar source: {source}")


def _pick(values: list | None, idx: int):
    if values is None or idx >= len(values):
        return None
    return values[idx]


def _float_or_none(value):
    try:
        if value in {None, "", "N/D"}:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _split_ratio_value(event: dict) -> float | None:
    numerator = _float_or_none(event.get("numerator"))
    denominator = _float_or_none(event.get("denominator"))
    if numerator is not None and denominator not in {None, 0}:
        return numerator / denominator
    ratio = str(event.get("splitRatio") or "")
    if ":" in ratio:
        left, right = ratio.split(":", 1)
        numerator = _float_or_none(left)
        denominator = _float_or_none(right)
        if numerator is not None and denominator not in {None, 0}:
            return numerator / denominator
    return _float_or_none(ratio)

