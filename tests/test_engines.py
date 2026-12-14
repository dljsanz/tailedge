"""Deterministic quantitative & binary parsing unit tests for TailEdge."""

from __future__ import annotations

import math
import struct

import pytest

from src.data.solana_rpc import (
    SPL_TOKEN_2022_PROGRAM_ID,
    SPL_TOKEN_PROGRAM_ID,
    WRAPPED_SOL_MINT,
    b58encode,
    is_valid_solana_address,
    parse_spl_mint_bytes,
)
from src.engine.backtester import amm_price_impact_frac, run_slippage_backtest
from src.engine.funding_radar import analyze_funding_and_basis
from src.engine.lp_planner import clmm_position_state, compare_token_pools, simulate_clmm_lp
from src.engine.risk_audit import audit_pool_and_token_risk, evaluate_wallet_swaps


# ---------------------------------------------------------------------------
# 1. CLMM Concentrated Liquidity Math Invariants
# ---------------------------------------------------------------------------

def test_clmm_zero_il_at_entry_price():
    st = clmm_position_state(capital_usd=10_000.0, p_entry=100.0, p_current=100.0, p_min=80.0, p_max=125.0)
    assert math.isclose(st["lp_value_ex_fees_usd"], 10_000.0, rel_tol=1e-9)
    assert math.isclose(st["hodl_value_usd"], 10_000.0, rel_tol=1e-9)
    assert st["il_usd"] == 0.0


@pytest.mark.parametrize("p_exit", [50.0, 80.0, 90.0, 110.0, 125.0, 200.0])
def test_clmm_il_is_always_non_positive(p_exit: float):
    """Mathematically, LP value excluding fees must never exceed HODL of initial token split."""
    st = clmm_position_state(capital_usd=10_000.0, p_entry=100.0, p_current=p_exit, p_min=80.0, p_max=125.0)
    assert st["il_usd"] <= 0.0
    assert st["lp_value_ex_fees_usd"] <= st["hodl_value_usd"] + 1e-9


def test_clmm_boundary_single_asset_conversion():
    # Above upper bound => 100% quote USD, 0 base token
    st_hi = clmm_position_state(capital_usd=10_000.0, p_entry=100.0, p_current=150.0, p_min=80.0, p_max=120.0)
    assert st_hi["final_base"] == 0.0
    assert st_hi["final_quote_usd"] > 0.0

    # Below lower bound => 100% base token, 0 quote USD
    st_lo = clmm_position_state(capital_usd=10_000.0, p_entry=100.0, p_current=50.0, p_min=80.0, p_max=120.0)
    assert st_lo["final_quote_usd"] == 0.0
    assert st_lo["final_base"] > 0.0


def test_clmm_simulation_net_edge_identity():
    pool = {
        "pool_address": "TestPool111111111111111111111111111111111111",
        "name": "TEST / USDC",
        "dex": "raydium-clmm",
        "reserve_usd": 500_000.0,
        "volume_24h_usd": 1_000_000.0,
        "fee_tier_pct": 0.25,
        "base_token": {"symbol": "TEST", "address": "Base111"},
        "quote_token": {"symbol": "USDC", "address": "Quote111"},
    }
    bars = [
        {"ts": 1_700_000_000 + i * 3600, "open": 100 + i * 0.5, "high": 102 + i * 0.5, "low": 98 + i * 0.5, "close": 100 + i * 0.5, "volume_usd": 50_000.0}
        for i in range(48)
    ]
    res = simulate_clmm_lp(pool, bars, capital_usd=10_000.0, range_pct_below=20.0, range_pct_above=20.0)
    s = res["summary"]
    # Exact accounting identity: Net Edge vs HODL == Fee Income + Impermanent Loss (where IL <= 0)
    assert math.isclose(s["net_edge_vs_hodl_usd"], s["fee_income_usd"] + s["il_usd"], abs_tol=0.05)
    assert 0.0 <= s["time_in_range_pct"] <= 100.0
    assert s["fee_income_usd"] > 0.0


def test_cross_dex_comparison_orders_deep_high_yield_first():
    pools = [
        {"pool_address": "A", "name": "T/SOL", "dex": "raydium", "fee_tier_pct": 0.25, "reserve_usd": 5_000, "volume_24h_usd": 50_000},
        {"pool_address": "B", "name": "T/USDC", "dex": "orca", "fee_tier_pct": 0.30, "reserve_usd": 200_000, "volume_24h_usd": 900_000},
        {"pool_address": "C", "name": "T/USDC", "dex": "meteora", "fee_tier_pct": 0.25, "reserve_usd": 300_000, "volume_24h_usd": 300_000},
    ]
    ranked = compare_token_pools(pools, capital_usd=10_000)
    assert ranked[0]["pool_address"] == "B"
    assert ranked[-1]["pool_address"] == "A"


