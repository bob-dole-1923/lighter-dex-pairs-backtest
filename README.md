# Lighter DEX Pairs Backtest Framework (NVDA/AMD + XAU/XAG focus)

**Goal**: Clean, production-ready OOS z-score pairs trading system targeting **Lighter perpetuals** (zero fees, 10–20x leverage).

**Files included**:
- `data.py` — Polygon.io primary + yfinance fallback + parquet cache
- `backtest.py` — Exact same OOS z-score + frozen entry model as live `trader.py`, slippage (2 bp), walk-forward, param sweep
- `config.py` — Strategy params, Lighter-specific pairs/leverage, 2024-2026 date range
- Results CSVs in `/results/` folder (default runs + full sweep + walk-forward)

**Key backtest results (daily bars, 2024-01-01 → 2026-04-14, 2 bp slippage modeled)**

| Pair          | Run              | Trades | Win % | Profit Factor | Sharpe | Net %   | Max DD % |
|---------------|------------------|--------|-------|---------------|--------|---------|----------|
| NVDA/AMD      | Default          | 24     | 45.8  | **1.525**     | **2.59** | **+17.3** | -        |
| XAU/XAG       | Best sweep params (window=20, entry_z=1.8, exit_z=0.5, stop_z=3.5) | 36 | 50.0 | **1.862** | **2.911** | **+26.5** | 12.6 |

**Walk-forward (NVDA/AMD)**: Sparse on daily bars (typical low-frequency pairs behavior) but positive OOS in windows that produced trades.

**What I want reviewed (brutal honesty welcome)**:
1. Is the OOS z-score + frozen model implementation correct / truly lookahead-free?
2. Walk-forward realism — too few trades per OOS window on daily bars?
3. Param sensitivity / overfitting risk (see `XAU_XAG_sweep.csv`)
4. Readiness for live Lighter deployment (next step: lighter-python SDK + 5-minute bars)
5. Any red flags that would kill it on a zero-fee perp DEX

Feedback from real quants is extremely appreciated. Happy to run 5-minute bars once I have a Polygon Starter key or switch to Lighter WebSocket data.

Repo created following Grok’s exact recommendations.
