// Trade setups tab (screener/trade_setups/): GET /api/setups?since=REV gives only the rows that changed; only cells whose text
// changed are rewritten. The page shows and filters; every decision (signals, triggers, stops, exits) is made on the server.
(() => {
  const box = document.getElementById("setupsTab");
  if (!box) return;
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const has = (v) => v !== null && v !== undefined;
  const fix = (v, d = 2) => has(v) ? Number(v).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d }) : "—";
  const PARTS = { rvol: "RVOL", adx_di: "ADX + DI", macd: "MACD", ema: "EMA alignment", vwap: "VWAP", rsi: "RSI", rs: "Relative strength", price_action: "Price action" };
  const DOT = { active: "●", pending: "◔", watching: "○", ended: "–", closed: "■" };
  const S = { rows: new Map(), rev: null, status: null, shown: false, sort: "Confidence", dir: -1, dirF: "", strat: "", stat: "", sel: null, busy: false, error: "", seen: null, histDay: null };
  try { Object.assign(S, JSON.parse(localStorage.getItem("setupsView") || "{}")); } catch { /* private mode */ }
  const keep = () => { try { localStorage.setItem("setupsView", JSON.stringify({ sort: S.sort, dir: S.dir, dirF: S.dirF, strat: S.strat, stat: S.stat })); } catch { /* private mode */ } };

  const up = (r) => r.direction === "LONG";
  // [title, cell html, sort value, tooltip]
  const COLS = [
    ["Symbol", (r) => `<a class="sym" href="#" data-sym="${esc(r.symbol)}">${esc(r.symbol)}</a>`, (r) => r.symbol],
    ["Strategy", (r) => esc(r.strategy_name), (r) => r.strategy_name],
    ["Direction", (r) => `<span class="${up(r) ? "up" : "down"}">${up(r) ? "▲" : "▼"} ${r.direction}</span>`, (r) => r.direction],
    ["Confidence", (r) => has(r.confidence) ? `<b>${r.confidence}</b> <span class="muted">${esc(r.band)}</span>` : "—", (r) => r.confidence, "How many of the readings agree (0–100). Not a probability of profit."],
    ["CMP", (r) => fix(r.ltp), (r) => r.ltp, "Current market price"],
    ["Signal price", (r) => fix(r.signal_price), (r) => r.signal_price, "Close of the 5-min candle that confirmed the signal. Not an entry."],
    ["Entry trigger", (r) => has(r.trigger) ? fix(r.trigger) : "—", (r) => r.trigger, "The entry counts only when price crosses this"],
    ["Entry status", (r) => `<span class="su-st ${r.group}" title="${esc(r.reason)}">${DOT[r.group]} ${esc(r.status)}</span>`, (r) => ["active", "pending", "watching", "closed", "ended"].indexOf(r.group)],
    ["Entry price", (r) => has(r.entry) ? `${fix(r.entry)} <span class="muted">${esc(r.entry_time)}</span>` : "—", (r) => r.entry, "The price that was payable when the trigger was crossed"],
    ["Stop-loss", (r) => has(r.stop) ? `<span class="down">${fix(r.stop)}</span>` : "—", (r) => r.stop],
    ["Target 1", (r) => has(r.t1) ? `<span class="up">${fix(r.t1)}</span>` : "—", (r) => r.t1],
    ["Target 2", (r) => has(r.t2) ? `<span class="up">${fix(r.t2)}</span>` : "—", (r) => r.t2],
    ["Target 3", (r) => has(r.t3) ? `<span class="up">${fix(r.t3)}</span>` : "—", (r) => r.t3],
    ["Risk/Reward", (r) => has(r.rr) ? `1:${fix(r.rr)}${has(r.rr_now) ? ` <span class="muted" title="If entered at the current price">now ${fix(r.rr_now)}</span>` : ""}` : "—", (r) => r.rr, "Reward to target 2 for each 1 of risk"],
    ["Result", (r) => has(r.r) ? `<b class="${r.r > 0 ? "up" : "down"}">${r.r > 0 ? "+" : ""}${fix(r.r)}R</b>${has(r.net_pct) ? ` <span class="muted" title="After approximate costs and slippage">net ${fix(r.net_pct)}%</span>` : ""}` : has(r.r_now) ? `${r.r_now > 0 ? "+" : ""}${fix(r.r_now)}R now` : r.exit_time ? "unknown" : "—", (r) => r.r ?? r.r_now, "In multiples of the risk"],
    ["ADX", (r) => has(r.adx) ? `${fix(r.adx, 1)}${r.adx_rising ? " ↑" : ""}` : "—", (r) => r.adx],
    ["+DI", (r) => fix(r.plus_di, 1), (r) => r.plus_di], ["−DI", (r) => fix(r.minus_di, 1), (r) => r.minus_di],
    ["RVOL", (r) => has(r.rvol) ? `${fix(r.rvol, 1)}×` : "—", (r) => r.rvol, "5-min candle's volume against the same time of day over 20 sessions"],
    ["MACD", (r) => fix(r.macd), (r) => r.macd], ["RSI", (r) => fix(r.rsi, 0), (r) => r.rsi], ["VWAP", (r) => fix(r.vwap), (r) => r.vwap],
  ];

  box.innerHTML = `<div class="su-bar"><label class="rk-main"><input type="checkbox" id="suOn"> <b>Find trade setups</b></label><span id="suState" class="muted"></span></div>
    <div class="su-bar" id="suStrats" role="group" aria-label="Strategies"></div>
    <div class="su-bar"><select id="suDir" aria-label="Direction"><option value="">Long and short</option><option value="LONG">Long only</option><option value="SHORT">Short only</option></select>
      <select id="suStrat" aria-label="Strategy"><option value="">Any strategy</option></select>
      <select id="suStat" aria-label="Entry status"><option value="">Any status</option><option value="active">Active</option><option value="pending">Pending entry</option><option value="watching">Watching</option><option value="closed">Closed trades</option><option value="ended">Expired, missed, cancelled</option></select>
      <span id="suInfo" class="muted"></span></div>
    <div class="table-wrap"><table id="suTable"><thead><tr></tr></thead><tbody></tbody></table></div>
    <p id="suEmpty" class="muted"></p><div id="suDetail" hidden></div>
    <div class="su-bar"><label>Why isn't it listed? <input id="suWhy" placeholder="Symbol" size="12" autocapitalize="characters"></label><button id="suWhyGo">Check</button></div><div id="suWhyOut"></div>
    <details id="suHist"><summary>Saved signals and results</summary><div id="suHistOut" class="muted">Loading…</div></details>`;
  const $ = (id) => document.getElementById(id);
  $("suDir").value = S.dirF; $("suStat").value = S.stat;

  async function call(url, body) {
    const r = await fetch(url, body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || Object.values(j.errors || {}).join("; ") || `HTTP ${r.status}`);
    return j;
  }

  let stratHtml = "";
  function renderBar() {
    const st = S.status || {}, on = !!st.enabled;
    $("suOn").checked = on; $("suOn").disabled = S.busy || st.available === false;
    const words = { RUNNING: "running", INITIALIZING: "starting…", STOPPING: "stopping…", ERROR: "error", STOPPED: "stopped", DISABLED: "off" };
    $("suState").textContent = S.error || st.reason || [words[st.state] || "", st.error, on && st.note, on && st.last_scan && `last candle checked: ${st.last_scan}`, on && st.waiting_for_data ? `${st.waiting_for_data} stocks still to check` : ""].filter(Boolean).join(" · ");
    const list = Object.entries(st.strategies || {});
    const html = list.map(([k, x]) => `<label><input type="checkbox" data-strat="${k}"${x.enabled ? " checked" : ""}> ${esc(x.name)} <span class="muted">RVOL ≥ ${x.rvol_min}×</span></label>`).join("") + '<a href="/settings">All rules in Settings → Trade setups</a>';
    if (html !== stratHtml) {
      stratHtml = html; $("suStrats").innerHTML = html;
      $("suStrat").innerHTML = '<option value="">Any strategy</option>' + list.map(([k, x]) => `<option value="${k}">${esc(x.name)}</option>`).join("");
      $("suStrat").value = S.strat;
    }
  }

  function renderTable() {
    const head = $("suTable").tHead.rows[0], body = $("suTable").tBodies[0];
    const h = COLS.map(([t, , , tip]) => `<th data-sort="${esc(t)}" tabindex="0" title="${esc(tip || "")}" aria-sort="${S.sort === t ? (S.dir < 0 ? "descending" : "ascending") : "none"}">${esc(t)}${S.sort === t ? (S.dir < 0 ? " ▾" : " ▴") : ""}</th>`).join("");
    if (head._html !== h) { head.innerHTML = h; head._html = h; }
    const val = (COLS.find(([t]) => t === S.sort) || COLS[3])[2];
    const rows = [...S.rows.entries()].filter(([, r]) => (!S.dirF || r.direction === S.dirF) && (!S.strat || r.strategy === S.strat) && (!S.stat || r.group === S.stat));
    rows.sort(([ka, a], [kb, b]) => {
      const x = val(a), y = val(b);
      if (has(x) !== has(y)) return has(x) ? -1 : 1;
      return (x < y ? -1 : x > y ? 1 : 0) * S.dir || (ka < kb ? -1 : 1);
    });
    const have = new Map([...body.rows].map((tr) => [tr.dataset.setup, tr]));
    let at = body.firstChild;
    for (const [k, r] of rows) {
      let tr = have.get(k);
      have.delete(k);
      if (!tr) { tr = document.createElement("tr"); tr.dataset.setup = k; COLS.forEach(() => tr.insertCell()); }
      const cls = `nodetail su-${r.group} ${up(r) ? "su-long" : "su-short"}${k === S.sel ? " su-sel" : ""}`;
      if (tr.className !== cls) tr.className = cls;
      COLS.forEach(([, f], n) => { const t = f(r), c = tr.cells[n]; if (c._html !== t) { c.innerHTML = t; c._html = t; } });
      if (tr === at) at = at.nextSibling; else body.insertBefore(tr, at);
    }
    for (const tr of have.values()) tr.remove();
    $("suInfo").textContent = rows.length === S.rows.size ? `${rows.length} setups` : `${rows.length} of ${S.rows.size} setups`;
    const c = (S.status || {}).counts || {}, w = (S.status || {}).watched || 0;
    if (w > (c.watching || 0)) $("suInfo").textContent += ` · the best ${c.watching || 0} of ${w} being watched`;
    $("suEmpty").textContent = rows.length ? "Click a row for its reasons and timeline." : S.rows.size ? "No setup matches the filters." : (S.status || {}).enabled ? "No setup right now. They appear as 5-min candles complete." : "Switched off. Tick “Find trade setups” to start.";
    renderDetail();
  }

  function renderDetail() {
    const r = S.sel && S.rows.get(S.sel), d = $("suDetail");
    d.hidden = !r;
    if (!r) return;
    const html = `<h3>${esc(r.symbol)} · ${esc(r.strategy_name)} · ${r.direction} <button data-close>Close</button></h3>
      <p>${r.why.map(esc).join(" · ")}${r.reason ? ` · <b>${esc(r.reason)}</b>` : ""}${r.expires && r.group === "pending" ? ` · expires ${r.expires}` : ""}</p>
      <div class="su-two"><div><b>Confidence ${r.confidence ?? "—"}</b><table>${Object.entries(r.parts || {}).map(([k, [p, of, no]]) => `<tr><td>${PARTS[k] || k}</td><td>${p} / ${of}</td><td class="muted">${no || ""}</td></tr>`).join("")}</table>
      <p class="muted">15-min trend: ${r.trend15 === null ? "not measured" : r.trend15 ? "agrees" : "doesn't agree"} · vs Nifty ${has(r.rs_nifty) ? fix(r.rs_nifty) : "—"} · vs sector ${has(r.rs_sector) ? fix(r.rs_sector) : "—"} (% points today)</p></div>
      <div><b>Timeline</b><table>${r.history.map((h) => `<tr><td>${h.at}</td><td>${esc(h.to.replace(/_/g, " ").toLowerCase())}</td><td>${has(h.price) ? fix(h.price) : ""}</td><td class="muted">${esc(h.reason)}</td></tr>`).join("")}</table></div></div>`;
    if (d._html !== html) { d.innerHTML = html; d._html = html; }
  }

  async function loadHistory() {
    try {
      const j = await call("/api/setups/history");
      const perf = j.performance.map((p) => `<tr><td>${esc(((S.status || {}).strategies || {})[p.strategy]?.name || p.strategy)}</td><td>${p.direction}</td><td>${p.trades}</td><td>${fix(100 * p.wins / p.trades, 0)}%</td><td>${fix(p.avg_r)}R</td><td>${fix(p.avg_net_pct)}%</td><td>${p.lost_pct ? fix((p.won_pct || 0) / p.lost_pct) : "—"}</td></tr>`).join("");
      const rows = j.rows.map((r) => `<tr><td>${esc(r.day)} ${esc(r.candle.slice(11, 16))}</td><td>${esc(r.symbol)}</td><td>${esc(((S.status || {}).strategies || {})[r.strategy]?.name || r.strategy)}</td><td>${r.direction}</td><td>${r.confidence}</td><td>${fix(r.trigger_price)}</td><td>${has(r.entry_price) ? fix(r.entry_price) : "—"}</td><td>${esc(r.exit_reason || r.state.toLowerCase())}</td><td>${has(r.result_r) ? fix(r.result_r) + "R" : "—"}</td><td>${has(r.net_pct) ? fix(r.net_pct) + "%" : "—"}</td></tr>`).join("");
      $("suHistOut").innerHTML = rows ? `${perf ? `<div class="table-wrap"><table><thead><tr><th>Strategy</th><th></th><th>Trades</th><th>Won</th><th>Average</th><th>Net average</th><th>Profit factor</th></tr></thead><tbody>${perf}</tbody></table></div><p class="muted">Fewer than about 100 trades per strategy say very little.</p>` : ""}
        <div class="table-wrap"><table><thead><tr><th>Signal</th><th>Symbol</th><th>Strategy</th><th></th><th>Confidence</th><th>Trigger</th><th>Entry</th><th>Outcome</th><th>Result</th><th>Net</th></tr></thead><tbody>${rows}</tbody></table></div>` : "Nothing saved yet.";
    } catch (e) { $("suHistOut").textContent = `Couldn't load: ${e.message}`; }
  }

  let timer = null, polling = false;
  async function poll() {
    if (polling) return;
    polling = true; clearTimeout(timer);
    try {
      const j = await call(`/api/setups${S.rev === null ? "" : `?since=${S.rev}`}`);
      const keys = new Set(j.keys);
      for (const k of [...S.rows.keys()]) if (!keys.has(k)) S.rows.delete(k);
      for (const [k, r] of Object.entries(j.rows)) S.rows.set(k, r);
      S.rev = keys.size === S.rows.size ? j.rev : null; S.status = j.status; S.error = "";
      const active = new Map([...S.rows].filter(([, r]) => r.group === "active").map(([k, r]) => [`${k}|${r.id}`, r]));
      if (S.seen) for (const [k, r] of active) if (!S.seen.has(k) && window.ScreenerSound) window.ScreenerSound.beep(up(r) ? "up" : "down");
      S.seen = new Set(active.keys());
    } catch (e) { S.error = `Can't reach the app: ${e.message}`; }
    polling = false;
    if (S.shown) { renderBar(); renderTable(); }
    timer = setTimeout(poll, S.shown ? 1500 : (S.status || {}).enabled ? 5000 : 30000);
  }

  async function act(fn) {
    S.busy = true; renderBar();
    let msg = "";
    try { await fn(); } catch (e) { msg = e.message; }
    while (polling) await new Promise((ok) => setTimeout(ok, 50));      // an answer from before the change doesn't count
    S.busy = false; stratHtml = "";
    await poll();
    if (msg) { S.error = msg; renderBar(); }
  }
  box.addEventListener("change", (e) => {
    const t = e.target, on = t.checked;                       // read now: act() redraws the boxes from the last status
    if (t.id === "suOn") act(() => call(`/api/setups/${on ? "enable" : "disable"}`, {}));
    else if (t.dataset.strat) act(() => call("/api/setups/config", { changes: { [`SETUPS_STRATEGIES.${t.dataset.strat}.enabled`]: on } }));
    else if (t.id === "suDir" || t.id === "suStrat" || t.id === "suStat") { S.dirF = $("suDir").value; S.strat = $("suStrat").value; S.stat = $("suStat").value; keep(); renderTable(); }
  });
  const sortBy = (th) => { const t = th.dataset.sort; S.dir = S.sort === t ? -S.dir : ["Symbol", "Strategy", "Direction", "Entry status"].includes(t) ? 1 : -1; S.sort = t; keep(); renderTable(); };
  async function why() {
    const s = $("suWhy").value.trim().toUpperCase();
    if (!s) return;
    try {
      const j = await call(`/api/setups/why/${encodeURIComponent(s)}`);
      $("suWhyOut").innerHTML = j.reasons ? `<p>${esc(s)}, candle ${esc(j.candle)}:</p><ul>${j.reasons.map((x) => `<li><b>${esc(x.strategy)} ${esc(x.direction)}</b>: ${x.reasons.map(esc).join("; ")}</li>`).join("") || "<li>It is listed above.</li>"}</ul>`
        : `<p class="muted">${esc(s)} hasn't been checked: the module is off, no candle has completed yet, or the stock doesn't pass the screener's filters.</p>`;
    } catch (e) { $("suWhyOut").textContent = e.message; }
  }
  box.addEventListener("click", (e) => {
    const th = e.target.closest("th[data-sort]"), tr = e.target.closest("tr[data-setup]");
    if (th) sortBy(th);
    else if (e.target.closest("[data-close]")) { S.sel = null; renderTable(); }
    else if (e.target.id === "suWhyGo") why();
    else if (tr && !e.target.closest("a")) { S.sel = S.sel === tr.dataset.setup ? null : tr.dataset.setup; renderTable(); }
  });
  box.addEventListener("keydown", (e) => {
    if (e.key !== "Enter") return;
    if (e.target.id === "suWhy") why(); else if (e.target.matches("th[data-sort]")) sortBy(e.target);
  });
  $("suHist").addEventListener("toggle", () => { if ($("suHist").open) loadHistory(); });

  window.SetupsTab = {
    count: () => [...S.rows.values()].filter((r) => r.group === "active" || r.group === "pending").length,
    show(on) { if (on === S.shown) return; S.shown = on; box.hidden = !on; if (on) { renderBar(); renderTable(); poll(); } },
  };
  poll();
})();
