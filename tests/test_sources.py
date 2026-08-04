from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

from market_data_engine import sources


def test_yahoo_corporate_actions_are_preserved(monkeypatch) -> None:
    timestamp = int(datetime(2026, 8, 3, tzinfo=timezone.utc).timestamp())
    payload = {
        "chart": {
            "result": [
                {
                    "timestamp": [timestamp],
                    "indicators": {
                        "quote": [
                            {
                                "open": [50.0],
                                "high": [51.0],
                                "low": [49.0],
                                "close": [50.5],
                                "volume": [1_000_000],
                            }
                        ],
                        "adjclose": [{"adjclose": [50.5]}],
                    },
                    "events": {
                        "splits": {
                            str(timestamp): {
                                "date": timestamp,
                                "numerator": 4.0,
                                "denominator": 1.0,
                                "splitRatio": "4:1",
                            }
                        }
                    },
                }
            ],
            "error": None,
        }
    }
    monkeypatch.setattr(sources, "_request_bytes", lambda *args, **kwargs: json.dumps(payload).encode())

    bars = sources.fetch_yahoo_daily_bars("TEST", start=date(2026, 8, 1))

    assert len(bars) == 1
    assert bars.attrs["corporate_actions"][0]["action_type"] == "split"
    assert bars.attrs["corporate_actions"][0]["value"] == 4.0


def test_stooq_close_is_not_mislabeled_as_adjusted(monkeypatch) -> None:
    csv_payload = b"Date,Open,High,Low,Close,Volume\n2026-08-03,50,51,49,50.5,1000000\n"
    monkeypatch.setattr(sources, "_request_bytes", lambda *args, **kwargs: csv_payload)

    bars = sources.fetch_stooq_daily_bars("TEST", start=date(2026, 8, 1))

    assert bars["adjusted_close"].isna().all()
    assert bars.attrs["adjustment_available"] is False


def test_yahoo_open_daily_bar_is_excluded(monkeypatch) -> None:
    now = datetime.now(timezone.utc)
    timestamp = int(now.timestamp())
    payload = {
        "chart": {
            "result": [
                {
                    "timestamp": [timestamp],
                    "meta": {
                        "currentTradingPeriod": {
                            "regular": {"end": int((now + timedelta(hours=1)).timestamp())}
                        }
                    },
                    "indicators": {
                        "quote": [
                            {
                                "open": [50.0],
                                "high": [51.0],
                                "low": [49.0],
                                "close": [50.5],
                                "volume": [1_000_000],
                            }
                        ],
                        "adjclose": [{"adjclose": [50.5]}],
                    },
                }
            ],
            "error": None,
        }
    }
    monkeypatch.setattr(sources, "_request_bytes", lambda *args, **kwargs: json.dumps(payload).encode())

    bars = sources.fetch_yahoo_daily_bars("TEST", start=date.today() - timedelta(days=2))

    assert bars.empty
    assert bars.attrs["intraday_bar_excluded"] is True
