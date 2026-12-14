"""FastAPI server exposing TailEdge quantitative engines and serving the static terminal UI."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from src.config import BASE_DIR, get_settings
from src.data.coingecko_client import CoinGeckoClient
from src.data.solana_rpc import SolanaRPCClient, WRAPPED_SOL_MINT, is_valid_solana_address
from src.engine.backtester import run_slippage_backtest
from src.engine.funding_radar import analyze_funding_and_basis
from src.engine.lp_planner import compare_token_pools, simulate_clmm_lp
from src.engine.risk_audit import audit_pool_and_token_risk, evaluate_wallet_swaps

app = FastAPI(
    title="TailEdge — Solana Long-Tail LP, Backtest & Execution Risk Engine",
    version="1.0.0",
    description="Quantitative Solana DEX risk analytics powered by CoinGecko API & Solana Mainnet RPC.",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET"],
    allow_headers=["*"],
)

settings = get_settings()
cg = CoinGeckoClient(settings=settings)
rpc = SolanaRPCClient(settings=settings, cache=cg.cache)

# Curated real Solana mainnet benchmark pools (Blue-chip CLMM + volatile long-tail)
CURATED_BENCHMARK_POOLS = [
    {
        "pool_address": "Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu44zE",
        "label": "Orca SOL / USDC (Deep CLMM Benchmark)",
        "category": "benchmark",
    },
    {
        "pool_address": "8sLbNZoA1cfnvMJLPfp98ZLAnFSYCFApfJKMbiXNLwxj",
        "label": "Raydium CLMM SOL / USDC 0.01%",
        "category": "benchmark",
    },
    {
        "pool_address": "GUWFT7bbLphGrcpAPnnEnBbe1uErv9e6LLC2qPx2wZy1",
        "label": "Raydium CLMM BIRB / USDC (Mid-Cap)",
        "category": "midcap",
    },
]

# Real active public Solana trader wallet discovered from mainnet pool trades
DEFAULT_SAMPLE_WALLET = "DJteBAzFYcRb4HzoybnJq3RveRYUeURtWRr2asuU9mjP"

ATTRIBUTION = {
    "text": "Powered by CoinGecko API",
    "url": "https://www.coingecko.com/en/api",
    "solana_rpc": settings.solana_rpc_url,
}


@app.get("/api/health")
def api_health() -> dict:
    slot = None
    rpc_ok = False
    try:
        slot, _ = rpc.get_slot()
        rpc_ok = True
    except Exception:
        rpc_ok = False
    return {
        "status": "ok",
        "app": "TailEdge",
        "api_tier": settings.api_tier,
        "solana_rpc_ok": rpc_ok,
        "solana_slot": slot,
        "attribution": ATTRIBUTION,
    }


@app.get("/api/presets")
def api_presets() -> dict:
    """Return live trending & distressed Solana long-tail pools alongside benchmark CLMM pools."""
    trending: List[dict] = []
    meta: dict = {}
    try:
        trending, meta = cg.get_trending_solana_pools(page=1)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to load live Solana pools: {exc}")

    # Select high-volatility long-tail pools + sharpest drawdown pool (survivorship-bias demo)
    long_tail = trending[:6]
    distressed = sorted(trending, key=lambda p: p.get("price_change_24h_pct", 0.0))[:3]

    return {
        "benchmarks": CURATED_BENCHMARK_POOLS,
        "trending_long_tail": [
            {
                "pool_address": p["pool_address"],
                "name": p["name"],
                "dex": p["dex"],
                "reserve_usd": round(p["reserve_usd"], 2),
                "volume_24h_usd": round(p["volume_24h_usd"], 2),
                "price_change_24h_pct": round(p["price_change_24h_pct"], 2),
                "fee_tier_pct": p["fee_tier_pct"],
            }
            for p in long_tail
        ],
        "distressed_long_tail": [
            {
                "pool_address": p["pool_address"],
                "name": p["name"],
                "dex": p["dex"],
                "reserve_usd": round(p["reserve_usd"], 2),
                "volume_24h_usd": round(p["volume_24h_usd"], 2),
                "price_change_24h_pct": round(p["price_change_24h_pct"], 2),
                "fee_tier_pct": p["fee_tier_pct"],
            }
            for p in distressed
        ],
        "sample_wallet": DEFAULT_SAMPLE_WALLET,
        "provenance": [meta],
        "attribution": ATTRIBUTION,
    }


@app.get("/api/search")
def api_search(q: str = Query(..., min_length=2, max_length=80)) -> dict:
    try:
        pools, meta = cg.search_solana_pools(q)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return {
        "query": q,
        "results": pools,
        "provenance": [meta],
        "attribution": ATTRIBUTION,
    }


@app.get("/api/lp-plan")
def api_lp_plan(
    pool_address: str = Query(..., min_length=32, max_length=64),
    capital_usd: float = Query(10000.0, gt=0, le=10_000_000),
    range_below: float = Query(15.0, ge=1.0, le=90.0),
    range_above: float = Query(15.0, ge=1.0, le=300.0),
    timeframe: str = Query("hour", pattern="^(minute|hour|day)$"),
    limit: int = Query(168, ge=12, le=360),
    fee_tier_pct: Optional[float] = Query(None, gt=0, le=5.0),
) -> dict:
    try:
        pool, m_pool = cg.get_pool_detail(pool_address)
        ohlcv, m_ohlcv = cg.get_pool_ohlcv(pool_address, timeframe=timeframe, aggregate=1, limit=limit)
        if len(ohlcv) < 2 and timeframe == "hour":
            ohlcv, m_ohlcv = cg.get_pool_ohlcv(pool_address, timeframe="minute", aggregate=15, limit=96)
        sim = simulate_clmm_lp(
            pool=pool,
            ohlcv_bars=ohlcv,
            capital_usd=capital_usd,
            range_pct_below=range_below,
            range_pct_above=range_above,
            fee_tier_pct=fee_tier_pct,
        )
        provenance = [m_pool, m_ohlcv]

        # Cross-DEX comparison for the same base token
        peer_comparison: List[dict] = []
        base_mint = (pool.get("base_token") or {}).get("address")
        if base_mint:
            try:
                peers, m_peers = cg.get_token_top_pools(base_mint, limit=6)
                peer_comparison = compare_token_pools(peers, capital_usd=capital_usd)
                provenance.append(m_peers)
            except Exception:
                peer_comparison = []

        return {
            **sim,
            "cross_dex_comparison": peer_comparison,
            "provenance": provenance,
            "attribution": ATTRIBUTION,
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@app.get("/api/backtest")
def api_backtest(
    pool_address: str = Query(..., min_length=32, max_length=64),
    strategy: str = Query("ema_cross", pattern="^(ema_cross|bollinger_reversion|breakout_momentum)$"),
    order_size_usd: float = Query(5000.0, gt=0, le=5_000_000),
    priority_fee_usd: float = Query(0.02, ge=0.0, le=50.0),
    timeframe: str = Query("hour", pattern="^(minute|hour|day)$"),
    limit: int = Query(168, ge=24, le=360),
) -> dict:
    try:
        pool, m_pool = cg.get_pool_detail(pool_address)
        ohlcv, m_ohlcv = cg.get_pool_ohlcv(pool_address, timeframe=timeframe, aggregate=1, limit=limit)
        if len(ohlcv) < 24 and timeframe == "hour":
            ohlcv, m_ohlcv = cg.get_pool_ohlcv(pool_address, timeframe="minute", aggregate=15, limit=120)
        res = run_slippage_backtest(
            pool=pool,
            ohlcv_bars=ohlcv,
            strategy=strategy,
            order_size_usd=order_size_usd,
            priority_fee_usd=priority_fee_usd,
        )
        return {
            **res,
            "provenance": [m_pool, m_ohlcv],
            "attribution": ATTRIBUTION,
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@app.get("/api/audit/pool")
def api_audit_pool(pool_address: str = Query(..., min_length=32, max_length=64)) -> dict:
    try:
        pool, m_pool = cg.get_pool_detail(pool_address)
        base_mint = (pool.get("base_token") or {}).get("address")
        mint_sec = None
        provenance = [m_pool]
        if base_mint and is_valid_solana_address(base_mint):
            try:
                mint_sec, m_rpc = rpc.get_mint_security(base_mint)
                provenance.append(m_rpc)
            except Exception:
                mint_sec = None
        audit = audit_pool_and_token_risk(pool, mint_sec)
        return {
            "pool": pool,
            **audit,
            "provenance": provenance,
            "attribution": ATTRIBUTION,
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@app.get("/api/audit/wallet")
def api_audit_wallet(
    wallet_address: str = Query(..., min_length=32, max_length=64),
    max_sigs: int = Query(10, ge=3, le=20),
) -> dict:
    if not is_valid_solana_address(wallet_address):
        raise HTTPException(status_code=400, detail="Invalid Solana Base58 wallet address.")
    try:
        swaps, m_rpc = rpc.get_wallet_swaps(wallet_address, max_sigs=max_sigs)
        mints = {WRAPPED_SOL_MINT}
        for s in swaps:
            mints.add(s["sell_mint"])
            mints.add(s["buy_mint"])
        prices, m_px = cg.get_token_prices_by_mint(list(mints))
        report = evaluate_wallet_swaps(wallet_address, swaps, prices)
        return {
            **report,
            "provenance": [m_rpc, m_px],
            "attribution": ATTRIBUTION,
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@app.get("/api/funding")
def api_funding() -> dict:
    try:
        contracts, m_deriv = cg.get_derivatives_solana()
        analysis = analyze_funding_and_basis(contracts)
        return {
            **analysis,
            "provenance": [m_deriv],
            "attribution": ATTRIBUTION,
        }
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))


WEB_DIR = BASE_DIR / "web"
if WEB_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


@app.get("/")
def serve_index() -> FileResponse:
    index_file = WEB_DIR / "index.html"
    if not index_file.is_file():
        raise HTTPException(status_code=404, detail="Frontend index.html not found")
    return FileResponse(str(index_file))
