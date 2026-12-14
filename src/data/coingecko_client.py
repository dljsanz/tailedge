"""Unified CoinGecko API + GeckoTerminal Onchain API client with SQLite TTL caching.

Supports three automatic modes:
- Pro/Analyst key (`COINGECKO_PRO_API_KEY`): routes through pro-api.coingecko.com/api/v3 (500+ RPM)
- Demo key (`COINGECKO_DEMO_API_KEY`): routes through api.coingecko.com/api/v3 (100 RPM)
- Keyless public mode: routes onchain DEX queries via api.geckoterminal.com/api/v2 and CEX/derivatives
  via api.coingecko.com/api/v3 with polite spacing, backoff, and persistent SQLite TTL caching.

Data attribution: Powered by CoinGecko API (https://www.coingecko.com/en/api).
"""

from __future__ import annotations

import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

import httpx

from src.config import Settings, get_settings
from src.data.cache import TTLCache

# Typical DEX fee defaults when pool name does not explicitly include fee tier (e.g. "0.01%")
DEX_DEFAULT_FEE_PCT: Dict[str, float] = {
    "raydium": 0.25,
    "raydium-clmm": 0.25,
    "raydium-cpmm": 0.25,
    "orca": 0.30,
    "meteora": 0.25,
    "meteora-dlmm": 0.25,
    "meteora-dlmm-pro": 0.25,
    "pumpswap": 0.25,
    "pump-fun": 1.00,
    "lifinity": 0.20,
    "phoenix": 0.05,
}

SOLANA_ECOSYSTEM_PERP_SYMBOLS = {
    "SOL", "JUP", "WIF", "BONK", "PYTH", "JTO", "RAY", "RENDER", "POPCAT", "ORCA", "PENGU", "TRUMP",
}

SOLANA_SPOT_COIN_IDS = {
    "SOL": "solana",
    "JUP": "jupiter-exchange-solana",
    "WIF": "dogwifcoin",
    "BONK": "bonk",
    "PYTH": "pyth-network",
    "JTO": "jito-governance-token",
    "RAY": "raydium",
    "RENDER": "render-token",
    "ORCA": "orca",
}


class _HostPacer:
    """Thread-safe minimum-interval pacer to prevent HTTP 429 on free tiers."""

    def __init__(self, min_interval_sec: float) -> None:
        self.min_interval_sec = min_interval_sec
        self._lock = threading.Lock()
        self._last_ts = 0.0

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            delta = now - self._last_ts
            if delta < self.min_interval_sec:
                time.sleep(self.min_interval_sec - delta)
            self._last_ts = time.monotonic()


def _safe_float(val: Any, default: float = 0.0) -> float:
    if val is None or val == "":
        return default
    try:
        f = float(val)
        return f if f == f else default
    except (TypeError, ValueError):
        return default


def _parse_fee_pct(pool_name: str, dex_id: str) -> float:
    """Extract explicit fee tier (e.g. 'SOL / USDC 0.04%') or fall back to DEX standard."""
    m = re.search(r"(\d+(?:\.\d+)?)\s*%", pool_name or "")
    if m:
        fee = _safe_float(m.group(1), 0.25)
        if 0.001 <= fee <= 5.0:
            return fee
    return DEX_DEFAULT_FEE_PCT.get((dex_id or "").lower(), 0.25)


def _strip_solana_prefix(raw_id: str) -> str:
    return raw_id[7:] if raw_id.startswith("solana_") else raw_id


