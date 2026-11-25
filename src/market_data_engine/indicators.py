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
        raw_close = pd.to_numeric(g["close"], errors="coerce").astype(float)
        adjusted_close = pd.to_numeric(g["adjusted_close"], errors="coerce")
        valid_adjusted = adjusted_close.gt(0) & raw_close.gt(0)
        adjustment_factor = (adjusted_close / raw_close).where(valid_adjusted, 1.0)
        analysis_close = raw_close * adjustment_factor
        adjusted_ohlc = g[["open", "high", "low", "close"]].astype(float).mul(
            adjustment_factor,
            axis=0,
        )
        volume = g["volume"].astype(float)

        out = pd.DataFrame(
            {
                "ticker": ticker,
                "date": g["date"],
                "close": raw_close,
                "adjusted_close": analysis_close,
                "dollar_volume": raw_close * volume,
                "return_1d": analysis_close.pct_change(1),
                "return_5d": analysis_close.pct_change(5),
                "return_21d": analysis_close.pct_change(21),
                "return_63d": analysis_close.pct_change(63),
                "return_126d": analysis_close.pct_change(126),
                "return_252d": analysis_close.pct_change(252),
                "sma_20": analysis_close.rolling(20, min_periods=20).mean(),
                "sma_50": analysis_close.rolling(50, min_periods=50).mean(),
                "sma_150": analysis_close.rolling(150, min_periods=150).mean(),
                "sma_200": analysis_close.rolling(200, min_periods=200).mean(),
                "ema_20": analysis_close.ewm(span=20, adjust=False, min_periods=20).mean(),
                "rsi_14": _rsi(analysis_close, rsi_period),
                "obv": _obv(analysis_close, volume),
                "atr_14": _atr(adjusted_ohlc, atr_period),
                "mom_10": analysis_close.diff(10),
                "mom_20": analysis_close.diff(20),
                "mom_63": analysis_close.diff(63),
                "mom_126": analysis_close.diff(126),
                "mom_252": analysis_close.diff(252),
                "rel_volume_20": volume / volume.rolling(20, min_periods=20).mean(),
                "range_pct": (adjusted_ohlc["high"] - adjusted_ohlc["low"])
                / analysis_close.replace(0, np.nan),
                "close_position_in_range": (analysis_close - adjusted_ohlc["low"])
                / (adjusted_ohlc["high"] - adjusted_ohlc["low"]).replace(0, np.nan),
                "adjustment_factor": adjustment_factor,
                "price_basis": np.where(valid_adjusted, "adjusted_close", "raw_close_fallback"),
            }
        )
        ema_fast = analysis_close.ewm(span=macd_fast, adjust=False, min_periods=macd_fast).mean()
        ema_slow = analysis_close.ewm(span=macd_slow, adjust=False, min_periods=macd_slow).mean()
        out["macd_line"] = ema_fast - ema_slow
        out["macd_signal"] = out["macd_line"].ewm(
            span=macd_signal, adjust=False, min_periods=macd_signal
        ).mean()
        out["macd_hist"] = out["macd_line"] - out["macd_signal"]
        out["atr_pct_14"] = out["atr_14"] / analysis_close.replace(0, np.nan)
        low_14 = adjusted_ohlc["low"].rolling(14, min_periods=14).min()
        high_14 = adjusted_ohlc["high"].rolling(14, min_periods=14).max()
        fast_k = 100.0 * (analysis_close - low_14) / (high_14 - low_14).replace(0, np.nan)
        out["stoch_k_14_3_3"] = fast_k.rolling(3, min_periods=3).mean()
        out["stoch_d_14_3_3"] = out["stoch_k_14_3_3"].rolling(3, min_periods=3).mean()
        frames.append(out)

    result = pd.concat(frames, ignore_index=True)
    return result.replace({np.inf: np.nan, -np.inf: np.nan})

