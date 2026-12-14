"""Solana Mainnet RPC client: SPL Token / Token-2022 mint parser & real swap extractor.

Zero heavy dependencies: uses pure-Python Base58 encoding + binary SPL Mint layout parsing
directly against Solana Mainnet RPC (`getAccountInfo`, `getSignaturesForAddress`, `getParsedTransaction`).
"""

from __future__ import annotations

import base64
import struct
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx

from src.config import Settings, get_settings
from src.data.cache import TTLCache

SPL_TOKEN_PROGRAM_ID = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
SPL_TOKEN_2022_PROGRAM_ID = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
WRAPPED_SOL_MINT = "So11111111111111111111111111111111111111112"
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
USDT_MINT = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"

STABLE_MINTS = {
    USDC_MINT: "USDC",
    USDT_MINT: "USDT",
    "2b1kV6DkPAnxd5ixfnxCpjxmKwqjjaYmCZfHsFu24GXo": "PYUSD",
    "USDSwr9ApdHk5bvJKMjzff41FfuX8bSxdKcR81vTwcA": "USDS",
}

_B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def b58encode(data: bytes) -> str:
    """Pure-Python Base58 encoder for 32-byte Solana public keys."""
    if not data:
        return ""
    leading_zeros = len(data) - len(data.lstrip(b"\x00"))
    num = int.from_bytes(data, "big")
    chars: List[str] = []
    while num > 0:
        num, rem = divmod(num, 58)
        chars.append(_B58_ALPHABET[rem])
    return ("1" * leading_zeros) + "".join(reversed(chars))


def parse_spl_mint_bytes(raw: bytes, owner_program: str) -> dict:
    """Deterministically decode the 82-byte SPL Token / Token-2022 Mint layout.

    Layout (little-endian):
      0..4   mintAuthorityOption (u32): 0 = None (renounced), 1 = Some
      4..36  mintAuthority (Pubkey, 32 bytes)
      36..44 supply (u64)
      44     decimals (u8)
      45     isInitialized (u8)
      46..50 freezeAuthorityOption (u32): 0 = None (renounced), 1 = Some
      50..82 freezeAuthority (Pubkey, 32 bytes)
      82+    Token-2022 TLV extensions (if owner == TokenzQd...)
    """
    if len(raw) < 82:
        raise ValueError(f"Invalid SPL mint account data length: {len(raw)} bytes")

    mint_opt = struct.unpack_from("<I", raw, 0)[0]
    mint_auth = b58encode(raw[4:36]) if mint_opt == 1 else None
    supply_raw = struct.unpack_from("<Q", raw, 36)[0]
    decimals = raw[44]
    is_initialized = bool(raw[45])
    freeze_opt = struct.unpack_from("<I", raw, 46)[0]
    freeze_auth = b58encode(raw[50:82]) if freeze_opt == 1 else None

    is_token_2022 = owner_program == SPL_TOKEN_2022_PROGRAM_ID
    has_extensions = is_token_2022 and len(raw) > 82

    return {
        "token_program": "SPL Token-2022" if is_token_2022 else ("SPL Token" if owner_program == SPL_TOKEN_PROGRAM_ID else owner_program),
        "is_token_2022": is_token_2022,
        "has_token_2022_extensions": has_extensions,
        "raw_data_bytes": len(raw),
        "is_initialized": is_initialized,
        "decimals": decimals,
        "supply_raw": str(supply_raw),
        "supply_ui": supply_raw / (10**decimals) if decimals <= 18 else float(supply_raw),
        "mint_authority_active": mint_auth is not None,
        "mint_authority": mint_auth,
        "freeze_authority_active": freeze_auth is not None,
        "freeze_authority": freeze_auth,
    }


def is_valid_solana_address(addr: str) -> bool:
    s = (addr or "").strip()
    if not (32 <= len(s) <= 44):
        return False
    return all(ch in _B58_ALPHABET for ch in s)


