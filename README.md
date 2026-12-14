# TailEdge — Solana Long-Tail LP, Slippage Backtest & Execution Risk Engine

[![Powered by CoinGecko API](https://img.shields.io/badge/Data-Powered%20by%20CoinGecko%20API-8dc63f?style=flat-square)](https://www.coingecko.com/en/api)
[![Solana Mainnet](https://img.shields.io/badge/Chain-Solana%20Mainnet-10b981?style=flat-square)](https://solana.com)
[![License: MIT](https://img.shields.io/badge/License-MIT-38bdf8?style=flat-square)](LICENSE)

> **Built for the Long Tail: CoinGecko API Hackathon on Solana — Trading & Financial Markets Track**  
> Built by **SANZ Dev** (`dljsanz`) · **1080p Demo Video**: [Watch / Download `tailedge_demo.mp4` (v1.0.0 Release)](https://github.com/dljsanz/tailedge/releases/download/v1.0.0/tailedge_demo.mp4)

**TailEdge** is a deterministic quantitative risk terminal for Solana liquidity providers and DEX traders. Headline APYs and zero-slippage backtests routinely hide severe impermanent loss, thin-pool market impact, and SPL token authority risks on Solana's long tail. TailEdge computes exact closed-form CLMM LP returns, runs survivorship-free AMM slippage backtests, audits real Solana wallet executions, and tracks cross-venue perpetual funding divergences—with every figure traceable to live **CoinGecko API** and **Solana Mainnet RPC** data.

---

## Core Modules

1. **LP Edge — Closed-Form CLMM Fee vs. Impermanent Loss Simulator**
   - Evaluates any Solana Raydium, Orca, Meteora, or PumpSwap pool over real hourly OHLCV history.
   - Computes exact Uniswap v3 / Raydium CLMM inventory valuation, time-in-range %, realized fee income, impermanent loss, net edge vs. HODL, break-even daily volume, and cross-DEX pool comparison for the same base token.
   - *Real live finding*: On `BROK / WBTC` (PumpSwap, $95k TVL), a ±15% range shows a **199.5% realized fee APR** ($132 fees), yet spends only **6.0% time in range** and underperforms HODL by **-$69,272.89** due to concentrated IL.

![TailEdge CLMM LP Edge](docs/screenshots/lp_1440x900.png)

2. **Slippage Lab — Survivorship-Free AMM Impact Backtester**
   - Runs strictly causal strategies (`EMA 6/18 Crossover`, `Bollinger Mean Reversion`, `12-Bar Breakout`) on real historical Solana pool OHLCV, including volatile and distressed long-tail pools.
   - Models constant-product AMM single-leg price impact (`2Q / (TVL_t + 2Q)`), DEX swap fees, and Solana priority fees side by side against a naive zero-friction backtest and Buy & Hold.

![TailEdge Slippage Lab](docs/screenshots/backtest_1440x900.png)

3. **Onchain Audit — Binary SPL Mint Security Gate & Wallet Execution Slippage Audit**
   - **Pool & Mint Gate**: Fetches raw 82+ byte SPL Token / Token-2022 Mint account data directly from Solana Mainnet RPC (`getAccountInfo`) to verify `Mint Authority`, `Freeze Authority`, and Token-2022 extensions, combined with CoinGecko liquidity depth, pool age, FDV/TVL exit ratio, and order-size slippage ladder ($500 to $50k).
   - **Wallet Execution Audit**: Connects read-only to Phantom or accepts any Base58 Solana address, parses real mainnet v1 transactions (`getSignaturesForAddress` + `getTransaction`), extracts SPL/SOL balance deltas, and benchmarks each swap leg against CoinGecko onchain USD spot prices.

![TailEdge Onchain Audit](docs/screenshots/audit_1440x1300.png)

4. **Funding Radar — Perpetual Funding & Spot-Perp Basis Divergence Monitor**
   - Aggregates live unexpired Solana ecosystem perpetual contracts across major exchanges from CoinGecko's Derivatives API to compute OI-weighted annualized funding, spot-perp basis (bps), and cross-venue funding arbitrage spreads.

![TailEdge Funding Radar](docs/screenshots/funding_1440x900.png)

---

## Quick Start (30 Seconds)

TailEdge runs locally with **zero required API keys** (automatically routing through CoinGecko / GeckoTerminal public endpoints with persistent SQLite TTL caching and polite rate limiting), and upgrades seamlessly when `COINGECKO_DEMO_API_KEY` or `COINGECKO_PRO_API_KEY` is provided.

```bash
git clone https://github.com/dljsanz/tailedge.git
cd tailedge
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

### Run Web Terminal

```bash
uvicorn src.api.server:app --host 127.0.0.1 --port 19110
```

Open **http://127.0.0.1:19110** in your browser.

### Run CLI Audit Commands

```bash
# CLMM LP Fee vs Impermanent Loss audit
python cli.py lp Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu44zE --capital 10000 --below 10 --above 10

# Slippage-aware strategy backtest
python cli.py backtest 2hAZAsB63kGThF2BvhoMxoSUGWk8mvkdWudVXGNLLKQ4 --strategy ema_cross --size 5000

# Solana RPC binary SPL Mint + CoinGecko pool risk gate
python cli.py audit-pool 2hAZAsB63kGThF2BvhoMxoSUGWk8mvkdWudVXGNLLKQ4

# Solana Mainnet wallet swap execution audit
python cli.py audit-wallet DJteBAzFYcRb4HzoybnJq3RveRYUeURtWRr2asuU9mjP

# Perpetual funding & basis divergence radar
python cli.py funding
```

### Run Deterministic Unit Tests

```bash
pytest -v
```

Tests verify CLMM zero-IL invariants, non-positive IL bounds across price regimes, single-asset boundary conversion, exact `Net Edge = Fees + IL` accounting identity, AMM price-impact monotonicity, zero-liquidity/crash NaN/Inf clamping, and binary SPL Token / Token-2022 Mint decoding.

---

## How CoinGecko API is Used

All market pricing, DEX pool discovery, historical OHLCV, cross-DEX pool comparison, and perpetual derivatives data are powered by **CoinGecko API** (`src/data/coingecko_client.py`):

| Feature | CoinGecko / GeckoTerminal Endpoint | Purpose |
| :--- | :--- | :--- |
| Live Presets & Search | `/networks/solana/trending_pools`, `/search/pools?network=solana` | Live Solana long-tail & distressed pool discovery |
| Pool Metadata & Depth | `/networks/solana/pools/{address}` | TVL (`reserve_in_usd`), 24h volume, FDV, pool age, buy/sell counts |
| Historical Candles | `/networks/solana/pools/{address}/ohlcv/{timeframe}` | Bar-by-bar CLMM range overlap, fee accrual & strategy backtesting |
| Cross-DEX LP Comparison | `/networks/solana/tokens/{mint}/pools` | Compares Raydium, Orca, Meteora & PumpSwap pools for the same token |
| Wallet Swap Pricing | `/simple/networks/solana/token_price/{addresses}` | Batch USD spot pricing for SPL mints extracted from mainnet swaps |
| Funding & Basis Radar | `/api/v3/derivatives?include_tickers=unexpired` | Venue-level perp prices, index prices, basis, funding rates & open interest |

- **Automatic Tier Routing**: Supports `COINGECKO_PRO_API_KEY` (`pro-api.coingecko.com/api/v3/onchain/...`), `COINGECKO_DEMO_API_KEY` (`api.coingecko.com/api/v3/onchain/...`), and zero-key public mode (`api.geckoterminal.com/api/v2/...` + `api.coingecko.com/api/v3/...`).
- **Rate-Limit Resilience & Provenance**: Every response passes through a thread-safe per-host pacer and SQLite WAL TTL cache (`src/data/cache.py`), displaying `LIVE` vs `CACHED (Xs)` and UTC timestamps under every panel.
- **Attribution**: Visible `Powered by CoinGecko API` badges link to `https://www.coingecko.com/en/api` in the top navigation bar, every panel footer, and CLI output.

---

## How Solana is Used

Solana integration runs natively against **Solana Mainnet RPC** (`src/data/solana_rpc.py`) and browser wallets:

1. **Deterministic Binary SPL Mint Parsing (`getAccountInfo`)**: Decodes raw base64 SPL Token (`TokenkegQfe...`) and SPL Token-2022 (`TokenzQdB...`) Mint accounts byte-by-byte to inspect `mintAuthorityOption`, `mintAuthority` (Base58), `freezeAuthorityOption`, `freezeAuthority`, `supply`, `decimals`, and Token-2022 TLV extension length (`> 82 bytes`).
2. **Mainnet Transaction Swap Extraction (`getSignaturesForAddress` + `getTransaction` v1)**: Parses `preTokenBalances`, `postTokenBalances`, and native SOL lamport deltas (net of tx fees) for real Solana wallets, outputting Solscan-verifiable swap legs and adverse slippage cost.
3. **Read-Only Phantom Wallet Connect**: One-click `window.phantom.solana.connect()` populates the user's Solana public key into the Wallet Execution Audit without requesting transaction signatures.
4. **Live Mainnet Heartbeat (`getSlot`)**: Displays live Solana Mainnet slot height in the terminal header.

---

## Quantitative Methodology

- **CLMM Inventory Curve**: For active range $[P_a, P_b]$ and entry price $P_0$, liquidity $L = V_0 / (x_1(P_0) P_0 + y_1(P_0))$ where $x_1(P) = 1/\sqrt{P} - 1/\sqrt{P_b}$ and $y_1(P) = \sqrt{P} - \sqrt{P_a}$ clamped to $[P_a, P_b]$. Impermanent loss is $\text{IL}(P_t) = V_{\text{LP}}(P_t) - V_{\text{HODL}}(P_t) \le 0$.
- **AMM Price Impact**: Single-leg slippage for order size $Q$ against pool TVL $R$ (depth $R/2$ per side) is modeled via constant-product impact $2Q / (R + 2Q)$, scaled with bar price ratio to approximate liquidity contraction during drawdowns.

---

## Environment Configuration (`.env.example`)

```dotenv
COINGECKO_DEMO_API_KEY=
COINGECKO_PRO_API_KEY=
SOLANA_RPC_URL=https://api.mainnet-beta.solana.com
HOST=127.0.0.1
PORT=19110
```

> Never commit real API keys. `.env` is excluded in `.gitignore`.

---

## License

MIT License — see [LICENSE](LICENSE). Data **Powered by CoinGecko API** (https://www.coingecko.com/en/api).
