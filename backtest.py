#!/usr/bin/env python3
"""
backtest.py — OOS pairs backtest + walk-forward for Lighter DEX targets.

Usage:
  python backtest.py                         # all pairs, daily, 2024-2026
  python backtest.py --pair NVDA_AMD         # single pair
  python backtest.py --pair XAU_XAG --walk-forward
  python backtest.py --pair NVDA_AMD --sweep  # parameter grid search
  python backtest.py --interval 5m           # 5-minute bars (requires paid Polygon plan)
  python backtest.py --force-yf              # force yfinance (testing without Polygon key)
"""

from __future__ import annotations

import argparse
import csv
import itertools
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

# Project imports
sys.path.insert(0, str(Path(__file__).parent))
from config import (
    PAIRS, PARAM_GRID,
    ENTRY_Z, EXIT_Z, HARD_STOP_Z, WINDOW, ENTRY_CONFIRM_BARS, MAX_HOLD_BARS,
    SLIPPAGE_BPS, BACKTEST_START, BACKTEST_END,
    WF_IS_BARS, WF_OOS_BARS, WF_STEP,
)
from data import fetch_pair_data


# ── Strategy params (frozen snapshot for one backtest run) ───────────────────

@dataclass
class StrategyParams:
    window:            int   = WINDOW
    entry_z:           float = ENTRY_Z
    exit_z:            float = EXIT_Z
    hard_stop_z:       float = HARD_STOP_Z
    confirm_bars:      int   = ENTRY_CONFIRM_BARS
    max_hold_bars:     int   = MAX_HOLD_BARS
    slippage_bps:      float = SLIPPAGE_BPS


# ── Trade record ──────────────────────────────────────────────────────────────

@dataclass
class Trade:
    entry_bar:    int
    exit_bar:     int
    side:         str           # "LONG" or "SHORT"
    entry_z:      float
    exit_z:       float
    entry_a:      float         # leg A entry price
    entry_b:      float
    exit_a:       float
    exit_b:       float
    hedge:        float         # hedge ratio at entry
    pnl_pct:      float         # return % on notional
    reason:       str           # TARGET / HARD_STOP / MAX_HOLD


# ── Core OOS z-score (identical logic to trader.py) ──────────────────────────

def calc_zscore_oos(
    a_bars: np.ndarray,
    b_bars: np.ndarray,
    window: int,
) -> tuple[Optional[float], Optional[float], Optional[float], Optional[float], Optional[float]]:
    """
    OOS z-score: regression fit on bars[-(window+1):-1], score bar[-1].
    Returns (z, hedge, alpha, spread_mean, spread_std) or (None,)*5.
    """
    if len(a_bars) < window + 1:
        return None, None, None, None, None

    a_fit = a_bars[-(window + 1):-1]
    b_fit = b_bars[-(window + 1):-1]
    a_cur = float(a_bars[-1])
    b_cur = float(b_bars[-1])

    X = np.column_stack([np.ones(window), b_fit])
    try:
        beta, _, _, _ = np.linalg.lstsq(X, a_fit, rcond=None)
    except np.linalg.LinAlgError:
        return None, None, None, None, None

    alpha, hedge = float(beta[0]), float(beta[1])
    residuals    = a_fit - (alpha + hedge * b_fit)
    spread_mean  = float(residuals.mean())
    spread_std   = float(residuals.std(ddof=1))

    if spread_std < 1e-8:
        return None, None, None, None, None

    current_spread = a_cur - (alpha + hedge * b_cur)
    z = (current_spread - spread_mean) / spread_std
    return z, hedge, alpha, spread_mean, spread_std


def calc_zscore_frozen(
    a_cur: float,
    b_cur: float,
    alpha: float,
    hedge: float,
    spread_mean: float,
    spread_std: float,
) -> Optional[float]:
    """Score current bar against frozen entry model."""
    if spread_std < 1e-8:
        return None
    spread = a_cur - (alpha + hedge * b_cur)
    return (spread - spread_mean) / spread_std


# ── Single-run backtest ───────────────────────────────────────────────────────