class SolanaRPCClient:
    def __init__(self, settings: Optional[Settings] = None, cache: Optional[TTLCache] = None) -> None:
        self.settings = settings or get_settings()
        self.cache = cache or TTLCache(self.settings.cache_db_path)
        self.rpc_urls = [self.settings.solana_rpc_url]
        for fallback in ("https://api.mainnet-beta.solana.com",):
            if fallback not in self.rpc_urls:
                self.rpc_urls.append(fallback)
        self._client = httpx.Client(
            timeout=httpx.Timeout(18.0, connect=8.0),
            headers={"Content-Type": "application/json", "User-Agent": "TailEdge/1.0"},
        )

    def _rpc_call(self, method: str, params: list, cache_key: Optional[str] = None, ttl_seconds: int = 300) -> Tuple[Any, dict]:
        if cache_key:
            hit = self.cache.get(cache_key, allow_stale=False)
            if hit is not None:
                return hit

        last_err: Optional[Exception] = None
        for url in self.rpc_urls:
            for attempt in range(2):
                try:
                    resp = self._client.post(
                        url,
                        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                    )
                    if resp.status_code == 200:
                        body = resp.json()
                        if "error" in body and body["error"]:
                            last_err = RuntimeError(f"Solana RPC error: {body['error']}")
                            time.sleep(0.8)
                            continue
                        result = body.get("result")
                        if cache_key:
                            meta = self.cache.set(cache_key, result, "Solana Mainnet RPC", f"{url}#{method}", ttl_seconds)
                        else:
                            meta = {
                                "source": "Solana Mainnet RPC",
                                "endpoint": f"{url}#{method}",
                                "fetched_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                "cached": False,
                                "stale": False,
                            }
                        return result, meta
                    if resp.status_code == 429:
                        time.sleep(1.5 * (attempt + 1))
                        last_err = RuntimeError("Solana RPC rate-limited (HTTP 429)")
                        continue
                    last_err = RuntimeError(f"Solana RPC HTTP {resp.status_code}")
                except Exception as exc:
                    last_err = exc
                    time.sleep(0.6)

        if cache_key:
            stale = self.cache.get(cache_key, allow_stale=True)
            if stale is not None:
                return stale
        raise RuntimeError(f"Solana RPC {method} failed: {last_err}")

    def get_slot(self) -> Tuple[int, dict]:
        res, meta = self._rpc_call("getSlot", [], cache_key="sol_rpc_slot", ttl_seconds=20)
        return int(res or 0), meta

    def get_mint_security(self, mint_address: str) -> Tuple[dict, dict]:
        addr = mint_address.strip()
        if not is_valid_solana_address(addr):
            raise ValueError(f"Invalid Solana mint address: {addr}")
        res, meta = self._rpc_call(
            "getAccountInfo",
            [addr, {"encoding": "base64"}],
            cache_key=f"sol_mint_{addr}",
            ttl_seconds=600,
        )
        val = (res or {}).get("value")
        if not val:
            raise ValueError(f"Mint account not found on Solana Mainnet: {addr}")
        owner = val.get("owner", "")
        b64_data = (val.get("data") or [""])[0]
        raw = base64.b64decode(b64_data)
        parsed = parse_spl_mint_bytes(raw, owner)
        parsed["mint_address"] = addr
        parsed["solscan_url"] = f"https://solscan.io/token/{addr}"
        return parsed, meta

    def get_wallet_swaps(self, wallet_address: str, max_sigs: int = 12) -> Tuple[List[dict], dict]:
        """Inspect recent mainnet transactions for a wallet and extract real token swaps."""
        addr = wallet_address.strip()
        if not is_valid_solana_address(addr):
            raise ValueError(f"Invalid Solana wallet address: {addr}")

        cache_key = f"sol_wallet_swaps_{addr}_{max_sigs}"
        hit = self.cache.get(cache_key, allow_stale=False)
        if hit is not None:
            return hit

        sigs, meta = self._rpc_call(
            "getSignaturesForAddress",
            [addr, {"limit": max_sigs}],
            cache_key=f"sol_sigs_{addr}_{max_sigs}",
            ttl_seconds=180,
        )
        swaps: List[dict] = []
        for entry in (sigs or []):
            if entry.get("err") is not None:
                continue
            sig = entry.get("signature")
            if not sig:
                continue
            time.sleep(0.25)
            try:
                tx, _ = self._rpc_call(
                    "getTransaction",
                    [sig, {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 1}],
                    cache_key=f"sol_tx_{sig}",
                    ttl_seconds=3600,
                )
            except Exception:
                continue
            if not tx or not tx.get("meta"):
                continue
            parsed_swap = _extract_swap_from_tx(tx, addr, sig)
            if parsed_swap:
                swaps.append(parsed_swap)
            if len(swaps) >= 8:
                break

        saved_meta = self.cache.set(
            cache_key,
            swaps,
            "Solana Mainnet RPC",
            f"{self.settings.solana_rpc_url}#getSignaturesForAddress+getTransaction",
            240,
        )
        return swaps, saved_meta


