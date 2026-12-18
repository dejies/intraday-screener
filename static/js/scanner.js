// Intraday signals (screener/signal_scanner/): the 📡 Signals control in the header and its floating window.
// The control opens a small menu: the ON / OFF switch, Start, Stop, Restart, Open scanner window and the status. The
// window has five tabs (Bullish confirmed, Bearish confirmed, Developing bullish, Developing bearish, Signal history),
// a symbol search, pattern and timeframe filters, the candle sizes scanned, and its own Start / Stop / Restart /
// Refresh. Closing the window doesn't stop the scanner; it keeps scanning while it is ON, and reopening shows the
// latest results. The table is patched in place: new rows are added, rows that stopped qualifying removed, and only
// cells whose text changed are rewritten, so the selected row and the scroll position stay. Click a header to sort
// (score, highest first, by default); double-click a row to open the stock's chart. I opens / closes the window.
(() => {
  const chip = document.getElementById("scannerChip");
  if (!chip) return;
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
  };
  const fix = (v, d = 2) => (v === null || v === undefined || Number.isNaN(Number(v))) ? "—"
    : Number(v).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d });
  const sgn = (v, d = 2, suf = "") => (v === null || v === undefined) ? "—"
    : `<span class="${v > 0 ? "up" : v < 0 ? "down" : ""}">${v > 0 ? "+" : ""}${fix(v, d)}${suf}</span>`;
  const STATES = { DISABLED: "OFF", INITIALIZING: "starting…", RUNNING: "running", STOPPING: "stopping…", STOPPED: "stopped", ERROR: "error" };
  const TABS = [["bull", "Bullish confirmed"], ["bear", "Bearish confirmed"], ["dev_bull", "Developing bullish"],
    ["dev_bear", "Developing bearish"], ["history", "Signal history"]];
  const POLL_MS = 2500, STATUS_MS = 5000, HISTORY_MS = 30000;

  // ---------------------------------------------------------------- columns
  const tfText = (r) => `${r.timeframe}m <span class="muted">${esc(r.candle || "")}</span>`;
  const pat = (r) => `${esc(r.pattern || "—")}${r.patterns_more && r.patterns_more.length ? ` <span class="muted" title="${esc(r.patterns_more.join(", "))}">+${r.patterns_more.length}</span>` : ""}`;
  const emaText = (r) => r.ema ? `<span class="${r.ema === "bullish" ? "up" : r.ema === "bearish" ? "down" : ""}">${esc(r.ema)}</span>${r.ema200 ? `<br><span class="muted">${esc(r.ema200)}</span>` : ""}` : "—";
  const rsTitle = (r, k) => {
    const p = r.rs || {};
    return ["60m", "day", "5d"].map((h) => `${h}: ${p[h] && p[h][k] !== null && p[h][k] !== undefined ? (p[h][k] > 0 ? "+" : "") + Number(p[h][k]).toFixed(2) : "no data"}`).join(" · ")
      + (k === "vs_sector" && r.benchmark ? ` (vs ${r.benchmark})` : "") + (r.quadrant ? ` — ${r.quadrant}` : "");
  };
  const catText = (r) => `<span class="sg-cat ${esc(String(r.category || "").toLowerCase())}">${esc(r.category || "—")}</span>`;
  const LIVE = [
    ["symbol", "Symbol", (r) => `<span class="sym">${esc(r.symbol)}</span>`, (r) => r.symbol],
    ["company", "Company Name", (r) => `<span class="sg-co" title="${esc(r.company || "")}">${esc(r.company || "—")}</span>`, (r) => r.company || ""],
    ["ltp", "LTP", (r) => fix(r.ltp), (r) => r.ltp],
    ["chg_pct", "Change %", (r) => sgn(r.chg_pct, 2, "%"), (r) => r.chg_pct],
    ["pattern", "Pattern", pat, (r) => r.pattern || ""],
    ["timeframe", "Timeframe", tfText, (r) => r.timeframe * 1e4 + (r.candle_ts ? Number(r.candle_ts.slice(11, 13) + r.candle_ts.slice(14, 16)) : 0)],
    ["rvol", "RVOL", (r) => r.rvol === null || r.rvol === undefined ? "—" : `${fix(r.rvol)}×`, (r) => r.rvol],
    ["macd", "MACD", (r) => `<span class="sg-macd" title="MACD ${fix(r.macd_value, 3)} · signal ${fix(r.macd_signal, 3)} · histogram ${fix(r.macd_hist, 3)}">${esc(r.macd || "—")}</span>`, (r) => r.macd_hist],
    ["rsi", "RSI", (r) => fix(r.rsi, 1), (r) => r.rsi],
    ["adx", "ADX", (r) => `<span title="${esc(r.trend || "")}">${fix(r.adx, 1)}</span>`, (r) => r.adx],
    ["plus_di", "+DI", (r) => fix(r.plus_di, 1), (r) => r.plus_di],
    ["minus_di", "−DI", (r) => fix(r.minus_di, 1), (r) => r.minus_di],
    ["vwap", "VWAP", (r) => `${fix(r.vwap)} <span class="muted">${r.vwap_diff_pct === null || r.vwap_diff_pct === undefined ? "" : (r.vwap_diff_pct > 0 ? "+" : "") + fix(r.vwap_diff_pct) + "%"}</span>`, (r) => r.vwap_diff_pct],
    ["ema", "EMA", emaText, (r) => r.ema || ""],
    ["rs_nifty", "RS Nifty", (r) => `<span title="${esc(rsTitle(r, "vs_nifty"))}">${sgn(r.rs_nifty)}</span>`, (r) => r.rs_nifty],
    ["rs_sector", "RS Sector", (r) => `<span title="${esc(rsTitle(r, "vs_sector"))}">${sgn(r.rs_sector)}</span>`, (r) => r.rs_sector],
    ["score", "Score", (r) => `<b>${esc(r.score)}</b>`, (r) => r.score],
    ["category", "Signal", catText, (r) => r.score],
    ["time", "Timestamp", (r) => esc(r.time || ""), (r) => r.time || ""],
  ];
  // what a developing setup still needs, short ("RSI < 50"; the reading itself is in its own column, the full
  // text on hover): the mandatory conditions that haven't passed, from the row's condition list
  const need = (c) => `${/[A-Z]{2,}/.test(c.need) ? c.need : `${c.label} ${c.need}`}${c.passed === null ? " (no data yet)" : ""}`;
  const pending = (r) => (r.conditions || []).filter((c) => c.mandatory && c.passed !== true);
  const MISSING = ["missing", "Still pending", (r) => {
    const p = pending(r);
    return p.length ? `<span class="sg-miss" title="${esc((r.missing || []).join("\n"))}">${p.map((c) => esc(need(c))).join("<br>")}</span>` : "—";
  }, (r) => pending(r).length];
  const DEV = [...LIVE.slice(0, 6), MISSING, ...LIVE.slice(6)];                   // after Pattern and Timeframe
  const COLS = { bull: LIVE, bear: LIVE, dev_bull: DEV, dev_bear: DEV };
  const HCOLS = [
    ["signal_timestamp", "Time", (r) => esc(String(r.signal_timestamp || "").slice(11, 19)), (r) => r.signal_timestamp],
    ["symbol", "Symbol", (r) => `<span class="sym">${esc(r.symbol)}</span>`, (r) => r.symbol],
    ["company_name", "Company Name", (r) => `<span class="sg-co" title="${esc(r.company_name || "")}">${esc(r.company_name || "—")}</span>`, (r) => r.company_name || ""],
    ["direction", "Direction", (r) => `<span class="${r.direction === "bullish" ? "up" : "down"}">${r.direction === "bullish" ? "▲ bullish" : "▼ bearish"}</span>`, (r) => r.direction],
    ["pattern_name", "Pattern", (r) => esc(r.pattern_name), (r) => r.pattern_name],
    ["timeframe", "Timeframe", (r) => `${r.timeframe}m <span class="muted">${esc(String(r.candle_timestamp || "").slice(11, 16))}</span>`, (r) => r.timeframe],
    ["ltp", "LTP then", (r) => fix(r.ltp), (r) => r.ltp],
    ["rvol", "RVOL", (r) => r.rvol === null ? "—" : `${fix(r.rvol)}×`, (r) => r.rvol],
    ["rsi", "RSI", (r) => fix(r.rsi, 1), (r) => r.rsi],
    ["adx", "ADX", (r) => fix(r.adx, 1), (r) => r.adx],
    ["vwap", "VWAP", (r) => fix(r.vwap), (r) => r.vwap],
    ["ema_alignment", "EMA", (r) => esc(r.ema_alignment || "—"), (r) => r.ema_alignment || ""],
    ["rs_nifty", "RS Nifty", (r) => sgn(r.rs_nifty), (r) => r.rs_nifty],
    ["rs_sector", "RS Sector", (r) => sgn(r.rs_sector), (r) => r.rs_sector],
    ["signal_score", "Score", (r) => `<b>${esc(r.signal_score)}</b>`, (r) => r.signal_score],
    ["signal_category", "Signal", (r) => catText({ category: r.signal_category }), (r) => r.signal_score],
  ];

  // ---------------------------------------------------------------- state
  const S = {
    open: store.get("sgOpen") === "1", tab: store.get("sgTab") || "bull", status: null, view: null, rev: null,
    history: null, historyAt: 0, historyDay: "", selected: null, sort: {}, q: "", pattern: "", tf: "", busy: false,
    statusTimer: null, viewTimer: null, message: "",
  };
  if (!TABS.some(([k]) => k === S.tab)) S.tab = "bull";
  try { S.sort = JSON.parse(store.get("sgSort") || "{}") || {}; } catch { S.sort = {}; }
  const stats = { added: 0, removed: 0, cells: 0, moved: 0, renders: 0 };     // read by the UI test

  // ---------------------------------------------------------------- the header menu
  const menu = document.createElement("div");
  menu.id = "scannerMenu"; menu.className = "menu sgm"; menu.hidden = true;
  menu.setAttribute("role", "menu"); menu.setAttribute("aria-label", "Intraday signal scanner");
  menu.innerHTML = `
    <div class="menu-label">Intraday signal scanner</div>
    <label class="sg-switch" title="ON: the scanner runs (and starts with the app). OFF: it stops and frees its resources; saved signals stay">
      <input type="checkbox" id="sgmOn" role="menuitemcheckbox"> <span>Intraday Signal Scanner: <b id="sgmOnText">OFF</b></span></label>
    <button id="sgmStart" role="menuitem">▶ Start scanner</button>
    <button id="sgmStop" role="menuitem">■ Stop scanner</button>
    <button id="sgmRestart" role="menuitem">↻ Restart scanner</button>
    <div class="menu-sep" role="separator"></div>
    <button id="sgmOpen" role="menuitem">Open scanner window <span class="muted">(I)</span></button>
    <div class="sgm-status" id="sgmStatus" aria-live="polite"></div>`;
  document.body.appendChild(menu);
  const $m = (id) => menu.querySelector(`#${id}`);
  function placeMenu() {
    const r = chip.getBoundingClientRect();
    menu.style.top = `${Math.round(r.bottom + 6)}px`;
    menu.style.right = `${Math.max(8, Math.round(window.innerWidth - r.right))}px`;
  }
  function setMenu(open) {
    menu.hidden = !open;
    chip.setAttribute("aria-expanded", String(open));
    if (open) { placeMenu(); renderStatus(); }
  }
  chip.addEventListener("click", () => setMenu(menu.hidden));
  document.addEventListener("pointerdown", (e) => {
    if (!menu.hidden && !menu.contains(e.target) && !chip.contains(e.target)) setMenu(false);
  }, true);
  window.addEventListener("resize", () => { if (!menu.hidden) placeMenu(); });

  // ---------------------------------------------------------------- the window
  const win = document.createElement("section");
  win.id = "sgWin"; win.className = "sgw"; win.hidden = !S.open;
  win.setAttribute("aria-label", "Intraday signals");
  win.innerHTML = `
    <div class="sgw-head" id="sgHead" title="Drag to move">
      <span class="sgw-title">📡 Intraday signals</span>
      <span class="sgw-counts" id="sgCounts"></span>
      <button class="sgw-icon" id="sgClose" title="Close the window (the scanner keeps running) — I">×</button>
    </div>
    <div class="sgw-body" id="sgBody">
      <div class="sg-bar">
        <label class="sg-switch" title="ON / OFF (saved)"><input type="checkbox" id="sgOn"> <b id="sgOnText">OFF</b></label>
        <button id="sgStart" title="Start scanning">▶ Start</button>
        <button id="sgStop" title="Stop scanning (stays ON; results kept until you start again)">■ Stop</button>
        <button id="sgRestart" title="Restart the scanner only (the app and its feed keep running)">↻ Restart</button>
        <button id="sgRefresh" title="Check every stock again now">⟳ Refresh</button>
        <span id="sgState" class="sg-state"></span>
        <span id="sgLast" class="muted"></span>
      </div>
      <div class="sg-bar sg-filters">
        <span class="muted">Candles:</span><span id="sgTfs" class="sg-tfs"></span>
        <input id="sgSearch" type="search" placeholder="Symbol" autocomplete="off" spellcheck="false" aria-label="Filter by symbol">
        <select id="sgPattern" aria-label="Filter by pattern"><option value="">All patterns</option></select>
        <select id="sgTf" aria-label="Filter by timeframe"><option value="">All timeframes</option></select>
        <input id="sgDay" type="date" title="Signal history: the session to show" hidden>
        <span id="sgInfo" class="muted"></span>
      </div>
      <nav class="tabs sg-tabs" role="tablist" id="sgTabs"></nav>
      <div id="sgMsg" class="sg-msg" hidden></div>
      <div class="table-wrap sg-table" id="sgWrap"><table id="sgTable"><thead></thead><tbody></tbody></table></div>
      <p class="muted sg-note" id="sgNote"></p>
    </div>`;
  document.body.appendChild(win);
  const $w = (id) => win.querySelector(`#${id}`);
  const table = $w("sgTable"), thead = table.tHead, tbody = table.tBodies[0];
  const fw = window.FloatWin ? window.FloatWin(win, $w("sgHead"), $w("sgBody"), { key: "sgPos", side: "right", ignore: "#sgClose", initial: { x: 16, top: 70 }, maxShare: 0.8 }) : { place() {}, raise() {}, justDragged: () => false };

  function setOpen(v) {
    S.open = v; store.set("sgOpen", v ? "1" : "0");
    win.hidden = !v;
    if (v) { fw.place(); fw.raise(); loadView(true); startView(); } else stopView();
  }
  $w("sgClose").addEventListener("click", () => setOpen(false));
  $m("sgmOpen").addEventListener("click", () => { setMenu(false); setOpen(true); });
  document.addEventListener("keydown", (e) => {
    const t = e.target;
    if (t && (t.isContentEditable || ["INPUT", "SELECT", "TEXTAREA"].includes(t.tagName))) return;
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.key === "i" || e.key === "I") setOpen(!S.open);
  });

  // ---------------------------------------------------------------- server calls
  async function post(path, body) {
    const res = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
    const out = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(out.error || (out.errors && Object.values(out.errors).join("; ")) || `HTTP ${res.status}`);
    return out;
  }
  async function action(name) {
    if (S.busy) return;
    S.busy = true; S.message = ""; renderStatus();
    try {
      S.status = await post(`/api/scanner/${name}`);
      if (name === "disable") { S.view = null; S.rev = null; }
    } catch (e) { S.message = `${name}: ${e.message}`; }
    finally { S.busy = false; renderStatus(); loadView(true); }
  }
  for (const [id, name] of [["sgmStart", "start"], ["sgmStop", "stop"], ["sgmRestart", "restart"], ["sgStart", "start"],
    ["sgStop", "stop"], ["sgRestart", "restart"], ["sgRefresh", "refresh"]]) {
    (menu.querySelector(`#${id}`) || win.querySelector(`#${id}`)).addEventListener("click", () => action(name));
  }
  for (const id of ["sgmOn", "sgOn"]) {
    const el = menu.querySelector(`#${id}`) || win.querySelector(`#${id}`);
    el.addEventListener("change", () => action(el.checked ? "enable" : "disable"));
  }
  async function loadStatus() {
    try {
      const res = await fetch("/api/scanner/status", { cache: "no-store" });
      if (res.status === 404) { chip.hidden = true; return; }         // a server without the scanner
      S.status = await res.json();
    } catch { /* keep the last one */ }
    renderStatus();
  }
  async function loadView(force = false) {
    if (!S.open) return;
    if (S.tab === "history") { await loadHistory(force); return; }
    try {
      const res = await fetch(`/api/scanner${!force && S.rev !== null ? `?rev=${S.rev}` : ""}`, { cache: "no-store" });
      const v = await res.json();
      if (v.status) S.status = v.status;
      if (!v.unchanged) { S.view = v; S.rev = v.rev; }
    } catch (e) { S.message = `Couldn't load the signals: ${e}`; }
    renderStatus();
    render();
  }
  async function loadHistory(force) {
    if (!force && Date.now() - S.historyAt < HISTORY_MS) { render(); return; }
    const day = $w("sgDay").value || S.historyDay;
    try {
      const res = await fetch(`/api/scanner/history${day ? `?day=${encodeURIComponent(day)}` : ""}`, { cache: "no-store" });
      S.history = await res.json();
      S.historyAt = Date.now();
      if (!day && S.history.days && S.history.days.length) { S.historyDay = S.history.days[0].day; $w("sgDay").value = S.historyDay; return loadHistory(true); }
    } catch (e) { S.message = `Couldn't load the signal history: ${e}`; }
    render();
  }
  $w("sgDay").addEventListener("change", () => loadHistory(true));
  function startView() { if (!S.viewTimer) S.viewTimer = setInterval(() => { if (!document.hidden && S.open) loadView(); }, POLL_MS); }
  function stopView() { clearInterval(S.viewTimer); S.viewTimer = null; }

  // ---------------------------------------------------------------- status (chip, menu, window bar)
  function renderStatus() {
    const st = S.status || { state: "DISABLED", enabled: false };
    const c = st.counts || {};
    const on = !!st.enabled, state = st.state || "DISABLED";
    const n = (c.bull || 0) + (c.bear || 0), d = (c.dev_bull || 0) + (c.dev_bear || 0);
    let text = `Signals: ${STATES[state] || state}`;
    if (state === "RUNNING") text = `Signals: <span class="up">▲${c.bull || 0}</span> <span class="down">▼${c.bear || 0}</span>${d ? ` <span class="muted">· ${d} dev.</span>` : ""}`;
    chip.querySelector("#scannerChipText").innerHTML = text;
    chip.className = `badge-btn sg-chip s-${state.toLowerCase()}`;
    chip.title = `Intraday signal scanner: ${STATES[state] || state}${st.error ? ` — ${st.error}` : ""}. Click for ON / OFF, start, stop, restart and its window (I).`;
    for (const [sw, lbl] of [[$m("sgmOn"), $m("sgmOnText")], [$w("sgOn"), $w("sgOnText")]]) { sw.checked = on; lbl.textContent = on ? "ON" : "OFF"; sw.disabled = S.busy || st.available === false; }
    const running = state === "RUNNING" || state === "INITIALIZING";
    for (const id of ["sgmStart", "sgStart"]) (menu.querySelector(`#${id}`) || win.querySelector(`#${id}`)).disabled = S.busy || running || st.available === false;
    for (const id of ["sgmStop", "sgStop"]) (menu.querySelector(`#${id}`) || win.querySelector(`#${id}`)).disabled = S.busy || !(running || state === "ERROR");
    for (const id of ["sgmRestart", "sgRestart"]) (menu.querySelector(`#${id}`) || win.querySelector(`#${id}`)).disabled = S.busy || !on;
    $w("sgRefresh").disabled = S.busy || state !== "RUNNING";
    const uni = st.universe || {};
    const lines = [`<b class="sg-st s-${state.toLowerCase()}">${esc(STATES[state] || state)}</b>`];
    if (st.error && state === "ERROR") lines.push(`<span class="down">${esc(st.error)}</span> — Restart to retry`);
    if (st.reason) lines.push(esc(st.reason));
    if (uni.size) lines.push(`${uni.size} stocks (${esc((uni.indices || []).join(", "))}), ${st.eligible ?? 0} under ₹${Number((st.config || {}).max_price || 0).toLocaleString("en-IN")}`);
    if (st.last_scan) lines.push(`last check ${esc(String(st.last_scan).slice(11))}${st.cycle_ms !== null && st.cycle_ms !== undefined ? ` (${st.cycle_ms} ms)` : ""}`);
    if (st.last_candle) lines.push(Object.entries(st.last_candle).map(([tf, t]) => `${tf}m candle ${t || "— (none completed yet today)"}${st.evaluated && st.evaluated[tf] !== undefined ? `: ${st.evaluated[tf]} stocks` : ""}`).join(" · "));
    if (st.waiting) lines.push(`${st.waiting} waiting for their candle's data`);
    if (st.history_short) lines.push(`${st.history_short} with a short history${st.history_fetch ? "" : " (Settings → Signal scanner → fill missing history)"}`);
    if (st.errors) lines.push(`<span class="down">${st.errors} errors</span>${st.last_error ? `: ${esc(st.last_error)}` : ""}`);
    if (uni.notes && uni.notes.length) lines.push(...uni.notes.map((x) => `<span class="warn">${esc(x)}</span>`));
    if (S.message) lines.push(`<span class="down">${esc(S.message)}</span>`);
    $m("sgmStatus").innerHTML = lines.join("<br>");
    $w("sgState").innerHTML = lines[0];
    $w("sgLast").innerHTML = lines.slice(1, 4).join(" · ");
    $w("sgCounts").innerHTML = state === "RUNNING" || n || d
      ? `<span class="up">▲ ${c.bull || 0}</span> <span class="down">▼ ${c.bear || 0}</span> <span class="muted">developing ${c.dev_bull || 0} / ${c.dev_bear || 0}</span>`
      : `<span class="muted">${esc(STATES[state] || state)}</span>`;
    const msg = $w("sgMsg");
    const showMsg = (state === "ERROR" && st.error) || S.message || st.reason;
    msg.hidden = !showMsg;
    if (showMsg) msg.innerHTML = esc(S.message || (state === "ERROR" ? `The scanner stopped: ${st.error}. Restart to try again; the rest of the dashboard is unaffected.` : st.reason));
    renderTfs(st.config || {});
  }

  // ---------------------------------------------------------------- the candle sizes scanned (a setting)
  let tfsKey = "";
  function renderTfs(cfg) {
    const all = cfg.all_timeframes || [5, 15, 30, 60], on = cfg.timeframes || [];
    const key = `${all}|${on}|${S.busy}`;
    if (key === tfsKey) return;
    tfsKey = key;
    $w("sgTfs").innerHTML = all.map((t) => `<label title="Scan ${t}-minute candles"><input type="checkbox" value="${t}" ${on.includes(t) ? "checked" : ""} ${S.busy ? "disabled" : ""}> ${t}m</label>`).join("");
    const sel = $w("sgTf"), cur = S.tf;
    sel.innerHTML = `<option value="">All timeframes</option>` + on.map((t) => `<option value="${t}" ${String(t) === cur ? "selected" : ""}>${t} min</option>`).join("");
  }
  $w("sgTfs").addEventListener("change", async (e) => {
    const boxes = [...$w("sgTfs").querySelectorAll("input")];
    const picked = boxes.filter((b) => b.checked).map((b) => Number(b.value));
    if (!picked.length) { e.target.checked = true; S.message = "Keep at least one candle size."; renderStatus(); return; }
    S.busy = true; S.message = ""; tfsKey = ""; renderStatus();
    try { const out = await post("/api/scanner/config", { changes: { SIGNAL_SCANNER_TIMEFRAMES: picked } }); if (out.status) S.status = out.status; }
    catch (err) { S.message = `Candle sizes: ${err.message}`; }
    finally { S.busy = false; tfsKey = ""; renderStatus(); loadView(true); }
  });

  // ---------------------------------------------------------------- tabs, filters, sorting
  function renderTabs() {
    const c = (S.view && S.view.lists) || {};
    $w("sgTabs").innerHTML = TABS.map(([k, label]) => `<button role="tab" data-tab="${k}" aria-selected="${S.tab === k}" class="t-${k}">${label}${k === "history" ? "" : `<span class="n">${(c[k] || []).length}</span>`}</button>`).join("");
  }
  $w("sgTabs").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-tab]");
    if (!b || b.dataset.tab === S.tab) return;
    S.tab = b.dataset.tab; store.set("sgTab", S.tab);
    thead.innerHTML = ""; tbody.innerHTML = ""; headKey = "";
    loadView(true);
  });
  $w("sgSearch").addEventListener("input", (e) => { S.q = e.target.value.trim().toUpperCase(); render(); });
  $w("sgSearch").addEventListener("keydown", (e) => { if (e.key === "Escape" && e.target.value) { e.stopPropagation(); e.target.value = ""; S.q = ""; render(); } });
  $w("sgPattern").addEventListener("change", (e) => { S.pattern = e.target.value; render(); });
  $w("sgTf").addEventListener("change", (e) => { S.tf = e.target.value; render(); });
  thead.addEventListener("click", (e) => {
    const th = e.target.closest("th[data-col]");
    if (!th) return;
    const cur = S.sort[S.tab] || defaultSort();
    S.sort[S.tab] = { col: th.dataset.col, dir: cur.col === th.dataset.col ? -cur.dir : (th.dataset.col === "symbol" || th.dataset.col === "company" ? 1 : -1) };
    store.set("sgSort", JSON.stringify(S.sort));
    headKey = ""; render();
  });
  const defaultSort = () => (S.tab === "history" ? { col: "signal_timestamp", dir: -1 } : { col: "score", dir: -1 });

  // ---------------------------------------------------------------- the table, patched in place
  let headKey = "";
  function rowsNow() {
    if (S.tab === "history") return ((S.history && S.history.signals) || []).map((r) => ({ ...r, key: String(r.id) }));
    return ((S.view && S.view.lists && S.view.lists[S.tab]) || []);
  }
  function render() {
    renderTabs();
    const hist = S.tab === "history";
    $w("sgDay").hidden = !hist;
    const cols = hist ? HCOLS : COLS[S.tab];
    const all = rowsNow();
    // the pattern filter offers the patterns in this tab
    const pats = [...new Set(all.map((r) => (hist ? r.pattern_name : r.pattern)).filter(Boolean))].sort();
    const ps = $w("sgPattern"), pkey = pats.join("|") + "|" + S.pattern;
    if (ps.dataset.k !== pkey) {
      ps.innerHTML = `<option value="">All patterns</option>` + pats.map((p) => `<option ${p === S.pattern ? "selected" : ""}>${esc(p)}</option>`).join("")
        + (S.pattern && !pats.includes(S.pattern) ? `<option selected>${esc(S.pattern)}</option>` : "");
      ps.dataset.k = pkey;
    }
    const rows = all.filter((r) => (!S.q || String(r.symbol).includes(S.q))
      && (!S.pattern || (hist ? r.pattern_name : r.pattern) === S.pattern)
      && (!S.tf || String(r.timeframe) === S.tf));
    const sort = S.sort[S.tab] || defaultSort();
    const col = cols.find((c) => c[0] === sort.col) || cols.find((c) => c[0] === "score") || cols[0];
    rows.sort((a, b) => {
      const x = col[3](a), y = col[3](b);
      if (x === y || (x === null && y === null)) return String(a.symbol).localeCompare(String(b.symbol));
      if (x === null || x === undefined) return 1;
      if (y === null || y === undefined) return -1;
      return (x > y ? 1 : -1) * sort.dir;
    });
    const hk = `${S.tab}|${col[0]}|${sort.dir}`;
    if (hk !== headKey) {
      thead.innerHTML = `<tr>${cols.map((c) => `<th data-col="${c[0]}" class="${c[0] === col[0] ? (sort.dir > 0 ? "asc" : "desc") : ""}" title="Sort by ${esc(c[1])}">${esc(c[1])}${c[0] === col[0] ? (sort.dir > 0 ? " ▲" : " ▼") : ""}</th>`).join("")}</tr>`;
      headKey = hk;
    }
    patch(rows, cols, hist);
    const total = all.length, shown = rows.length;
    $w("sgInfo").textContent = total !== shown ? `${shown} of ${total} shown` : "";
    const empty = !rows.length;
    let note = "";
    const st = (S.status || {}).state;
    if (empty) {
      note = hist ? "No saved signal for this session." : st === "DISABLED" ? "The scanner is OFF: switch it ON to scan." :
        st === "INITIALIZING" ? "Starting: loading the stock lists…" : st === "ERROR" ? "The scanner stopped with an error (above)." :
        total ? "No row matches the filters." : S.tab.startsWith("dev") ? "No developing setup right now." : "No confirmed signal right now.";
    }
    const stale = S.view && S.view.stale && !hist && st !== "DISABLED" ? " Stopped: these are the last results." : "";
    $w("sgNote").innerHTML = `${esc(note)}${stale} ${hist ? "Saved confirmed signals (data/market.sqlite), with their values when they first qualified." :
      S.tab.startsWith("dev") ? "A pattern with strong volume, still waiting for the conditions listed. Not a signal." :
      "Every mandatory condition met on the latest completed candle; price, VWAP and RS are live."} Patterns and indicators use completed candles only. For learning only: mechanical rules, not predictions or advice.`;
  }
  function makeRow(r, cols, hist) {
    const tr = document.createElement("tr");
    tr.dataset.sg = r.key; tr.dataset.sym = r.symbol;          // not data-key: app.js opens the chart on those
    for (const c of cols) {
      const td = document.createElement("td"), h = c[2](r);
      td.innerHTML = h; td.dataset.v = h; tr.appendChild(td);
    }
    stats.added++;
    return tr;
  }
  function patch(rows, cols, hist) {
    stats.renders++;
    const old = new Map();
    for (const tr of [...tbody.rows]) { if (tr.dataset.sg) old.set(tr.dataset.sg, tr); else tr.remove(); }
    let prev = null;
    for (const r of rows) {
      let tr = old.get(r.key);
      if (tr && tr.cells.length !== cols.length) { tr.remove(); tr = null; }
      if (!tr) tr = makeRow(r, cols, hist);
      else {
        old.delete(r.key);
        cols.forEach((c, i) => {
          const h = c[2](r), td = tr.cells[i];
          if (td.dataset.v !== h) { td.innerHTML = h; td.dataset.v = h; stats.cells++; }
        });
      }
      const dir = r.direction;
      tr.className = `${dir === "bullish" ? "sg-bull" : dir === "bearish" ? "sg-bear" : ""}${r.status === "developing" ? " sg-dev" : ""}${S.selected === r.key ? " sg-sel" : ""}`;
      tr.title = r.missing && r.missing.length ? `Still pending: ${r.missing.join("; ")}` : (r.quadrant || "");
      const want = prev ? prev.nextSibling : tbody.firstChild;
      if (tr !== want) { tbody.insertBefore(tr, want); if (old.size || prev) stats.moved++; }
      prev = tr;
    }
    for (const tr of old.values()) { tr.remove(); stats.removed++; }    // a selection whose row went stays chosen:
  }                                                                     // it shows again if the row comes back
  tbody.addEventListener("click", (e) => {
    const tr = e.target.closest("tr[data-sg]");
    if (!tr) return;
    S.selected = S.selected === tr.dataset.sg ? null : tr.dataset.sg;
    for (const x of tbody.rows) x.classList.toggle("sg-sel", x.dataset.sg === S.selected);
  });
  tbody.addEventListener("dblclick", (e) => {
    const tr = e.target.closest("tr[data-sym]");
    if (tr && window.ScreenerDetail) window.ScreenerDetail.open(tr.dataset.sym);
  });

  // ---------------------------------------------------------------- start
  window.SignalWindow = { open: () => setOpen(true), close: () => setOpen(false), stats, state: S, reload: () => loadView(true) };
  loadStatus();
  S.statusTimer = setInterval(() => { if (!document.hidden) loadStatus(); }, STATUS_MS);
  if (S.open) { fw.place(); loadView(true); startView(); }
})();
