"""
config.py — Pairs Backtest Configuration
Data: Polygon.io (preferred) with yfinance fallback.
Target universe: Lighter DEX pairs only.
"""

import os
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))

# ── Polygon API ───────────────────────────────────────────────────────────────
POLYGON_API_KEY = os.getenv("POLYGON_API_KEY", "")

# ── Pairs universe ────────────────────────────────────────────────────────────
# Each entry: (leg_a, leg_b, polygon_a, polygon_b, yf_a, yf_b, description)
# polygon_*: ticker string for Polygon API (C: prefix = forex/metals)
# yf_*:      yfinance ticker for fallback
PAIRS = {
    "NVDA_AMD": {
        "leg_a":      "NVDA",
        "leg_b":      "AMD",
        "polygon_a":  "NVDA",
        "polygon_b":  "AMD",
        "yf_a":       "NVDA",
        "yf_b":       "AMD",
        "description": "NVDA vs AMD (semiconductor duopoly)",
        "leverage_a": 10,
        "leverage_b": 10,
    },
    "XAU_XAG": {
        "leg_a":      "XAU",
        "leg_b":      "XAG",
        "polygon_a":  "C:XAUUSD",
        "polygon_b":  "C:XAGUSD",
        "yf_a":       "GLD",   # ETF proxies for yfinance fallback
        "yf_b":       "SLV",
        "description": "Gold vs Silver (precious metals ratio)",
        "leverage_a": 20,
        "leverage_b": 20,
    },
    "COIN_MSTR": {
        "leg_a":      "COIN",
        "leg_b":      "MSTR",
        "polygon_a":  "COIN",
        "polygon_b":  "MSTR",
        "yf_a":       "COIN",
        "yf_b":       "MSTR",
        "description": "COIN vs MSTR (Bitcoin proxy pair)",
        "leverage_a": 10,
        "leverage_b": 10,
    },
    "TSLA_NVDA": {
        "leg_a":      "TSLA",
        "leg_b":      "NVDA",
        "polygon_a":  "TSLA",
        "polygon_b":  "NVDA",
        "yf_a":       "TSLA",
        "yf_b":       "NVDA",
        "description": "TSLA vs NVDA (EV/AI correlation)",
        "leverage_a": 10,
        "leverage_b": 10,
    },
}

# ── Default strategy parameters ───────────────────────────────────────────────
ENTRY_Z            = 1.8    # entry threshold (Grok recommendation: 1.8 vs old 1.5)
EXIT_Z             = 0.60   # exit threshold (Grok: 0.60 vs old 0.75)
HARD_STOP_Z        = 3.0    # stop-loss (Grok: 3.5, conservative at 3.0)
WINDOW             = 40     # OOS regression window in bars (Grok: 40-60)
ENTRY_CONFIRM_BARS = 2      # consecutive bars required to confirm entry
MAX_HOLD_BARS      = 20     # max bars held before forced exit

# ── Parameter grid for sweep ──────────────────────────────────────────────────
PARAM_GRID = {
    "window":      [20, 30, 40, 60],
    "entry_z":     [1.5, 1.8, 2.0],
    "exit_z":      [0.50, 0.60, 0.75],
    "hard_stop_z": [2.5, 3.0, 3.5],
}

# ── Walk-forward settings ─────────────────────────────────────────────────────
WF_IS_BARS  = 252   # in-sample window (trading days, ~1 year)
WF_OOS_BARS = 63    # out-of-sample window (~1 quarter)
WF_STEP     = 21    # roll step (~1 month)

# ── Transaction costs ─────────────────────────────────────────────────────────
# Lighter DEX: zero maker fees, near-zero taker fees
# Slippage model: 2bp per leg roundtrip (conservative for perp DEX)
SLIPPAGE_BPS = 2.0   # basis points per leg, both entry and exit

# ── Date range ────────────────────────────────────────────────────────────────
BACKTEST_START = "2024-01-01"
BACKTEST_END   = "2026-04-14"

# ── Regime filters (optional, flag-driven) ────────────────────────────────────
VIX_MAX = 30.0   # skip entries if VIX > this (requires VIX data)
