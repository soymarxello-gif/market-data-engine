from __future__ import annotations

import re

import pandas as pd


DEFAULT_MIN_MARKET_CAP = 2_800_000_000
DEFAULT_EXCHANGES = {"NYSE", "NASDAQ", "AMEX", "ARCA", "BATS"}
DEFAULT_TYPES = {"stock", "adr"}

EXCLUDED_NAME_PATTERNS = re.compile(
    r"\b(?:ETF|ETN|FUND|TRUST|PREFERRED|PFD|WARRANT|RIGHT|UNIT|SPAC)\b",
    flags=re.IGNORECASE,
)


def filter_universe(
    assets: pd.DataFrame,
    min_market_cap: float = DEFAULT_MIN_MARKET_CAP,
    allowed_exchanges: set[str] | None = None,
    allowed_types: set[str] | None = None,
) -> pd.DataFrame:
    allowed_exchanges = allowed_exchanges or DEFAULT_EXCHANGES
    allowed_types = allowed_types or DEFAULT_TYPES

    df = assets.copy()
    for column in [
        "ticker",
        "name",
        "asset_type",
        "exchange",
        "sector",
        "industry",
        "country",
        "currency",
        "is_active",
    ]:
        if column not in df.columns:
            df[column] = ""
    if "market_cap" not in df.columns:
        df["market_cap"] = pd.NA

    df["ticker"] = df["ticker"].astype(str).str.upper().str.strip()
    df["asset_type"] = df["asset_type"].astype(str).str.lower().str.strip()
    df["exchange"] = df["exchange"].astype(str).str.upper().str.strip()
    df["currency"] = df["currency"].fillna("USD").astype(str).str.upper().str.strip()
    df["is_active"] = df["is_active"].fillna(True).astype(str).str.lower().isin(
        {"true", "1", "yes", "y", "active"}
    )
    df["market_cap"] = pd.to_numeric(df["market_cap"], errors="coerce")
    source_subtype = (
        df["source_subtype"].astype(str).str.lower().str.strip()
        if "source_subtype" in df.columns
        else pd.Series("", index=df.index)
    )
    source_typespecs = (
        df["source_typespecs"].astype(str).str.lower()
        if "source_typespecs" in df.columns
        else pd.Series("", index=df.index)
    )

    mask = (
        df["is_active"]
        & df["asset_type"].isin(allowed_types)
        & df["exchange"].isin(allowed_exchanges)
        & (df["currency"] == "USD")
        & (df["market_cap"] >= min_market_cap)
        & ~source_subtype.isin({"preferred", "fund", "etf", "warrant", "unit"})
        & ~source_typespecs.str.contains("preferred|fund|etf|warrant|unit", na=False)
        & ~df["name"].astype(str).str.contains(EXCLUDED_NAME_PATTERNS, na=False)
    )
    return df.loc[mask].drop_duplicates(subset=["ticker"]).reset_index(drop=True)
