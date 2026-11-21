/* Dashboard UI. All API-provided text is inserted with textContent (never innerHTML) so token names,
   headlines and post text cannot inject markup. */
(function () {
  "use strict";
  const $ = s => document.querySelector(s);
  const state = { mode: "live", horizon: "short", screen: null, status: null };

  // ---------- helpers ----------
  function h(tag, attrs, ...kids) {
    const n = document.createElement(tag);
    if (attrs) for (const [k, v] of Object.entries(attrs)) {
      if (v == null || v === false) continue;
      if (k === "class") n.className = v;
      else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
      else n.setAttribute(k, v === true ? "" : v);
    }
    for (const k of kids.flat()) if (k != null && k !== false) n.appendChild(typeof k === "object" ? k : document.createTextNode(String(k)));
    return n;
  }
  const clear = (n, ...kids) => { n.textContent = ""; kids.flat().forEach(k => k && n.appendChild(k)); };
  const isNum = v => typeof v === "number" && isFinite(v);
  const pct = (v, d = 1, sign = true) => isNum(v) ? (sign && v > 0 ? "+" : "") + (v * 100).toFixed(d) + "%" : "—";
  const num = (v, d = 2) => isNum(v) ? v.toLocaleString(undefined, { maximumFractionDigits: d, minimumFractionDigits: 0 }) : "—";
  const usd = v => !isNum(v) ? "—" : Math.abs(v) >= 1e9 ? "$" + (v / 1e9).toFixed(2) + "B" : Math.abs(v) >= 1e6 ? "$" + (v / 1e6).toFixed(2) + "M" : Math.abs(v) >= 1e3 ? "$" + (v / 1e3).toFixed(1) + "k" : "$" + v.toFixed(2);
  const price = v => !isNum(v) ? "—" : v >= 1 ? "$" + v.toFixed(2) : "$" + v.toPrecision(3);
  const badge = (text, cls) => h("span", { class: "badge " + (cls || String(text).replace(/\s.*/, "")) }, text);
  const link = (url, text) => url ? h("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, text || url) : (text || "—");
  const signed = v => h("span", { class: isNum(v) ? (v >= 0 ? "pos" : "neg") : "" }, pct(v));
  const empty = t => h("p", { class: "empty" }, t);
  const table = (heads, rows, numCols = []) => h("div", { class: "table-wrap" }, h("table", null,
    h("thead", null, h("tr", null, heads.map((x, i) => h("th", { class: numCols.includes(i) ? "num" : null }, x)))),
    h("tbody", null, rows)));

  async function api(path, opts = {}) {
    const sep = path.includes("?") ? "&" : "?";
    const r = await fetch(path + sep + "mode=" + state.mode, opts);
    let body;
    try { body = await r.json(); } catch { throw new Error(`HTTP ${r.status}: non-JSON response`); }
    if (!r.ok && !body.status) throw new Error(body.error || `HTTP ${r.status}`);
    return body;
  }
  const post = (path, data, raw) => api(path, { method: "POST", body: raw ? data : JSON.stringify(data || {}), headers: { "Content-Type": raw ? "text/csv" : "application/json" } });

  function loading(node, text) { clear(node, h("p", { class: "empty" }, "⏳ " + (text || "Loading…"))); }
  function errorBox(node, msg) { clear(node, h("div", { class: "alert critical" }, h("b", null, "Could not load: "), msg)); }

  function progressBox(node, job) {
    const pctDone = job.total ? Math.round(job.done / job.total * 100) : 5;
    clear(node, h("div", { class: "progress" },
      h("div", { class: "muted small" }, `${job.kind.replace("_", " ")}: ${job.message || job.status} (${job.done}/${job.total || "?"})`),
      h("div", { class: "bar" }, h("span", { style: `width:${pctDone}%` }))));
  }

  async function runJob(startPromise, progressNode) {
    const job = await startPromise;
    if (job.status === "error") throw new Error(job.error);
    for (;;) {
      await new Promise(r => setTimeout(r, 1200));
      const j = await fetch(`/api/jobs/${job.id}`).then(r => r.json());
      progressBox(progressNode, j);
      if (j.status === "done") { progressNode.textContent = ""; return j.result; }
      if (j.status === "error") { progressNode.textContent = ""; throw new Error(j.error || "job failed"); }
    }
  }

  function sourcesTable(sources) {
    if (!sources || !sources.length) return empty("No sources recorded.");
    return table(["Source", "Status", "Retrieved (UTC)", "Data as of", "Note"], sources.map(s => h("tr", null,
      h("td", null, link(s.url, s.name)), h("td", null, badge(s.status)), h("td", null, s.retrieved_at || "—"),
      h("td", null, s.data_as_of || "—"), h("td", { class: "small wrap" }, s.detail || ""))));
  }
  const warnList = ws => (ws && ws.length) ? h("div", null, ws.map(w => h("div", { class: "alert" }, "⚠ ", w))) : null;

  // ---------- mode / tabs ----------
  function setMode(m) {
    state.mode = m;
    $("#mode-live").classList.toggle("active", m === "live");
    $("#mode-sample").classList.toggle("active", m === "sample");
    $("#sample-banner").hidden = m !== "sample";
    state.screen = null;
    clear($("#screen-table"), empty("No screen yet. Run the screen or analyze a single ticker."));
    clear($("#stock-detail")); clear($("#meme-detail")); clear($("#discover-table"), empty("Nothing loaded yet."));
    $("#tickers").value = m === "sample" ? "DEMOA,DEMOB,DEMOC,DEMOD,DEMOE,DEMOF,DEMOG,DEMOH,DEMOI,DEMOJ,DEMOK,DEMOL" : (state.status?.watchlist || []).join(",");
    loadMacro();
  }
  $("#mode-live").onclick = () => setMode("live");
  $("#mode-sample").onclick = () => setMode("sample");
  document.querySelectorAll(".tab").forEach(t => t.onclick = () => {
    document.querySelectorAll(".tab").forEach(x => x.classList.toggle("active", x === t));
    document.querySelectorAll(".tabpanel").forEach(p => p.hidden = p.id !== "tab-" + t.dataset.tab);
    if (t.dataset.tab === "backtests") loadHistory();
    if (t.dataset.tab === "sources") renderStatus();
  });

  // ---------- status ----------
  async function loadStatus() {
    try {
      state.status = await fetch("/api/status").then(r => r.json());
      $("#tickers").value = state.status.watchlist.join(",");
      const g = $("#global-warnings");
      clear(g, (state.status.warnings || []).map(w => h("div", { class: "banner warn" }, "⚠ " + w)));
    } catch (e) { clear($("#global-warnings"), h("div", { class: "banner warn" }, "Server unreachable: " + e.message)); }
  }

  function renderStatus() {
    const s = state.status; const node = $("#status");
    if (!s) return errorBox(node, "status unavailable");
    const keys = Object.entries(s.keys).map(([k, v]) => h("tr", null, h("td", null, h("code", null, k)), h("td", null, v ? badge("configured", "ok") : badge("not set", "missing"))));
    clear(node,
      h("div", { class: "kv" },
        h("div", null, h("span", null, "Equity price provider"), h("b", null, s.price_provider)),
        h("div", null, h("span", null, "Offline mode"), h("b", null, s.offline ? "on" : "off")),
        h("div", null, h("span", null, "GDELT news"), h("b", null, s.gdelt_enabled ? "enabled" : "disabled")),
        h("div", null, h("span", null, "Cached responses"), h("b", null, num(s.cache.cached_responses, 0))),
        h("div", null, h("span", null, "Memecoin snapshots recorded"), h("b", null, num(s.cache.snapshots, 0))),
        h("div", null, h("span", null, "CSV price imports"), h("b", null, (s.csv_price_imports || []).join(", ") || "none"))),
      h("h3", null, "Optional credentials (values never shown)"), table(["Variable", "Status"], keys),
      warnList(s.warnings));
    const matrix = [
      ["Prices (US stocks)", "Yahoo chart API — unofficial, no key", "Tiingo (free key; includes delisted tickers) or CSV import", "No delisted tickers on Yahoo → survivorship bias"],
      ["Fundamentals", "SEC EDGAR XBRL company facts — primary source, free", "—", "No guidance; tags vary by company; IFRS filers sparse"],
      ["Filings / catalysts", "SEC EDGAR submissions (8-K items, 10-Q/10-K)", "—", "Earnings dates are estimated, not confirmed"],
      ["Macro", "FRED graph CSV — free", "FRED API key for vintages (not implemented)", "Latest vintage only (not point-in-time)"],
      ["News / tone", "GDELT DOC 2.0 — free, ~1 req/5 s", "—", "Returned HTTP 429 throughout development; context only"],
      ["Memecoin market", "DexScreener — free", "—", "Current snapshot only, no history"],
      ["Memecoin OHLCV", "GeckoTerminal public API", "CoinGecko paid plans for >180 days", "Last 180 days, ~30 calls/min"],
      ["Contract / holders", "RugCheck + Solana RPC — free", "Helius or another RPC (SOLANA_RPC_URL)", "Public RPC rate-limits holder queries; no history"],
      ["Social (X)", "CSV import", "X API (paid, X_BEARER_TOKEN)", "Metrics are as of measurement time"],
    ];
    clear($("#provider-matrix"), table(["Data", "Default (free)", "Optional upgrade", "Main gap"], matrix.map(r => h("tr", null, r.map(c => h("td", null, c))))));
  }

  // ---------- macro ----------
  async function loadMacro() {
    const node = $("#macro");
    if (state.mode === "sample") { clear(node, empty("Macro context uses live FRED data and is not shown in sample mode.")); return; }
    loading(node, "Loading FRED series…");
    try {
      const m = await api("/api/macro");
      clear(node,
        m.regime_notes.length ? h("ul", { class: "tight" }, m.regime_notes.map(n => h("li", null, n))) : null,
        h("div", { class: "macro-grid" }, m.series.map(s => h("div", { class: "m" },
          h("div", { class: "muted small" }, s.label),
          s.status === "error" ? h("div", null, badge("error"), " ", h("span", { class: "small" }, s.detail)) :
            h("div", null,
              h("span", { class: "v" }, isNum(s.value) ? s.value.toFixed(2) + (s.unit === "%" ? "%" : s.unit === "pp" ? "pp" : "") : "—"), " ",
              h("span", { class: "small " + (isNum(s.change_3m) ? (s.change_3m >= 0 ? "" : "") : "") }, isNum(s.change_3m) ? `${s.change_3m >= 0 ? "+" : ""}${s.change_3m.toFixed(2)} vs 3m ago` : ""),
              s.spark ? Charts.sparkline(s.spark) : null,
              h("div", { class: "muted small" }, "obs ", s.observation_date, " · ", link(s.url, "FRED " + s.id), " ", badge(s.status)))))),
        h("p", { class: "muted small" }, m.caveat));
    } catch (e) { errorBox(node, e.message); }
  }

  // ---------- stocks ----------
  $("#horizon-seg").querySelectorAll(".seg").forEach(b => b.onclick = () => {
    state.horizon = b.dataset.h;
    $("#horizon-seg").querySelectorAll(".seg").forEach(x => x.classList.toggle("active", x === b));
    renderScreen();
  });

  $("#run-screen").onclick = async () => {
    const btn = $("#run-screen"); btn.disabled = true;
    const symbols = $("#tickers").value.split(/[\s,]+/).filter(Boolean);
    try {
      state.screen = await runJob(post("/api/stocks/screen", { symbols }), $("#screen-progress"));
      renderScreen();
    } catch (e) { errorBox($("#screen-table"), e.message); }
    btn.disabled = false;
  };
  $("#analyze-one").onclick = () => { const t = $("#single-ticker").value.trim().toUpperCase(); if (t) loadStock(t); };
  $("#single-ticker").addEventListener("keydown", e => { if (e.key === "Enter") $("#analyze-one").click(); });

  function renderScreen() {
    const s = state.screen, node = $("#screen-table");
    if (!s) return;
    const hz = state.horizon;
    const bySym = Object.fromEntries(s.results.map(r => [r.symbol, r]));
    const ranked = s.rankings[hz].map(x => bySym[x]);
    const unscored = s.results.filter(r => !s.rankings[hz].includes(r.symbol));
    const rows = ranked.map((r, i) => {
      const hh = r.horizons[hz];
      const f = hh.reasons_for[0], a = hh.reasons_against[0];
      return h("tr", { class: "clickable", onclick: () => loadStock(r.symbol) },
        h("td", { class: "num" }, i + 1),
        h("td", null, h("b", null, r.symbol), h("div", { class: "muted small" }, r.name || "")),
        h("td", { class: "num" }, num(hh.score, 1), h("span", { class: "scorebar" }, h("span", { style: `width:${hh.score}%` }))),
        h("td", null, badge(hh.confidence), h("div", { class: "muted small" }, `${Math.round(hh.coverage * 100)}% coverage`)),
        h("td", { class: "small" }, f ? `▲ ${f.factor}: ${f.display}` : "—"),
        h("td", { class: "small" }, a ? `▼ ${a.factor}: ${a.display}` : "—"),
        h("td", { class: "num" }, price(r.price.last), h("div", { class: "small" }, r.price.date, " ", r.price.freshness !== "ok" ? badge(r.price.freshness) : null)),
        h("td", { class: "num" }, usd(r.key.market_cap)), h("td", { class: "num" }, pct(r.key.revenue_growth)),
        h("td", { class: "num" }, signed(r.key.rs_3m)),
        h("td", null, r.status === "partial" ? badge("partial") : badge(r.data_mode === "sample" ? "sample" : "ok")));
    });
    clear(node,
      h("p", { class: "muted small" }, `Ranked by the ${hz}-term score. Click a row for the full report. `, s.disclaimer),
      rows.length ? table(["#", "Ticker", "Score", "Confidence", "Main reason for", "Main reason against", "Price / date", "Mkt cap (est.)", "Rev. growth", "RS 3m", "Data"], rows, [0, 2, 6, 7, 8, 9]) : empty("No ticker could be scored."),
      unscored.length ? h("p", { class: "muted small" }, "Not scored for this horizon (insufficient data): ", unscored.map(r => r.symbol).join(", ")) : null,
      s.errors.length ? h("div", null, h("h3", null, `Failed (${s.errors.length})`), h("ul", { class: "tight small" }, s.errors.map(e => h("li", null, h("b", null, e.symbol), ": ", e.error)))) : null);
  }

  async function loadStock(sym, news) {
    const node = $("#stock-detail");
    loading(node, `Analyzing ${sym}…`);
    node.scrollIntoView({ behavior: "smooth", block: "start" });
    try {
      const r = await api(`/api/stocks/analyze?symbol=${encodeURIComponent(sym)}${news ? "&news=1" : ""}`);
      if (r.status === "error") return clear(node, h("div", { class: "card" }, h("h2", null, sym), h("div", { class: "alert critical" }, r.error), sourcesTable(r.sources)));
      renderStock(node, r);
    } catch (e) { errorBox(node, e.message); }
  }

  function renderStock(node, r) {
    const t = r.technicals, f = r.fundamentals || {};
    const fd = r.fundamentals_detail || {};
    const chartBox = h("div");
    const hzCards = Object.values(r.horizons).map(hh => h("div", { class: "horizon" },
      h("div", { class: "muted small" }, hh.label),
      h("div", null, h("span", { class: "big" }, num(hh.score, 1)), h("span", { class: "muted" }, " / 100 "), badge(hh.confidence)),
      h("div", { class: "muted small" }, "Confidence basis: ", hh.confidence_basis, ". Describes data completeness, not the chance of gains."),
      hh.reasons_for.length ? h("div", null, h("h3", null, "Main reasons for"), h("ul", { class: "tight" }, hh.reasons_for.map(x => h("li", null, `${x.factor}: ${x.display} (+${x.impact} pts)`)))) : null,
      hh.reasons_against.length ? h("div", null, h("h3", null, "Main reasons against"), h("ul", { class: "tight" }, hh.reasons_against.map(x => h("li", null, `${x.factor}: ${x.display} (${x.impact} pts)`)))) : null,
      hh.missing.length ? h("div", { class: "small muted" }, "Missing data: ", hh.missing.join(", ")) : null,
      scenarioBlock(hh.scenarios),
      h("h3", null, "Would invalidate the thesis"), h("ul", { class: "tight small" }, hh.invalidation.map(x => h("li", null, x))),
      h("div", { class: "small" }, h("b", null, "Review / holding horizon: "), hh.review)));
    const factorRows = r.factors.map(x => h("tr", null, h("td", null, x.label), h("td", null, x.group),
      h("td", null, x.display || "—"), h("td", { class: "num" }, x.subscore == null ? "—" : num(x.subscore, 0)),
      h("td", null, badge(x.status === "ok" ? "ok" : x.status === "n/a" ? "n/a" : "missing", x.status === "ok" ? "ok" : x.status === "n/a" ? "estimated" : "missing")),
      h("td", { class: "small muted" }, x.rule, x.note ? " — " + x.note : "")));
    const fRow = (label, key, fmt, detailKey) => {
      const d = fd[detailKey || key];
      return h("tr", null, h("td", null, label), h("td", { class: "num" }, fmt(f[key])), h("td", { class: "small muted" }, d && d.end ? `period ending ${d.end}, filed ${d.filed}` : ""), h("td", { class: "small muted" }, d ? (d.basis || d.concept || "") : ""));
    };
    const news = r.news;
    clear(node, h("div", { class: "card" },
      h("div", { class: "row space" },
        h("div", null, h("h2", null, `${r.symbol} — ${r.name}`),
          h("div", { class: "muted small" }, [r.profile?.exchange, r.sector?.name && `${r.sector.name} (${r.sector.etf})`, r.profile?.sic_description].filter(Boolean).join(" · "))),
        h("div", { class: "num" }, h("div", { class: "big", style: "font-size:22px;font-weight:700" }, price(r.price.last)),
          h("div", { class: "small" }, "close ", r.price.date, " ", badge(r.price.freshness === "ok" ? (r.data_mode === "sample" ? "sample" : "ok") : r.price.freshness)))),
      warnList(r.warnings), chartBox,
      h("h3", null, "Horizon assessments"), h("div", { class: "grid3" }, hzCards),
      h("h3", null, "Factors (all horizons)"), table(["Factor", "Group", "Value", "Sub-score", "Status", "Rule"], factorRows, [3]),
      h("h3", null, "Fundamentals (SEC XBRL, trailing twelve months)"),
      table(["Metric", "Value", "Period", "Basis"], [
        fRow("Revenue (TTM)", "revenue_ttm", usd), fRow("Revenue growth YoY", "revenue_growth", pct, "revenue_growth_yoy"),
        fRow("Net income (TTM)", "net_income_ttm", usd), fRow("Earnings growth YoY", "earnings_growth", pct, "earnings_growth_yoy"),
        fRow("Gross margin", "gross_margin", v => pct(v, 1, false)), fRow("Operating margin", "operating_margin", v => pct(v, 1, false)),
        fRow("Free cash flow (TTM)", "fcf_ttm", usd), fRow("FCF margin", "fcf_margin", v => pct(v, 1, false)),
        fRow("Cash", "cash", usd), fRow("Debt (reported tags)", "debt", usd), fRow("Debt / equity", "debt_to_equity", v => num(v, 2)),
        fRow("Share count change YoY", "share_change_yoy", pct),
        h("tr", null, h("td", null, "Market cap (estimated)"), h("td", { class: "num" }, usd(f.market_cap)), h("td", { colspan: 2, class: "small muted" }, f.market_cap_note || "")),
        h("tr", null, h("td", null, "P/E · P/S · FCF yield (estimated)"), h("td", { class: "num" }, `${num(f.pe, 1)} · ${num(f.ps, 1)} · ${pct(f.fcf_yield, 1, false)}`), h("td", { colspan: 2, class: "small muted" }, "from estimated market cap and TTM figures")),
      ], [1]),
      h("div", { class: "alert" }, h("b", null, "Guidance: "), r.guidance.detail),
      h("div", { class: "grid2" },
        h("div", null, h("h3", null, "Catalysts"), r.catalysts.length ? h("ul", { class: "tight small" }, r.catalysts.map(c => h("li", null, h("b", null, c.date || ""), " ", c.type, ": ", c.detail, " ", c.url ? link(c.url, "[filing]") : "", " ", badge(c.status === "estimated" ? "estimated" : "primary", c.status === "estimated" ? "estimated" : "ok")))) : empty("None found.")),
        h("div", null, h("h3", null, "Major risks (rule-based)"), h("ul", { class: "tight small" }, r.risks.map(x => h("li", null, x))),
          h("h3", null, "Macro sensitivity"), r.macro_sensitivity.length ? h("ul", { class: "tight small" }, r.macro_sensitivity.map(x => h("li", null, x))) : empty("No specific notes."))),
      h("h3", null, "Technicals"),
      h("div", { class: "kv" }, [["RSI(14)", num(t.rsi14, 1)], ["SMA50 / SMA200", `${num(t.sma50)} / ${num(t.sma200)}`], ["MACD hist", num(t.macd_hist, 3)],
        ["ATR(14)", num(t.atr14)], ["Volatility 60d", pct(t.vol60, 0, false)], ["Return 3m / vs SPY", `${pct(t.ret_3m)} / ${pct(t.rs_3m)}`],
        ["12-1 momentum", pct(t.mom_12_1)], ["Max drawdown 1y", pct(t.max_drawdown_1y)], ["Volume 20d/120d", num(t.volume_ratio_20_120)],
        ["Avg $ volume 20d", usd(t.adv20_usd)], ["Sector ETF vs SPY 3m", pct(t.sector_rs_3m)]].map(([k, v]) => h("div", null, h("span", null, k), h("b", null, v)))),
      h("h3", null, "News & tone (GDELT)"),
      news ? newsBlock(news) : h("button", { type: "button", onclick: () => loadStock(r.symbol, true) }, "Load news (slow, rate-limited)"),
      h("h3", null, "Recent filings (primary sources)"),
      r.filings.length ? table(["Form", "Filed", "Period", "8-K items", "Link"], r.filings.map(x => h("tr", null, h("td", null, x.form), h("td", null, x.filed), h("td", null, x.report_date || ""), h("td", { class: "small" }, x.items || ""), h("td", null, link(x.url, "open"))))) : empty("No filings available."),
      h("h3", null, "Sources & timestamps"), sourcesTable(r.sources),
      h("p", { class: "muted small" }, r.disclaimer)));
    const c = r.price.chart;
    Charts.lineChart(chartBox, [{ name: r.symbol, color: "var(--series-1)", points: c.dates.map((d, i) => [Date.parse(d), c.close[i]]) }],
      { yFormat: v => "$" + v.toFixed(2), label: `${r.symbol} adjusted close, last year`, caption: `Adjusted close (splits and dividends), last ${c.dates.length} sessions. Source: ${(r.sources.find(s => s.id === "prices") || {}).name || "prices"}.` });
  }

  function scenarioBlock(sc) {
    if (!sc) return null;
    const rows = [];
    if (sc.volatility) rows.push(h("tr", null, h("td", null, "Volatility band"), h("td", { class: "num" }, price(sc.volatility.bear)), h("td", { class: "num" }, price(sc.volatility.base)), h("td", { class: "num" }, price(sc.volatility.bull))));
    if (sc.fundamental) rows.push(h("tr", null, h("td", null, "Revenue × multiple"), h("td", { class: "num" }, price(sc.fundamental.bear)), h("td", { class: "num" }, price(sc.fundamental.base)), h("td", { class: "num" }, price(sc.fundamental.bull))));
    return h("div", null, h("h3", null, `Scenarios (~${sc.years} yr)`),
      rows.length ? table(["Method", "Bear", "Base", "Bull"], rows, [1, 2, 3]) : empty("Not enough data for scenarios."),
      h("details", { class: "small" }, h("summary", null, "Assumptions"),
        sc.volatility ? h("p", null, sc.volatility.method, ` Volatility used: ${pct(sc.volatility.assumptions.annual_volatility, 0, false)}/yr.`) : null,
        sc.fundamental ? h("div", null, h("p", null, sc.fundamental.method), h("ul", { class: "tight" },
          ["bear", "base", "bull"].map(k => h("li", null, `${k}: ${sc.fundamental[k + "_assumption"]}`)))) : null,
        sc.fundamental_unavailable ? h("p", null, "Fundamental scenario unavailable: ", sc.fundamental_unavailable) : null),
      h("div", { class: "muted small" }, sc.disclaimer));
  }

  function newsBlock(n) {
    if (n.status === "unavailable" || n.status === "sample") return empty(n.note || "News unavailable.");
    return h("div", null,
      n.error ? h("div", { class: "alert" }, "Articles: ", n.error) : null,
      n.tone_error ? h("div", { class: "alert" }, "Tone: ", n.tone_error) : null,
      isNum(n.tone_recent_avg) ? h("p", null, `Average GDELT tone, last 14 points: ${n.tone_recent_avg.toFixed(2)} (negative = negative wording).`) : null,
      n.articles.length ? h("ul", { class: "tight small" }, n.articles.map(a => h("li", null, a.seen || "", " · ", a.domain || "", " · ", link(a.url, a.title || a.url)))) : empty("No articles returned."),
      h("p", { class: "muted small" }, "Query ", n.query, ". ", n.note));
  }

  // ---------- memecoins ----------
  $("#run-discover").onclick = async () => {
    const node = $("#discover-table"); loading(node, "Querying GeckoTerminal and DexScreener…");
    try {
      const d = await api("/api/memecoins/discover");
      const rows = d.tokens.map(t => h("tr", { class: "clickable", onclick: () => loadMeme(t.mint) },
        h("td", null, h("b", null, t.symbol || "?"), h("div", { class: "muted small wrap" }, t.name || "")),
        h("td", { class: "small" }, t.found_via),
        h("td", null, badge(t.exit_risk, t.exit_risk)),
        h("td", { class: "num" }, usd(t.liquidity_usd)), h("td", { class: "num" }, usd(t.market_cap)), h("td", { class: "num" }, usd(t.volume_24h)),
        h("td", { class: "num" }, isNum(t.change_24h) ? h("span", { class: t.change_24h >= 0 ? "pos" : "neg" }, `${t.change_24h > 0 ? "+" : ""}${t.change_24h.toFixed(1)}%`) : "—"),
        h("td", { class: "num" }, isNum(t.age_hours) ? (t.age_hours < 48 ? `${t.age_hours.toFixed(0)} h` : `${(t.age_hours / 24).toFixed(0)} d`) : "—"),
        h("td", { class: "num" }, num(t.prelim_score, 0), h("div", { class: "muted small" }, `${Math.round(t.coverage * 100)}% cov.`)),
        h("td", { class: "num" }, t.bot_signals ? badge(`${t.bot_signals} signal(s)`, "high") : "—")));
      clear(node, d.note ? h("p", { class: "muted small" }, d.note) : null,
        rows.length ? table(["Token", "Found via", "Exit risk", "Liquidity", "Mkt cap", "Vol 24h", "24h", "Pair age", "Prelim. score", "Bot signals"], rows, [3, 4, 5, 6, 7, 8, 9]) : empty("No candidates returned."),
        h("p", { class: "muted small" }, d.disclaimer), h("details", null, h("summary", { class: "small" }, "Sources"), sourcesTable(d.sources)));
    } catch (e) { errorBox(node, e.message); }
  };
  $("#analyze-mint").onclick = () => { const m = $("#mint").value.trim(); if (m) loadMeme(m); };

  async function loadMeme(mint, withX) {
    const node = $("#meme-detail"); loading(node, "Fetching market, contract, holder and price data…");
    node.scrollIntoView({ behavior: "smooth", block: "start" });
    try {
      const r = await api(`/api/memecoins/analyze?mint=${encodeURIComponent(mint)}${withX ? "&x=1" : ""}`);
      if (r.status === "error") return errorBox(node, r.error);
      renderMeme(node, r);
    } catch (e) { errorBox(node, e.message); }
  }

  function renderMeme(node, r) {
    const m = r.market || {}, c = r.contract || {}, ho = r.holders || {}, er = r.exit_risk, sc = r.score;
    const chartBox = h("div");
    const posts = (r.social && r.social.posts) || [];
    const fileIn = h("input", { type: "file", accept: ".csv,text/csv" });
    const upMsg = h("span", { class: "small muted" });
    clear(node,
      h("div", { class: "exitrisk " + er.level },
        h("h2", null, `Liquidity & exit risk: ${er.level.toUpperCase()}`, er.level === "low" ? h("span", { class: "muted small" }, " (relative to other memecoins; total loss is still possible)") : null),
        h("ul", { class: "tight" }, er.reasons.map(x => h("li", null, x))),
        h("div", { class: "kv" }, [["Pool liquidity", usd(m.liquidity_usd)], ["All Solana pairs", usd(m.liquidity_usd_all_pairs)], ["Liquidity / mkt cap", pct(m.liq_to_mcap, 2, false)],
          ["Est. impact, $1k sale", pct(m.sell_impact_1k, 2, false)], ["Est. impact, $10k sale", pct(m.sell_impact_10k, 2, false)],
          ["Freeze authority", c.freeze_authority ? "SET" : (c.status === "ok" ? "none" : "unknown")], ["Mint authority", c.mint_authority ? "SET" : (c.status === "ok" ? "none" : "unknown")]]
          .map(([k, v]) => h("div", null, h("span", null, k), h("b", null, v)))),
        h("div", { class: "muted small" }, er.note || "")),
      h("div", { class: "card" },
        h("div", { class: "row space" },
          h("div", null, h("h2", null, `${r.symbol || "?"} — ${r.name || ""}`), h("div", { class: "muted small wrap" }, "Mint ", r.mint, " · ", link(m.url, "DexScreener"), " · ", link(`https://rugcheck.xyz/tokens/${r.mint}`, "RugCheck"), " · ", link(`https://solscan.io/token/${r.mint}`, "Solscan"))),
          h("div", { class: "num" }, h("div", { style: "font-size:22px;font-weight:700" }, num(sc.score, 1), h("span", { class: "muted", style: "font-size:13px" }, " / 100")), badge(sc.confidence), h("div", { class: "muted small" }, sc.label))),
        sc.capped_for_exit_risk ? h("div", { class: "alert critical" }, `Score capped at 20 because exit risk is critical (uncapped: ${sc.raw_score}).`) : null,
        warnList(r.warnings), chartBox,
        h("div", { class: "kv" }, [["Price", price(m.price_usd)], ["Market cap", usd(m.market_cap)], ["FDV", usd(m.fdv)], ["Volume 24h", usd((m.volume || {}).h24)],
          ["Txns 24h", num(m.txns_24h, 0)], ["Avg trade 24h", usd(m.avg_trade_usd_24h)], ["Buy/sell count ratio", num(m.buy_sell_ratio_24h)], ["Pair created", m.pair_created_at || "—"],
          ["DEX", m.dex || "—"], ["Holders", num(ho.total_holders, 0)], ["Top-10 holders (ex-pools)", isNum(ho.top10_pct_ex_pools) ? ho.top10_pct_ex_pools.toFixed(1) + "%" : "—"], ["Launchpad", c.launchpad || "—"]]
          .map(([k, v]) => h("div", null, h("span", null, k), h("b", null, v)))),
        h("h3", null, "Score factors"),
        table(["Factor", "Value", "Sub-score", "Rule"], r.factors.map(f => h("tr", null, h("td", null, f.label), h("td", null, f.display || "—"), h("td", { class: "num" }, f.subscore == null ? h("span", null, badge("missing")) : num(f.subscore, 0)), h("td", { class: "small muted" }, f.rule))), [2]),
        h("div", { class: "grid2" },
          h("div", null, h("h3", null, "Contract & deployer flags"),
            c.flags && c.flags.length ? h("ul", { class: "tight small" }, c.flags.map(x => h("li", null, badge(x.level, x.level), " ", x.text))) : empty(c.status === "ok" ? "No contract flags raised." : "Contract data unavailable."),
            c.authority_source ? h("div", { class: "muted small" }, "Authorities from: ", c.authority_source) : null,
            c.rugcheck_risks && c.rugcheck_risks.length ? h("details", { class: "small" }, h("summary", null, `RugCheck risk items (${c.rugcheck_risks.length})`), h("ul", { class: "tight" }, c.rugcheck_risks.map(x => h("li", null, `${x.name} (${x.level}): ${x.description || ""}`)))) : null),
          h("div", null, h("h3", null, "Bot / manipulation signals (heuristic)"),
            r.bot_signals.length ? h("ul", { class: "tight small" }, r.bot_signals.map(x => h("li", null, h("b", null, x.signal), ": ", x.detail))) : empty("No on-chain bot heuristic triggered."))),
        h("h3", null, "Holder distribution"),
        ho.status === "ok" ? h("div", null, table(["Holder (owner)", "% supply", "Insider", "Pool/locker", "Label"], ho.rows.slice(0, 12).map(x => h("tr", null,
          h("td", { class: "small wrap" }, link(`https://solscan.io/account/${x.owner}`, (x.owner || "").slice(0, 10) + "…")), h("td", { class: "num" }, isNum(x.pct) ? x.pct.toFixed(2) + "%" : "—"),
          h("td", null, x.insider ? badge("insider", "high") : ""), h("td", null, x.is_pool_or_locker ? "yes" : ""), h("td", { class: "small" }, x.label || ""))), [1]), h("p", { class: "muted small" }, ho.note)) : empty("Holder data unavailable."),
        h("h3", null, "Community & social signals"),
        posts.length ? table(["Post", "Publisher", "Published", "Followers", "Likes / reposts / replies / views", "Measured at", "Metric timing", "Flags"], posts.map(p => h("tr", null,
          h("td", { class: "small wrap" }, link(p.post_url, (p.text || "post").slice(0, 80))), h("td", null, p.publisher || "—"), h("td", { class: "small" }, p.published_at),
          h("td", { class: "num" }, num(p.publisher_followers, 0)), h("td", { class: "num" }, [p.likes, p.reposts, p.replies, p.views].map(v => num(v, 0)).join(" / ")),
          h("td", { class: "small" }, p.measured_at || "unknown", h("div", { class: "muted" }, p.snapshot_source || "")), h("td", { class: "small" }, p.metrics_basis),
          h("td", { class: "small" }, (p.bot_or_spam_flags || []).join("; ") || "—"))), [3, 4]) :
          empty("No social posts loaded. Import a CSV (columns below) or configure the paid X API."),
        r.social && r.social.lead_lag ? leadLagBlock(r.social.lead_lag) : null,
        h("details", { class: "small" }, h("summary", null, "Import posts (CSV)"),
          h("p", null, "Columns: ", h("code", null, (r.social?.csv_columns || []).join(",")), ". Timestamps ISO-8601 UTC. ",
            "Set measured_at to when you recorded the metrics; the dashboard never treats them as at-publication values unless measured within 1 hour."),
          h("div", { class: "row" }, fileIn, h("button", { type: "button", onclick: async () => {
            if (!fileIn.files[0]) return; upMsg.textContent = "uploading…";
            try { const res = await post(`/api/memecoins/social?mint=${encodeURIComponent(r.mint)}`, await fileIn.files[0].text(), true); upMsg.textContent = res.ok ? `${res.rows} rows saved` : res.error; if (res.ok) loadMeme(r.mint); } catch (e) { upMsg.textContent = e.message; }
          } }, "Upload"), upMsg),
          state.status?.keys?.X_BEARER_TOKEN ? h("button", { type: "button", onclick: () => loadMeme(r.mint, true) }, "Fetch recent X posts (paid API)") : null),
        h("div", { class: "grid2" },
          h("div", null, h("h3", null, "Observed events / catalysts"), r.catalysts.length ? h("ul", { class: "tight small" }, r.catalysts.map(x => h("li", null, x.date ? h("b", null, x.date + " ") : "", x.event, " (", x.source, ")"))) : empty("None.")),
          h("div", null, h("h3", null, "Would invalidate interest"), h("ul", { class: "tight small" }, r.invalidation.map(x => h("li", null, x))), h("p", { class: "small" }, h("b", null, "Horizon: "), r.horizon))),
        h("h3", null, "Not available"), h("ul", { class: "tight small muted" }, r.unavailable.map(x => h("li", null, x))),
        h("h3", null, "Sources & timestamps"), sourcesTable(r.sources),
        h("p", { class: "muted small" }, r.disclaimer)));
    const ch = r.chart || {};
    Charts.lineChart(chartBox, [{ name: r.symbol || "price", color: "var(--series-1)", points: (ch.t || []).map((t, i) => [t * 1000, ch.close[i]]) }],
      { yFormat: v => v >= 1 ? "$" + v.toFixed(2) : "$" + v.toPrecision(3), empty: "No price history (GeckoTerminal unavailable or pool not indexed).", label: "hourly close", caption: "Hourly close of the main pool, USD (GeckoTerminal)." });
  }

  function leadLagBlock(ll) {
    if (ll.status !== "ok") return h("p", { class: "muted small" }, "Post timing vs price: ", ll.note);
    return h("div", null, h("h3", null, "Post timing vs price (association only)"),
      h("div", { class: "kv" }, [["Posts with price coverage", ll.n_posts], ["Avg 24h change BEFORE post", pct(ll.avg_before_24h)], ["Avg 24h change AFTER post", pct(ll.avg_after_24h)], ["Avg 24h change, any time", pct(ll.baseline_avg_24h)]]
        .map(([k, v]) => h("div", null, h("span", null, k), h("b", null, v)))),
      h("div", { class: "alert" }, ll.interpretation));
  }

  // ---------- backtests ----------
  $("#run-bt-stocks").onclick = async () => {
    const btn = $("#run-bt-stocks"); btn.disabled = true;
    const syms = $("#bt-tickers").value.split(/[\s,]+/).filter(Boolean);
    try {
      const r = await runJob(post("/api/backtest/stocks", { horizon: $("#bt-horizon").value, include_fundamentals: $("#bt-fund").checked, symbols: syms.length ? syms : null }), $("#bt-progress"));
      renderBacktest(r); loadHistory();
    } catch (e) { errorBox($("#bt-result"), e.message); }
    btn.disabled = false;
  };
  $("#run-bt-meme").onclick = async () => {
    const btn = $("#run-bt-meme"); btn.disabled = true;
    try {
      const r = await runJob(post("/api/backtest/memecoins", { universe: $("#bt-meme-universe").value }), $("#bt-progress"));
      renderBacktest(r); loadHistory();
    } catch (e) { errorBox($("#bt-result"), e.message); }
    btn.disabled = false;
  };

  function mrow(name, m) {
    if (!m) return h("tr", null, h("td", null, name), h("td", { colspan: 6, class: "muted" }, "unavailable"));
    return h("tr", null, h("td", null, name), h("td", { class: "num" }, signed(m.total_return)), h("td", { class: "num" }, pct(m.cagr)),
      h("td", { class: "num" }, pct(m.max_drawdown)), h("td", { class: "num" }, m.hit_rate == null ? "—" : pct(m.hit_rate, 0, false)),
      h("td", { class: "num" }, m.trades == null ? "—" : m.trades), h("td", { class: "num" }, m.sharpe_rf0 == null ? "—" : num(m.sharpe_rf0, 2)));
  }

  function renderBacktest(r) {
    const node = $("#bt-result");
    if (!r || r.status !== "ok") return errorBox(node, (r && r.error) || "backtest failed");
    const s = r.survivorship;
    const periodTables = ["train", "validation", "test"].map(p => {
      const P = r.periods[p];
      const bhKey = r.kind === "stocks" ? "baseline_buy_hold_benchmark" : "baseline_buy_hold_SOL";
      const bh = P[bhKey];
      const rows = [mrow("Strategy", P.strategy.metrics),
        mrow(r.kind === "stocks" ? "Buy & hold benchmark" : "Buy & hold SOL", bh && !bh.error ? { total_return: bh.total_return, cagr: bh.cagr, max_drawdown: bh.max_drawdown } : null),
        mrow("Equal-weight universe", P.baseline_equal_weight_universe.metrics)];
      if (P.baseline_momentum_12_1) rows.push(mrow("12-1 momentum", P.baseline_momentum_12_1.metrics));
      const box = h("div");
      const card = h("div", { class: "horizon" }, h("h3", null, `${p[0].toUpperCase() + p.slice(1)} · ${P.range[0]} → ${P.range[1]}`, p === "test" ? " (locked, run once)" : ""),
        table(["", "Total", "CAGR", "Max DD", "Hit rate", "Trades", "Sharpe"], rows, [1, 2, 3, 4, 5, 6]), box,
        P.strategy.diagnostics ? h("div", { class: "muted small" }, `Avg eligible ${num(P.strategy.diagnostics.avg_eligible, 1)}, fill ratio ${pct(P.strategy.diagnostics.avg_fill_ratio, 0, false)}, skipped for liquidity ${P.strategy.diagnostics.skipped_for_liquidity}, data-ended trades ${P.strategy.diagnostics.data_ended_trades}`) : null);
      const series = [{ name: "Strategy", color: "var(--series-1)", points: (P.strategy.equity || []).map(([d, v]) => [Date.parse(d), v]) }];
      if (bh && bh.equity) series.push({ name: r.kind === "stocks" ? "Benchmark" : "SOL", color: "var(--series-2)", points: bh.equity.map(([d, v]) => [Date.parse(d), v]) });
      series.push({ name: "Equal weight", color: "var(--series-3)", points: (P.baseline_equal_weight_universe.equity || []).map(([d, v]) => [Date.parse(d), v]) });
      if (P.baseline_momentum_12_1) series.push({ name: "12-1 momentum", color: "var(--series-4)", points: (P.baseline_momentum_12_1.equity || []).map(([d, v]) => [Date.parse(d), v]) });
      setTimeout(() => Charts.lineChart(box, series, { height: 200, baseline: 1, yFormat: v => v.toFixed(2) + "x", label: `${p} equity curves` }), 0);
      return card;
    });
    const cs = r.case_studies;
    clear(node, h("div", { class: "card" },
      h("h2", null, `${r.kind === "stocks" ? "Stock" : "Memecoin"} backtest ${r.horizon ? "· " + r.horizon + " horizon" : ""} `, badge(r.data_mode === "sample" ? "sample" : "live")),
      h("div", { class: "muted small" }, `Generated ${r.generated_at}. `, r.saved_as ? `Saved as ${r.saved_as}.` : ""),
      h("div", { class: "alert " + (s.survivorship_biased ? "critical" : "ok") }, h("b", null, s.survivorship_biased ? "Survivorship bias: " : "Survivorship: "), s.statement),
      r.test_run && r.test_run.warning ? h("div", { class: "alert critical" }, h("b", null, "Test-period reuse: "), r.test_run.warning) : null,
      h("div", { class: "kv" }, [["Universe requested", r.universe.requested], ["Loaded with data", r.universe.loaded], ["Failed to load", r.universe.failures.length],
        ["Assets whose data ended", s.assets_whose_data_ended], ["Chosen params (on train)", JSON.stringify(r.tuning.chosen)], ["Selection metric", r.tuning.metric || "—"]]
        .map(([k, v]) => h("div", null, h("span", null, k), h("b", { class: "wrap" }, String(v))))),
      h("div", { class: "periods" }, periodTables),
      h("h3", null, "Research-target case studies"),
      h("div", { class: "alert " + (cs.met ? "ok" : "") }, cs.statement),
      cs.cases.length ? h("details", null, h("summary", { class: "small" }, `Show ${Math.min(cs.cases.length, 200)} case(s)`), table(["Asset", "Gain", "From", "To", "Data ended"], cs.cases.map(x => h("tr", null, h("td", null, x.symbol), h("td", { class: "num" }, pct(x.gain, 0)), h("td", null, x.from), h("td", null, x.to), h("td", null, x.data_ended ? "yes" : ""))), [1])) : null,
      h("details", null, h("summary", { class: "small" }, "Parameter grid evaluated on train"), table(["Params", "Train metric", "Train total return"], r.tuning.grid.map(g => h("tr", null, h("td", null, JSON.stringify(g.params)), h("td", { class: "num" }, num(g.train_metric, 2)), h("td", { class: "num" }, pct(g.train_total_return)))), [1, 2])),
      r.universe.failures.length ? h("details", null, h("summary", { class: "small" }, `Load failures (${r.universe.failures.length})`), h("ul", { class: "tight small" }, r.universe.failures.map(f => h("li", null, (f.symbol || f.pool) + ": " + f.error)))) : null,
      h("h3", null, "Limitations"), h("ul", { class: "tight small" }, r.limitations.map(x => h("li", null, x))),
      h("p", { class: "muted small" }, r.disclaimer)));
  }

  async function loadHistory() {
    const node = $("#bt-history");
    try {
      const d = await fetch("/api/backtest/history").then(r => r.json());
      clear(node,
        d.runs.length ? table(["Saved run", "Kind", "Mode", "Assets", "Test total return", "Survivorship-biased"], d.runs.map(x => h("tr", { class: "clickable", onclick: async () => renderBacktest(await fetch(`/api/backtest/load?file=${encodeURIComponent(x.file)}`).then(r => r.json())) },
          h("td", { class: "small" }, x.file), h("td", null, `${x.kind}${x.horizon ? " · " + x.horizon : ""}`), h("td", null, badge(x.data_mode === "sample" ? "sample" : "live")), h("td", { class: "num" }, x.loaded),
          h("td", { class: "num" }, signed(x.test_total_return)), h("td", null, x.survivorship_biased ? badge("yes", "high") : badge("no", "ok")))), [3, 4]) : empty("No saved runs yet."),
        h("h3", null, "Test-period log"), h("p", { class: "muted small" }, "Every evaluation of a locked test period is appended here, so repeated peeking is visible."),
        d.test_period_log.length ? table(["Ran at", "Experiment", "Params", "Test period", "Total return"], d.test_period_log.slice().reverse().map(x => h("tr", null, h("td", { class: "small" }, x.ran_at), h("td", { class: "small wrap" }, x.experiment.slice(0, 60)), h("td", { class: "small" }, JSON.stringify(x.params)), h("td", { class: "small" }, x.test_period.join(" → ")), h("td", { class: "num" }, signed(x.total_return)))), [4]) : empty("No test-period runs yet."));
    } catch (e) { errorBox(node, e.message); }
  }

  // ---------- imports ----------
  $("#imp-go").onclick = async () => {
    const sym = $("#imp-symbol").value.trim().toUpperCase(), f = $("#imp-file").files[0], out = $("#imp-result");
    if (!sym || !f) return clear(out, h("div", { class: "alert" }, "Choose a ticker and a CSV file."));
    try {
      const r = await post(`/api/import/prices?symbol=${encodeURIComponent(sym)}`, await f.text(), true);
      clear(out, r.ok ? h("div", { class: "alert ok" }, `Imported ${r.rows} rows for ${r.symbol} (${r.first} → ${r.last}). They are labeled “import” wherever used.`) : h("div", { class: "alert critical" }, r.error));
      await loadStatus(); renderStatus();
    } catch (e) { clear(out, h("div", { class: "alert critical" }, e.message)); }
  };

  // ---------- boot ----------
  loadStatus().then(loadMacro);
})();
