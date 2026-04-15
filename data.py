"""
data.py — Price data fetcher for pairs backtest.
Primary: Polygon.io REST API.
Fallback: yfinance (for testing without a Polygon key).
"""

from __future__ import annotations

import os
import time
import datetime as dt
from pathlib import Path

import numpy as np
import pandas as pd

# ── Polygon client (lazy import — works even if key is missing) ───────────────
def _polygon_client():
    from polygon import RESTClient
    from config import POLYGON_API_KEY
    if not POLYGON_API_KEY:
        raise RuntimeError(
            "POLYGON_API_KEY not set.\n"
            "  1. Sign up free at https://polygon.io\n"
            "  2. Add POLYGON_API_KEY=your_key to /Users/mini4/pairs-backtest/.env\n"
            "  3. Rerun — falls back to yfinance in the meantime."
        )
    return RESTClient(POLYGON_API_KEY)


# ── Cache (simple parquet on disk so we don't re-download) ───────────────────
CACHE_DIR = Path(__file__).parent / ".cache"
CACHE_DIR.mkdir(exist_ok=True)


def _cache_path(ticker: str, start: str, end: str, timespan: str, multiplier: int) -> Path:
    safe = ticker.replace(":", "_").replace("/", "_")
    return CACHE_DIR / f"{safe}_{start}_{end}_{multiplier}{timespan}.parquet"


def _from_cache(path: Path) -> pd.DataFrame | None:
    if path.exists():
        age_hours = (time.time() - path.stat().st_mtime) / 3600
        if age_hours < 4:   # treat cache as fresh for 4h
            return pd.read_parquet(path)
    return None


def _to_cache(path: Path, df: pd.DataFrame) -> None:
    try:
        df.to_parquet(path)
    except Exception:
        pass


# ── Polygon fetch ─────────────────────────────────────────────────────────────

def _fetch_polygon(
    ticker: str,
    start: str,
    end: str,
    timespan: str = "day",
    multiplier: int = 1,
) -> pd.DataFrame:
    """
    Fetch OHLCV bars from Polygon.io.

    timespan: "minute", "hour", "day"
    multiplier: 1 = 1-day, 5 = 5-minute, etc.

    Returns DataFrame with DatetimeIndex (UTC) and columns: open, high, low, close, volume.
    Raises RuntimeError if no data returned or API error.
    """
    cache_path = _cache_path(ticker, start, end, timespan, multiplier)
    cached = _from_cache(cache_path)
    if cached is not None:
        print(f"  [cache] {ticker} {multiplier}{timespan} {start}→{end}", flush=True)
        return cached

    print(f"  [polygon] fetching {ticker} {multiplier}{timespan} {start}→{end} ...", flush=True)
    client = _polygon_client()

    rows = []
    for agg in client.list_aggs(
        ticker=ticker,
        multiplier=multiplier,
        timespan=timespan,
        from_=start,
        to=end,
        adjusted=True,
        limit=50000,
    ):
        rows.append({
            "ts":     agg.timestamp,     # ms since epoch
            "open":   agg.open,
            "high":   agg.high,
            "low":    agg.low,
            "close":  agg.close,
            "volume": agg.volume or 0.0,
        })

    if not rows:
        raise RuntimeError(f"Polygon returned no data for {ticker} ({start}→{end})")

    df = pd.DataFrame(rows)
    df["ts"] = pd.to_datetime(df["ts"], unit="ms", utc=True)
    df = df.set_index("ts").sort_index()
    df.index = df.index.rename("datetime")

    _to_cache(cache_path, df)
    return df


# ── yfinance fallback ─────────────────────────────────────────────────────────

def _fetch_yfinance(ticker: str, start: str, end: str, interval: str = "1d") -> pd.DataFrame:
    """Fetch via yfinance. Returns same schema as _fetch_polygon."""
    import yfinance as yf
    os.makedirs(os.path.join(os.path.expanduser("~"), ".cache", "py-yfinance"), exist_ok=True)

    cache_path = _cache_path(ticker, start, end, interval, 1)
    cached = _from_cache(cache_path)
    if cached is not None:
        print(f"  [cache] {ticker} yf:{interval} {start}→{end}", flush=True)
        return cached

    print(f"  [yfinance] fetching {ticker} {interval} {start}→{end} ...", flush=True)
    raw = yf.download(ticker, start=start, end=end, interval=interval,
                      auto_adjust=True, progress=False)

    if raw.empty:
        raise RuntimeError(f"yfinance returned no data for {ticker}")

    # Flatten MultiIndex if present
    if isinstance(raw.columns, pd.MultiIndex):
        raw.columns = [c[0].lower() for c in raw.columns]
    else:
        raw.columns = [c.lower() for c in raw.columns]

    # Standardise index to UTC DatetimeIndex
    if raw.index.tzinfo is None:
        raw.index = raw.index.tz_localize("America/New_York")
    raw.index = raw.index.tz_convert("UTC").rename("datetime")

    df = raw[["open", "high", "low", "close", "volume"]].copy()
    df = df[df["close"].notna()]

    _to_cache(cache_path, df)
    return df


# ── Public API ────────────────────────────────────────────────────────────────

def fetch_pair_data(
    pair_cfg: dict,
    start: str,
    end: str,
    timespan: str = "day",
    multiplier: int = 1,
    force_yf: bool = False,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    Fetch both legs of a pair and return aligned DataFrames.

    pair_cfg: dict from config.PAIRS (has polygon_a/b and yf_a/b keys)
    timespan: "day", "minute", "hour"
    multiplier: 1 for daily, 5 for 5-minute, etc.
    force_yf: force yfinance even if Polygon key exists

    Returns (df_a, df_b) both with DatetimeIndex and close/volume columns.
    Raises if either leg fails.
    """
    from config import POLYGON_API_KEY

    use_polygon = bool(POLYGON_API_KEY) and not force_yf

    if use_polygon:
        try:
            df_a = _fetch_polygon(pair_cfg["polygon_a"], start, end, timespan, multiplier)
            df_b = _fetch_polygon(pair_cfg["polygon_b"], start, end, timespan, multiplier)
            print(f"  Polygon: {len(df_a)} bars for {pair_cfg['leg_a']}, "
                  f"{len(df_b)} bars for {pair_cfg['leg_b']}", flush=True)
        except Exception as e:
            print(f"  Polygon failed ({e}), falling back to yfinance...", flush=True)
            use_polygon = False

    if not use_polygon:
        yf_interval = "1d" if timespan == "day" else f"{multiplier}m"
        df_a = _fetch_yfinance(pair_cfg["yf_a"], start, end, yf_interval)
        df_b = _fetch_yfinance(pair_cfg["yf_b"], start, end, yf_interval)
        print(f"  yfinance: {len(df_a)} bars for {pair_cfg['leg_a']}, "
              f"{len(df_b)} bars for {pair_cfg['leg_b']}", flush=True)

    # Align to common timestamps (inner join on index)
    common = df_a.index.intersection(df_b.index)
    if len(common) < 100:
        raise RuntimeError(
            f"Only {len(common)} common bars after alignment — need at least 100"
        )
    df_a = df_a.loc[common]
    df_b = df_b.loc[common]

    print(f"  Aligned: {len(common)} bars ({common[0].date()} → {common[-1].date()})",
          flush=True)
    return df_a, df_b