def normalize_pool(raw_pool: dict, included_map: Optional[Dict[str, dict]] = None) -> dict:
    """Normalize a CoinGecko/GeckoTerminal pool object into TailEdge's deterministic schema."""
    attrs = raw_pool.get("attributes") or {}
    rels = raw_pool.get("relationships") or {}
    dex_id = ((rels.get("dex") or {}).get("data") or {}).get("id", "unknown")
    base_rel_id = ((rels.get("base_token") or {}).get("data") or {}).get("id", "")
    quote_rel_id = ((rels.get("quote_token") or {}).get("data") or {}).get("id", "")

    base_mint = _strip_solana_prefix(base_rel_id)
    quote_mint = _strip_solana_prefix(quote_rel_id)

    base_meta = (included_map or {}).get(base_rel_id, {}).get("attributes", {})
    quote_meta = (included_map or {}).get(quote_rel_id, {}).get("attributes", {})

    name = attrs.get("name") or f"{base_meta.get('symbol', 'TOKEN')} / {quote_meta.get('symbol', 'QUOTE')}"
    vol_map = attrs.get("volume_usd") or {}
    chg_map = attrs.get("price_change_percentage") or {}
    txns_h24 = (attrs.get("transactions") or {}).get("h24") or {}

    base_symbol = base_meta.get("symbol") or name.split("/")[0].strip()
    quote_symbol = quote_meta.get("symbol") or (name.split("/")[1].strip().split(" ")[0] if "/" in name else "USD")

    return {
        "pool_address": attrs.get("address") or _strip_solana_prefix(raw_pool.get("id", "")),
        "name": name,
        "dex": dex_id,
        "fee_tier_pct": _parse_fee_pct(name, dex_id),
        "base_token": {
            "address": base_mint,
            "symbol": base_symbol,
            "name": base_meta.get("name") or base_symbol,
            "coingecko_coin_id": base_meta.get("coingecko_coin_id"),
            "price_usd": _safe_float(attrs.get("base_token_price_usd")),
        },
        "quote_token": {
            "address": quote_mint,
            "symbol": quote_symbol,
            "name": quote_meta.get("name") or quote_symbol,
            "price_usd": _safe_float(attrs.get("quote_token_price_usd")),
        },
        "price_usd": _safe_float(attrs.get("base_token_price_usd")),
        "price_in_quote": _safe_float(attrs.get("base_token_price_quote_token")),
        "reserve_usd": _safe_float(attrs.get("reserve_in_usd")),
        "fdv_usd": _safe_float(attrs.get("fdv_usd")),
        "market_cap_usd": _safe_float(attrs.get("market_cap_usd")),
        "volume_24h_usd": _safe_float(vol_map.get("h24")),
        "volume_6h_usd": _safe_float(vol_map.get("h6")),
        "volume_1h_usd": _safe_float(vol_map.get("h1")),
        "price_change_24h_pct": _safe_float(chg_map.get("h24")),
        "price_change_6h_pct": _safe_float(chg_map.get("h6")),
        "price_change_1h_pct": _safe_float(chg_map.get("h1")),
        "txns_24h": {
            "buys": int(txns_h24.get("buys") or 0),
            "sells": int(txns_h24.get("sells") or 0),
            "buyers": int(txns_h24.get("buyers") or 0),
            "sellers": int(txns_h24.get("sellers") or 0),
        },
        "pool_created_at": attrs.get("pool_created_at"),
    }


