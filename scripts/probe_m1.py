"""M1 live data & Solana RPC diagnostic probe."""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.data.coingecko_client import CoinGeckoClient
from src.data.solana_rpc import SolanaRPCClient


def main() -> None:
    cg = CoinGeckoClient()
    rpc = SolanaRPCClient()

    t0 = time.monotonic()
    pools, m1 = cg.get_trending_solana_pools()
    t1 = time.monotonic()
    _, m2 = cg.get_trending_solana_pools()
    t2 = time.monotonic()
    print(
        f"[M1] Trending pools: {len(pools)} | cold={t1 - t0:.2f}s cached={m1['cached']} "
        f"| warm={(t2 - t1) * 1000:.1f}ms cached={m2['cached']}"
    )

    for p in pools[:6]:
        print(
            f"  POOL: {p['pool_address']} | {p['name']} | dex={p['dex']} "
            f"| liq=${p['reserve_usd']:,.0f} | vol24=${p['volume_24h_usd']:,.0f} | chg24={p['price_change_24h_pct']}%"
        )

    p0 = pools[0]
    ohlcv, _ = cg.get_pool_ohlcv(p0["pool_address"], timeframe="hour", limit=72)
    print(f"[M1] OHLCV for {p0['name']}: {len(ohlcv)} hourly bars | first={ohlcv[0]} | last={ohlcv[-1]}")

    derivs, _ = cg.get_derivatives_solana()
    print(f"[M1] CoinGecko Solana Perps: {len(derivs)} contracts | top={derivs[0] if derivs else None}")

    slot, _ = rpc.get_slot()
    mint_sec, _ = rpc.get_mint_security(p0["base_token"]["address"])
    print(f"[M1] Solana Mainnet slot={slot} | MintSec={mint_sec}")

    trades, _ = cg.get_pool_trades(p0["pool_address"])
    print(f"[M1] Pool trades: {len(trades)}")
    if trades:
        sample_wallet = next(
            (t["tx_from_address"] for t in trades if t.get("tx_from_address") and t["volume_usd"] >= 50),
            trades[0]["tx_from_address"],
        )
        print(f"[M1] Real active Solana wallet: {sample_wallet}")
        swaps, _ = rpc.get_wallet_swaps(sample_wallet, max_sigs=8)
        print(f"[M1] Extracted {len(swaps)} real mainnet swaps; sample={swaps[0] if swaps else None}")


if __name__ == "__main__":
    main()
