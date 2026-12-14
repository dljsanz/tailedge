"""Concentrated Liquidity (CLMM) LP Fee vs. Impermanent Loss Engine.

Implements exact closed-form Uniswap v3 / Raydium CLMM position valuation:
  - For active range [P_a, P_b] with entry price P_0 and initial USD capital V_0:
      L = V_0 / (x_unit(P_0)*P_0 + y_unit(P_0))
      V_LP(P_t) = L * (x_unit(P_t)*P_t + y_unit(P_t))
      V_HODL(P_t) = x_0*P_t + y_0
      IL(P_t) = V_LP(P_t) - V_HODL(P_t)  <= 0  (zero at P_t == P_0)
  - Fee accrual integrates bar-by-bar over real CoinGecko/GeckoTerminal OHLCV volume,
    scaled by active range overlap and conservative liquidity share.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Tuple


def _clmm_unit_amounts(price: float, p_min: float, p_max: float) -> Tuple[float, float]:
    """Return (base_units, quote_usd_units) for L = 1 at `price` in [p_min, p_max]."""
    sa = math.sqrt(p_min)
    sb = math.sqrt(p_max)
    if price <= p_min:
        return (1.0 / sa) - (1.0 / sb), 0.0
    if price >= p_max:
        return 0.0, sb - sa
    sp = math.sqrt(price)
    return (1.0 / sp) - (1.0 / sb), sp - sa


def clmm_position_state(capital_usd: float, p_entry: float, p_current: float, p_min: float, p_max: float) -> dict:
    """Exact CLMM valuation, HODL benchmark, and impermanent loss at `p_current`."""
    if capital_usd <= 0 or p_entry <= 0 or p_current <= 0:
        raise ValueError("capital_usd, p_entry, and p_current must be positive")
    if p_min <= 0 or p_max <= p_min:
        raise ValueError("Invalid range: require 0 < p_min < p_max")

    x1_0, y1_0 = _clmm_unit_amounts(p_entry, p_min, p_max)
    v1_0 = x1_0 * p_entry + y1_0
    if v1_0 <= 0:
        raise ValueError("Degenerate CLMM range produced zero initial unit value")

    liquidity_l = capital_usd / v1_0
    x0 = liquidity_l * x1_0
    y0 = liquidity_l * y1_0

    x1_t, y1_t = _clmm_unit_amounts(p_current, p_min, p_max)
    xt = liquidity_l * x1_t
    yt = liquidity_l * y1_t

    lp_value = xt * p_current + yt
    hodl_value = x0 * p_current + y0
    il_usd = lp_value - hodl_value
    # Clamp numerical floating-point noise (+1e-12) to 0.0 since IL <= 0 theoretically
    if il_usd > 0 and il_usd < 1e-7 * capital_usd:
        il_usd = 0.0
    il_pct = (il_usd / hodl_value * 100.0) if hodl_value > 0 else 0.0

    return {
        "liquidity_l": liquidity_l,
        "initial_base": x0,
        "initial_quote_usd": y0,
        "final_base": xt,
        "final_quote_usd": yt,
        "lp_value_ex_fees_usd": lp_value,
        "hodl_value_usd": hodl_value,
        "il_usd": il_usd,
        "il_pct": il_pct,
    }


def _bar_overlap_fraction(low: float, high: float, p_min: float, p_max: float) -> float:
    """Fraction of bar's [low, high] price interval that falls inside [p_min, p_max]."""
    lo = min(low, high)
    hi = max(low, high)
    if hi <= p_min or lo >= p_max:
        return 0.0
    if hi == lo:
        return 1.0 if (p_min <= lo <= p_max) else 0.0
    overlap = min(hi, p_max) - max(lo, p_min)
    return max(0.0, min(1.0, overlap / (hi - lo)))


