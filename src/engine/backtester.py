"""Survivorship-Free Solana DEX Strategy Backtester with Real AMM Price Impact.

Runs transparent deterministic strategies over real historical Solana pool OHLCV,
comparing:
  1. Naive Backtest (zero slippage, zero fees — what toy backtesters show)
  2. Reality-Adjusted Backtest (exact x*y=k AMM price impact from pool TVL + DEX fee + Solana priority fee)
  3. Buy & Hold Benchmark
"""

from __future__ import annotations

import math
from typing import Dict, List


def amm_price_impact_frac(order_usd: float, reserve_usd: float) -> float:
    """Exact constant-product x*y=k single-leg price impact fraction.

    With total pool liquidity R (split R/2 base and R/2 quote):
      impact = Q / (R/2 + Q) = 2Q / (R + 2Q)
    Monotonically increases with order size Q and approaches 1.0 as Q >> R.
    """
    if order_usd <= 0:
        return 0.0
    if reserve_usd <= 0:
        return 0.99
    return (2.0 * order_usd) / (reserve_usd + 2.0 * order_usd)


def _ema(values: List[float], period: int) -> List[float]:
    if not values:
        return []
    k = 2.0 / (period + 1.0)
    out = [values[0]]
    for v in values[1:]:
        out.append(v * k + out[-1] * (1.0 - k))
    return out


def _generate_signals(closes: List[float], strategy: str) -> List[int]:
    """Return target position (+1 long, 0 flat) per bar using strictly past/current closes (no lookahead)."""
    n = len(closes)
    signals = [0] * n
    if strategy == "ema_cross":
        fast = _ema(closes, 6)
        slow = _ema(closes, 18)
        for i in range(18, n):
            signals[i] = 1 if fast[i] > slow[i] else 0
    elif strategy == "bollinger_reversion":
        win = 14
        pos = 0
        for i in range(win, n):
            window = closes[i - win : i]
            mean = sum(window) / win
            var = sum((x - mean) ** 2 for x in window) / win
            std = math.sqrt(var)
            if pos == 0 and std > 0 and closes[i] < mean - 1.35 * std:
                pos = 1
            elif pos == 1 and closes[i] >= mean:
                pos = 0
            signals[i] = pos
    elif strategy == "breakout_momentum":
        win = 12
        pos = 0
        for i in range(win, n):
            recent_hi = max(closes[i - win : i])
            recent_lo = min(closes[i - win : i])
            if pos == 0 and closes[i] > recent_hi:
                pos = 1
            elif pos == 1 and closes[i] < (recent_hi + recent_lo) * 0.5:
                pos = 0
            signals[i] = pos
    else:
        raise ValueError(f"Unknown strategy: {strategy}")
    return signals


def _max_drawdown_pct(equity: List[float]) -> float:
    peak = 0.0
    max_dd = 0.0
    for eq in equity:
        if eq > peak:
            peak = eq
        if peak > 0:
            dd = ((peak - eq) / peak) * 100.0
            if dd > max_dd:
                max_dd = dd
    return max_dd


