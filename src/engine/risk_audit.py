"""Onchain SPL Token Risk Gate & Solana Wallet Execution Slippage Tax Audit."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, List, Optional

from src.data.solana_rpc import STABLE_MINTS, WRAPPED_SOL_MINT
from src.engine.backtester import amm_price_impact_frac


def audit_pool_and_token_risk(pool: dict, mint_sec: Optional[dict]) -> dict:
    """Deterministic 0-100 Safety Score combining Solana RPC binary mint checks & CoinGecko pool data."""
    score = 100
    checks: List[dict] = []

    # 1. Solana RPC binary Mint Authority check
    if mint_sec:
        if mint_sec.get("mint_authority_active"):
            score -= 25
            checks.append(
                {
                    "name": "SPL Mint Authority",
                    "status": "HIGH_RISK",
                    "penalty": -25,
                    "detail": f"Active mint authority ({mint_sec['mint_authority'][:8]}...): issuer can mint unlimited supply.",
                    "source": "Solana Mainnet RPC (getAccountInfo)",
                }
            )
        else:
            checks.append(
                {
                    "name": "SPL Mint Authority",
                    "status": "PASS",
                    "penalty": 0,
                    "detail": "Renounced (mintAuthorityOption = 0). Fixed supply enforced onchain.",
                    "source": "Solana Mainnet RPC (getAccountInfo)",
                }
            )

        # 2. Freeze Authority check
        if mint_sec.get("freeze_authority_active"):
            score -= 20
            checks.append(
                {
                    "name": "SPL Freeze Authority",
                    "status": "HIGH_RISK",
                    "penalty": -20,
                    "detail": f"Active freeze authority ({mint_sec['freeze_authority'][:8]}...): issuer can freeze holder accounts.",
                    "source": "Solana Mainnet RPC (getAccountInfo)",
                }
            )
        else:
            checks.append(
                {
                    "name": "SPL Freeze Authority",
                    "status": "PASS",
                    "penalty": 0,
                    "detail": "Renounced (freezeAuthorityOption = 0). Token accounts cannot be frozen.",
                    "source": "Solana Mainnet RPC (getAccountInfo)",
                }
            )

        # 3. Token-2022 extensions awareness
        if mint_sec.get("has_token_2022_extensions"):
            score -= 6
            checks.append(
                {
                    "name": "Token-2022 Extensions",
                    "status": "WARN",
                    "penalty": -6,
                    "detail": f"SPL Token-2022 account ({mint_sec['raw_data_bytes']} bytes > 82): inspect transfer-fee / delegate hooks.",
                    "source": "Solana Mainnet RPC (getAccountInfo)",
                }
            )
        else:
            checks.append(
                {
                    "name": "Token Program Standard",
                    "status": "PASS",
                    "penalty": 0,
                    "detail": f"{mint_sec.get('token_program', 'SPL Token')} (decimals={mint_sec.get('decimals')}).",
                    "source": "Solana Mainnet RPC (getAccountInfo)",
                }
            )
    else:
        checks.append(
            {
                "name": "Solana Mint Binary Check",
                "status": "INFO",
                "penalty": 0,
                "detail": "Mint security check unavailable for this address.",
                "source": "Solana Mainnet RPC",
            }
        )

    # 4. Liquidity depth
    tvl = float(pool.get("reserve_usd") or 0.0)
    if tvl < 10_000:
        score -= 25
        liq_status, liq_pen = "HIGH_RISK", -25
    elif tvl < 50_000:
        score -= 15
        liq_status, liq_pen = "WARN", -15
    elif tvl < 250_000:
        score -= 6
        liq_status, liq_pen = "WARN", -6
    else:
        liq_status, liq_pen = "PASS", 0
    checks.append(
        {
            "name": "Pool Liquidity Depth (TVL)",
            "status": liq_status,
            "penalty": liq_pen,
            "detail": f"${tvl:,.0f} USD total pool reserve on {pool.get('dex', 'Solana DEX')}.",
            "source": "CoinGecko / GeckoTerminal API",
        }
    )

    # 5. Pool Age
    created_raw = pool.get("pool_created_at")
    age_hours = None
    if created_raw:
        try:
            dt = datetime.fromisoformat(created_raw.replace("Z", "+00:00"))
            age_hours = max(0.0, (datetime.now(timezone.utc) - dt).total_seconds() / 3600.0)
        except Exception:
            age_hours = None
    if age_hours is not None:
        if age_hours < 24:
            score -= 15
            a_st, a_pen = "HIGH_RISK", -15
        elif age_hours < 168:
            score -= 8
            a_st, a_pen = "WARN", -8
        else:
            a_st, a_pen = "PASS", 0
        checks.append(
            {
                "name": "Pool Age",
                "status": a_st,
                "penalty": a_pen,
                "detail": f"Live for {age_hours / 24.0:.1f} days (created {created_raw[:10]}).",
                "source": "CoinGecko / GeckoTerminal API",
            }
        )

    # 6. FDV / Liquidity exit stress
    fdv = float(pool.get("fdv_usd") or 0.0)
    fdv_liq_ratio = (fdv / tvl) if (fdv > 0 and tvl > 0) else 0.0
    if fdv_liq_ratio > 100:
        score -= 12
        f_st, f_pen = "HIGH_RISK", -12
    elif fdv_liq_ratio > 40:
        score -= 6
        f_st, f_pen = "WARN", -6
    else:
        f_st, f_pen = "PASS", 0
    checks.append(
        {
            "name": "FDV / Liquidity Exit Ratio",
            "status": f_st,
            "penalty": f_pen,
            "detail": f"{fdv_liq_ratio:.1f}x (FDV ${fdv:,.0f} vs TVL ${tvl:,.0f}).",
            "source": "CoinGecko / GeckoTerminal API",
        }
    )

    # 7. Order Flow & Turnover check
    vol24 = float(pool.get("volume_24h_usd") or 0.0)
    turnover = (vol24 / tvl) if tvl > 0 else 0.0
    txns = pool.get("txns_24h") or {}
    buys = int(txns.get("buys") or 0)
    sells = int(txns.get("sells") or 0)
    buy_ratio = (buys / (buys + sells) * 100.0) if (buys + sells) > 0 else 50.0
    if turnover > 40 or buy_ratio < 30:
        score -= 8
        o_st, o_pen = "WARN", -8
    else:
        o_st, o_pen = "PASS", 0
    checks.append(
        {
            "name": "24h Turnover & Order Flow",
            "status": o_st,
            "penalty": o_pen,
            "detail": f"Vol/TVL = {turnover:.1f}x | Buys {buys:,} vs Sells {sells:,} ({buy_ratio:.1f}% buy flow).",
            "source": "CoinGecko / GeckoTerminal API",
        }
    )

    score = max(0, min(100, score))
    if score >= 80:
        tier = "LOW_RISK"
    elif score >= 55:
        tier = "MODERATE_RISK"
    else:
        tier = "HIGH_RISK"

    # Slippage Impact Ladder for standard trade sizes
    impact_ladder = []
    fee_pct = float(pool.get("fee_tier_pct") or 0.25)
    for size in (500, 2500, 10000, 50000):
        imp = amm_price_impact_frac(size, tvl)
        imp_bps = imp * 10_000.0
        total_bps = imp_bps + fee_pct * 100.0
        impact_ladder.append(
            {
                "order_usd": size,
                "price_impact_bps": round(imp_bps, 1),
                "dex_fee_bps": round(fee_pct * 100.0, 1),
                "total_cost_bps": round(total_bps, 1),
                "est_loss_usd": round(size * (total_bps / 10_000.0), 2),
            }
        )

    return {
        "safety_score": score,
        "risk_tier": tier,
        "checks": checks,
        "mint_security": mint_sec,
        "impact_ladder": impact_ladder,
    }


def evaluate_wallet_swaps(
    wallet_address: str,
    swaps: List[dict],
    mint_prices_usd: Dict[str, float],
    mint_symbols: Optional[Dict[str, str]] = None,
) -> dict:
    """Compare each real Solana mainnet swap's implied execution value against CoinGecko market prices.

    For a swap selling `sell_amount` of token A and receiving `buy_amount` of token B:
      sell_value_usd = sell_amount * P_cg(A)
      buy_value_usd  = buy_amount  * P_cg(B)
      execution_gap_usd = buy_value_usd - sell_value_usd  (negative = slippage + fee cost paid)
      slippage_bps = ((sell_value_usd - buy_value_usd) / sell_value_usd) * 10_000
    """
    sym_map = {WRAPPED_SOL_MINT: "SOL", **STABLE_MINTS, **(mint_symbols or {})}
    audited: List[dict] = []
    priced_count = 0
    total_volume_usd = 0.0
    total_slippage_cost_usd = 0.0
    total_priority_fee_sol = 0.0
    slippage_bps_list: List[float] = []

    for sw in swaps:
        s_mint = sw["sell_mint"]
        b_mint = sw["buy_mint"]
        s_px = 1.0 if s_mint in STABLE_MINTS else float(mint_prices_usd.get(s_mint) or 0.0)
        b_px = 1.0 if b_mint in STABLE_MINTS else float(mint_prices_usd.get(b_mint) or 0.0)
        total_priority_fee_sol += float(sw.get("fee_sol") or 0.0)

        sell_usd = sw["sell_amount"] * s_px if s_px > 0 else None
        buy_usd = sw["buy_amount"] * b_px if b_px > 0 else None

        gap_usd = None
        slip_bps = None
        status = "UNPRICED_LONG_TAIL"

        if sell_usd is not None and buy_usd is not None and sell_usd > 0.01:
            priced_count += 1
            total_volume_usd += sell_usd
            gap_usd = buy_usd - sell_usd
            slip_bps = ((sell_usd - buy_usd) / sell_usd) * 10_000.0
            # Filter out extreme post-trade drift (>2500 bps) from cumulative slippage tax while keeping it visible
            if -2500.0 <= slip_bps <= 2500.0:
                if slip_bps > 0:
                    total_slippage_cost_usd += (sell_usd - buy_usd)
                slippage_bps_list.append(slip_bps)
                status = "AUDITED"
            else:
                status = "PRICE_DRIFT_HIGH"

        audited.append(
            {
                "signature": sw["signature"],
                "solscan_url": sw["solscan_url"],
                "block_time_utc": sw.get("block_time_utc"),
                "sell_symbol": sym_map.get(s_mint, s_mint[:6] + "..."),
                "sell_mint": s_mint,
                "sell_amount": sw["sell_amount"],
                "sell_value_usd": round(sell_usd, 2) if sell_usd is not None else None,
                "buy_symbol": sym_map.get(b_mint, b_mint[:6] + "..."),
                "buy_mint": b_mint,
                "buy_amount": sw["buy_amount"],
                "buy_value_usd": round(buy_usd, 2) if buy_usd is not None else None,
                "execution_gap_usd": round(gap_usd, 2) if gap_usd is not None else None,
                "slippage_bps": round(slip_bps, 1) if slip_bps is not None else None,
                "fee_sol": sw.get("fee_sol"),
                "status": status,
            }
        )

    avg_bps = (sum(slippage_bps_list) / len(slippage_bps_list)) if slippage_bps_list else 0.0
    sol_px = float(mint_prices_usd.get(WRAPPED_SOL_MINT) or 0.0)
    gas_usd = total_priority_fee_sol * sol_px if sol_px > 0 else 0.0

    return {
        "wallet_address": wallet_address,
        "solscan_url": f"https://solscan.io/account/{wallet_address}",
        "summary": {
            "swaps_found": len(audited),
            "swaps_priced": priced_count,
            "total_volume_usd": round(total_volume_usd, 2),
            "est_hidden_slippage_usd": round(total_slippage_cost_usd, 2),
            "avg_execution_cost_bps": round(avg_bps, 1),
            "total_solana_fees_sol": round(total_priority_fee_sol, 6),
            "total_solana_fees_usd": round(gas_usd, 4),
        },
        "swaps": audited,
        "methodology": (
            "Parses real SPL token & SOL balance deltas directly from Solana Mainnet RPC transactions, "
            "then benchmarks each executed swap leg against live CoinGecko onchain USD prices (showing both adverse execution cost and mark-to-market drift)."
        ),
    }
