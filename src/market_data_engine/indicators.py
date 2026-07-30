from __future__ import annotations

import numpy as np
import pandas as pd


def _rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    rsi = 100 - (100 / (1 + rs))
    return rsi.mask((avg_loss == 0) & (avg_gain > 0), 100)


def _atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    previous_close = df["close"].shift(1)
    true_range = pd.concat(
        [
            df["high"] - df["low"],
            (df["high"] - previous_close).abs(),
            (df["low"] - previous_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return true_range.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()


def _obv(close: pd.Series, volume: pd.Series) -> pd.Series:
    direction = np.sign(close.diff()).fillna(0)
    return (direction * volume).cumsum()


def compute_indicators(
    bars: pd.DataFrame,
    rsi_period: int = 14,
    atr_period: int = 14,
    macd_fast: int = 12,
    macd_slow: int = 26,
    macd_signal: int = 9,
) -> pd.DataFrame:
    required = {"ticker", "date", "open", "high", "low", "close", "volume"}
    missing = required - set(bars.columns)
    if missing:
        raise ValueError(f"Missing required columns: {sorted(missing)}")

    df = bars.copy()
    df["date"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
    df = df.sort_values(["ticker", "date"]).reset_index(drop=True)
    if "adjusted_close" not in df.columns:
        df["adjusted_close"] = np.nan

    frames: list[pd.DataFrame] = []
    for ticker, g in df.groupby("ticker", sort=False):
        g = g.copy().reset_index(drop=True)
        close = g["close"].astype(float)
        volume = g["volume"].astype(float)

        out = pd.DataFrame(
            {
                "ticker": ticker,
                "date": g["date"],
                "close": close,
                "adjusted_close": g["adjusted_close"],
                "dollar_volume": close * volume,
                "return_1d": close.pct_change(1),
                "return_5d": close.pct_change(5),
                "return_21d": close.pct_change(21),
                "return_63d": close.pct_change(63),
                "return_126d": close.pct_change(126),
                "return_252d": close.pct_change(252),
                "sma_20": close.rolling(20, min_periods=20).mean(),
                "sma_50": close.rolling(50, min_periods=50).mean(),
                "sma_150": close.rolling(150, min_periods=150).mean(),
                "sma_200": close.rolling(200, min_periods=200).mean(),
                "ema_20": close.ewm(span=20, adjust=False, min_periods=20).mean(),
                "rsi_14": _rsi(close, rsi_period),
                "obv": _obv(close, volume),
                "atr_14": _atr(g, atr_period),
                "mom_10": close.diff(10),
                "mom_20": close.diff(20),
                "mom_63": close.diff(63),
                "mom_126": close.diff(126),
                "mom_252": close.diff(252),
                "rel_volume_20": volume / volume.rolling(20, min_periods=20).mean(),
                "range_pct": (g["high"] - g["low"]) / close.replace(0, np.nan),
                "close_position_in_range": (close - g["low"])
                / (g["high"] - g["low"]).replace(0, np.nan),
            }
        )
        ema_fast = close.ewm(span=macd_fast, adjust=False, min_periods=macd_fast).mean()
        ema_slow = close.ewm(span=macd_slow, adjust=False, min_periods=macd_slow).mean()
        out["macd_line"] = ema_fast - ema_slow
        out["macd_signal"] = out["macd_line"].ewm(
            span=macd_signal, adjust=False, min_periods=macd_signal
        ).mean()
        out["macd_hist"] = out["macd_line"] - out["macd_signal"]
        out["atr_pct_14"] = out["atr_14"] / close.replace(0, np.nan)
        frames.append(out)

    result = pd.concat(frames, ignore_index=True)
    return result.replace({np.inf: np.nan, -np.inf: np.nan})