def run_backtest(
    a_closes: np.ndarray,
    b_closes: np.ndarray,
    params: StrategyParams,
    slippage_bps: float = SLIPPAGE_BPS,
) -> list[Trade]:
    """
    Simulate pairs trading on pre-aligned close arrays.
    Returns list of Trade objects.
    """
    n        = len(a_closes)
    trades: list[Trade] = []

    in_pos       = False
    side         = ""
    entry_bar    = 0
    entry_a      = 0.0
    entry_b      = 0.0
    entry_z_val  = 0.0
    frz_hedge    = 0.0
    frz_alpha    = 0.0
    frz_smean    = 0.0
    frz_sstd     = 0.0
    confirm_cnt  = 0
    pending_side = ""

    slip = slippage_bps / 10_000   # fraction

    for i in range(params.window + 2, n):
        a_win = a_closes[: i + 1]
        b_win = b_closes[: i + 1]
        a_cur = float(a_closes[i])
        b_cur = float(b_closes[i])

        if not in_pos:
            z, hedge, alpha, smean, sstd = calc_zscore_oos(a_win, b_win, params.window)
            if z is None:
                continue

            # 2-bar confirmation
            new_side = "SHORT" if z >= params.entry_z else ("LONG" if z <= -params.entry_z else "")
            if new_side == "":
                confirm_cnt  = 0
                pending_side = ""
                continue

            if new_side != pending_side:
                confirm_cnt  = 1
                pending_side = new_side
                continue
            confirm_cnt += 1
            if confirm_cnt < params.confirm_bars:
                continue

            # Enter
            confirm_cnt  = 0
            pending_side = ""
            in_pos       = True
            side         = new_side
            entry_bar    = i
            entry_a      = a_cur * (1 + slip * (1 if side == "LONG" else -1))
            entry_b      = b_cur * (1 - slip * (1 if side == "LONG" else -1))
            entry_z_val  = z
            frz_hedge    = hedge
            frz_alpha    = alpha
            frz_smean    = smean
            frz_sstd     = sstd

        else:
            z = calc_zscore_frozen(a_cur, b_cur, frz_alpha, frz_hedge, frz_smean, frz_sstd)
            if z is None:
                continue

            is_target   = abs(z) <= params.exit_z
            is_stop     = (z >= params.hard_stop_z if side == "SHORT" else z <= -params.hard_stop_z)
            is_max_hold = (i - entry_bar) >= params.max_hold_bars

            if not (is_target or is_stop or is_max_hold):
                continue

            reason = "TARGET" if is_target else ("HARD_STOP" if is_stop else "MAX_HOLD")

            # Exit with slippage (adverse to trade direction)
            exit_a = a_cur * (1 - slip * (1 if side == "LONG" else -1))
            exit_b = b_cur * (1 + slip * (1 if side == "LONG" else -1))

            # PnL on notional: leg A 1 unit, leg B hedge units
            a_size  = 1.0
            b_size  = abs(frz_hedge)
            if side == "LONG":
                pnl_a = (exit_a - entry_a) / entry_a
                pnl_b = -(exit_b - entry_b) / entry_b
            else:
                pnl_a = -(exit_a - entry_a) / entry_a
                pnl_b = (exit_b - entry_b) / entry_b
            # Dollar-weighted avg (leg A notional = leg B notional via hedge)
            pnl_pct = (pnl_a * a_size + pnl_b * b_size) / (a_size + b_size)

            trades.append(Trade(
                entry_bar=entry_bar, exit_bar=i,
                side=side,
                entry_z=entry_z_val, exit_z=z,
                entry_a=entry_a, entry_b=entry_b,
                exit_a=exit_a, exit_b=exit_b,
                hedge=frz_hedge,
                pnl_pct=pnl_pct,
                reason=reason,
            ))

            in_pos = False

    return trades


# ── Stats ─────────────────────────────────────────────────────────────────────