# ---------------------------------------------------------------------------
# 2. AMM Price Impact & Slippage-Aware Backtester Invariants
# ---------------------------------------------------------------------------

def test_amm_price_impact_monotonic_and_bounded():
    imp_small = amm_price_impact_frac(1_000, 100_000)
    imp_med = amm_price_impact_frac(10_000, 100_000)
    imp_huge = amm_price_impact_frac(100_000, 100_000)
    assert 0.0 < imp_small < imp_med < imp_huge < 1.0
    assert math.isclose(imp_huge, 2 / 3, rel_tol=1e-9)


def test_backtester_reality_never_beats_naive_when_trading():
    pool = {"pool_address": "ThinPool", "name": "MEME / SOL", "dex": "pumpswap", "reserve_usd": 40_000.0, "fee_tier_pct": 0.30}
    # Oscillating price series that triggers EMA crosses
    bars = []
    for i in range(60):
        px = 1.0 + 0.35 * math.sin(i / 4.0)
        bars.append({"ts": 1_700_000_000 + i * 3600, "open": px, "high": px * 1.02, "low": px * 0.98, "close": px, "volume_usd": 20_000.0})
    res = run_slippage_backtest(pool, bars, strategy="ema_cross", order_size_usd=5_000.0)
    s = res["summary"]
    assert s["trades_executed"] >= 2
    assert s["real_return_pct"] < s["naive_return_pct"]
    assert s["friction_drag_pct"] > 0.0
    assert s["total_slippage_usd"] > 0.0


# ---------------------------------------------------------------------------
# 3. Solana Binary SPL Mint Parser & Risk Audit
# ---------------------------------------------------------------------------

def test_parse_spl_mint_bytes_active_and_renounced():
    # Build synthetic 82-byte SPL Mint with active mint authority & renounced freeze authority
    mint_auth_bytes = bytes([7] * 32)
    raw = (
        struct.pack("<I", 1)           # mintAuthorityOption = Some
        + mint_auth_bytes              # mintAuthority pubkey
        + struct.pack("<Q", 1_000_000_000)  # supply = 1000.0 with 6 decimals
        + bytes([6, 1])                # decimals = 6, isInitialized = 1
        + struct.pack("<I", 0)         # freezeAuthorityOption = None
        + bytes(32)                    # empty freeze pubkey
    )
    parsed = parse_spl_mint_bytes(raw, SPL_TOKEN_PROGRAM_ID)
    assert parsed["mint_authority_active"] is True
    assert parsed["mint_authority"] == b58encode(mint_auth_bytes)
    assert parsed["freeze_authority_active"] is False
    assert parsed["decimals"] == 6
    assert math.isclose(parsed["supply_ui"], 1000.0)
    assert parsed["is_token_2022"] is False

    # Token-2022 with extra extension bytes (>82)
    parsed_2022 = parse_spl_mint_bytes(raw + b"\x00" * 40, SPL_TOKEN_2022_PROGRAM_ID)
    assert parsed_2022["is_token_2022"] is True
    assert parsed_2022["has_token_2022_extensions"] is True


def test_risk_audit_penalizes_active_authorities_and_thin_liquidity():
    pool = {
        "pool_address": "RiskyPool",
        "name": "RUG / SOL",
        "dex": "pump-fun",
        "reserve_usd": 5_000.0,
        "fdv_usd": 2_000_000.0,
        "volume_24h_usd": 300_000.0,
        "fee_tier_pct": 1.0,
        "pool_created_at": "2026-12-14T15:00:00Z",
        "txns_24h": {"buys": 50, "sells": 200},
    }
    mint_sec = {
        "mint_authority_active": True,
        "mint_authority": "Auth111111111111111111111111111111111111111",
        "freeze_authority_active": True,
        "freeze_authority": "Frz1111111111111111111111111111111111111111",
        "has_token_2022_extensions": False,
        "token_program": "SPL Token",
        "decimals": 6,
    }
    audit = audit_pool_and_token_risk(pool, mint_sec)
    assert audit["risk_tier"] == "HIGH_RISK"
    assert audit["safety_score"] < 40
    assert len(audit["impact_ladder"]) == 4