def _extract_swap_from_tx(tx: dict, wallet: str, signature: str) -> Optional[dict]:
    """Derive net SPL token + SOL balance changes for `wallet` to identify real DEX swaps."""
    meta = tx.get("meta") or {}
    if meta.get("err") is not None:
        return None

    # Compute SPL token deltas owned by wallet
    pre_map: Dict[str, float] = {}
    post_map: Dict[str, float] = {}

    for b in meta.get("preTokenBalances") or []:
        if b.get("owner") == wallet:
            mint = b.get("mint")
            uia = b.get("uiTokenAmount") or {}
            amt = float(uia.get("uiAmount") if uia.get("uiAmount") is not None else (uia.get("uiAmountString") or 0.0))
            pre_map[mint] = pre_map.get(mint, 0.0) + amt

    for b in meta.get("postTokenBalances") or []:
        if b.get("owner") == wallet:
            mint = b.get("mint")
            uia = b.get("uiTokenAmount") or {}
            amt = float(uia.get("uiAmount") if uia.get("uiAmount") is not None else (uia.get("uiAmountString") or 0.0))
            post_map[mint] = post_map.get(mint, 0.0) + amt

    deltas: Dict[str, float] = {}
    for mint in set(pre_map.keys()) | set(post_map.keys()):
        d = post_map.get(mint, 0.0) - pre_map.get(mint, 0.0)
        if abs(d) > 1e-9:
            deltas[mint] = d

    # Native SOL delta (excluding tx fee)
    acct_keys = ((tx.get("transaction") or {}).get("message") or {}).get("accountKeys") or []
    wallet_idx = None
    for i, ak in enumerate(acct_keys):
        pubkey = ak.get("pubkey") if isinstance(ak, dict) else ak
        if pubkey == wallet:
            wallet_idx = i
            break
    fee_sol = float(meta.get("fee") or 0) / 1e9
    if wallet_idx is not None:
        pre_bals = meta.get("preBalances") or []
        post_bals = meta.get("postBalances") or []
        if wallet_idx < len(pre_bals) and wallet_idx < len(post_bals):
            sol_delta = (post_bals[wallet_idx] - pre_bals[wallet_idx]) / 1e9 + fee_sol
            # Ignore tiny rent/priority-fee dust (< 0.005 SOL)
            if abs(sol_delta) >= 0.005:
                deltas[WRAPPED_SOL_MINT] = deltas.get(WRAPPED_SOL_MINT, 0.0) + sol_delta

    sold = [(m, -amt) for m, amt in deltas.items() if amt < 0]
    bought = [(m, amt) for m, amt in deltas.items() if amt > 0]
    if not sold or not bought:
        return None

    # Pick largest outgoing and largest incoming leg
    sold.sort(key=lambda x: x[1], reverse=True)
    bought.sort(key=lambda x: x[1], reverse=True)
    sell_mint, sell_amt = sold[0]
    buy_mint, buy_amt = bought[0]
    if sell_mint == buy_mint:
        return None

    block_time = int(tx.get("blockTime") or 0)
    return {
        "signature": signature,
        "solscan_url": f"https://solscan.io/tx/{signature}",
        "block_time": block_time,
        "block_time_utc": datetime.fromtimestamp(block_time, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if block_time
        else None,
        "fee_sol": round(fee_sol, 6),
        "sell_mint": sell_mint,
        "sell_amount": round(sell_amt, 6),
        "buy_mint": buy_mint,
        "buy_amount": round(buy_amt, 6),
    }