def compute_stats(trades: list[Trade], label: str = "") -> dict:
    if not trades:
        return {"label": label, "n_trades": 0, "sharpe": 0.0, "profit_factor": 0.0,
                "win_rate": 0.0, "net_pnl_pct": 0.0, "max_dd_pct": 0.0}

    pnls    = [t.pnl_pct for t in trades]
    wins    = [p for p in pnls if p > 0]
    losses  = [p for p in pnls if p <= 0]
    gross_w = sum(wins)
    gross_l = abs(sum(losses))
    pf      = gross_w / gross_l if gross_l > 0 else float("inf")
    win_r   = len(wins) / len(pnls) * 100
    net     = sum(pnls) * 100

    # Drawdown (cumulative equity curve)
    cum     = np.cumsum(pnls)
    roll_mx = np.maximum.accumulate(cum)
    dd      = roll_mx - cum
    max_dd  = float(dd.max()) * 100

    # Sharpe: per-trade PnL / std, annualised by assuming 100 trades/year as reference
    pnl_arr = np.array(pnls)
    sharpe  = (pnl_arr.mean() / pnl_arr.std(ddof=1) * np.sqrt(252)) if len(pnls) > 1 else 0.0

    return {
        "label":          label,
        "n_trades":       len(trades),
        "win_rate":       round(win_r, 1),
        "net_pnl_pct":    round(net, 3),
        "profit_factor":  round(pf, 3),
        "sharpe":         round(sharpe, 3),
        "max_dd_pct":     round(max_dd, 3),
        "avg_win_pct":    round(np.mean(wins) * 100, 4) if wins else 0.0,
        "avg_loss_pct":   round(np.mean(losses) * 100, 4) if losses else 0.0,
        "n_target":       sum(1 for t in trades if t.reason == "TARGET"),
        "n_stop":         sum(1 for t in trades if t.reason == "HARD_STOP"),
        "n_maxhold":      sum(1 for t in trades if t.reason == "MAX_HOLD"),
    }


# ── Walk-forward ──────────────────────────────────────────────────────────────

def _best_params_on_is(
    a: np.ndarray,
    b: np.ndarray,
    metric: str = "profit_factor",
) -> StrategyParams:
    """Grid-search the param grid on in-sample window; return best params."""
    best_score  = -1e9
    best_params = StrategyParams()

    combos = list(itertools.product(
        PARAM_GRID["window"],
        PARAM_GRID["entry_z"],
        PARAM_GRID["exit_z"],
        PARAM_GRID["hard_stop_z"],
    ))

    for window, entry_z, exit_z, stop_z in combos:
        if exit_z >= entry_z:          # degenerate
            continue
        p = StrategyParams(
            window=window, entry_z=entry_z, exit_z=exit_z, hard_stop_z=stop_z
        )
        trades = run_backtest(a, b, p)
        # Require at least 5 trades in IS so OOS has a chance to produce trades
        if len(trades) < 5:
            continue
        stats = compute_stats(trades)
        score = stats.get(metric, 0.0)
        if score > best_score:
            best_score  = score
            best_params = p

    return best_params


def walk_forward(
    a_closes: np.ndarray,
    b_closes: np.ndarray,
    optimize_on: str = "profit_factor",
) -> tuple[list[Trade], list[dict]]:
    """
    Walk-forward backtest.
    IS: WF_IS_BARS, OOS: WF_OOS_BARS, step: WF_STEP.
    Returns (all_oos_trades, window_summaries).
    """
    n            = len(a_closes)
    all_trades:  list[Trade] = []
    summaries:   list[dict]  = []
    start        = WF_IS_BARS

    while start + WF_OOS_BARS <= n:
        is_start  = start - WF_IS_BARS
        is_end    = start
        oos_start = start
        oos_end   = min(start + WF_OOS_BARS, n)

        a_is = a_closes[is_start:is_end]
        b_is = b_closes[is_start:is_end]
        a_os = a_closes[oos_start:oos_end]
        b_os = b_closes[oos_start:oos_end]

        # Optimise on IS
        best_p = _best_params_on_is(a_is, b_is, metric=optimize_on)

        # Evaluate on OOS
        oos_trades = run_backtest(a_os, b_os, best_p)
        is_trades  = run_backtest(a_is, b_is, best_p)

        is_stats  = compute_stats(is_trades,  f"IS  [{is_start}:{is_end}]")
        oos_stats = compute_stats(oos_trades, f"OOS [{oos_start}:{oos_end}]")

        summaries.append({
            "is_start":  is_start,
            "is_end":    is_end,
            "oos_start": oos_start,
            "oos_end":   oos_end,
            "best_window":    best_p.window,
            "best_entry_z":   best_p.entry_z,
            "best_exit_z":    best_p.exit_z,
            "best_stop_z":    best_p.hard_stop_z,
            "is_pf":          is_stats["profit_factor"],
            "oos_pf":         oos_stats["profit_factor"],
            "is_sharpe":      is_stats["sharpe"],
            "oos_sharpe":     oos_stats["sharpe"],
            "oos_trades":     oos_stats["n_trades"],
            "oos_net_pct":    oos_stats["net_pnl_pct"],
        })

        # Adjust bar indices to be relative to full array
        for t in oos_trades:
            t.entry_bar += oos_start
            t.exit_bar  += oos_start
        all_trades.extend(oos_trades)

        start += WF_STEP

    return all_trades, summaries


