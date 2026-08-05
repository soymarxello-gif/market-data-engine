from __future__ import annotations

import math

import pandas as pd


class DataQualityError(ValueError):
    """Raised when a batch contains data that must not be persisted."""

    def __init__(self, issues: list[dict[str, str]]):
        self.issues = issues
        codes = sorted({issue.get("code", "unknown") for issue in issues})
        super().__init__(f"Blocking bar quality errors: {', '.join(codes)}")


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

    duplicate_mask = df.duplicated(subset=["ticker", "date"], keep=False)
    for row in df.loc[duplicate_mask, ["ticker", "date"]].drop_duplicates().itertuples(index=False):
        issues.append(
            {
                "ticker": str(row.ticker),
                "date": str(row.date)[:10],
                "severity": "error",
                "code": "duplicate_bar",
                "message": "Duplicate ticker/date row in the same source batch.",
            }
        )

    for row in df.itertuples(index=False):
        ticker = getattr(row, "ticker", None)
        date = str(getattr(row, "date", ""))[:10]
        try:
            open_ = float(getattr(row, "open"))
            high = float(getattr(row, "high"))
            low = float(getattr(row, "low"))
            close = float(getattr(row, "close"))
            volume = float(getattr(row, "volume"))
        except (TypeError, ValueError):
            issues.append(
                {
                    "ticker": str(ticker or ""),
                    "date": date,
                    "severity": "error",
                    "code": "non_numeric_bar",
                    "message": "OHLCV contains a non-numeric value.",
                }
            )
            continue
        if not all(math.isfinite(value) for value in [open_, high, low, close, volume]):
            issues.append(
                {
                    "ticker": str(ticker or ""),
                    "date": date,
                    "severity": "error",
                    "code": "non_finite_bar",
                    "message": "OHLCV contains NaN or infinity.",
                }
            )
            continue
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
        envelope_violation = high < max(open_, close) or low > min(open_, close)
        envelope_tolerance = max(0.01, abs(close) * 0.001)
        material_envelope_violation = (
            high + envelope_tolerance < max(open_, close)
            or low - envelope_tolerance > min(open_, close)
        )
        if material_envelope_violation:
            issues.append(
                {
                    "ticker": ticker,
                    "date": date,
                    "severity": "error",
                    "code": "ohlc_envelope_invalid",
                    "message": "Open or close falls outside the reported high/low range.",
                }
            )
        elif envelope_violation:
            issues.append(
                {
                    "ticker": ticker,
                    "date": date,
                    "severity": "warning",
                    "code": "ohlc_rounding_tolerance",
                    "message": "Minor OHLC envelope difference accepted within 0.10% tolerance.",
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

