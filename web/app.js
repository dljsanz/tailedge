/* TailEdge Interactive Terminal Controller */
(() => {
  const state = {
    activeTab: "lp",
    activePool: "Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu44zE",
    sampleWallet: "DJteBAzFYcRb4HzoybnJq3RveRYUeURtWRr2asuU9mjP",
    connectedWallet: null,
    presets: null,
    lastData: {},
  };

  const $ = (id) => document.getElementById(id);

  const fmtUSD = (v, dec = 2) => {
    if (v === null || v === undefined || !Number.isFinite(Number(v))) return "—";
    const n = Number(v);
    const sign = n < 0 ? "-" : "";
    const abs = Math.abs(n);
    if (abs >= 1e9) return `${sign}$${(abs / 1e9).toFixed(2)}B`;
    if (abs >= 1e6) return `${sign}$${(abs / 1e6).toFixed(2)}M`;
    return `${sign}$${abs.toLocaleString("en-US", { minimumFractionDigits: dec, maximumFractionDigits: dec })}`;
  };

  const fmtSignedUSD = (v) => {
    if (v === null || v === undefined || !Number.isFinite(Number(v))) return "—";
    const n = Number(v);
    return (n >= 0 ? "+" : "") + fmtUSD(n);
  };

  const fmtPct = (v, signed = true) => {
    if (v === null || v === undefined || !Number.isFinite(Number(v))) return "—";
    const n = Number(v);
    const prefix = signed && n > 0 ? "+" : "";
    return `${prefix}${n.toFixed(2)}%`;
  };

  const fmtPx = (v) => {
    const n = Number(v);
    if (!Number.isFinite(n) || n <= 0) return "—";
    if (n >= 1) return "$" + n.toFixed(4);
    if (n >= 0.001) return "$" + n.toFixed(6);
    return "$" + n.toExponential(3);
  };

  const esc = (s) =>
    String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  async function apiGet(path) {
    const res = await fetch(path);
    const body = await res.json();
    if (!res.ok) throw new Error(body.detail || `HTTP ${res.status}`);
    return body;
  }

  function renderProvenance(targetEl, provenanceList) {
    const items = (provenanceList || []).filter(Boolean);
    const summary = items
      .map((m) => {
        const badge = m.cached ? `CACHED (${m.age_seconds ?? 0}s)` : "LIVE";
        return `${m.source} [${badge} · ${m.fetched_at_utc || ""}]`;
      })
      .join("  |  ");
    targetEl.innerHTML = `
      <div>${esc(summary || "Live data")}</div>
      <div>
        <a href="https://www.coingecko.com/en/api" target="_blank" rel="noopener">
          Powered by CoinGecko API ↗
        </a>
      </div>
    `;
  }

  function setPoolEverywhere(poolAddress) {
    state.activePool = poolAddress;
    $("lp-pool").value = poolAddress;
    $("bt-pool").value = poolAddress;
    $("audit-pool-input").value = poolAddress;
    document.querySelectorAll(".preset-chip").forEach((el) => {
      el.classList.toggle("selected", el.dataset.pool === poolAddress);
    });
  }

  function switchTab(tab) {
    state.activeTab = tab;
    document.querySelectorAll(".nav-tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
    document.querySelectorAll(".view-panel").forEach((p) => p.classList.toggle("active", p.id === `view-${tab}`));

    if (tab === "lp" && !state.lastData.lp) runLpSimulation();
    if (tab === "backtest" && !state.lastData.backtest) runBacktest();
    if (tab === "audit" && !state.lastData.poolAudit) {
      runPoolAudit();
      runWalletAudit();
    }
    if (tab === "funding" && !state.lastData.funding) runFundingRadar();
  }

  async function initHealthAndPresets() {
    const initialTab = new URLSearchParams(window.location.search).get("tab");
    if (initialTab && ["lp", "backtest", "audit", "funding"].includes(initialTab)) {
      state.activeTab = initialTab;
      document.querySelectorAll(".nav-tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === initialTab));
      document.querySelectorAll(".view-panel").forEach((p) => p.classList.toggle("active", p.id === `view-${initialTab}`));
    }

    try {
      const h = await apiGet("/api/health");
      const slotStr = h.solana_slot ? `SOL #${(Number(h.solana_slot) / 1e6).toFixed(1)}M` : "SOL RPC";
      $("health-pill").innerHTML = `<span class="dot ${h.solana_rpc_ok ? "" : "warn"}"></span>${esc(slotStr)} · CG ${esc(h.api_tier.toUpperCase())}`;
    } catch {
      $("health-pill").innerHTML = `<span class="dot err"></span>API OFFLINE`;
    }

    try {
      const p = await apiGet("/api/presets");
      state.presets = p;
      state.sampleWallet = p.sample_wallet || state.sampleWallet;
      $("audit-wallet-input").value = state.sampleWallet;

      const strip = $("preset-strip");
      const chips = [];
      for (const b of p.benchmarks || []) {
        chips.push(
          `<button class="preset-chip" data-pool="${esc(b.pool_address)}">
            <span>${esc(b.label)}</span>
          </button>`
        );
      }
      for (const t of (p.trending_long_tail || []).slice(0, 4)) {
        const cls = t.price_change_24h_pct >= 0 ? "tag-pos" : "tag-neg";
        chips.push(
          `<button class="preset-chip" data-pool="${esc(t.pool_address)}">
            <span>${esc(t.name)}</span>
            <span class="tag-dex">${esc(t.dex)}</span>
            <span class="${cls}">${fmtPct(t.price_change_24h_pct)}</span>
          </button>`
        );
      }
      for (const d of (p.distressed_long_tail || []).slice(0, 2)) {
        if ((p.trending_long_tail || []).slice(0, 4).some((x) => x.pool_address === d.pool_address)) continue;
        chips.push(
          `<button class="preset-chip" data-pool="${esc(d.pool_address)}">
            <span>⚠ ${esc(d.name)}</span>
            <span class="tag-neg">${fmtPct(d.price_change_24h_pct)}</span>
          </button>`
        );
      }

      strip.innerHTML = `<span class="strip-label">Live Solana Pools</span>` + chips.join("");
      strip.querySelectorAll(".preset-chip").forEach((btn) => {
        btn.addEventListener("click", () => {
          setPoolEverywhere(btn.dataset.pool);
          if (state.activeTab === "lp") runLpSimulation();
          else if (state.activeTab === "backtest") runBacktest();
          else if (state.activeTab === "audit") runPoolAudit();
          else {
            switchTab("lp");
            runLpSimulation();
          }
        });
      });

      // Default to first volatile long-tail pool to immediately demonstrate real LP edge vs IL!
      const defaultPool =
        (p.trending_long_tail && p.trending_long_tail[0] && p.trending_long_tail[0].pool_address) ||
        state.activePool;
      setPoolEverywhere(defaultPool);

      const urlTab = new URLSearchParams(window.location.search).get("tab");
      if (urlTab && ["lp", "backtest", "audit", "funding"].includes(urlTab)) {
        switchTab(urlTab);
      } else {
        await runLpSimulation();
      }
    } catch (err) {
      $("preset-strip").innerHTML = `<span class="strip-label warn-txt">Preset load error: ${esc(err.message)}</span>`;
      setPoolEverywhere(state.activePool);
      const urlTab = new URLSearchParams(window.location.search).get("tab");
      if (urlTab && ["lp", "backtest", "audit", "funding"].includes(urlTab)) {
        switchTab(urlTab);
      } else {
        await runLpSimulation();
      }
    }
  }

  // -------------------- TAB 1: CLMM LP PLANNER --------------------
  async function runLpSimulation() {
    const pool = $("lp-pool").value.trim();
    const capital = $("lp-capital").value;
    const below = $("lp-below").value;
    const above = $("lp-above").value;
    const limit = $("lp-limit").value;
    if (!pool) return;

    const out = $("lp-output");
    out.innerHTML = `<div class="loading">Fetching live Solana OHLCV & computing closed-form CLMM LP curve...</div>`;
    try {
      const qs = new URLSearchParams({
        pool_address: pool,
        capital_usd: capital,
        range_below: below,
        range_above: above,
        timeframe: "hour",
        limit,
      });
      const d = await apiGet(`/api/lp-plan?${qs}`);
      state.lastData.lp = d;
      const s = d.summary;
      const isGood = s.net_edge_vs_hodl_usd >= 0;

      const warnHtml = (d.warnings || [])
        .map((w) => `<div class="alert-item">${esc(w)}</div>`)
        .join("");

      const crossRows = (d.cross_dex_comparison || [])
        .map(
          (r) => `<tr class="clickable" data-switch-pool="${esc(r.pool_address)}">
            <td>${esc(r.name)}</td>
            <td>${esc(r.dex)}</td>
            <td class="num">${r.fee_tier_pct.toFixed(2)}%</td>
            <td class="num">${fmtUSD(r.reserve_usd, 0)}</td>
            <td class="num">${fmtUSD(r.volume_24h_usd, 0)}</td>
            <td class="num">${r.vol_to_tvl_ratio.toFixed(1)}x</td>
            <td class="num cg-txt">${r.est_full_range_apr_pct.toFixed(1)}%</td>
            <td class="num ${r.exit_5k_impact_bps > 200 ? "neg" : ""}">${r.exit_5k_impact_bps.toFixed(1)} bps</td>
          </tr>`
        )
        .join("");

      out.innerHTML = `
        <div class="verdict-bar ${isGood ? "good" : "bad"}">
          <div>
            <strong>${esc(d.pool.name)}</strong> (${esc(d.pool.dex)} · Fee ${d.pool.fee_tier_pct}% · TVL ${fmtUSD(d.pool.reserve_usd, 0)})
            &nbsp;→&nbsp; <strong>${esc(s.verdict)}</strong>
          </div>
          <div>
            Range [${fmtPx(d.params.p_min)} – ${fmtPx(d.params.p_max)}] · ${d.params.span_days}d (${d.params.bars_count} hourly bars)
          </div>
        </div>
        ${warnHtml ? `<div class="alert-list">${warnHtml}</div>` : ""}
        <div class="kpi-grid">
          <div class="kpi-card">
            <div class="kpi-label">Net Edge vs HODL (Fees + IL)</div>
            <div class="kpi-value ${isGood ? "pos" : "neg"}">${fmtSignedUSD(s.net_edge_vs_hodl_usd)}</div>
            <div class="kpi-sub">${fmtPct(s.net_edge_vs_hodl_pct)} of initial capital</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">Accrued Fee Income</div>
            <div class="kpi-value cg-txt">${fmtUSD(s.fee_income_usd)}</div>
            <div class="kpi-sub">Realized Fee APR: ${s.realized_fee_apr_pct.toFixed(1)}%</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">Impermanent Loss (CLMM)</div>
            <div class="kpi-value neg">${fmtSignedUSD(s.il_usd)}</div>
            <div class="kpi-sub">${fmtPct(s.il_pct)} vs initial token HODL</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">Time In Range</div>
            <div class="kpi-value ${s.time_in_range_pct >= 50 ? "pos" : "warn-txt"}">${s.time_in_range_pct.toFixed(1)}%</div>
            <div class="kpi-sub">Conc. mult: ${d.params.concentration_multiplier}x (share ${d.params.estimated_pool_share_pct}%)</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">LP Net Value vs HODL</div>
            <div class="kpi-value">${fmtUSD(s.lp_net_value_usd)}</div>
            <div class="kpi-sub">HODL Benchmark: ${fmtUSD(s.hodl_value_usd)} (${fmtPct(s.hodl_pnl_pct)})</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">Break-Even Daily Vol</div>
            <div class="kpi-value">${fmtUSD(s.breakeven_daily_volume_usd, 0)}</div>
            <div class="kpi-sub">24h Actual Vol: ${fmtUSD(d.pool.volume_24h_usd, 0)}</div>
          </div>
        </div>

        <div class="grid-2">
          <div class="panel">
            <div class="panel-head">
              <span class="panel-title">LP Net Value vs. HODL Benchmark (USD)</span>
              <div class="legend">
                <span class="legend-item"><span class="swatch" style="background:#8dc63f"></span>LP Net (with Fees)</span>
                <span class="legend-item"><span class="swatch" style="background:#9aa7b8"></span>HODL Benchmark</span>
                <span class="legend-item"><span class="swatch" style="background:#f43f5e"></span>LP Ex-Fees</span>
              </div>
            </div>
            <div class="panel-body">
              <div class="chart-wrap" id="chart-lp-val"></div>
            </div>
          </div>

          <div class="panel">
            <div class="panel-head">
              <span class="panel-title">Spot Price vs. Active CLMM Range</span>
              <span class="panel-meta">Entry ${fmtPx(d.params.p_entry)} → Exit ${fmtPx(d.params.p_exit)} (${fmtPct(s.price_change_window_pct)})</span>
            </div>
            <div class="panel-body">
              <div class="chart-wrap" id="chart-lp-px"></div>
            </div>
          </div>
        </div>

        <div class="panel">
          <div class="panel-head">
            <span class="panel-title">Cross-DEX Pool Comparison for ${esc(d.pool.base_token?.symbol || "Token")} (Click row to load)</span>
            <span class="panel-meta">Sorted by depth-filtered full-range yield</span>
          </div>
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Pool</th><th>DEX</th><th class="num">Fee</th><th class="num">TVL</th>
                  <th class="num">24h Vol</th><th class="num">Vol/TVL</th>
                  <th class="num">Est. 1x Fee APR</th><th class="num">$5k Exit Impact</th>
                </tr>
              </thead>
              <tbody>
                ${crossRows || `<tr><td colspan="8" style="color:var(--text-muted)">No additional Solana pools indexed for this token.</td></tr>`}
              </tbody>
            </table>
          </div>
        </div>

        <div class="panel">
          <div class="panel-head"><span class="panel-title">Transparent Model Assumptions</span></div>
          <div class="panel-body">
            <ul class="assumptions">${(d.assumptions || []).map((a) => `<li>${esc(a)}</li>`).join("")}</ul>
          </div>
        </div>
      `;

      window.TailCharts.renderMultiLine($("chart-lp-val"), {
        data: d.series,
        lines: [
          { key: "hodl_usd", color: "#9aa7b8", width: 1.7, dashed: true },
          { key: "lp_ex_fees_usd", color: "#f43f5e", width: 1.5 },
          { key: "lp_net_usd", color: "#8dc63f", width: 2.3 },
        ],
      });

      window.TailCharts.renderMultiLine($("chart-lp-px"), {
        data: d.series,
        band: { min: d.params.p_min, max: d.params.p_max },
        lines: [{ key: "price_usd", color: "#38bdf8", width: 2.0 }],
      });

      out.querySelectorAll("tr[data-switch-pool]").forEach((row) => {
        row.addEventListener("click", () => {
          setPoolEverywhere(row.dataset.switchPool);
          runLpSimulation();
        });
      });

      renderProvenance($("lp-provenance"), d.provenance);
    } catch (err) {
      out.innerHTML = `<div class="alert-item high">Error: ${esc(err.message)}</div>`;
    }
  }

  // -------------------- TAB 2: SLIPPAGE-AWARE BACKTESTER --------------------
  async function runBacktest() {
    const pool = $("bt-pool").value.trim();
    const strategy = $("bt-strategy").value;
    const orderSize = $("bt-size").value;
    const priorityFee = $("bt-priority").value;
    const limit = $("bt-limit").value;
    if (!pool) return;

    const out = $("bt-output");
    out.innerHTML = `<div class="loading">Running causal strategy backtest with constant-product AMM price impact...</div>`;
    try {
      const qs = new URLSearchParams({
        pool_address: pool,
        strategy,
        order_size_usd: orderSize,
        priority_fee_usd: priorityFee,
        timeframe: "hour",
        limit,
      });
      const d = await apiGet(`/api/backtest?${qs}`);
      state.lastData.backtest = d;
      const s = d.summary;
      const warnHtml = (d.warnings || [])
        .map((w) => `<div class="alert-item high">${esc(w)}</div>`)
        .join("");

      const tradeRows = (d.trades || [])
        .slice(-15)
        .reverse()
        .map(
          (t) => `<tr>
            <td>${window.TailCharts.fmtTime(t.ts)} UTC</td>
            <td><span class="pill ${t.side === "BUY" ? "pill-pass" : "pill-risk"}">${t.side}</span></td>
            <td class="num">${fmtPx(t.market_price_usd)}</td>
            <td class="num">${fmtPx(t.exec_price_usd)}</td>
            <td class="num ${t.impact_bps >= 100 ? "neg" : "warn-txt"}">${t.impact_bps.toFixed(1)} bps</td>
            <td class="num neg">${fmtUSD(t.slippage_usd)}</td>
            <td class="num">${fmtUSD(t.fee_usd)}</td>
          </tr>`
        )
        .join("");

      out.innerHTML = `
        <div class="verdict-bar ${s.real_return_pct >= 0 ? "good" : "bad"}">
          <div>
            <strong>${esc(d.pool.name)}</strong> (${esc(d.pool.dex)} · TVL ${fmtUSD(d.pool.reserve_usd, 0)})
            &nbsp;·&nbsp; Strategy: <strong>${esc(strategy)}</strong>
          </div>
          <div>
            Current Single-Leg Impact for ${fmtUSD(d.params.order_size_usd, 0)}: <strong>${d.params.single_leg_impact_bps_now.toFixed(1)} bps</strong>
          </div>
        </div>
        ${warnHtml ? `<div class="alert-list">${warnHtml}</div>` : ""}

        <div class="kpi-grid">
          <div class="kpi-card">
            <div class="kpi-label">Naive Return (Zero Slippage)</div>
            <div class="kpi-value warn-txt">${fmtPct(s.naive_return_pct)}</div>
            <div class="kpi-sub">Final: ${fmtUSD(s.naive_final_usd)}</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">Reality Return (After AMM Impact)</div>
            <div class="kpi-value ${s.real_return_pct >= 0 ? "pos" : "neg"}">${fmtPct(s.real_return_pct)}</div>
            <div class="kpi-sub">Final: ${fmtUSD(s.real_final_usd)}</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">Friction Drag (Slippage + Fees)</div>
            <div class="kpi-value neg">-${s.friction_drag_pct.toFixed(2)}%</div>
            <div class="kpi-sub">Total Friction: ${fmtUSD(s.total_friction_usd)}</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">Buy & Hold Benchmark</div>
            <div class="kpi-value">${fmtPct(s.hodl_return_pct)}</div>
            <div class="kpi-sub">Final: ${fmtUSD(s.hodl_final_usd)}</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">Max Drawdown (Real / Pool)</div>
            <div class="kpi-value neg">${s.real_max_drawdown_pct.toFixed(1)}%</div>
            <div class="kpi-sub">Underlying Pool DD: ${s.pool_max_drawdown_pct.toFixed(1)}%</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">Executions / Win Rate</div>
            <div class="kpi-value">${s.trades_executed} legs</div>
            <div class="kpi-sub">${s.round_trips} round trips · ${s.win_rate_pct.toFixed(1)}% win</div>
          </div>
        </div>

        <div class="panel">
          <div class="panel-head">
            <span class="panel-title">Equity Curve: Naive Paper Backtest vs. Slippage-Adjusted Reality</span>
            <div class="legend">
              <span class="legend-item"><span class="swatch" style="background:#f59e0b"></span>Naive (Zero Friction)</span>
              <span class="legend-item"><span class="swatch" style="background:#10b981"></span>Reality (AMM Impact + Fees)</span>
              <span class="legend-item"><span class="swatch" style="background:#9aa7b8"></span>Buy & Hold</span>
            </div>
          </div>
          <div class="panel-body">
            <div class="chart-wrap" id="chart-bt-eq"></div>
          </div>
        </div>

        <div class="grid-2">
          <div class="panel">
            <div class="panel-head">
              <span class="panel-title">Simulated Fill Ledger (Last 15 Legs)</span>
              <span class="panel-meta">Slippage ${fmtUSD(s.total_slippage_usd)} + DEX Fees ${fmtUSD(s.total_dex_fees_usd)}</span>
            </div>
            <div class="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Time</th><th>Side</th><th class="num">Spot</th><th class="num">Exec Fill</th>
                    <th class="num">Impact</th><th class="num">Slippage $</th><th class="num">Fees $</th>
                  </tr>
                </thead>
                <tbody>
                  ${tradeRows || `<tr><td colspan="7" style="color:var(--text-muted)">No strategy signals fired in this window. Try a longer bar limit or another strategy.</td></tr>`}
                </tbody>
              </table>
            </div>
          </div>

          <div class="panel">
            <div class="panel-head"><span class="panel-title">Backtest Friction Assumptions</span></div>
            <div class="panel-body">
              <ul class="assumptions">${(d.assumptions || []).map((a) => `<li>${esc(a)}</li>`).join("")}</ul>
            </div>
          </div>
        </div>
      `;

      window.TailCharts.renderMultiLine($("chart-bt-eq"), {
        data: d.series,
        lines: [
          { key: "hodl_equity_usd", color: "#9aa7b8", width: 1.5, dashed: true },
          { key: "naive_equity_usd", color: "#f59e0b", width: 1.8, dashed: true },
          { key: "real_equity_usd", color: "#10b981", width: 2.3 },
        ],
      });

      renderProvenance($("bt-provenance"), d.provenance);
    } catch (err) {
      out.innerHTML = `<div class="alert-item high">Error: ${esc(err.message)}</div>`;
    }
  }

  // -------------------- TAB 3: SOLANA ONCHAIN RISK GATE & WALLET AUDIT --------------------
  async function runPoolAudit() {
    const pool = $("audit-pool-input").value.trim();
    if (!pool) return;
    const out = $("audit-pool-output");
    out.innerHTML = `<div class="loading">Inspecting Solana Mainnet RPC binary SPL Mint account & CoinGecko pool depth...</div>`;
    try {
      const d = await apiGet(`/api/audit/pool?pool_address=${encodeURIComponent(pool)}`);
      state.lastData.poolAudit = d;
      const tierCls = d.risk_tier === "LOW_RISK" ? "good" : d.risk_tier === "MODERATE_RISK" ? "warn" : "bad";
      const pillOf = (st) =>
        st === "PASS" ? "pill-pass" : st === "HIGH_RISK" ? "pill-risk" : st === "WARN" ? "pill-warn" : "pill-info";

      const checkRows = (d.checks || [])
        .map(
          (c) => `<tr>
            <td><strong>${esc(c.name)}</strong></td>
            <td><span class="pill ${pillOf(c.status)}">${esc(c.status)}</span></td>
            <td style="white-space:normal">${esc(c.detail)}</td>
            <td class="num ${c.penalty < 0 ? "neg" : "pos"}">${c.penalty === 0 ? "0" : c.penalty}</td>
            <td style="color:var(--text-muted)">${esc(c.source)}</td>
          </tr>`
        )
        .join("");

      const ladderRows = (d.impact_ladder || [])
        .map(
          (r) => `<tr>
            <td class="num">${fmtUSD(r.order_usd, 0)}</td>
            <td class="num ${r.price_impact_bps > 150 ? "neg" : ""}">${r.price_impact_bps.toFixed(1)} bps</td>
            <td class="num">${r.dex_fee_bps.toFixed(1)} bps</td>
            <td class="num warn-txt">${r.total_cost_bps.toFixed(1)} bps</td>
            <td class="num neg">${fmtUSD(r.est_loss_usd)}</td>
          </tr>`
        )
        .join("");

      const mintUrl = d.mint_security?.solscan_url
        ? `<a href="${esc(d.mint_security.solscan_url)}" target="_blank" rel="noopener">Verify Mint on Solscan ↗</a>`
        : "";

      out.innerHTML = `
        <div class="verdict-bar ${tierCls}">
          <div>
            <strong>${esc(d.pool.name)}</strong> (${esc(d.pool.dex)})
            &nbsp;·&nbsp; Safety Score: <strong>${d.safety_score}/100 (${esc(d.risk_tier)})</strong>
          </div>
          <div>${mintUrl}</div>
        </div>

        <div class="grid-2">
          <div class="panel">
            <div class="panel-head">
              <span class="panel-title">Deterministic Solana RPC + CoinGecko Risk Checks</span>
              <span class="panel-meta">Every deduction traceable to raw bytes or pool metrics</span>
            </div>
            <div class="table-wrap">
              <table>
                <thead><tr><th>Check</th><th>Status</th><th>Evidence</th><th class="num">Score</th><th>Source</th></tr></thead>
                <tbody>${checkRows}</tbody>
              </table>
            </div>
          </div>

          <div class="panel">
            <div class="panel-head">
              <span class="panel-title">Order-Size Execution Slippage Ladder</span>
              <span class="panel-meta">TVL ${fmtUSD(d.pool.reserve_usd, 0)}</span>
            </div>
            <div class="table-wrap">
              <table>
                <thead>
                  <tr><th class="num">Order Size</th><th class="num">AMM Impact</th><th class="num">DEX Fee</th><th class="num">Total Cost</th><th class="num">Est. Loss</th></tr>
                </thead>
                <tbody>${ladderRows}</tbody>
              </table>
            </div>
          </div>
        </div>
      `;
      renderProvenance($("audit-provenance"), d.provenance);
    } catch (err) {
      out.innerHTML = `<div class="alert-item high">Pool audit error: ${esc(err.message)}</div>`;
    }
  }

  async function runWalletAudit() {
    const wallet = $("audit-wallet-input").value.trim();
    if (!wallet) return;
    const out = $("audit-wallet-output");
    out.innerHTML = `<div class="loading">Querying Solana Mainnet RPC transaction ledger & benchmarking against CoinGecko prices...</div>`;
    try {
      const d = await apiGet(`/api/audit/wallet?wallet_address=${encodeURIComponent(wallet)}&max_sigs=10`);
      state.lastData.walletAudit = d;
      const s = d.summary;

      const swapRows = (d.swaps || [])
        .map((sw) => {
          const gapCls = sw.execution_gap_usd === null ? "" : sw.execution_gap_usd >= 0 ? "pos" : "neg";
          const stPill = sw.status === "AUDITED" ? "pill-pass" : sw.status === "PRICE_DRIFT_HIGH" ? "pill-warn" : "pill-info";
          return `<tr>
            <td>${esc((sw.block_time_utc || "—").replace("T", " ").replace("Z", ""))}</td>
            <td>${sw.sell_amount.toLocaleString(undefined, { maximumFractionDigits: 4 })} <strong>${esc(sw.sell_symbol)}</strong> (${fmtUSD(sw.sell_value_usd)})</td>
            <td>${sw.buy_amount.toLocaleString(undefined, { maximumFractionDigits: 4 })} <strong>${esc(sw.buy_symbol)}</strong> (${fmtUSD(sw.buy_value_usd)})</td>
            <td class="num ${gapCls}">${sw.execution_gap_usd !== null ? fmtSignedUSD(sw.execution_gap_usd) : "—"}</td>
            <td class="num ${sw.slippage_bps > 0 ? "neg" : "pos"}">${sw.slippage_bps !== null ? `${sw.slippage_bps > 0 ? "+" : ""}${sw.slippage_bps.toFixed(1)} bps` : "—"}</td>
            <td><span class="pill ${stPill}">${esc(sw.status)}</span></td>
            <td><a href="${esc(sw.solscan_url)}" target="_blank" rel="noopener">${esc(sw.signature.slice(0, 8))}… ↗</a></td>
          </tr>`;
        })
        .join("");

      out.innerHTML = `
        <div class="kpi-grid">
          <div class="kpi-card">
            <div class="kpi-label">Mainnet Swaps Extracted</div>
            <div class="kpi-value">${s.swaps_found}</div>
            <div class="kpi-sub">${s.swaps_priced} benchmarked with CoinGecko USD</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">Audited Swap Volume</div>
            <div class="kpi-value">${fmtUSD(s.total_volume_usd)}</div>
            <div class="kpi-sub"><a href="${esc(d.solscan_url)}" target="_blank" rel="noopener">View Wallet on Solscan ↗</a></div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">Adverse Slippage Cost Paid</div>
            <div class="kpi-value neg">${fmtUSD(s.est_hidden_slippage_usd)}</div>
            <div class="kpi-sub">Cumulative negative fill gap vs CoinGecko spot</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">Solana Network Fees</div>
            <div class="kpi-value">${s.total_solana_fees_sol.toFixed(5)} SOL</div>
            <div class="kpi-sub">≈ ${fmtUSD(s.total_solana_fees_usd, 4)}</div>
          </div>
        </div>

        <div class="panel">
          <div class="panel-head">
            <span class="panel-title">Recent Solana Mainnet Swap Executions</span>
            <span class="panel-meta">${esc(d.methodology)}</span>
          </div>
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>UTC Time</th><th>Sold Leg</th><th>Bought Leg</th>
                  <th class="num">Gap vs Spot</th><th class="num">Cost (bps)</th><th>Status</th><th>Tx</th>
                </tr>
              </thead>
              <tbody>
                ${swapRows || `<tr><td colspan="7" style="color:var(--text-muted)">No recent SPL token swaps found in the latest 10 mainnet signatures for this wallet.</td></tr>`}
              </tbody>
            </table>
          </div>
        </div>
      `;
      renderProvenance($("audit-provenance"), d.provenance);
    } catch (err) {
      out.innerHTML = `<div class="alert-item high">Wallet audit error: ${esc(err.message)}</div>`;
    }
  }

  // -------------------- TAB 4: PERP FUNDING & BASIS RADAR --------------------
  async function runFundingRadar() {
    const out = $("funding-output");
    out.innerHTML = `<div class="loading">Pulling live Solana ecosystem perpetual funding & spot-perp basis from CoinGecko Derivatives API...</div>`;
    try {
      const d = await apiGet("/api/funding");
      state.lastData.funding = d;

      const alertHtml = (d.alerts || [])
        .map((a) => `<div class="alert-item ${a.severity === "HIGH" ? "high" : ""}"><strong>[${esc(a.type)}]</strong> ${esc(a.message)}</div>`)
        .join("");

      const assetRows = (d.assets || [])
        .map(
          (a) => `<tr>
            <td><strong>${esc(a.asset)}</strong></td>
            <td class="num">${a.venues_count}</td>
            <td class="num">${fmtUSD(a.total_open_interest_usd, 0)}</td>
            <td class="num">${fmtUSD(a.total_volume_24h_usd, 0)}</td>
            <td class="num ${a.oi_weighted_funding_ann_pct >= 0 ? "pos" : "neg"}">${fmtPct(a.oi_weighted_funding_ann_pct)}</td>
            <td class="num ${Math.abs(a.oi_weighted_basis_bps) >= 10 ? "warn-txt" : ""}">${a.oi_weighted_basis_bps > 0 ? "+" : ""}${a.oi_weighted_basis_bps.toFixed(1)} bps</td>
            <td class="num cg-txt">${a.cross_venue_funding_spread_ann_pct.toFixed(2)}%</td>
            <td>${esc(a.highest_funding_venue)}</td>
            <td>${esc(a.lowest_funding_venue)}</td>
          </tr>`
        )
        .join("");

      const contractRows = (d.contracts || [])
        .map(
          (c) => `<tr>
            <td><strong>${esc(c.asset)}</strong></td>
            <td>${esc(c.market)}</td>
            <td>${esc(c.symbol)}</td>
            <td class="num">${fmtPx(c.perp_price_usd)}</td>
            <td class="num">${fmtPx(c.index_price_usd)}</td>
            <td class="num ${c.basis_bps >= 0 ? "pos" : "neg"}">${c.basis_bps > 0 ? "+" : ""}${c.basis_bps.toFixed(1)} bps</td>
            <td class="num ${c.annualized_funding_pct >= 0 ? "pos" : "neg"}">${fmtPct(c.annualized_funding_pct)}</td>
            <td class="num">${fmtUSD(c.open_interest_usd, 0)}</td>
          </tr>`
        )
        .join("");

      out.innerHTML = `
        ${alertHtml ? `<div class="alert-list">${alertHtml}</div>` : ""}
        <div class="panel">
          <div class="panel-head">
            <span class="panel-title">Solana Ecosystem Perpetual Funding & Basis Summary (OI-Weighted)</span>
            <span class="panel-meta">Annualized funding assumes standard 8h intervals (3×/day)</span>
          </div>
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Asset</th><th class="num">Venues</th><th class="num">Total OI</th><th class="num">24h Vol</th>
                  <th class="num">OI-W Funding (Ann)</th><th class="num">OI-W Basis</th><th class="num">Arb Spread</th>
                  <th>Highest Venue</th><th>Lowest Venue</th>
                </tr>
              </thead>
              <tbody>${assetRows}</tbody>
            </table>
          </div>
        </div>

        <div class="panel">
          <div class="panel-head">
            <span class="panel-title">Live Venue-Level Perpetual Tickers</span>
            <span class="panel-meta">${(d.contracts || []).length} unexpired Solana perp contracts</span>
          </div>
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Asset</th><th>Exchange</th><th>Contract</th><th class="num">Perp Price</th>
                  <th class="num">Index Price</th><th class="num">Basis</th><th class="num">Funding (Ann)</th><th class="num">Open Interest</th>
                </tr>
              </thead>
              <tbody>${contractRows}</tbody>
            </table>
          </div>
        </div>
      `;
      renderProvenance($("funding-provenance"), d.provenance);
    } catch (err) {
      out.innerHTML = `<div class="alert-item high">Funding radar error: ${esc(err.message)}</div>`;
    }
  }

  // -------------------- PHANTOM READ-ONLY WALLET CONNECT --------------------
  async function connectPhantom() {
    const provider = window.phantom?.solana || window.solana;
    if (!provider || !provider.isPhantom) {
      alert("Phantom browser extension not detected. You can paste any Solana wallet address directly in the Onchain Audit tab or use the live sample trader wallet.");
      switchTab("audit");
      return;
    }
    try {
      const resp = await provider.connect();
      const pubkey = resp.publicKey.toString();
      state.connectedWallet = pubkey;
      $("phantom-btn").textContent = `Phantom: ${pubkey.slice(0, 4)}…${pubkey.slice(-4)}`;
      $("audit-wallet-input").value = pubkey;
      switchTab("audit");
      runWalletAudit();
    } catch (err) {
      console.warn("Phantom connect cancelled:", err);
    }
  }

  // -------------------- LIVE SEARCH --------------------
  let searchTimer = null;
  function wireSearch() {
    const input = $("global-search");
    const drop = $("search-dropdown");
    input.addEventListener("input", () => {
      clearTimeout(searchTimer);
      const q = input.value.trim();
      if (q.length < 2) {
        drop.classList.remove("open");
        return;
      }
      searchTimer = setTimeout(async () => {
        try {
          const res = await apiGet(`/api/search?q=${encodeURIComponent(q)}`);
          const rows = (res.results || [])
            .map(
              (p) => `<div class="search-row" data-pool="${esc(p.pool_address)}">
                <span><strong>${esc(p.name)}</strong> · ${esc(p.dex)}</span>
                <span>TVL ${fmtUSD(p.reserve_usd, 0)}</span>
              </div>`
            )
            .join("");
          drop.innerHTML = rows || `<div class="search-row">No matching Solana pools found.</div>`;
          drop.classList.add("open");
          drop.querySelectorAll("[data-pool]").forEach((el) => {
            el.addEventListener("click", () => {
              drop.classList.remove("open");
              input.value = "";
              setPoolEverywhere(el.dataset.pool);
              if (state.activeTab === "backtest") runBacktest();
              else if (state.activeTab === "audit") runPoolAudit();
              else {
                switchTab("lp");
                runLpSimulation();
              }
            });
          });
        } catch {
          drop.classList.remove("open");
        }
      }, 350);
    });
    document.addEventListener("click", (e) => {
      if (!e.target.closest(".search-box")) drop.classList.remove("open");
    });
  }

  // -------------------- BOOT --------------------
  document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll(".nav-tab").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });
    $("lp-run").addEventListener("click", runLpSimulation);
    $("bt-run").addEventListener("click", runBacktest);
    $("audit-pool-run").addEventListener("click", runPoolAudit);
    $("audit-wallet-run").addEventListener("click", runWalletAudit);
    $("funding-refresh").addEventListener("click", runFundingRadar);
    $("phantom-btn").addEventListener("click", connectPhantom);
    wireSearch();
    initHealthAndPresets();
  });
})();
