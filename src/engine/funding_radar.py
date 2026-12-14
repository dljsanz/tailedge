"""CoinGecko Perpetual Funding Rate & Spot-Perp Basis Divergence Monitor."""

from __future__ import annotations

from collections import defaultdict
from typing import Dict, List


def analyze_funding_and_basis(contracts: List[dict]) -> dict:
    """Group CoinGecko perpetual contracts by Solana asset and detect cross-venue funding/basis divergences."""
    by_asset: Dict[str, List[dict]] = defaultdict(list)
    for c in contracts:
        by_asset[c["asset"]].append(c)

    asset_summaries: List[dict] = []
    alerts: List[dict] = []

    for asset, items in by_asset.items():
        items.sort(key=lambda x: x["open_interest_usd"], reverse=True)
        total_oi = sum(x["open_interest_usd"] for x in items)
        total_vol = sum(x["volume_24h_usd"] for x in items)
        if total_oi > 0:
            w_funding = sum(x["annualized_funding_pct"] * x["open_interest_usd"] for x in items) / total_oi
            w_basis_bps = sum(x["basis_bps"] * x["open_interest_usd"] for x in items) / total_oi
        else:
            w_funding = sum(x["annualized_funding_pct"] for x in items) / max(1, len(items))
            w_basis_bps = sum(x["basis_bps"] for x in items) / max(1, len(items))

        max_fund = max(items, key=lambda x: x["annualized_funding_pct"])
        min_fund = min(items, key=lambda x: x["annualized_funding_pct"])
        funding_spread_ann = max_fund["annualized_funding_pct"] - min_fund["annualized_funding_pct"]

        asset_summaries.append(
            {
                "asset": asset,
                "venues_count": len(items),
                "total_open_interest_usd": round(total_oi, 2),
                "total_volume_24h_usd": round(total_vol, 2),
                "oi_weighted_funding_ann_pct": round(w_funding, 2),
                "oi_weighted_basis_bps": round(w_basis_bps, 2),
                "highest_funding_venue": f"{max_fund['market']} ({max_fund['annualized_funding_pct']:+.2f}%)",
                "lowest_funding_venue": f"{min_fund['market']} ({min_fund['annualized_funding_pct']:+.2f}%)",
                "cross_venue_funding_spread_ann_pct": round(funding_spread_ann, 2),
            }
        )

        if funding_spread_ann >= 5.0:
            alerts.append(
                {
                    "severity": "HIGH" if funding_spread_ann >= 15.0 else "MEDIUM",
                    "asset": asset,
                    "type": "CROSS_VENUE_FUNDING_ARB",
                    "message": (
                        f"{asset} annualized funding diverges by {funding_spread_ann:.2f}% "
                        f"({max_fund['market']} {max_fund['annualized_funding_pct']:+.2f}% vs "
                        f"{min_fund['market']} {min_fund['annualized_funding_pct']:+.2f}%)."
                    ),
                }
            )
        if abs(w_basis_bps) >= 8.0:
            direction = "premium" if w_basis_bps > 0 else "discount"
            alerts.append(
                {
                    "severity": "HIGH" if abs(w_basis_bps) >= 25.0 else "MEDIUM",
                    "asset": asset,
                    "type": "SPOT_PERP_BASIS_DIVERGENCE",
                    "message": f"{asset} OI-weighted perp basis at {w_basis_bps:+.1f} bps ({direction} to index).",
                }
            )

    asset_summaries.sort(key=lambda a: a["total_open_interest_usd"], reverse=True)
    return {
        "assets": asset_summaries,
        "alerts": alerts,
        "contracts": contracts[:40],
    }