def test_wallet_swap_slippage_calculation():
    swaps = [
        {
            "signature": "sig1",
            "solscan_url": "https://solscan.io/tx/sig1",
            "block_time_utc": "2026-12-14T18:00:00Z",
            "fee_sol": 0.0001,
            "sell_mint": WRAPPED_SOL_MINT,
            "sell_amount": 10.0,   # $1,000 sold at $100/SOL
            "buy_mint": "TokenMintXYZ",
            "buy_amount": 980.0,   # $980 received at $1/token => 200 bps slippage ($20)
        }
    ]
    prices = {WRAPPED_SOL_MINT: 100.0, "TokenMintXYZ": 1.0}
    rep = evaluate_wallet_swaps("Wallet111111111111111111111111111111111111", swaps, prices)
    assert rep["summary"]["swaps_priced"] == 1
    assert math.isclose(rep["summary"]["est_hidden_slippage_usd"], 20.0, abs_tol=0.01)
    assert math.isclose(rep["summary"]["avg_execution_cost_bps"], 200.0, abs_tol=0.1)


# ---------------------------------------------------------------------------
# 4. Funding & Basis Radar + Address Validation
# ---------------------------------------------------------------------------

def test_funding_radar_detects_cross_venue_spread():
    contracts = [
        {"asset": "SOL", "market": "Binance", "symbol": "SOLUSDT", "perp_price_usd": 100.2, "index_price_usd": 100.0, "basis_bps": 20.0, "basis_pct": 0.2, "funding_rate_pct": 0.02, "annualized_funding_pct": 21.9, "open_interest_usd": 500_000_000, "volume_24h_usd": 1_000_000_000, "spread_pct": 0.01},
        {"asset": "SOL", "market": "Bybit", "symbol": "SOLUSDT", "perp_price_usd": 99.9, "index_price_usd": 100.0, "basis_bps": -10.0, "basis_pct": -0.1, "funding_rate_pct": -0.005, "annualized_funding_pct": -5.48, "open_interest_usd": 150_000_000, "volume_24h_usd": 300_000_000, "spread_pct": 0.02},
    ]
    out = analyze_funding_and_basis(contracts)
    assert len(out["assets"]) == 1
    assert out["assets"][0]["cross_venue_funding_spread_ann_pct"] > 25.0
    assert any(a["type"] == "CROSS_VENUE_FUNDING_ARB" for a in out["alerts"])


def test_solana_address_validation():
    assert is_valid_solana_address(WRAPPED_SOL_MINT) is True
    assert is_valid_solana_address("0x1234567890abcdef") is False
    assert is_valid_solana_address("short") is False


def test_zero_liquidity_and_extreme_bounds_no_nan_inf():
    """Verify extreme tiny-TVL, zero-volume, and crash scenarios never produce NaN or Inf."""
    pool = {
        "pool_address": "DeadPool111111111111111111111111111111111111",
        "name": "DEAD / SOL",
        "dex": "pumpswap",
        "reserve_usd": 12.0,
        "volume_24h_usd": 0.0,
        "fee_tier_pct": 1.0,
        "base_token": {"symbol": "DEAD", "address": "DeadMint"},
        "quote_token": {"symbol": "SOL", "address": WRAPPED_SOL_MINT},
    }
    bars = [
        {
            "ts": 1_700_000_000 + i * 3600,
            "open": max(1e-6, 1.0 * (0.85**i)),
            "high": max(1e-6, 1.02 * (0.85**i)),
            "low": max(1e-6, 0.80 * (0.85**i)),
            "close": max(1e-6, 0.85 ** (i + 1)),
            "volume_usd": 0.0,
        }
        for i in range(30)
    ]
    lp_res = simulate_clmm_lp(pool, bars, capital_usd=1000.0, range_pct_below=25.0, range_pct_above=25.0)
    for k, v in lp_res["summary"].items():
        if isinstance(v, (int, float)):
            assert math.isfinite(v), f"Non-finite LP summary field {k}: {v}"

    bt_res = run_slippage_backtest(pool, bars, strategy="bollinger_reversion", order_size_usd=5000.0)
    for k, v in bt_res["summary"].items():
        if isinstance(v, (int, float)):
            assert math.isfinite(v), f"Non-finite Backtest summary field {k}: {v}"
    assert bt_res["summary"]["pool_max_drawdown_pct"] > 90.0

    # Zero reserve AMM impact must stay strictly bounded below 1.0
    assert 0.0 < amm_price_impact_frac(1000.0, 0.0) < 1.0

