#!/usr/bin/env python3
"""TailEdge CLI — Instant terminal quantitative audit for Solana long-tail pools & wallets.

Examples:
  python cli.py lp Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu44zE --capital 10000 --below 10 --above 10
  python cli.py backtest 2hAZAsB63kGThF2BvhoMxoSUGWk8mvkdWudVXGNLLKQ4 --strategy ema_cross --size 5000
  python cli.py audit-pool 2hAZAsB63kGThF2BvhoMxoSUGWk8mvkdWudVXGNLLKQ4
  python cli.py audit-wallet DJteBAzFYcRb4HzoybnJq3RveRYUeURtWRr2asuU9mjP
  python cli.py funding
"""

from __future__ import annotations

import argparse
import json
import sys

from src.data.coingecko_client import CoinGeckoClient
from src.data.solana_rpc import SolanaRPCClient, WRAPPED_SOL_MINT
from src.engine.backtester import run_slippage_backtest
from src.engine.funding_radar import analyze_funding_and_basis
from src.engine.lp_planner import simulate_clmm_lp
from src.engine.risk_audit import audit_pool_and_token_risk, evaluate_wallet_swaps


def main() -> int:
    parser = argparse.ArgumentParser(description="TailEdge — Solana Long-Tail Quant & Risk CLI (Powered by CoinGecko API)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_lp = sub.add_parser("lp", help="Run CLMM LP Fee vs Impermanent Loss simulation on a Solana pool")
    p_lp.add_argument("pool_address")
    p_lp.add_argument("--capital", type=float, default=10000.0)
    p_lp.add_argument("--below", type=float, default=15.0)
    p_lp.add_argument("--above", type=float, default=15.0)
    p_lp.add_argument("--limit", type=int, default=168)
    p_lp.add_argument("--json", action="store_true")

    p_bt = sub.add_parser("backtest", help="Run survivorship-free AMM slippage backtest")
    p_bt.add_argument("pool_address")
    p_bt.add_argument("--strategy", choices=["ema_cross", "bollinger_reversion", "breakout_momentum"], default="ema_cross")
    p_bt.add_argument("--size", type=float, default=5000.0)
    p_bt.add_argument("--limit", type=int, default=168)
    p_bt.add_argument("--json", action="store_true")

    p_ap = sub.add_parser("audit-pool", help="Run Solana RPC SPL Mint + CoinGecko pool risk audit")
    p_ap.add_argument("pool_address")
    p_ap.add_argument("--json", action="store_true")

    p_aw = sub.add_parser("audit-wallet", help="Audit real Solana wallet swaps for hidden execution slippage")
    p_aw.add_argument("wallet_address")
    p_aw.add_argument("--sigs", type=int, default=10)
    p_aw.add_argument("--json", action="store_true")

    p_f = sub.add_parser("funding", help="Show Solana perpetual funding & spot-perp basis divergence")
    p_f.add_argument("--json", action="store_true")

    args = parser.parse_args()
    cg = CoinGeckoClient()
    rpc = SolanaRPCClient(cache=cg.cache)

    if args.cmd == "lp":
        pool, _ = cg.get_pool_detail(args.pool_address)
        ohlcv, _ = cg.get_pool_ohlcv(args.pool_address, timeframe="hour", limit=args.limit)
        res = simulate_clmm_lp(pool, ohlcv, capital_usd=args.capital, range_pct_below=args.below, range_pct_above=args.above)
        if args.json:
            print(json.dumps(res, indent=2))
            return 0
        s = res["summary"]
        print(f"\n=== TailEdge CLMM LP Audit: {pool['name']} ({pool['dex']}) ===")
        print(f"Verdict:         {s['verdict']}")
        print(f"Time in Range:   {s['time_in_range_pct']:.2f}%  |  Fee Income: ${s['fee_income_usd']:,.2f} ({s['realized_fee_apr_pct']:.1f}% APR)")
        print(f"Impermanent Loss:{s['il_usd']:+,.2f} ({s['il_pct']:+.2f}%)")
        print(f"LP Net PnL:      ${s['net_pnl_usd']:+,.2f} ({s['net_pnl_pct']:+.2f}%)  vs  HODL: ${s['hodl_pnl_usd']:+,.2f} ({s['hodl_pnl_pct']:+.2f}%)")
        print(f"Net Edge vs HODL:${s['net_edge_vs_hodl_usd']:+,.2f} ({s['net_edge_vs_hodl_pct']:+.2f}%)")
        print("Data: Powered by CoinGecko API (https://www.coingecko.com/en/api)\n")
        return 0

    if args.cmd == "backtest":
        pool, _ = cg.get_pool_detail(args.pool_address)
        ohlcv, _ = cg.get_pool_ohlcv(args.pool_address, timeframe="hour", limit=args.limit)
        res = run_slippage_backtest(pool, ohlcv, strategy=args.strategy, order_size_usd=args.size)
        if args.json:
            print(json.dumps(res, indent=2))
            return 0
        s = res["summary"]
        print(f"\n=== TailEdge Slippage Backtest: {pool['name']} [{args.strategy}] ===")
        print(f"Naive Return:    {s['naive_return_pct']:+.2f}%  (${s['naive_final_usd']:,.2f})")
        print(f"Reality Return:  {s['real_return_pct']:+.2f}%  (${s['real_final_usd']:,.2f})  |  HODL: {s['hodl_return_pct']:+.2f}%")
        print(f"Friction Drag:  -{s['friction_drag_pct']:.2f}%  (Slippage ${s['total_slippage_usd']:,.2f} + DEX Fee ${s['total_dex_fees_usd']:,.2f})")
        print(f"Max Drawdown:    {s['real_max_drawdown_pct']:.2f}%  |  Trades: {s['trades_executed']}  |  Win Rate: {s['win_rate_pct']:.1f}%")
        print("Data: Powered by CoinGecko API (https://www.coingecko.com/en/api)\n")
        return 0

    if args.cmd == "audit-pool":
        pool, _ = cg.get_pool_detail(args.pool_address)
        mint_sec, _ = rpc.get_mint_security(pool["base_token"]["address"])
        res = audit_pool_and_token_risk(pool, mint_sec)
        if args.json:
            print(json.dumps({"pool": pool, **res}, indent=2))
            return 0
        print(f"\n=== TailEdge Onchain Risk Gate: {pool['name']} ===")
        print(f"Safety Score:    {res['safety_score']}/100 ({res['risk_tier']})")
        for chk in res["checks"]:
            print(f"  [{chk['status']:9s}] {chk['name']}: {chk['detail']} ({chk['penalty']} pts)")
        print("Data: Powered by CoinGecko API & Solana Mainnet RPC\n")
        return 0

    if args.cmd == "audit-wallet":
        swaps, _ = rpc.get_wallet_swaps(args.wallet_address, max_sigs=args.sigs)
        mints = {WRAPPED_SOL_MINT} | {s["sell_mint"] for s in swaps} | {s["buy_mint"] for s in swaps}
        prices, _ = cg.get_token_prices_by_mint(list(mints))
        res = evaluate_wallet_swaps(args.wallet_address, swaps, prices)
        if args.json:
            print(json.dumps(res, indent=2))
            return 0
        s = res["summary"]
        print(f"\n=== TailEdge Wallet Slippage Audit: {args.wallet_address} ===")
        print(f"Swaps Found: {s['swaps_found']} | Priced: {s['swaps_priced']} | Audited Vol: ${s['total_volume_usd']:,.2f}")
        print(f"Est. Hidden Slippage Cost: ${s['est_hidden_slippage_usd']:,.2f} | Avg Cost: {s['avg_execution_cost_bps']:+.1f} bps")
        print("Data: Solana Mainnet RPC + Powered by CoinGecko API\n")
        return 0

    if args.cmd == "funding":
        contracts, _ = cg.get_derivatives_solana()
        res = analyze_funding_and_basis(contracts)
        if args.json:
            print(json.dumps(res, indent=2))
            return 0
        print("\n=== TailEdge Solana Perp Funding & Basis Radar ===")
        for a in res["assets"]:
            print(
                f"  {a['asset']:6s} | Venues: {a['venues_count']} | OI: ${a['total_open_interest_usd']:,.0f} "
                f"| OI-W Funding(Ann): {a['oi_weighted_funding_ann_pct']:+.2f}% | Basis: {a['oi_weighted_basis_bps']:+.1f} bps "
                f"| Spread: {a['cross_venue_funding_spread_ann_pct']:.2f}%"
            )
        print("Data: Powered by CoinGecko API (https://www.coingecko.com/en/api)\n")
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