# ── Reporting ─────────────────────────────────────────────────────────────────

def print_stats(stats: dict) -> None:
    label = stats.get("label", "")
    n     = stats["n_trades"]
    if n == 0:
        print(f"  {label}: 0 trades")
        return
    print(
        f"  {label}:"
        f"  trades={n}"
        f"  win={stats['win_rate']}%"
        f"  PF={stats['profit_factor']}"
        f"  Sharpe={stats['sharpe']}"
        f"  net={stats['net_pnl_pct']}%"
        f"  maxDD={stats['max_dd_pct']}%"
        f"  [T={stats['n_target']} S={stats['n_stop']} H={stats['n_maxhold']}]"
    )


def save_results(pair_name: str, trades: list[Trade], stats: dict, label: str) -> None:
    out_dir = Path(__file__).parent / "results"
    out_dir.mkdir(exist_ok=True)
    csv_path = out_dir / f"{pair_name}_{label}.csv"
    with open(csv_path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["entry_bar", "exit_bar", "side", "entry_z", "exit_z",
                    "entry_a", "entry_b", "exit_a", "exit_b", "hedge",
                    "pnl_pct", "reason"])
        for t in trades:
            w.writerow([
                t.entry_bar, t.exit_bar, t.side,
                round(t.entry_z, 4), round(t.exit_z, 4),
                round(t.entry_a, 4), round(t.entry_b, 4),
                round(t.exit_a,  4), round(t.exit_b,  4),
                round(t.hedge,   6),
                round(t.pnl_pct * 100, 4),
                t.reason,
            ])
    print(f"  Saved: {csv_path}")


def save_wf_summary(pair_name: str, summaries: list[dict]) -> None:
    out_dir = Path(__file__).parent / "results"
    out_dir.mkdir(exist_ok=True)
    path = out_dir / f"{pair_name}_wf_windows.csv"
    if not summaries:
        return
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(summaries[0].keys()))
        w.writeheader()
        w.writerows(summaries)
    print(f"  Saved walk-forward summary: {path}")