def run_slippage_backtest(
    pool: dict,
    ohlcv_bars: List[dict],
    strategy: str = "ema_cross",
    order_size_usd: float = 5000.0,
    priority_fee_usd: float = 0.02,
    fee_tier_pct: float | None = None,
) -> dict:
    """Execute side-by-side Naive vs Slippage-Adjusted backtest on real Solana pool OHLCV."""
    if not ohlcv_bars or len(ohlcv_bars) < 20:
        raise ValueError("Need at least 20 OHLCV bars for backtesting")
    if order_size_usd <= 0:
        raise ValueError("order_size_usd must be positive")

    closes = [float(b["close"]) for b in ohlcv_bars]
    timestamps = [int(b["ts"]) for b in ohlcv_bars]
    signals = _generate_signals(closes, strategy)

    reserve_usd = max(float(pool.get("reserve_usd") or 0.0), 1.0)
    fee_pct = float(fee_tier_pct) if fee_tier_pct is not None else float(pool.get("fee_tier_pct") or 0.25)
    dex_fee_frac = fee_pct / 100.0

    # Parallel state: Naive (zero friction) vs Reality (AMM impact + DEX fee + Solana priority fee)
    naive_cash = order_size_usd
    naive_tokens = 0.0
    real_cash = order_size_usd
    real_tokens = 0.0

    pos = 0
    total_slippage_usd = 0.0
    total_dex_fees_usd = 0.0
    total_priority_fees_usd = 0.0
    trades: List[dict] = []
    entry_real_eq = order_size_usd
    wins = 0
    round_trips = 0

    naive_curve: List[float] = []
    real_curve: List[float] = []
    hodl_curve: List[float] = []
    series: List[dict] = []

    p0 = closes[0]

    for i, px in enumerate(closes):
        target = signals[i]
        # Scale historical pool liquidity roughly with price/p_end to reflect liquidity contraction on crashing pools
        p_last = closes[-1]
        est_bar_reserve = max(500.0, reserve_usd * (px / p_last)) if p_last > 0 else reserve_usd

        if target == 1 and pos == 0:
            # BUY
            naive_tokens = naive_cash / px
            naive_cash = 0.0

            notional = max(0.0, real_cash - priority_fee_usd)
            impact = amm_price_impact_frac(notional, est_bar_reserve)
            fee_usd = notional * dex_fee_frac
            slip_usd = notional * impact
            eff_price = px * (1.0 + impact)
            real_tokens = max(0.0, (notional - fee_usd) / eff_price) if eff_price > 0 else 0.0
            entry_real_eq = real_cash
            real_cash = 0.0

            total_slippage_usd += slip_usd
            total_dex_fees_usd += fee_usd
            total_priority_fees_usd += priority_fee_usd
            pos = 1
            trades.append(
                {
                    "ts": timestamps[i],
                    "side": "BUY",
                    "market_price_usd": px,
                    "exec_price_usd": eff_price,
                    "impact_bps": round(impact * 10_000.0, 1),
                    "slippage_usd": round(slip_usd, 2),
                    "fee_usd": round(fee_usd + priority_fee_usd, 2),
                }
            )
        elif target == 0 and pos == 1:
            # SELL
            naive_cash = naive_tokens * px
            naive_tokens = 0.0

            gross_usd = real_tokens * px
            impact = amm_price_impact_frac(gross_usd, est_bar_reserve)
            eff_price = px * max(0.01, 1.0 - impact)
            proceeds_before_fee = real_tokens * eff_price
            fee_usd = proceeds_before_fee * dex_fee_frac
            slip_usd = gross_usd - proceeds_before_fee
            real_cash = max(0.0, proceeds_before_fee - fee_usd - priority_fee_usd)
            real_tokens = 0.0

            total_slippage_usd += slip_usd
            total_dex_fees_usd += fee_usd
            total_priority_fees_usd += priority_fee_usd
            pos = 0
            round_trips += 1
            if real_cash > entry_real_eq:
                wins += 1
            trades.append(
                {
                    "ts": timestamps[i],
                    "side": "SELL",
                    "market_price_usd": px,
                    "exec_price_usd": eff_price,
                    "impact_bps": round(impact * 10_000.0, 1),
                    "slippage_usd": round(slip_usd, 2),
                    "fee_usd": round(fee_usd + priority_fee_usd, 2),
                }
            )

        naive_eq = naive_cash + naive_tokens * px
        # Mark-to-market reality equity accounts for current exit slippage if still holding
        if real_tokens > 0:
            mtm_gross = real_tokens * px
            mtm_impact = amm_price_impact_frac(mtm_gross, est_bar_reserve)
            real_eq = max(0.0, mtm_gross * (1.0 - mtm_impact) * (1.0 - dex_fee_frac))
        else:
            real_eq = real_cash
        hodl_eq = order_size_usd * (px / p0)

        naive_curve.append(naive_eq)
        real_curve.append(real_eq)
        hodl_curve.append(hodl_eq)
        series.append(
            {
                "ts": timestamps[i],
                "price_usd": px,
                "naive_equity_usd": round(naive_eq, 2),
                "real_equity_usd": round(real_eq, 2),
                "hodl_equity_usd": round(hodl_eq, 2),
                "position": pos,
            }
        )

    naive_ret_pct = ((naive_curve[-1] - order_size_usd) / order_size_usd) * 100.0
    real_ret_pct = ((real_curve[-1] - order_size_usd) / order_size_usd) * 100.0
    hodl_ret_pct = ((hodl_curve[-1] - order_size_usd) / order_size_usd) * 100.0
    friction_drag_pct = naive_ret_pct - real_ret_pct
    total_friction_usd = total_slippage_usd + total_dex_fees_usd + total_priority_fees_usd

    peak_px = max(closes)
    trough_after_peak_dd = _max_drawdown_pct(closes)
    current_impact_bps = amm_price_impact_frac(order_size_usd, reserve_usd) * 10_000.0

    warnings: List[str] = []
    if current_impact_bps >= 200.0:
        warnings.append(
            f"Severe market impact: a ${order_size_usd:,.0f} order incurs ~{current_impact_bps:.0f} bps ({current_impact_bps / 100:.2f}%) single-leg slippage."
        )
    if trough_after_peak_dd >= 50.0 or reserve_usd < 25_000:
        warnings.append(
            f"Survivorship / collapse alert: pool suffered {trough_after_peak_dd:.1f}% drawdown with ${reserve_usd:,.0f} current TVL."
        )
    if naive_ret_pct > 0 and real_ret_pct < 0:
        warnings.append(
            "Mirage strategy: profitable on paper (+{:.2f}%), but loses money (-{:.2f}%) after real AMM slippage & DEX fees!".format(
                naive_ret_pct, abs(real_ret_pct)
            )
        )

    return {
        "pool": {
            "pool_address": pool.get("pool_address"),
            "name": pool.get("name"),
            "dex": pool.get("dex"),
            "reserve_usd": round(reserve_usd, 2),
            "fee_tier_pct": fee_pct,
        },
        "params": {
            "strategy": strategy,
            "order_size_usd": round(order_size_usd, 2),
            "priority_fee_usd": priority_fee_usd,
            "bars_count": len(ohlcv_bars),
            "single_leg_impact_bps_now": round(current_impact_bps, 1),
        },
        "summary": {
            "naive_final_usd": round(naive_curve[-1], 2),
            "naive_return_pct": round(naive_ret_pct, 2),
            "real_final_usd": round(real_curve[-1], 2),
            "real_return_pct": round(real_ret_pct, 2),
            "hodl_final_usd": round(hodl_curve[-1], 2),
            "hodl_return_pct": round(hodl_ret_pct, 2),
            "friction_drag_pct": round(friction_drag_pct, 2),
            "total_slippage_usd": round(total_slippage_usd, 2),
            "total_dex_fees_usd": round(total_dex_fees_usd, 2),
            "total_priority_fees_usd": round(total_priority_fees_usd, 2),
            "total_friction_usd": round(total_friction_usd, 2),
            "real_max_drawdown_pct": round(_max_drawdown_pct(real_curve), 2),
            "pool_max_drawdown_pct": round(trough_after_peak_dd, 2),
            "trades_executed": len(trades),
            "round_trips": round_trips,
            "win_rate_pct": round((wins / round_trips) * 100.0, 1) if round_trips > 0 else 0.0,
            "peak_price_usd": peak_px,
        },
        "warnings": warnings,
        "assumptions": [
            f"Constant-product AMM impact per leg: 2*Q / (TVL_t + 2*Q), plus {fee_pct:.2f}% DEX fee and ${priority_fee_usd:.2f} Solana priority fee.",
            "Strictly causal signal generation (zero lookahead bias); open positions marked-to-market net of exit impact.",
            "Pool TVL scaled proportionally to historical price ratio to approximate liquidity contraction during drawdowns.",
        ],
        "trades": trades[-30:],
        "series": series,
    }