def simulate_clmm_lp(
    pool: dict,
    ohlcv_bars: List[dict],
    capital_usd: float = 10000.0,
    range_pct_below: float = 15.0,
    range_pct_above: float = 15.0,
    fee_tier_pct: float | None = None,
) -> dict:
    """Simulate a historical CLMM LP position over real Solana pool OHLCV bars."""
    if not ohlcv_bars or len(ohlcv_bars) < 2:
        raise ValueError("Need at least 2 OHLCV bars to run LP simulation")
    if capital_usd <= 0:
        raise ValueError("capital_usd must be positive")
    if not (1.0 <= range_pct_below <= 95.0) or not (1.0 <= range_pct_above <= 500.0):
        raise ValueError("Range percentages out of bounds")

    p_entry = float(ohlcv_bars[0]["close"])
    p_exit = float(ohlcv_bars[-1]["close"])
    p_min = p_entry * (1.0 - range_pct_below / 100.0)
    p_max = p_entry * (1.0 + range_pct_above / 100.0)
    if p_min <= 0 or p_max <= p_min:
        raise ValueError("Computed price range is invalid")

    fee_pct = float(fee_tier_pct) if fee_tier_pct is not None else float(pool.get("fee_tier_pct") or 0.25)
    fee_rate = fee_pct / 100.0
    pool_tvl = max(float(pool.get("reserve_usd") or 0.0), 1000.0)

    # Capital efficiency multiplier vs full-range x*y=k (capped at 15x for realistic pool fee-share)
    raw_conc = 1.0 / max(1e-6, 1.0 - math.sqrt(p_min / p_max))
    conc_multiplier = min(raw_conc, 15.0)
    effective_user_tvl = capital_usd * conc_multiplier
    # Conservative active liquidity share: assumes pool TVL is actively deployed around spot
    pool_share = effective_user_tvl / (effective_user_tvl + pool_tvl)

    cum_fees = 0.0
    in_range_sum = 0.0
    total_vol = 0.0
    series: List[dict] = []

    for bar in ohlcv_bars:
        px = float(bar["close"])
        lo = float(bar["low"])
        hi = float(bar["high"])
        vol = max(0.0, float(bar.get("volume_usd") or 0.0))
        total_vol += vol

        in_frac = _bar_overlap_fraction(lo, hi, p_min, p_max)
        in_range_sum += in_frac
        bar_fee = vol * fee_rate * pool_share * in_frac
        cum_fees += bar_fee

        st = clmm_position_state(capital_usd, p_entry, px, p_min, p_max)
        net_val = st["lp_value_ex_fees_usd"] + cum_fees
        series.append(
            {
                "ts": int(bar["ts"]),
                "price_usd": px,
                "volume_usd": round(vol, 2),
                "in_range_frac": round(in_frac, 3),
                "cum_fees_usd": round(cum_fees, 2),
                "lp_ex_fees_usd": round(st["lp_value_ex_fees_usd"], 2),
                "lp_net_usd": round(net_val, 2),
                "hodl_usd": round(st["hodl_value_usd"], 2),
                "il_usd": round(st["il_usd"], 2),
            }
        )

    final_state = clmm_position_state(capital_usd, p_entry, p_exit, p_min, p_max)
    net_lp_value = final_state["lp_value_ex_fees_usd"] + cum_fees
    net_pnl_usd = net_lp_value - capital_usd
    net_pnl_pct = (net_pnl_usd / capital_usd) * 100.0
    hodl_pnl_usd = final_state["hodl_value_usd"] - capital_usd
    hodl_pnl_pct = (hodl_pnl_usd / capital_usd) * 100.0
    net_edge_vs_hodl_usd = net_lp_value - final_state["hodl_value_usd"]  # == cum_fees + il_usd
    net_edge_vs_hodl_pct = (net_edge_vs_hodl_usd / capital_usd) * 100.0

    span_seconds = max(3600, int(ohlcv_bars[-1]["ts"]) - int(ohlcv_bars[0]["ts"]))
    span_days = span_seconds / 86400.0
    realized_fee_apr = (cum_fees / capital_usd) * (365.0 / span_days) * 100.0
    net_apr = (net_pnl_usd / capital_usd) * (365.0 / span_days) * 100.0
    time_in_range_pct = (in_range_sum / len(ohlcv_bars)) * 100.0

    # Break-even daily pool volume required for fees to offset realized IL over same period
    il_abs = abs(final_state["il_usd"])
    active_frac = max(0.05, time_in_range_pct / 100.0)
    breakeven_daily_vol = (
        il_abs / (span_days * fee_rate * pool_share * active_frac)
        if (il_abs > 0 and fee_rate > 0 and pool_share > 0)
        else 0.0
    )

    quote_sym = (pool.get("quote_token") or {}).get("symbol", "USD")
    non_stable_quote = quote_sym.upper() not in ("USDC", "USDT", "USD", "PYUSD", "USDS", "DAI")

    verdict = "LP OUTPERFORMS HODL" if net_edge_vs_hodl_usd > 0 else "IL EXCEEDS FEES (HODL BETTER)"
    warnings: List[str] = []
    if time_in_range_pct < 40.0:
        warnings.append(f"Range too tight: price stayed in range only {time_in_range_pct:.1f}% of the window.")
    if net_edge_vs_hodl_usd < 0:
        warnings.append(
            f"Impermanent loss (${il_abs:,.2f}) outweighed accrued fees (${cum_fees:,.2f}) by ${abs(net_edge_vs_hodl_usd):,.2f}."
        )
    if float(pool.get("reserve_usd") or 0) < 50_000:
        warnings.append("Thin pool liquidity (< $50k TVL): high exit-slippage & rug/drain risk.")
    if non_stable_quote:
        warnings.append(
            f"Quote leg is {quote_sym} (volatile asset); USD valuation reflects combined base/{quote_sym} exposure."
        )

    return {
        "pool": {
            "pool_address": pool.get("pool_address"),
            "name": pool.get("name"),
            "dex": pool.get("dex"),
            "reserve_usd": round(float(pool.get("reserve_usd") or 0.0), 2),
            "volume_24h_usd": round(float(pool.get("volume_24h_usd") or 0.0), 2),
            "fee_tier_pct": fee_pct,
            "base_token": pool.get("base_token"),
            "quote_token": pool.get("quote_token"),
        },
        "params": {
            "capital_usd": round(capital_usd, 2),
            "p_entry": p_entry,
            "p_exit": p_exit,
            "p_min": p_min,
            "p_max": p_max,
            "range_pct_below": range_pct_below,
            "range_pct_above": range_pct_above,
            "span_days": round(span_days, 2),
            "bars_count": len(ohlcv_bars),
            "concentration_multiplier": round(conc_multiplier, 2),
            "estimated_pool_share_pct": round(pool_share * 100.0, 4),
        },
        "summary": {
            "verdict": verdict,
            "time_in_range_pct": round(time_in_range_pct, 2),
            "fee_income_usd": round(cum_fees, 2),
            "realized_fee_apr_pct": round(realized_fee_apr, 2),
            "il_usd": round(final_state["il_usd"], 2),
            "il_pct": round(final_state["il_pct"], 2),
            "lp_ex_fees_usd": round(final_state["lp_value_ex_fees_usd"], 2),
            "lp_net_value_usd": round(net_lp_value, 2),
            "net_pnl_usd": round(net_pnl_usd, 2),
            "net_pnl_pct": round(net_pnl_pct, 2),
            "net_apr_pct": round(net_apr, 2),
            "hodl_value_usd": round(final_state["hodl_value_usd"], 2),
            "hodl_pnl_usd": round(hodl_pnl_usd, 2),
            "hodl_pnl_pct": round(hodl_pnl_pct, 2),
            "net_edge_vs_hodl_usd": round(net_edge_vs_hodl_usd, 2),
            "net_edge_vs_hodl_pct": round(net_edge_vs_hodl_pct, 2),
            "observed_total_volume_usd": round(total_vol, 2),
            "breakeven_daily_volume_usd": round(breakeven_daily_vol, 2),
            "price_change_window_pct": round(((p_exit - p_entry) / p_entry) * 100.0, 2),
        },
        "warnings": warnings,
        "assumptions": [
            f"Fee tier: {fee_pct:.2f}% per swap; active liquidity share = {pool_share * 100:.4f}% (concentration {conc_multiplier:.2f}x, capped at 15x).",
            "Closed-form Uniswap v3 / Raydium CLMM inventory curve; ignores compounding & uncollected fee reinvestment.",
            "Historical pool volume from CoinGecko/GeckoTerminal OHLCV bars; past volume does not guarantee future APR.",
        ],
        "series": series,
    }