# ── CLI ───────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Pairs backtest for Lighter DEX")
    parser.add_argument("--pair",       default="all",  help="Pair key (e.g. NVDA_AMD) or 'all'")
    parser.add_argument("--start",      default=BACKTEST_START)
    parser.add_argument("--end",        default=BACKTEST_END)
    parser.add_argument("--interval",   default="1d",   help="1d | 5m | 1h")
    parser.add_argument("--walk-forward", action="store_true", help="Run walk-forward validation")
    parser.add_argument("--sweep",      action="store_true",   help="Full parameter grid sweep")
    parser.add_argument("--force-yf",   action="store_true",   help="Force yfinance (no Polygon)")
    parser.add_argument("--save",       action="store_true",   help="Save trade CSV to results/")
    args = parser.parse_args()

    # Parse interval → Polygon timespan + multiplier
    if args.interval == "1d":
        timespan, multiplier = "day", 1
    elif args.interval.endswith("m"):
        timespan, multiplier = "minute", int(args.interval[:-1])
    elif args.interval.endswith("h"):
        timespan, multiplier = "hour", int(args.interval[:-1])
    else:
        sys.exit(f"Unknown interval: {args.interval}")

    target_pairs = (
        {k: v for k, v in PAIRS.items() if k == args.pair}
        if args.pair != "all"
        else PAIRS
    )
    if not target_pairs:
        sys.exit(f"Unknown pair: {args.pair}. Options: {list(PAIRS.keys())}")

    for pair_name, pair_cfg in target_pairs.items():
        print(f"\n{'='*60}")
        print(f"  {pair_name}: {pair_cfg['description']}")
        print(f"  {args.start} → {args.end}  interval={args.interval}")
        print(f"{'='*60}")

        # ── Fetch data ────────────────────────────────────────────
        try:
            df_a, df_b = fetch_pair_data(
                pair_cfg, args.start, args.end,
                timespan=timespan, multiplier=multiplier,
                force_yf=args.force_yf,
            )
        except Exception as e:
            print(f"  ERROR fetching data: {e}")
            continue

        a_closes = df_a["close"].values.astype(float)
        b_closes = df_b["close"].values.astype(float)
        dates    = df_a.index

        # ── Walk-forward ──────────────────────────────────────────
        if args.walk_forward:
            print(f"\n  Running walk-forward (IS={WF_IS_BARS}d OOS={WF_OOS_BARS}d step={WF_STEP}d)...")
            wf_trades, summaries = walk_forward(a_closes, b_closes)
            wf_stats = compute_stats(wf_trades, "Walk-Forward OOS")
            print_stats(wf_stats)
            print(f"\n  Window-by-window OOS:")
            for s in summaries:
                print(
                    f"    OOS[{s['oos_start']}:{s['oos_end']}]"
                    f"  PF={s['oos_pf']:.3f}"
                    f"  Sharpe={s['oos_sharpe']:.3f}"
                    f"  net={s['oos_net_pct']:.3f}%"
                    f"  trades={s['oos_trades']}"
                    f"  (best params: w={s['best_window']}"
                    f"  ez={s['best_entry_z']}"
                    f"  xz={s['best_exit_z']}"
                    f"  sz={s['best_stop_z']})"
                )
            if args.save:
                save_results(pair_name, wf_trades, wf_stats, "walkforward")
                save_wf_summary(pair_name, summaries)
            continue

        # ── Parameter sweep ───────────────────────────────────────
        if args.sweep:
            print(f"\n  Parameter sweep ({len(list(itertools.product(*PARAM_GRID.values())))} combos)...")
            rows = []
            combos = list(itertools.product(
                PARAM_GRID["window"],
                PARAM_GRID["entry_z"],
                PARAM_GRID["exit_z"],
                PARAM_GRID["hard_stop_z"],
            ))
            for window, entry_z, exit_z, stop_z in combos:
                if exit_z >= entry_z:
                    continue
                p = StrategyParams(window=window, entry_z=entry_z,
                                   exit_z=exit_z, hard_stop_z=stop_z)
                trades = run_backtest(a_closes, b_closes, p)
                s = compute_stats(trades)
                rows.append({
                    "window": window, "entry_z": entry_z,
                    "exit_z": exit_z, "stop_z": stop_z,
                    **{k: s[k] for k in ["n_trades","win_rate","profit_factor","sharpe","net_pnl_pct","max_dd_pct"]}
                })
            df_res = pd.DataFrame(rows).sort_values("profit_factor", ascending=False)
            print(f"\n  Top 10 by profit_factor:")
            print(df_res.head(10).to_string(index=False))
            if args.save:
                path = Path(__file__).parent / "results" / f"{pair_name}_sweep.csv"
                df_res.to_csv(path, index=False)
                print(f"  Saved sweep: {path}")
            continue

        # ── Single run with default params ────────────────────────
        params = StrategyParams()
        trades = run_backtest(a_closes, b_closes, params)
        stats  = compute_stats(trades, f"{pair_name} (default params)")
        print_stats(stats)

        if args.save:
            save_results(pair_name, trades, stats, "default")


if __name__ == "__main__":
    main()
