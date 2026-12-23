// Stop-loss & target levels (screener/risk_management/): the section above the stock tables with the ON / OFF switch and
// the method selectors, and the columns it adds to the candidate and vote tables. The page asks only for the levels
// that changed since the last answer (/api/risk?since=REV); app.js rewrites only the cells whose text changed. While
// the module is OFF the last levels stay, greyed and marked inactive, and the tables otherwise work as before.
(() => {
  const panel = document.getElementById("riskPanel");
  if (!panel) return;
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const has = (v) => v !== null && v !== undefined;
  const fix = (v, d = 2) => has(v) ? Number(v).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d }) : "—";
  const POLL_MS = 2500;
  const STATES = { DISABLED: "off", INITIALIZING: "starting…", RUNNING: "running", STOPPING: "stopping…", STOPPED: "stopped", ERROR: "error" };
  const PARTS = { methods: "Valid stop methods", agreement: "Methods agreeing", swing: "Swing reliability", atr: "Volatility (ATR)", vwap: "VWAP position",
    ema: "EMA trend", levels: "Support / resistance", pattern: "Chart pattern", risk_reward: "Risk : reward" };
  const S = { rev: null, active: false, rows: new Map(), status: null, error: "", busy: false, timer: null };

  // ---------------------------------------------------------------- the table columns
  const get = (r) => S.rows.get(r.symbol);
  const why = (l) => (l.entered && l.reason ? `${l.reason}\n` : "") + (l.explanation && l.explanation.length ? l.explanation.join("\n") : l.reason || "") + (l.as_of ? `\nFrom completed candles up to the one starting ${l.as_of.slice(11)}` : "") + (S.active ? "" : "\nINACTIVE: calculated before the module was switched off");
  const cell = (f) => (r) => {
    const l = get(r);
    if (!l) return '<span class="muted">—</span>';
    const html = f(l);
    return S.active ? html : `<span class="rk-old" title="Inactive: calculated before the module was switched off">${html}</span>`;
  };
  const tip = (l, html, cls = "") => `<span class="${cls}" title="${esc(why(l))}">${html}</span>`;
  const confTip = (l) => `Confidence ${l.confidence} (${l.confidence_label}): how well the levels are supported, NOT a probability of profit\n`
    + Object.entries(l.confidence_parts || {}).map(([k, [p, of]]) => `${PARTS[k] || k}: ${p} / ${of}`).join("\n");
  const status = (l) => {
    const cls = l.status.toLowerCase();
    const btn = !S.active ? "" : l.entered ? ` <button class="rk-btn" data-risk="exited" data-sym="${esc(l.symbol)}" title="Forget this trade and calculate new levels. Doesn't close a position.">×</button>`
      : l.status === "VALID" ? ` <button class="rk-btn" data-risk="entered" data-sym="${esc(l.symbol)}" title="I took this trade: freeze these levels for today. A note in the dashboard, not an order.">✓</button>` : "";
    return `${tip(l, l.entered ? (l.reason ? "Square off" : "Entered") : cls[0].toUpperCase() + cls.slice(1), `rk-st ${l.entered ? (l.reason ? "invalid" : "entered") : cls}`)}${btn}`;
  };
  const columns = [
    ["Entry", cell((l) => l.side ? tip(l, `<span class="${l.side === "BUY" ? "up" : "down"}">${l.side}</span> ${fix(l.entry)}`) : "—")],
    ["Stop-loss", cell((l) => has(l.stop) ? tip(l, fix(l.stop), "down") : "—")],
    ["Target 1", cell((l) => has(l.target1) ? tip(l, fix(l.target1), "up") : "—")],
    ["Target 2", cell((l) => has(l.target2) ? `<span class="up" title="${esc(l.target2_method)}">${fix(l.target2)}</span>` : "—")],
    ["Risk / share", cell((l) => fix(l.risk))],
    ["Reward / share", cell((l) => fix(l.reward))],
    ["RRR", cell((l) => has(l.rrr) ? `1:${fix(l.rrr)}${has(l.net_rrr) ? ` <span class="muted" title="After approximate brokerage, taxes and slippage">net ${fix(l.net_rrr)}</span>` : ""}` : "—")],
    ["SL method", cell((l) => esc(l.sl_method || "—"))],
    ["Target method", cell((l) => esc(l.target_method || "—"))],
    ["SL distance %", cell((l) => has(l.sl_distance_pct) ? `${fix(l.sl_distance_pct)}%` : "—")],
    ["Confidence", cell((l) => has(l.confidence) ? `<span title="${esc(confTip(l))}"><b>${l.confidence}</b> <span class="rk-conf ${esc((l.confidence_label || "").toLowerCase())}">${esc(l.confidence_label)}</span></span>` : "—")],
    ["Trade status", cell(status)],
  ];
  const by = (f) => (r) => { const l = get(r); return l ? f(l) : null; };
  const RANK = { VALID: 2, INVALID: 1, PENDING: 0 };
  const sorters = { "Entry": by((l) => l.entry), "Stop-loss": by((l) => l.stop), "Target 1": by((l) => l.target1), "Target 2": by((l) => l.target2),
    "Risk / share": by((l) => l.risk), "Reward / share": by((l) => l.reward), "RRR": by((l) => l.rrr), "SL method": by((l) => l.sl_method),
    "Target method": by((l) => l.target_method), "SL distance %": by((l) => l.sl_distance_pct), "Confidence": by((l) => l.confidence),
    "Trade status": by((l) => l.entered ? 3 : RANK[l.status]) };

  // ---------------------------------------------------------------- the section
  const radios = (name, options, picked) => Object.entries(options).map(([k, n]) =>
    `<label><input type="radio" name="${name}" value="${k}"${k === picked ? " checked" : ""}> ${esc(n)}</label>`).join("");
  let drawn = "";
  function renderPanel() {
    const st = S.status;
    if (!st) return;
    const c = st.config || {}, on = !!st.enabled;
    $("riskOn").checked = on;
    $("riskOn").disabled = S.busy || st.available === false;
    const sig = JSON.stringify([c, on]);
    if (sig !== drawn && !$("riskConfig").contains(document.activeElement && document.activeElement.type === "number" ? document.activeElement : null)) {
      drawn = sig;
      $("riskStop").innerHTML = radios("riskStopM", c.stop_methods || {}, c.stop_method);
      $("riskTarget").innerHTML = radios("riskTargetM", c.target_methods || {}, c.target_method);
      $("riskRrr").innerHTML = (c.rrr_choices || []).map((v) => `<option value="${v}"${v === c.rrr ? " selected" : ""}>1:${v}</option>`).join("");
      $("riskRrrBox").hidden = !["auto", "risk_reward"].includes(c.target_method);
      $("riskMin").value = c.min_rrr; $("riskMax").value = c.max_sl_pct;
      $("riskHint").textContent = c.target_method === "risk_reward" && c.rrr < c.min_rrr
        ? `The target ratio 1:${c.rrr} is below the minimum 1:${c.min_rrr}, so every setup will be Invalid: raise the ratio or lower the minimum.` : "";
    }
    const n = st.counts || {};
    $("riskState").className = `rk-state ${st.state === "RUNNING" ? "up" : st.state === "ERROR" ? "down" : "muted"}`;
    $("riskState").textContent = S.error || (st.available === false ? st.reason : st.state === "ERROR" ? `error: ${st.error}`
      : st.state === "RUNNING" ? `running · ${n.valid || 0} valid · ${n.invalid || 0} invalid · ${n.pending || 0} pending${st.note ? ` · ${st.note}` : ""}`
        : STATES[st.state] + (S.rows.size && !on ? " · the last levels are shown greyed, as inactive" : ""));
  }

  async function post(path, body = {}) {
    S.busy = true; S.error = ""; renderPanel();
    try {
      const res = await fetch(`/api/risk/${path}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      const d = await res.json();
      if (!res.ok) S.error = d.error || Object.values(d.errors || {}).join("; ") || `HTTP ${res.status}`;
      else if (d.state) S.status = d;
      else if (d.status && d.status.state) S.status = d.status;
    } catch (e) { S.error = String(e); }
    S.busy = false;
    drawn = "";                                          // show what the server has now, also after a refusal
    renderPanel();
    poll(true);
  }

  let seq = 0;
  async function poll(keepError) {
    clearTimeout(S.timer);
    const n = ++seq;
    try {
      const res = await fetch(`/api/risk${S.rev === null ? "" : `?since=${S.rev}`}`, { cache: "no-store" });
      if (res.status === 404) { panel.hidden = true; return; }
      const d = await res.json();
      if (n !== seq) return;                             // a newer request is on its way
      const keep = new Set(d.symbols), changed = Object.keys(d.rows).length > 0 || d.active !== S.active
        || [...S.rows.keys()].some((s) => !keep.has(s));
      for (const s of [...S.rows.keys()]) if (!keep.has(s)) S.rows.delete(s);
      for (const [s, r] of Object.entries(d.rows)) S.rows.set(s, r);
      S.rev = d.rev || null; S.active = d.active; S.status = d.status;
      if (!keepError) S.error = "";
      panel.hidden = false;
      renderPanel();
      if (changed) window.dispatchEvent(new Event("risk-change"));
    } catch { /* the app restarts or the network is down: keep the last levels, try again */ }
    if (n === seq) S.timer = setTimeout(poll, POLL_MS);
  }

  $("riskOn").addEventListener("change", (e) => post(e.target.checked ? "enable" : "disable"));
  $("riskConfig").addEventListener("change", (e) => {
    const t = e.target, key = { riskStopM: "RISK_STOP_METHOD", riskTargetM: "RISK_TARGET_METHOD", riskRrr: "RISK_RRR", riskMin: "RISK_MIN_RRR", riskMax: "RISK_MAX_SL_PCT" }[t.name || t.id];
    if (!key) return;
    const num = !key.endsWith("METHOD");
    if (num && !(Number(t.value) > 0)) { drawn = ""; t.blur(); renderPanel(); return; }
    post("config", { changes: { [key]: num ? Number(t.value) : t.value } });
  });
  document.addEventListener("click", (e) => {
    const b = e.target.closest("button[data-risk]");
    if (b) post(b.dataset.risk, { symbol: b.dataset.sym });
  });

  // Right after the price and its change, so they are in view without scrolling the table sideways.
  const place = (cols) => { const i = cols.findIndex(([h]) => h === "Chg %") + 1 || cols.length; return [...cols.slice(0, i), ...columns, ...cols.slice(i)]; };
  window.RiskLevels = { with: (cols) => (S.active || S.rows.size ? place(cols) : cols), sorters, state: S };
  poll();
})();