def compare_token_pools(pools: List[dict], capital_usd: float = 10000.0) -> List[dict]:
    """Rank same-token pools across Solana DEXes by realistic 24h fee yield & depth."""
    ranked: List[dict] = []
    for p in pools:
        tvl = float(p.get("reserve_usd") or 0.0)
        vol24 = float(p.get("volume_24h_usd") or 0.0)
        fee_pct = float(p.get("fee_tier_pct") or 0.25)
        if tvl <= 0:
            continue
        # Conservative full-range baseline APR and 3x concentrated estimate
        share_1x = capital_usd / (capital_usd + tvl)
        daily_fee_1x = vol24 * (fee_pct / 100.0) * share_1x
        est_apr_1x = (daily_fee_1x / capital_usd) * 365.0 * 100.0
        vol_tvl_ratio = vol24 / tvl
        # Order impact for a $5,000 exit on this pool
        exit_impact_bps = (2.0 * 5000.0 / (tvl + 2.0 * 5000.0)) * 10_000.0
        ranked.append(
            {
                "pool_address": p.get("pool_address"),
                "name": p.get("name"),
                "dex": p.get("dex"),
                "fee_tier_pct": fee_pct,
                "reserve_usd": round(tvl, 2),
                "volume_24h_usd": round(vol24, 2),
                "vol_to_tvl_ratio": round(vol_tvl_ratio, 2),
                "est_full_range_apr_pct": round(min(est_apr_1x, 9999.0), 2),
                "exit_5k_impact_bps": round(exit_impact_bps, 1),
            }
        )
    ranked.sort(key=lambda r: (r["reserve_usd"] >= 25_000, r["est_full_range_apr_pct"]), reverse=True)
    return ranked
