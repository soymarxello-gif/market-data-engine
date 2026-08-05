from __future__ import annotations

import pandas as pd

from market_data_engine.indicators import compute_indicators


def test_indicators_use_adjusted_price_across_split() -> None:
    dates = pd.bdate_range("2026-01-02", periods=70)
    rows = []
    for index, bar_date in enumerate(dates):
        adjusted = 50.0 + index * 0.1
        raw = adjusted * 2.0 if index < 35 else adjusted
        rows.append(
            {
                "ticker": "TEST",
                "date": bar_date,
                "open": raw * 0.995,
                "high": raw * 1.01,
                "low": raw * 0.99,
                "close": raw,
                "adjusted_close": adjusted,
                "volume": 1_000_000,
            }
        )

    result = compute_indicators(pd.DataFrame(rows))
    split_row = result.iloc[35]

    assert abs(float(split_row["return_1d"])) < 0.01
    assert split_row["price_basis"] == "adjusted_close"
    assert float(split_row["adjustment_factor"]) == 1.0
    assert float(split_row["close"]) == float(rows[35]["close"])
    assert float(result.iloc[34]["adjustment_factor"]) == 0.5


def test_missing_adjusted_close_is_explicit_fallback() -> None:
    dates = pd.bdate_range("2026-01-02", periods=40)
    bars = pd.DataFrame(
        {
            "ticker": "RAW",
            "date": dates,
            "open": 20.0,
            "high": 21.0,
            "low": 19.0,
            "close": 20.0,
            "adjusted_close": None,
            "volume": 500_000,
        }
    )

    result = compute_indicators(bars)

    assert set(result["price_basis"]) == {"raw_close_fallback"}
    assert set(result["adjustment_factor"]) == {1.0}
