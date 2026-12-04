(() => {
  "use strict";

  const params = new URLSearchParams(window.location.search);
  const explicitApi = params.get("api");
  const isGithubPages = window.location.hostname.endsWith("github.io");
  const API_BASE = explicitApi
    ? explicitApi.replace(/\/$/, "")
    : isGithubPages
      ? ""
      : window.location.origin;

  const state = {
    mode: API_BASE ? "live" : "snapshot",
    overview: null,
    selectedTicker: "AAPL",
    tickerDetail: null,
    ledgerEntries: [],
    snapshotBundle: null,
    lastFocusEl: null,
  };

  const els = {
    modeTag: document.getElementById("mode-indicator"),
    statusBanner: document.getElementById("status-banner"),
    footerInfo: document.getElementById("footer-api-info"),
    themeBtn: document.getElementById("theme-toggle-btn"),
    runScanBtn: document.getElementById("run-scan-btn"),
    signalFilter: document.getElementById("signal-filter-select"),
    tickerSelect: document.getElementById("ticker-select"),
    watchlistCards: document.getElementById("watchlist-cards"),
    watchlistTbody: document.getElementById("watchlist-tbody"),
    positionsContainer: document.getElementById("positions-container"),
    ordersContainer: document.getElementById("orders-container"),
    chartSvg: document.getElementById("price-chart-svg"),
    chartLegend: document.getElementById("chart-legend"),
    chartSource: document.getElementById("chart-source-label"),
    detailRegime: document.getElementById("detail-regime-tag"),
    detailSummary: document.getElementById("detail-summary"),
    detailGrid: document.getElementById("detail-metrics-grid"),
    citationsList: document.getElementById("citations-list"),
    filingsList: document.getElementById("filings-list"),
    sendToRiskBtn: document.getElementById("send-to-risk-btn"),
    ticketForm: document.getElementById("risk-ticket-form"),
    ticketTicker: document.getElementById("ticket-ticker"),
    ticketSide: document.getElementById("ticket-side"),
    ticketStrategy: document.getElementById("ticket-strategy"),
    ticketEntry: document.getElementById("ticket-entry"),
    ticketStop: document.getElementById("ticket-stop"),
    ticketTarget: document.getElementById("ticket-target"),
    ticketWinProb: document.getElementById("ticket-winprob"),
    ticketConf: document.getElementById("ticket-conf"),
    kellyPreview: document.getElementById("kelly-preview-box"),
    gatekeeperResult: document.getElementById("gatekeeper-result"),
    guardrailChecklist: document.getElementById("guardrail-checklist"),
    simulateBreachBtn: document.getElementById("simulate-breach-btn"),
    resetDeskBtn: document.getElementById("reset-desk-btn"),
    verifyChainBtn: document.getElementById("verify-chain-btn"),
    exportSnapshotBtn: document.getElementById("export-snapshot-btn"),
    chainVerifyBox: document.getElementById("chain-verification-box"),
    ledgerList: document.getElementById("ledger-entries-list"),
    drawer: document.getElementById("audit-drawer"),
    drawerBody: document.getElementById("drawer-json-body"),
    closeDrawerBtn: document.getElementById("close-drawer-btn"),
  };

  function fmtMoney(val) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return "--";
    return "$" + Number(val).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function fmtPct(val, digits = 2) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return "--";
    return (Number(val) * 100).toFixed(digits) + "%";
  }

  function setStatus(message, isError = false) {
    els.statusBanner.textContent = message;
    els.statusBanner.classList.toggle("is-error", isError);
  }

  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem("pocket_desk_theme", theme);
    const isDark = theme === "dark";
    els.themeBtn.setAttribute("aria-pressed", String(isDark));
    els.themeBtn.textContent = isDark ? "Light Theme" : "Dark Theme";
    if (state.tickerDetail) {
      renderPriceChart(state.tickerDetail);
    }
  }

  function initTheme() {
    const saved = localStorage.getItem("pocket_desk_theme");
    applyTheme(saved === "dark" ? "dark" : "light");
  }

  function switchView(viewName) {
    document.querySelectorAll(".view-panel").forEach((panel) => {
      const match = panel.id === `view-${viewName}`;
      panel.hidden = !match;
      panel.classList.toggle("is-active", match);
    });
    document.querySelectorAll("[data-view]").forEach((btn) => {
      const match = btn.getAttribute("data-view") === viewName;
      btn.classList.toggle("is-active", match);
      if (match) {
        btn.setAttribute("aria-current", "page");
      } else {
        btn.removeAttribute("aria-current");
      }
    });
  }

  async function fetchJson(path, options = {}) {
    const resp = await fetch(`${API_BASE}${path}`, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    if (!resp.ok) {
      let detail = `${resp.status} ${resp.statusText}`;
      try {
        const body = await resp.json();
        if (body.detail) detail = body.detail;
      } catch (_) {}
      throw new Error(detail);
    }
    return resp.json();
  }

  function sideTagClass(side) {
    if (side === "BUY") return "status-tag is-long";
    if (side === "SELL") return "status-tag is-short";
    return "status-tag";
  }

  function renderPortfolioHeader(overview) {
    const p = overview.portfolio;
    const chain = overview.audit_chain;
    document.getElementById("metric-equity").textContent = fmtMoney(p.total_equity);
    document.getElementById("metric-pnl").textContent =
      `Cash ${fmtMoney(p.cash)} | Realized ${p.realized_pnl >= 0 ? "+" : ""}${fmtMoney(p.realized_pnl)}`;

    const ddPct = Number(p.drawdown_pct || 0);
    const maxDd = Number(overview.risk_limits.max_drawdown_pct || 0.05);
    document.getElementById("metric-drawdown").textContent =
      `${fmtPct(ddPct, 2)} / ${fmtPct(maxDd, 1)}`;
    const fillEl = document.getElementById("drawdown-meter-fill");
    const ratio = Math.min(100, (ddPct / Math.max(maxDd, 0.0001)) * 100);
    fillEl.style.width = `${ratio.toFixed(1)}%`;
    fillEl.className = "meter-fill" + (p.circuit_breaker_tripped ? " is-danger" : ratio > 60 ? " is-warn" : "");

    document.getElementById("metric-breaker").textContent = p.circuit_breaker_tripped
      ? `HALTED: ${p.circuit_breaker_reason}`
      : "Breaker ARMED (under 5.0% cap)";

    document.getElementById("metric-chain-status").textContent = chain.verified
      ? `VERIFIED #${chain.head_seq}`
      : `ALERT #${chain.head_seq}`;
    document.getElementById("metric-chain-hash").textContent =
      `Head ${String(chain.head_sha256 || "").slice(0, 12)} (${chain.entry_count} entries)`;

    document.getElementById("metric-positions-count").textContent = String(overview.positions.length);
    const firstVix = overview.watchlist.find((w) => w.vix_level !== null && w.vix_level !== undefined);
    document.getElementById("metric-vix").textContent = firstVix
      ? `VIX proxy ${Number(firstVix.vix_level).toFixed(2)}`
      : "VIX benchmark pending";

    els.modeTag.textContent = overview.engine_mode || (state.mode === "live" ? "Live API" : "Snapshot");
    els.footerInfo.textContent =
      state.mode === "live"
        ? `Backend: ${API_BASE} (${overview.engine_mode})`
        : "Source: Exported Live Snapshot + In-Browser Deterministic Risk Gatekeeper";
  }

  function renderWatchlist(overview) {
    const filterVal = els.signalFilter.value;
    const rows = overview.watchlist.filter((row) => {
      if (filterVal === "ACTIONABLE") return row.signal_side === "BUY" || row.signal_side === "SELL";
      if (filterVal === "ANOMALY") return Math.abs(Number(row.volume_zscore || 0)) >= 1.5;
      return true;
    });

    els.watchlistCards.replaceChildren();
    els.watchlistTbody.replaceChildren();

    if (rows.length === 0) {
      const emptyCard = document.createElement("div");
      emptyCard.className = "stack-item";
      emptyCard.textContent = "No tickers match this filter. Switch Filter to All 12 Tickers or run a scan cycle.";
      els.watchlistCards.appendChild(emptyCard);

      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 9;
      td.textContent = "No tickers match this filter.";
      tr.appendChild(td);
      els.watchlistTbody.appendChild(tr);
      return;
    }

    rows.forEach((row) => {
      // Mobile card
      const card = document.createElement("article");
      card.className = "ticker-card";
      card.innerHTML = `
        <div class="ticker-card-top">
          <div>
            <div class="ticker-symbol">${row.ticker}</div>
            <div class="ticker-company">${row.company}</div>
          </div>
          <span class="${sideTagClass(row.signal_side)}">${row.signal_side}</span>
        </div>
        <div class="ticker-grid mono">
          <div>Last: ${fmtMoney(row.last_price)}</div>
          <div>VWAP: ${fmtMoney(row.rolling_vwap)}</div>
          <div>Vol Z: ${Number(row.volume_zscore).toFixed(2)}</div>
          <div>RV/IV: ${fmtPct(row.realized_vol, 1)} / ${fmtPct(row.implied_vol, 1)}</div>
          <div>Regime: ${row.regime}</div>
          <div>Conf: ${Number(row.confidence || 0).toFixed(2)}</div>
        </div>
      `;
      const inspectBtn = document.createElement("button");
      inspectBtn.type = "button";
      inspectBtn.className = "btn btn-secondary btn-compact";
      inspectBtn.textContent = `Inspect ${row.ticker}`;
      inspectBtn.addEventListener("click", () => selectAndShowTicker(row.ticker));
      card.appendChild(inspectBtn);
      els.watchlistCards.appendChild(card);

      // Desktop table row
      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td><strong class="mono">${row.ticker}</strong><div class="ticker-company">${row.company}</div></td>
        <td class="num">${fmtMoney(row.last_price)}</td>
        <td class="num">${fmtMoney(row.rolling_vwap)}</td>
        <td class="num">${Number(row.volume_zscore).toFixed(2)}</td>
        <td class="num">${fmtPct(row.realized_vol, 1)} / ${fmtPct(row.implied_vol, 1)}</td>
        <td><span class="status-tag">${row.regime}</span></td>
        <td><span class="${sideTagClass(row.signal_side)}">${row.signal_side}</span></td>
        <td class="num">${Number(row.confidence || 0).toFixed(2)}</td>
        <td></td>
      `;
      const deskBtn = document.createElement("button");
      deskBtn.type = "button";
      deskBtn.className = "btn btn-secondary btn-compact";
      deskBtn.textContent = "Inspect";
      deskBtn.addEventListener("click", () => selectAndShowTicker(row.ticker));
      tr.lastElementChild.appendChild(deskBtn);
      els.watchlistTbody.appendChild(tr);
    });
  }

  function renderPositionsAndOrders(overview) {
    els.positionsContainer.replaceChildren();
    if (!overview.positions.length) {
      const empty = document.createElement("div");
      empty.className = "stack-item";
      empty.textContent = "No open paper positions. Run Scan Cycle or submit an approved ticket in Risk Lab.";
      els.positionsContainer.appendChild(empty);
    } else {
      overview.positions.forEach((p) => {
        const div = document.createElement("div");
        div.className = "stack-item mono";
        div.innerHTML = `
          <div class="stack-item-row">
            <strong>${p.ticker} ${p.side} x${p.qty}</strong>
            <span class="${p.unrealized_pnl >= 0 ? "status-tag is-long" : "status-tag is-short"}">
              ${p.unrealized_pnl >= 0 ? "+" : ""}${fmtMoney(p.unrealized_pnl)}
            </span>
          </div>
          <div>Entry ${fmtMoney(p.avg_entry)} | Last ${fmtMoney(p.last_price)}</div>
          <div>SL ${fmtMoney(p.stop_loss)} | TP ${fmtMoney(p.take_profit)}</div>
        `;
        els.positionsContainer.appendChild(div);
      });
    }

    els.ordersContainer.replaceChildren();
    if (!overview.recent_orders.length) {
      const empty = document.createElement("div");
      empty.className = "stack-item";
      empty.textContent = "No orders evaluated yet.";
      els.ordersContainer.appendChild(empty);
    } else {
      overview.recent_orders.slice(0, 8).forEach((o) => {
        const div = document.createElement("div");
        div.className = "stack-item mono";
        const tagClass =
          o.state === "FILLED" ? "status-tag is-long" : o.state === "RISK_REJECTED" ? "status-tag is-short" : "status-tag";
        const detail = o.rejection_reason
          ? o.rejection_reason
          : `${o.qty} sh @ ${fmtMoney(o.fill_price || o.proposed_entry)} (Risk ${fmtPct(o.risk_fraction_applied, 2)} / ${fmtMoney(o.risk_dollars)})`;
        div.innerHTML = `
          <div class="stack-item-row">
            <strong>${o.ticker} ${o.side}</strong>
            <span class="${tagClass}">${o.state}</span>
          </div>
          <div>${detail}</div>
          <div>Audit SHA: ${String(o.audit_entry_sha256 || "--").slice(0, 14)}</div>
        `;
        els.ordersContainer.appendChild(div);
      });
    }
  }

  function populateTickerSelectors(overview) {
    const tickers = overview.watchlist.map((w) => w.ticker);
    [els.tickerSelect, els.ticketTicker].forEach((sel) => {
      const prev = sel.value;
      sel.replaceChildren();
      tickers.forEach((sym) => {
        const opt = document.createElement("option");
        opt.value = sym;
        opt.textContent = sym;
        sel.appendChild(opt);
      });
      if (tickers.includes(prev)) {
        sel.value = prev;
      } else if (tickers.includes(state.selectedTicker)) {
        sel.value = state.selectedTicker;
      }
    });
  }

  function renderPriceChart(detail) {
    const svg = els.chartSvg;
    svg.replaceChildren();
    const bars = detail.bars || [];
    if (bars.length < 2) {
      const txt = document.createElementNS("http://www.w3.org/2000/svg", "text");
      txt.setAttribute("x", "320");
      txt.setAttribute("y", "130");
      txt.setAttribute("text-anchor", "middle");
      txt.setAttribute("fill", "currentColor");
      txt.textContent = "Not enough intraday bars stored yet for this ticker.";
      svg.appendChild(txt);
      return;
    }

    const styles = getComputedStyle(document.documentElement);
    const colInk = styles.getPropertyValue("--ink").trim();
    const colMuted = styles.getPropertyValue("--muted").trim();
    const colAccent = styles.getPropertyValue("--accent").trim();
    const colDanger = styles.getPropertyValue("--danger").trim();
    const colWarn = styles.getPropertyValue("--warn").trim();
    const colDiv = styles.getPropertyValue("--divider").trim();

    const closes = bars.map((b) => Number(b.close));
    const vwaps = bars.map((b) => Number(b.vwap_bar));
    const levels = [];
    if (detail.thesis) {
      levels.push(Number(detail.thesis.entry_price), Number(detail.thesis.stop_loss), Number(detail.thesis.take_profit));
    }
    const allPrices = [...closes, ...vwaps, ...levels].filter((v) => Number.isFinite(v) && v > 0);
    const minP = Math.min(...allPrices);
    const maxP = Math.max(...allPrices);
    const padP = Math.max((maxP - minP) * 0.12, minP * 0.002);
    const lo = minP - padP;
    const hi = maxP + padP;

    const W = 640;
    const H = 260;
    const padL = 62;
    const padR = 16;
    const padT = 18;
    const padB = 26;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const xOf = (i) => padL + (i / (bars.length - 1)) * plotW;
    const yOf = (p) => padT + ((hi - p) / Math.max(hi - lo, 1e-6)) * plotH;

    // Horizontal reference grid lines
    for (let g = 0; g <= 4; g += 1) {
      const priceVal = lo + ((hi - lo) * g) / 4;
      const y = yOf(priceVal);
      const line = document.createElementNS("http://www.w3.org/2000/svg", "line");
      line.setAttribute("x1", String(padL));
      line.setAttribute("x2", String(W - padR));
      line.setAttribute("y1", y.toFixed(1));
      line.setAttribute("y2", y.toFixed(1));
      line.setAttribute("stroke", colDiv);
      line.setAttribute("stroke-width", "1");
      svg.appendChild(line);

      const lbl = document.createElementNS("http://www.w3.org/2000/svg", "text");
      lbl.setAttribute("x", String(padL - 8));
      lbl.setAttribute("y", (y + 4).toFixed(1));
      lbl.setAttribute("text-anchor", "end");
      lbl.setAttribute("font-size", "11");
      lbl.setAttribute("font-family", "IBM Plex Mono, monospace");
      lbl.setAttribute("fill", colMuted);
      lbl.textContent = priceVal.toFixed(2);
      svg.appendChild(lbl);
    }

    // Optional bracket lines
    if (detail.thesis && detail.thesis.proposal_side !== "HOLD") {
      const brackets = [
        { p: detail.thesis.take_profit, color: colAccent, label: `TP ${Number(detail.thesis.take_profit).toFixed(2)}` },
        { p: detail.thesis.stop_loss, color: colDanger, label: `SL ${Number(detail.thesis.stop_loss).toFixed(2)}` },
      ];
      brackets.forEach((br) => {
        const y = yOf(Number(br.p));
        const ln = document.createElementNS("http://www.w3.org/2000/svg", "line");
        ln.setAttribute("x1", String(padL));
        ln.setAttribute("x2", String(W - padR));
        ln.setAttribute("y1", y.toFixed(1));
        ln.setAttribute("y2", y.toFixed(1));
        ln.setAttribute("stroke", br.color);
        ln.setAttribute("stroke-dasharray", "5 4");
        ln.setAttribute("stroke-width", "1.5");
        svg.appendChild(ln);

        const tag = document.createElementNS("http://www.w3.org/2000/svg", "text");
        tag.setAttribute("x", String(W - padR - 4));
        tag.setAttribute("y", (y - 4).toFixed(1));
        tag.setAttribute("text-anchor", "end");
        tag.setAttribute("font-size", "10.5");
        tag.setAttribute("font-family", "IBM Plex Mono, monospace");
        tag.setAttribute("fill", br.color);
        tag.textContent = br.label;
        svg.appendChild(tag);
      });
    }

    // VWAP polyline
    const vwapPts = vwaps.map((v, i) => `${xOf(i).toFixed(1)},${yOf(v).toFixed(1)}`).join(" ");
    const vwapLine = document.createElementNS("http://www.w3.org/2000/svg", "polyline");
    vwapLine.setAttribute("fill", "none");
    vwapLine.setAttribute("stroke", colWarn);
    vwapLine.setAttribute("stroke-width", "1.8");
    vwapLine.setAttribute("stroke-dasharray", "4 3");
    vwapLine.setAttribute("points", vwapPts);
    svg.appendChild(vwapLine);

    // Close price polyline
    const closePts = closes.map((c, i) => `${xOf(i).toFixed(1)},${yOf(c).toFixed(1)}`).join(" ");
    const closeLine = document.createElementNS("http://www.w3.org/2000/svg", "polyline");
    closeLine.setAttribute("fill", "none");
    closeLine.setAttribute("stroke", colInk);
    closeLine.setAttribute("stroke-width", "2.4");
    closeLine.setAttribute("points", closePts);
    svg.appendChild(closeLine);

    els.chartSource.textContent = `${detail.ticker} | ${bars[bars.length - 1].source_provider}`;
    els.chartLegend.innerHTML = `
      <span>Solid line: Close (${fmtMoney(closes[closes.length - 1])})</span>
      <span>Dashed amber: Bar VWAP</span>
      <span>Brackets: TP / SL when signal active</span>
    `;
  }

  function renderTickerDetail(detail) {
    state.tickerDetail = detail;
    renderPriceChart(detail);

    const th = detail.thesis;
    els.detailRegime.textContent = th ? `${th.regime} (${th.proposal_side})` : "UNSCANNED";
    els.detailRegime.className = sideTagClass(th ? th.proposal_side : "HOLD");
    els.detailSummary.textContent = th
      ? th.catalyst_summary
      : `No thesis recorded yet for ${detail.ticker}. Run a scan cycle to generate grounded signals.`;

    const vol = detail.volatility || {};
    els.detailGrid.innerHTML = `
      <div class="kv-cell"><span class="muted-note">Volume Z</span><strong>${th ? Number(th.volume_zscore).toFixed(2) : "--"}</strong></div>
      <div class="kv-cell"><span class="muted-note">Price Z (VWAP)</span><strong>${th ? Number(th.price_zscore).toFixed(2) : "--"}</strong></div>
      <div class="kv-cell"><span class="muted-note">Realized Vol (20b)</span><strong>${fmtPct(vol.realized_vol_20d, 1)}</strong></div>
      <div class="kv-cell"><span class="muted-note">Implied Vol Proxy</span><strong>${fmtPct(vol.atm_iv, 1)}</strong></div>
      <div class="kv-cell"><span class="muted-note">IV - RV Spread</span><strong>${vol.iv_rv_spread !== null && vol.iv_rv_spread !== undefined ? (Number(vol.iv_rv_spread) * 100).toFixed(1) + " pts" : "--"}</strong></div>
      <div class="kv-cell"><span class="muted-note">Strategy</span><strong>${th ? th.strategy : "--"}</strong></div>
    `;

    els.citationsList.replaceChildren();
    const citations = th && th.citations ? th.citations : [];
    if (!citations.length) {
      const empty = document.createElement("div");
      empty.className = "stack-item";
      empty.textContent = "No grounded citations yet for this ticker.";
      els.citationsList.appendChild(empty);
    } else {
      citations.forEach((c) => {
        const div = document.createElement("div");
        div.className = "stack-item mono";
        const valText = c.value !== null && c.value !== undefined ? `${c.value} ${c.unit}` : "Filing ref";
        div.innerHTML = `
          <div class="stack-item-row"><strong>${c.citation_id}</strong><span>${valText}</span></div>
          <div>${c.metric_name} | ${c.reference}</div>
        `;
        els.citationsList.appendChild(div);
      });
    }

    els.filingsList.replaceChildren();
    if (!detail.filings || !detail.filings.length) {
      const empty = document.createElement("div");
      empty.className = "stack-item";
      empty.textContent = "No SEC 8-K, 10-Q, or 10-K filings indexed yet.";
      els.filingsList.appendChild(empty);
    } else {
      detail.filings.forEach((f) => {
        const div = document.createElement("div");
        div.className = "stack-item";
        div.innerHTML = `
          <div class="stack-item-row">
            <strong class="mono">Form ${f.form_type} (${f.filed_at})</strong>
            <span class="mono muted-note">${f.accession_number}</span>
          </div>
          <div>${f.summary_headline}</div>
          <a class="filing-link" href="${f.source_url}" target="_blank" rel="noopener noreferrer">Open SEC EDGAR Archive</a>
        `;
        els.filingsList.appendChild(div);
      });
    }
  }

  function loadTickerIntoTicket(ticker, detail = null) {
    const row = state.overview ? state.overview.watchlist.find((w) => w.ticker === ticker) : null;
    els.ticketTicker.value = ticker;
    const th = detail && detail.thesis ? detail.thesis : row;
    const lastP = Number((th && th.entry_price) || (row && row.last_price) || 100);
    const side = th && (th.proposal_side === "SELL" || th.signal_side === "SELL") ? "SELL" : "BUY";
    els.ticketSide.value = side;
    if (th && th.strategy && th.strategy !== "NONE") {
      els.ticketStrategy.value = th.strategy;
    }
    els.ticketEntry.value = lastP.toFixed(2);
    if (th && th.stop_loss && th.take_profit && th.proposal_side !== "HOLD" && th.signal_side !== "HOLD") {
      els.ticketStop.value = Number(th.stop_loss).toFixed(2);
      els.ticketTarget.value = Number(th.take_profit).toFixed(2);
    } else if (side === "BUY") {
      els.ticketStop.value = (lastP * 0.985).toFixed(2);
      els.ticketTarget.value = (lastP * 1.03).toFixed(2);
    } else {
      els.ticketStop.value = (lastP * 1.015).toFixed(2);
      els.ticketTarget.value = (lastP * 0.97).toFixed(2);
    }
    els.ticketConf.value = Number((th && th.confidence) || 0.68).toFixed(2);
    updateKellyPreview();
  }

  function computeLocalKellyPreview() {
    const entry = Number(els.ticketEntry.value);
    const stop = Number(els.ticketStop.value);
    const target = Number(els.ticketTarget.value);
    const p = Number(els.ticketWinProb.value);
    const side = els.ticketSide.value;
    const equity = state.overview ? Number(state.overview.portfolio.total_equity) : 100000;
    const cash = state.overview ? Number(state.overview.portfolio.cash) : 100000;

    if (!entry || !stop || !target || entry <= 0) {
      return { valid: false, message: "Enter positive entry, stop loss, and take profit prices." };
    }
    const geomOk = side === "BUY" ? stop < entry && entry < target : target < entry && entry < stop;
    if (!geomOk) {
      return { valid: false, message: `Invalid ${side} bracket geometry: verify stop and target order.` };
    }
    const stopDist = Math.abs(entry - stop);
    const rewardDist = Math.abs(target - entry);
    const b = rewardDist / stopDist;
    const kellyRaw = p - (1 - p) / b;
    const riskFrac = Math.min(0.02, Math.max(0, kellyRaw * 0.25));
    const maxRiskBudget = equity * riskFrac;
    const perShareRisk = stopDist + entry * 0.0005;
    const qtyRisk = Math.floor(maxRiskBudget / perShareRisk);
    const qtyNotional = Math.floor((equity * 0.20) / entry);
    const qtyCash = Math.floor((cash * 0.98) / entry);
    const qty = Math.max(0, Math.min(qtyRisk, qtyNotional, qtyCash));
    return {
      valid: true,
      b,
      kellyRaw,
      riskFrac,
      qty,
      riskDollars: qty * stopDist,
      notional: qty * entry,
    };
  }

  function updateKellyPreview() {
    const res = computeLocalKellyPreview();
    if (!res.valid) {
      els.kellyPreview.textContent = res.message;
      return;
    }
    els.kellyPreview.textContent =
      `Preview | R:R=${res.b.toFixed(2)} | Full Kelly f*=${(res.kellyRaw * 100).toFixed(2)}% | ` +
      `Clamped 0.25x Risk=${(res.riskFrac * 100).toFixed(2)}% (<= 2.00% cap) | ` +
      `Est. Qty=${res.qty} sh (${fmtMoney(res.riskDollars)} risk)`;
  }

  function renderGatekeeperDecision(decision) {
    els.gatekeeperResult.className =
      "verdict-box " + (decision.approved ? "is-approved" : "is-rejected");
    if (decision.approved) {
      els.gatekeeperResult.innerHTML = `
        <strong>APPROVED &amp; ROUTED</strong><br />
        Qty: <span class="mono">${decision.qty}</span> shares |
        Applied Risk: <span class="mono">${fmtPct(decision.risk_fraction_applied, 2)} (${fmtMoney(decision.risk_dollars)})</span> |
        Kelly f*: <span class="mono">${fmtPct(decision.kelly_raw, 2)}</span><br />
        Order ID: <span class="mono">${decision.execution.client_order_id}</span> |
        Audit SHA: <span class="mono">${String(decision.execution.audit_entry_sha256 || "").slice(0, 14)}</span>
      `;
    } else {
      els.gatekeeperResult.innerHTML = `
        <strong>REJECTED BY RISK GATEKEEPER</strong><br />
        Reason: <span class="mono">${decision.rejection_reason}</span>
      `;
    }

    els.guardrailChecklist.replaceChildren();
    Object.entries(decision.checks || {}).forEach(([key, passed]) => {
      const li = document.createElement("li");
      li.className = "guardrail-item mono";
      li.innerHTML = `
        <span>${key}</span>
        <span class="${passed ? "status-tag is-long" : "status-tag is-short"}">${passed ? "PASS" : "FAIL"}</span>
      `;
      els.guardrailChecklist.appendChild(li);
    });
  }

  function renderLedger(entries) {
    state.ledgerEntries = entries;
    els.ledgerList.replaceChildren();
    if (!entries.length) {
      const empty = document.createElement("div");
      empty.className = "stack-item";
      empty.textContent = "Audit ledger is empty. Run a scan cycle to generate SHA-256 chained events.";
      els.ledgerList.appendChild(empty);
      return;
    }

    entries.forEach((e) => {
      const card = document.createElement("article");
      card.className = "stack-item mono";
      const badge = e.guardrail_violation
        ? `<span class="status-tag is-short">GUARDRAIL VIOLATION</span>`
        : `<span class="status-tag">${e.event_type}</span>`;
      card.innerHTML = `
        <div class="stack-item-row">
          <strong>#${e.seq} ${e.ticker} (${e.actor})</strong>
          ${badge}
        </div>
        <div>Transition: ${e.phase_before} -> ${e.phase_after} | ${e.ts_iso}</div>
        <div>Chain: ${String(e.prev_entry_sha256).slice(0, 10)} -> ${String(e.entry_sha256).slice(0, 10)}</div>
      `;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn btn-secondary btn-compact";
      btn.textContent = "Inspect JSON Payload";
      btn.addEventListener("click", () => openDrawer(e, btn));
      card.appendChild(btn);
      els.ledgerList.appendChild(card);
    });
  }

  function openDrawer(entry, triggerBtn) {
    state.lastFocusEl = triggerBtn;
    els.drawerBody.textContent = JSON.stringify(entry, null, 2);
    els.drawer.hidden = false;
    els.closeDrawerBtn.focus();
  }

  function closeDrawer() {
    els.drawer.hidden = true;
    if (state.lastFocusEl) {
      state.lastFocusEl.focus();
      state.lastFocusEl = null;
    }
  }

  async function selectAndShowTicker(ticker) {
    state.selectedTicker = ticker;
    els.tickerSelect.value = ticker;
    await loadTickerDetail(ticker);
    switchView("signals");
  }

  async function loadTickerDetail(ticker) {
    if (state.mode === "snapshot" && state.snapshotBundle) {
      const detail = state.snapshotBundle.ticker_details[ticker];
      if (detail) {
        renderTickerDetail(detail);
        loadTickerIntoTicket(ticker, detail);
      }
      return;
    }
    try {
      const detail = await fetchJson(`/api/v1/ticker/${encodeURIComponent(ticker)}`);
      renderTickerDetail(detail);
      loadTickerIntoTicket(ticker, detail);
    } catch (err) {
      setStatus(`Failed to load ${ticker} detail: ${err.message}`, true);
    }
  }

  async function refreshAll() {
    if (state.mode === "snapshot") {
      try {
        const resp = await fetch("./data/live_snapshot.json");
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const bundle = await resp.json();
        state.snapshotBundle = bundle;
        state.overview = bundle.overview;
        state.overview.engine_mode = "Static Snapshot + Browser Gatekeeper";
        renderPortfolioHeader(state.overview);
        renderWatchlist(state.overview);
        renderPositionsAndOrders(state.overview);
        populateTickerSelectors(state.overview);
        renderLedger(bundle.ledger.entries || []);
        await loadTickerDetail(state.selectedTicker);
        setStatus(
          "Loaded exported PostgreSQL snapshot. Connect ?api=https://your-host to run live backend cycles."
        );
      } catch (err) {
        setStatus(`Unable to load snapshot data: ${err.message}`, true);
      }
      return;
    }

    try {
      const [overview, ledger] = await Promise.all([
        fetchJson("/api/v1/overview"),
        fetchJson("/api/v1/audit/ledger?limit=50"),
      ]);
      state.overview = overview;
      renderPortfolioHeader(overview);
      renderWatchlist(overview);
      renderPositionsAndOrders(overview);
      populateTickerSelectors(overview);
      renderLedger(ledger.entries || []);
      if (!overview.watchlist.some((w) => w.ticker === state.selectedTicker) && overview.watchlist.length) {
        state.selectedTicker = overview.watchlist[0].ticker;
      }
      await loadTickerDetail(state.selectedTicker);
      setStatus(
        `Desk ready (${overview.engine_mode}): ${overview.watchlist.length} tickers indexed, SHA-256 chain #${overview.audit_chain.head_seq}.`
      );
    } catch (err) {
      setStatus(`API error: ${err.message}. Verify backend server is reachable.`, true);
    }
  }

  function evaluateBrowserSnapshotTicket(payload) {
    const p = state.overview.portfolio;
    const peak = Math.max(Number(p.peak_equity), 1);
    const dd = Math.max(0, (peak - Number(p.total_equity)) / peak);
    const stopDist = Math.abs(payload.entry_price - payload.stop_loss);
    const rewardDist = Math.abs(payload.take_profit - payload.entry_price);
    const rr = rewardDist / stopDist;
    const kellyRaw = payload.win_prob_est - (1 - payload.win_prob_est) / rr;
    const checks = {
      circuit_breaker_clear: !p.circuit_breaker_tripped && dd < 0.05,
      actionable_side: payload.side === "BUY" || payload.side === "SELL",
      bracket_geometry_valid:
        payload.side === "BUY"
          ? payload.stop_loss < payload.entry_price && payload.entry_price < payload.take_profit
          : payload.take_profit < payload.entry_price && payload.entry_price < payload.stop_loss,
      reward_risk_ge_1_2: rr >= 1.2,
      confidence_ge_0_52: payload.confidence >= 0.52,
      positive_kelly_edge: kellyRaw > 0,
    };
    const allPass = Object.values(checks).every(Boolean);
    const preview = computeLocalKellyPreview();
    const approved = allPass && preview.valid && preview.qty >= 1;
    const decision = {
      approved,
      qty: approved ? preview.qty : 0,
      kelly_raw: Number(kellyRaw.toFixed(6)),
      risk_fraction_applied: approved ? Number(preview.riskFrac.toFixed(6)) : 0,
      risk_dollars: approved ? Number(preview.riskDollars.toFixed(2)) : 0,
      rejection_reason: approved
        ? ""
        : !checks.circuit_breaker_clear
          ? "CIRCUIT_BREAKER_TRIPPED: drawdown >= 5.00%."
          : "SANITY_OR_KELLY_REJECT: check bracket geometry, R:R >= 1.2, and positive Kelly.",
      checks,
      execution: {
        client_order_id: `BROWSER-${payload.ticker}-${Date.now().toString(36).toUpperCase()}`,
        audit_entry_sha256: "snapshot-browser-sim",
      },
    };
    renderGatekeeperDecision(decision);
  }

  async function verifyChainInBrowser(entries) {
    const asc = [...entries].sort((a, b) => a.seq - b.seq);
    if (!asc.length) return { verified: true, count: 0, msg: "Ledger empty." };
    let expectedPrev = "0".repeat(64);
    for (let i = 0; i < asc.length; i += 1) {
      const e = asc[i];
      if (e.seq !== i + 1 || e.prev_entry_sha256 !== expectedPrev) {
        return { verified: false, count: asc.length, msg: `Chain break at seq #${e.seq}.` };
      }
      expectedPrev = e.entry_sha256;
    }
    return {
      verified: true,
      count: asc.length,
      msg: `VERIFIED ${asc.length} linked entries through head #${asc[asc.length - 1].seq} (${expectedPrev.slice(0, 16)}...)`,
    };
  }

  // Event wiring
  document.querySelectorAll("[data-view]").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.getAttribute("data-view")));
  });

  els.themeBtn.addEventListener("click", () => {
    const curr = document.documentElement.getAttribute("data-theme");
    applyTheme(curr === "dark" ? "light" : "dark");
  });

  els.signalFilter.addEventListener("change", () => {
    if (state.overview) renderWatchlist(state.overview);
  });

  els.tickerSelect.addEventListener("change", () => {
    state.selectedTicker = els.tickerSelect.value;
    loadTickerDetail(state.selectedTicker);
  });

  els.sendToRiskBtn.addEventListener("click", () => {
    loadTickerIntoTicket(state.selectedTicker, state.tickerDetail);
    switchView("risk");
  });

  [els.ticketSide, els.ticketEntry, els.ticketStop, els.ticketTarget, els.ticketWinProb, els.ticketConf].forEach(
    (input) => {
      input.addEventListener("input", updateKellyPreview);
      input.addEventListener("change", updateKellyPreview);
    }
  );

  els.runScanBtn.addEventListener("click", async () => {
    if (state.mode === "snapshot") {
      setStatus("Running in static snapshot mode; refreshing exported snapshot view.");
      await refreshAll();
      return;
    }
    els.runScanBtn.disabled = true;
    els.runScanBtn.textContent = "Scanning...";
    setStatus("Running async ingestion, Catalyst Agent, Quant Signal Agent, and Risk Gatekeeper...");
    try {
      const res = await fetchJson("/api/v1/cycle/run", {
        method: "POST",
        body: JSON.stringify({ allow_live_network: true }),
      });
      await refreshAll();
      setStatus(
        `Cycle ${res.cycle_id} complete: ${res.bars_upserted} bars, ${res.theses_created} theses, ${res.orders_filled} fills, ${res.orders_rejected} rejections.`
      );
    } catch (err) {
      setStatus(`Cycle failed: ${err.message}`, true);
    } finally {
      els.runScanBtn.disabled = false;
      els.runScanBtn.textContent = "Run Scan Cycle";
    }
  });

  els.ticketForm.addEventListener("submit", async (evt) => {
    evt.preventDefault();
    const payload = {
      ticker: els.ticketTicker.value,
      side: els.ticketSide.value,
      strategy: els.ticketStrategy.value,
      entry_price: Number(els.ticketEntry.value),
      stop_loss: Number(els.ticketStop.value),
      take_profit: Number(els.ticketTarget.value),
      win_prob_est: Number(els.ticketWinProb.value),
      confidence: Number(els.ticketConf.value),
      rationale: "Pocket Desk ticket submission",
    };

    if (state.mode === "snapshot") {
      evaluateBrowserSnapshotTicket(payload);
      return;
    }

    try {
      const decision = await fetchJson("/api/v1/orders/propose", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      renderGatekeeperDecision(decision);
      await refreshAll();
    } catch (err) {
      els.gatekeeperResult.className = "verdict-box is-rejected";
      els.gatekeeperResult.textContent = `Proposal validation error: ${err.message}`;
    }
  });

  els.simulateBreachBtn.addEventListener("click", async () => {
    if (state.mode === "snapshot") {
      state.overview.portfolio.total_equity = Number((state.overview.portfolio.peak_equity * 0.945).toFixed(2));
      state.overview.portfolio.drawdown_pct = 0.055;
      state.overview.portfolio.circuit_breaker_tripped = true;
      state.overview.portfolio.circuit_breaker_reason = "Simulated 5.50% drawdown breach";
      renderPortfolioHeader(state.overview);
      setStatus("Simulated 5.50% drawdown breach in browser; Risk Gatekeeper is now halted.");
      return;
    }
    try {
      await fetchJson("/api/v1/portfolio/simulate-drawdown", {
        method: "POST",
        body: JSON.stringify({ drawdown_pct: 0.055 }),
      });
      await refreshAll();
      setStatus("Simulated 5.50% drawdown breach: circuit breaker is now TRIPPED.");
    } catch (err) {
      setStatus(`Simulation failed: ${err.message}`, true);
    }
  });

  els.resetDeskBtn.addEventListener("click", async () => {
    if (state.mode === "snapshot") {
      await refreshAll();
      return;
    }
    try {
      await fetchJson("/api/v1/portfolio/reset", { method: "POST", body: "{}" });
      await refreshAll();
      setStatus("Paper desk reset to $100,000.00 with circuit breaker armed.");
    } catch (err) {
      setStatus(`Reset failed: ${err.message}`, true);
    }
  });

  els.verifyChainBtn.addEventListener("click", async () => {
    if (state.mode === "snapshot") {
      const res = await verifyChainInBrowser(state.ledgerEntries);
      els.chainVerifyBox.textContent = res.msg;
      return;
    }
    try {
      const rep = await fetchJson("/api/v1/audit/verify");
      els.chainVerifyBox.textContent = rep.verified
        ? `VERIFIED ${rep.entry_count} chained entries | Head #${rep.head_seq} | ${rep.head_sha256}`
        : `TAMPER DETECTED: ${(rep.errors || []).join("; ")}`;
    } catch (err) {
      els.chainVerifyBox.textContent = `Verification error: ${err.message}`;
    }
  });

  els.exportSnapshotBtn.addEventListener("click", async () => {
    if (state.mode === "snapshot") {
      els.chainVerifyBox.textContent = "Snapshot export requires live FastAPI backend (?api=...).";
      return;
    }
    try {
      const res = await fetchJson("/api/v1/snapshots/export", { method: "POST", body: "{}" });
      els.chainVerifyBox.textContent =
        `Exported Parquet snapshot: ${res.bars_rows} bars -> ${res.bars_parquet_path} | ` +
        `${res.audit_rows} audit entries -> ${res.audit_parquet_path}`;
    } catch (err) {
      els.chainVerifyBox.textContent = `Snapshot export failed: ${err.message}`;
    }
  });

  els.closeDrawerBtn.addEventListener("click", closeDrawer);
  els.drawer.addEventListener("click", (evt) => {
    if (evt.target === els.drawer) closeDrawer();
  });
  document.addEventListener("keydown", (evt) => {
    if (evt.key === "Escape" && !els.drawer.hidden) {
      closeDrawer();
    }
  });

  initTheme();
  refreshAll();
})();