class CoinGeckoClient:
    def __init__(self, settings: Optional[Settings] = None, cache: Optional[TTLCache] = None) -> None:
        self.settings = settings or get_settings()
        self.cache = cache or TTLCache(self.settings.cache_db_path)
        tier = self.settings.api_tier
        self._cg_pacer = _HostPacer(0.2 if tier == "pro" else (0.75 if tier == "demo" else 2.2))
        self._gt_pacer = _HostPacer(0.2 if tier == "pro" else (0.75 if tier == "demo" else 2.4))
        self._client = httpx.Client(
            timeout=httpx.Timeout(18.0, connect=8.0),
            headers={"User-Agent": "TailEdge/1.0 (+https://github.com/dljsanz/tailedge)", "Accept": "application/json"},
            follow_redirects=True,
        )

    def _onchain_url(self, path: str) -> Tuple[str, Dict[str, str], str]:
        """Return (url, headers, source_label) for Solana onchain endpoints."""
        clean = path.lstrip("/")
        if self.settings.coingecko_pro_key:
            return (
                f"https://pro-api.coingecko.com/api/v3/onchain/{clean}",
                {"x-cg-pro-api-key": self.settings.coingecko_pro_key},
                "CoinGecko Pro Onchain API",
            )
        if self.settings.coingecko_demo_key:
            return (
                f"https://api.coingecko.com/api/v3/onchain/{clean}",
                {"x-cg-demo-api-key": self.settings.coingecko_demo_key},
                "CoinGecko Demo Onchain API",
            )
        return (
            f"https://api.geckoterminal.com/api/v2/{clean}",
            {},
            "CoinGecko / GeckoTerminal Onchain API",
        )

    def _cg_url(self, path: str) -> Tuple[str, Dict[str, str], str]:
        clean = path.lstrip("/")
        if self.settings.coingecko_pro_key:
            return (
                f"https://pro-api.coingecko.com/api/v3/{clean}",
                {"x-cg-pro-api-key": self.settings.coingecko_pro_key},
                "CoinGecko Pro API",
            )
        if self.settings.coingecko_demo_key:
            return (
                f"https://api.coingecko.com/api/v3/{clean}",
                {"x-cg-demo-api-key": self.settings.coingecko_demo_key},
                "CoinGecko Demo API",
            )
        return (
            f"https://api.coingecko.com/api/v3/{clean}",
            {},
            "CoinGecko Public API",
        )

    def _request_cached(
        self,
        cache_key: str,
        url: str,
        headers: Dict[str, str],
        source: str,
        ttl_seconds: int,
        pacer: _HostPacer,
        max_retries: int = 3,
    ) -> Tuple[Any, dict]:
        hit = self.cache.get(cache_key, allow_stale=False)
        if hit is not None:
            return hit

        last_err: Optional[Exception] = None
        for attempt in range(max_retries):
            pacer.wait()
            try:
                resp = self._client.get(url, headers=headers)
                if resp.status_code == 200:
                    data = resp.json()
                    meta = self.cache.set(cache_key, data, source, url, ttl_seconds)
                    return data, meta
                if resp.status_code == 429:
                    retry_after = _safe_float(resp.headers.get("Retry-After"), 0.0)
                    wait_sec = max(retry_after, 2.5 * (attempt + 1))
                    time.sleep(min(wait_sec, 12.0))
                    last_err = RuntimeError(f"Upstream rate limit (HTTP 429) on {url}")
                    continue
                if resp.status_code == 404:
                    raise ValueError(f"Not found on CoinGecko/GeckoTerminal: {url}")
                last_err = RuntimeError(f"HTTP {resp.status_code} from {url}: {resp.text[:160]}")
                time.sleep(1.0 * (attempt + 1))
            except ValueError:
                raise
            except Exception as exc:
                last_err = exc
                time.sleep(1.0 * (attempt + 1))

        # Graceful stale-while-error fallback (never fabricate; explicitly marks stale=True)
        stale_hit = self.cache.get(cache_key, allow_stale=True)
        if stale_hit is not None:
            return stale_hit
        raise RuntimeError(f"Failed to fetch {url}: {last_err}")

    def _index_included(self, payload: dict) -> Dict[str, dict]:
        out: Dict[str, dict] = {}
        for item in payload.get("included") or []:
            if "id" in item:
                out[item["id"]] = item
        return out

    def get_trending_solana_pools(self, page: int = 1) -> Tuple[List[dict], dict]:
        url, headers, source = self._onchain_url(
            f"networks/solana/trending_pools?include=base_token,quote_token,dex&page={page}"
        )
        payload, meta = self._request_cached(f"sol_trending_p{page}", url, headers, source, 300, self._gt_pacer)
        inc = self._index_included(payload)
        return [normalize_pool(p, inc) for p in payload.get("data") or []], meta

    def get_new_solana_pools(self, page: int = 1) -> Tuple[List[dict], dict]:
        url, headers, source = self._onchain_url(
            f"networks/solana/new_pools?include=base_token,quote_token,dex&page={page}"
        )
        payload, meta = self._request_cached(f"sol_new_p{page}", url, headers, source, 300, self._gt_pacer)
        inc = self._index_included(payload)
        return [normalize_pool(p, inc) for p in payload.get("data") or []], meta

    def get_dex_pools(self, dex_id: str, page: int = 1) -> Tuple[List[dict], dict]:
        url, headers, source = self._onchain_url(
            f"networks/solana/dexes/{quote(dex_id)}/pools?include=base_token,quote_token,dex&page={page}"
        )
        payload, meta = self._request_cached(f"sol_dex_{dex_id}_p{page}", url, headers, source, 600, self._gt_pacer)
        inc = self._index_included(payload)
        return [normalize_pool(p, inc) for p in payload.get("data") or []], meta

    def get_pool_detail(self, pool_address: str) -> Tuple[dict, dict]:
        addr = pool_address.strip()
        url, headers, source = self._onchain_url(
            f"networks/solana/pools/{quote(addr)}?include=base_token,quote_token,dex"
        )
        payload, meta = self._request_cached(f"sol_pool_{addr}", url, headers, source, 300, self._gt_pacer)
        inc = self._index_included(payload)
        data = payload.get("data")
        if not data:
            raise ValueError(f"Pool not found on Solana: {addr}")
        return normalize_pool(data, inc), meta

    def get_pool_ohlcv(
        self,
        pool_address: str,
        timeframe: str = "hour",
        aggregate: int = 1,
        limit: int = 168,
    ) -> Tuple[List[dict], dict]:
        addr = pool_address.strip()
        tf = timeframe if timeframe in ("minute", "hour", "day") else "hour"
        url, headers, source = self._onchain_url(
            f"networks/solana/pools/{quote(addr)}/ohlcv/{tf}?aggregate={aggregate}&limit={limit}&currency=usd"
        )
        payload, meta = self._request_cached(
            f"sol_ohlcv_{addr}_{tf}_{aggregate}_{limit}", url, headers, source, 900, self._gt_pacer
        )
        raw_list = ((payload.get("data") or {}).get("attributes") or {}).get("ohlcv_list") or []
        bars = [
            {
                "ts": int(row[0]),
                "open": _safe_float(row[1]),
                "high": _safe_float(row[2]),
                "low": _safe_float(row[3]),
                "close": _safe_float(row[4]),
                "volume_usd": _safe_float(row[5]),
            }
            for row in raw_list
            if len(row) >= 6 and _safe_float(row[4]) > 0
        ]
        # GeckoTerminal returns newest-first; sort strictly ascending for quant simulation
        bars.sort(key=lambda b: b["ts"])
        return bars, meta

    def get_token_top_pools(self, token_address: str, limit: int = 8) -> Tuple[List[dict], dict]:
        addr = token_address.strip()
        url, headers, source = self._onchain_url(
            f"networks/solana/tokens/{quote(addr)}/pools?include=base_token,quote_token,dex&page=1"
        )
        payload, meta = self._request_cached(f"sol_tpools_{addr}", url, headers, source, 600, self._gt_pacer)
        inc = self._index_included(payload)
        pools = [normalize_pool(p, inc) for p in (payload.get("data") or [])[:limit]]
        return pools, meta

    def get_pool_trades(self, pool_address: str) -> Tuple[List[dict], dict]:
        addr = pool_address.strip()
        url, headers, source = self._onchain_url(f"networks/solana/pools/{quote(addr)}/trades")
        payload, meta = self._request_cached(f"sol_trades_{addr}", url, headers, source, 180, self._gt_pacer)
        trades = []
        for row in payload.get("data") or []:
            a = row.get("attributes") or {}
            trades.append(
                {
                    "tx_hash": a.get("tx_hash"),
                    "tx_from_address": a.get("tx_from_address"),
                    "kind": a.get("kind"),
                    "block_timestamp": a.get("block_timestamp"),
                    "volume_usd": _safe_float(a.get("volume_in_usd")),
                    "price_from_usd": _safe_float(a.get("price_from_in_usd")),
                    "price_to_usd": _safe_float(a.get("price_to_in_usd")),
                    "from_token_amount": _safe_float(a.get("from_token_amount")),
                    "to_token_amount": _safe_float(a.get("to_token_amount")),
                }
            )
        return trades, meta

    def search_solana_pools(self, query: str) -> Tuple[List[dict], dict]:
        q = query.strip()
        url, headers, source = self._onchain_url(
            f"search/pools?query={quote(q)}&network=solana&include=base_token,quote_token,dex&page=1"
        )
        payload, meta = self._request_cached(f"sol_search_{q.lower()}", url, headers, source, 300, self._gt_pacer)
        inc = self._index_included(payload)
        return [normalize_pool(p, inc) for p in (payload.get("data") or [])[:12]], meta

    def get_token_prices_by_mint(self, mint_addresses: List[str]) -> Tuple[Dict[str, float], dict]:
        unique = sorted({m.strip() for m in mint_addresses if m and m.strip()})[:30]
        if not unique:
            return {}, {"source": "CoinGecko Onchain API", "endpoint": "", "cached": True}
        joined = ",".join(unique)
        url, headers, source = self._onchain_url(f"simple/networks/solana/token_price/{quote(joined)}")
        payload, meta = self._request_cached(f"sol_prices_{joined}", url, headers, source, 180, self._gt_pacer)
        raw_map = ((payload.get("data") or {}).get("attributes") or {}).get("token_prices") or {}
        return {k: _safe_float(v) for k, v in raw_map.items()}, meta

    def get_derivatives_solana(self) -> Tuple[List[dict], dict]:
        url, headers, source = self._cg_url("derivatives?include_tickers=unexpired")
        payload, meta = self._request_cached("cg_derivatives_unexpired", url, headers, source, 300, self._cg_pacer)
        out: List[dict] = []
        for item in payload if isinstance(payload, list) else []:
            idx = (item.get("index_id") or "").upper()
            if idx not in SOLANA_ECOSYSTEM_PERP_SYMBOLS:
                continue
            if (item.get("contract_type") or "").lower() != "perpetual":
                continue
            price = _safe_float(item.get("price"))
            index_px = _safe_float(item.get("index"))
            if price <= 0:
                continue
            basis_pct = _safe_float(item.get("basis"))
            if basis_pct == 0.0 and index_px > 0:
                basis_pct = ((price - index_px) / index_px) * 100.0
            funding_rate = _safe_float(item.get("funding_rate"))
            # Annualized funding assuming 3 funding intervals per day (8h standard)
            annualized_funding_pct = funding_rate * 3.0 * 365.0
            out.append(
                {
                    "asset": idx,
                    "market": item.get("market") or "Unknown",
                    "symbol": item.get("symbol") or f"{idx}USDT",
                    "perp_price_usd": round(price, 6),
                    "index_price_usd": round(index_px, 6) if index_px > 0 else None,
                    "basis_bps": round(basis_pct * 100.0, 2),
                    "basis_pct": round(basis_pct, 4),
                    "funding_rate_pct": round(funding_rate, 6),
                    "annualized_funding_pct": round(annualized_funding_pct, 2),
                    "open_interest_usd": round(_safe_float(item.get("open_interest")), 2),
                    "volume_24h_usd": round(_safe_float(item.get("volume_24h")), 2),
                    "spread_pct": round(_safe_float(item.get("spread")), 4),
                }
            )
        out.sort(key=lambda x: x["open_interest_usd"], reverse=True)
        return out, meta

    def get_simple_prices(self, coin_ids: List[str]) -> Tuple[Dict[str, dict], dict]:
        joined = ",".join(sorted(set(coin_ids)))
        url, headers, source = self._cg_url(
            f"simple/price?ids={quote(joined)}&vs_currencies=usd&include_24hr_change=true"
        )
        payload, meta = self._request_cached(f"cg_simple_{joined}", url, headers, source, 180, self._cg_pacer)
        return payload if isinstance(payload, dict) else {}, meta
