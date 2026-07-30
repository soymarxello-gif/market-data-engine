from __future__ import annotations

import pandas as pd


def validate_bars(df: pd.DataFrame) -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []
    required = ["ticker", "date", "open", "high", "low", "close", "volume"]
    for column in required:
        if column not in df.columns:
            issues.append(
                {
                    "severity": "error",
                    "code": "missing_column",
                    "message": f"Missing required column: {column}",
                }
            )
    if issues:
        return issues

    for row in df.itertuples(index=False):
        ticker = getattr(row, "ticker", None)
        date = str(getattr(row, "date", ""))[:10]
        open_ = float(getattr(row, "open"))
        high = float(getattr(row, "high"))
        low = float(getattr(row, "low"))
        close = float(getattr(row, "close"))
        volume = float(getattr(row, "volume"))
        if low > high:
            issues.append(
                {
                    "ticker": ticker,
                    "date": date,
                    "severity": "error",
                    "code": "bad_range",
                    "message": "Low is greater than high.",
                }
            )
        if any(value <= 0 for value in [open_, high, low, close]):
            issues.append(
                {
                    "ticker": ticker,
                    "date": date,
                    "severity": "error",
                    "code": "non_positive_price",
                    "message": "OHLC contains non-positive values.",
                }
            )
        if volume < 0:
            issues.append(
                {
                    "ticker": ticker,
                    "date": date,
                    "severity": "error",
                    "code": "negative_volume",
                    "message": "Volume is negative.",
                }
            )
    return issues

