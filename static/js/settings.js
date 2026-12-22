// Settings page: the form is built from GET /api/settings (schema + current values); POST /api/settings
// validates every change together on the server, applies it live (or flags it for a restart) and saves
// it to data/settings.json. Credentials are not part of the schema, so they never reach this page.
(() => {
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  let SCHEMA = null;
  const pending = {};
  let errors = {};

  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  const show = (v) => v === null || v === undefined ? "none" : Array.isArray(v) ? (v.length ? v.join(", ") : "none") : typeof v === "boolean" ? (v ? "on" : "off") : String(v);

  function input(f) {
    const v = f.key in pending ? pending[f.key] : f.value;
    const k = esc(f.key);
    if (f.type === "bool") return `<input type="checkbox" data-key="${k}" ${v ? "checked" : ""}>`;
    if (f.type === "int" || f.type === "float") {
      const step = f.type === "int" ? 1 : "any";
      return `<input type="number" data-key="${k}" value="${esc(v)}" step="${step}"${f.min !== undefined ? ` min="${f.min}"` : ""}${f.max !== undefined ? ` max="${f.max}"` : ""}>`;
    }
    if (f.type === "choice") return `<select data-key="${k}">${f.options.map((o) => `<option value="${esc(o)}" ${String(o) === String(v) ? "selected" : ""}>${esc(o)}</option>`).join("")}</select>`;
    if (f.type === "time") return `<input type="text" data-key="${k}" value="${esc(v || "")}" placeholder="21:00" spellcheck="false" style="width:6em">`;
    if (f.type === "times") return `<input type="text" data-key="${k}" value="${esc((v || []).join(", "))}" placeholder="08:00, 15:40" spellcheck="false">`;
    if (f.type === "windows") return `<input type="text" data-key="${k}" value="${esc((v || []).join(", "))}" placeholder="05:00-09:15, 15:30-23:00" spellcheck="false">`;
    if (f.type === "multi") return `<span class="multi" data-key="${k}">${f.options.map((o) => `<label><input type="checkbox" data-multi="${k}" value="${esc(o)}" ${(v || []).includes(o) ? "checked" : ""}> ${esc(o)}</label>`).join("")}</span>`;
    return esc(show(v));
  }
  function row(f) {
    const cls = f.key in pending ? "pending" : f.changed ? "changed" : "";
    return `<tr class="${cls}" data-row="${esc(f.key)}" data-label="${esc((f.label + " " + f.key).toLowerCase())}">
      <td><strong>${esc(f.label)}</strong>${f.restart ? ' <span class="tag restart" title="Takes effect after restarting app.py">restart</span>' : ""}
        ${f.help ? `<div class="help">${esc(f.help)}</div>` : ""}<div class="help"><code>${esc(f.key)}</code></div></td>
      <td>${input(f)}${errors[f.key] ? `<div class="err">${esc(errors[f.key])}</div>` : ""}</td>
      <td class="help">default ${esc(show(f.default))}</td>
      <td>${f.changed ? `<button data-reset="${esc(f.key)}" title="Back to the config.py default">Reset</button>` : ""}</td></tr>`;
  }
  function render() {
    const byGroup = {};
    SCHEMA.fields.forEach((f) => (byGroup[f.group] = byGroup[f.group] || []).push(f));
    $("groups").innerHTML = SCHEMA.groups.filter((g) => byGroup[g]).map((g) => `
      <details class="panel" open><summary>${esc(g)} <span class="count">(${byGroup[g].length}${byGroup[g].some((f) => f.changed) ? `, ${byGroup[g].filter((f) => f.changed).length} changed` : ""})</span></summary>
        <table class="sgrid">${byGroup[g].map(row).join("")}</table></details>`).join("");
    const n = Object.keys(pending).length;
    $("save").disabled = !n; $("discard").disabled = !n;
    $("save").textContent = n ? `Save ${n} change${n === 1 ? "" : "s"}` : "Save changes";
    applyFind();
  }
  function applyFind() {
    const q = $("find").value.trim().toLowerCase();
    document.querySelectorAll("tr[data-row]").forEach((tr) => { tr.hidden = !!q && !tr.dataset.label.includes(q); });
  }
  async function load() {
    const res = await fetch("/api/settings", { cache: "no-store" });
    SCHEMA = await res.json();
    const n = SCHEMA.notes || {};
    $("notes").innerHTML = `<p><strong>How this works.</strong> Changes made on this page work in the running screener right after <em>Save</em>: no restart. The only
      exceptions are the few with a <span class="tag restart">restart</span> tag beside their own name (${SCHEMA.fields.filter((f) => f.restart).length} of ${SCHEMA.fields.length}).
      Editing <code>config.py</code> itself always needs a restart, so change settings here instead.
      They're saved to <code>${esc(SCHEMA.file || "(not saved: no settings file)")}</code> and loaded over the <code>config.py</code> defaults at start.
      Changing indicator periods changes the values from the next candle refresh.</p>
      <p class="muted">${esc(n.session || "")} ${esc(n.channels || "")} ${esc(n.credentials || "")}</p>`;
    render();
  }
  function valueOf(el) {
    const key = el.dataset.key || el.dataset.multi;
    const f = SCHEMA.fields.find((x) => x.key === key);
    if (f.type === "bool") return el.checked;
    if (f.type === "multi") return [...document.querySelectorAll(`input[data-multi="${CSS.escape(key)}"]`)].filter((x) => x.checked).map((x) => x.value);
    if (f.type === "int" || f.type === "float") return el.value === "" ? null : Number(el.value);
    if (f.type === "choice") return f.options.find((o) => String(o) === el.value);
    if (f.type === "times" || f.type === "windows") return el.value.split(/[,;]/).map((x) => x.trim()).filter(Boolean);
    return el.value;
  }
  $("groups").addEventListener("change", (e) => {
    const el = e.target;
    const key = el.dataset.key || el.dataset.multi;
    if (!key) return;
    const f = SCHEMA.fields.find((x) => x.key === key);
    const v = valueOf(el);
    if (same(v, f.value)) delete pending[key]; else pending[key] = v;
    delete errors[key];
    const tr = document.querySelector(`tr[data-row="${CSS.escape(key)}"]`);
    if (tr) tr.className = key in pending ? "pending" : f.changed ? "changed" : "";
    const n = Object.keys(pending).length;
    $("save").disabled = !n; $("discard").disabled = !n;
    $("save").textContent = n ? `Save ${n} change${n === 1 ? "" : "s"}` : "Save changes";
  });
  async function post(body) {
    const res = await fetch("/api/settings", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    return [res.status, await res.json()];
  }
  const name = (k) => (SCHEMA.fields.find((f) => f.key === k) || { label: k }).label;
  function report(r) {
    const parts = [];
    if (r.applied && r.applied.length) parts.push(`saved and working now, no restart needed: ${r.applied.map(name).join(", ")}`);
    if (r.restart && r.restart.length) parts.push(`saved, but works only after you restart app.py: ${r.restart.map(name).join(", ")}`);
    if (r.errors && Object.keys(r.errors).length) parts.push(`problems: ${Object.entries(r.errors).map(([k, v]) => `${k} ${v}`).join("; ")}`);
    $("result").textContent = parts.join(" · ") || "nothing changed";
    $("result").className = r.errors && Object.keys(r.errors).length ? "down" : "up";
  }
  $("save").addEventListener("click", async () => {
    const [status, r] = await post({ changes: pending });
    if (status === 422) { errors = r.errors || {}; render(); report(r); return; }
    Object.keys(pending).forEach((k) => delete pending[k]);
    errors = {};
    report(r);
    await load();
  });
  $("discard").addEventListener("click", () => { Object.keys(pending).forEach((k) => delete pending[k]); errors = {}; render(); $("result").textContent = ""; });
  $("groups").addEventListener("click", async (e) => {
    const b = e.target.closest("button[data-reset]");
    if (!b) return;
    const [, r] = await post({ reset: [b.dataset.reset] });
    delete pending[b.dataset.reset];
    report(r);
    await load();
  });
  $("find").addEventListener("input", applyFind);

  // Access token: expiry, renewal plan, "Renew now". The token itself never reaches the page.
  async function loadToken() {
    let t;
    try { t = await (await fetch("/api/token", { cache: "no-store" })).json(); } catch { return; }
    const el = $("tokenPanel");
    el.hidden = false;
    if (!t.available) { el.innerHTML = `<p><strong>Access token.</strong> <span class="muted">${esc(t.reason)}</span></p>`; return; }
    const cls = { ok: "up", expiring: "warn", unknown: "warn" }[t.state] || "down";
    const left = t.hours_left === null ? "" : t.hours_left <= 0 ? " (expired)" : ` (${t.hours_left} h left)`;
    const plan = t.auto_renew
      ? `Auto-renewal at <strong>${esc(t.times.length ? t.times.join(", ") : "no set times")}</strong> IST${t.on_exit ? ", when the app stops" : ""}, and whenever it's about to expire. Next: ${t.next ? `${esc(t.next.label)} (${esc(t.next.why)})` : "—"}.`
      : "Auto-renewal is <strong>off</strong>.";
    const last = t.last ? `<br>Last: <span class="${t.last.ok ? "up" : "down"}">${t.last.ok ? "OK" : "failed"}</span> at ${esc(t.last.time)} (${esc(t.last.reason)}): ${esc(t.last.message)}` : "";
    el.innerHTML = `<p><strong>Access token.</strong> Valid until <span class="${cls}">${esc(t.expires_label || "unknown")} IST${left}</span>. ${plan}${last}</p>
      <p><button id="renewNow" ${t.busy || t.state === "expired" ? "disabled" : ""}>Renew now</button>
      <span class="muted">Renewing replaces the token everywhere at once: a <code>history.py</code> or <code>backtest.py</code> still running with the old one stops working.</span>
      <span id="renewResult"></span></p>`;
    $("renewNow").addEventListener("click", async () => {
      if (!confirm("Renew the Dhan access token now? The current token stops working immediately.")) return;
      $("renewNow").disabled = true; $("renewResult").textContent = " renewing…";
      try {
        const res = await fetch("/api/token/renew", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
        const r = await res.json();
        $("renewResult").textContent = r.result ? ` ${r.result.ok ? "✓" : "✗"} ${r.result.message}` : ` ✗ ${r.error || res.status}`;
        $("renewResult").className = r.result && r.result.ok ? "up" : "down";
      } catch (e) { $("renewResult").textContent = ` ✗ ${e}`; $("renewResult").className = "down"; }
      setTimeout(loadToken, 1500);
    });
  }
  loadToken();
  setInterval(() => { if (!document.hidden && !($("renewNow") || {}).disabled) loadToken(); }, 60_000);

  // Daily stock-list update (watchlist.csv): schedule, last result, "Update now".
  let stockTimer = null;
  async function loadStocklist() {
    clearTimeout(stockTimer);
    let t;
    try { t = await (await fetch("/api/stocklist", { cache: "no-store" })).json(); } catch { return; }
    const el = $("stocklistPanel");
    el.hidden = false;
    if (!t.available) { el.innerHTML = `<p><strong>Stock list.</strong> <span class="muted">${esc(t.reason)}</span></p>`; return; }
    const f = t.file || {}, last = t.last;
    const plan = t.enabled
      ? `Updated every day at <strong>${esc(t.times.length ? t.times.join(", ") : "no set times")}</strong> IST (a missed time runs when the app is up). Next: ${esc(t.next || "—")}.`
      : "Daily update is <strong>off</strong> (Stock list group below).";
    const list = (label, xs) => xs && xs.length ? `<br>${label}: ${xs.map(esc).join(", ")}${xs.length >= 30 ? ", …" : ""}` : "";
    const res = last ? `<br>Last: <span class="${last.ok ? "up" : "down"}">${last.ok ? (last.changed ? "updated" : "no changes") : last.refused ? "refused" : "failed"}</span>
        at ${esc(last.time)} (${esc(last.reason)}): ${esc(last.message || "")}${last.seconds !== undefined ? ` <span class="muted">· ${esc(last.seconds)} s</span>` : ""}
        ${last.info && last.info.requested ? `<span class="muted">· ${esc(last.info.fetched)} of ${esc(last.info.requested)} sector lookups</span>` : ""}
        ${last.applied && last.applied.error ? `<br><span class="down">${esc(last.applied.error)}</span>` : ""}
        ${list("New", last.added)}${list("Removed", last.removed)}${list("Renamed", (last.renamed || []).map((p) => `${p[0]} → ${p[1]}`))}` : "";
    el.innerHTML = `<p><strong>Stock list.</strong> ${esc(f.path || "watchlist.csv")}: ${f.rows !== null && f.rows !== undefined ? `${Number(f.rows).toLocaleString("en-IN")} stocks` : "missing"}${f.written ? `, written ${esc(f.written)}` : ""}. ${plan}${res}</p>
      <p><button id="stockNow" ${t.busy ? "disabled" : ""}>${t.busy ? "Updating…" : "Update now"}</button>
      <span class="muted">Downloads NSE's stock lists and Dhan's instrument list (no orders, no access-token change), asks Dhan for the sectors of up to ${esc(t.info_per_run)} new stocks, and switches the running screener to the new list.</span>
      <span id="stockResult"></span></p>`;
    $("stockNow").addEventListener("click", async () => {
      $("stockNow").disabled = true; $("stockResult").textContent = " starting…";
      try {
        const res = await fetch("/api/stocklist/update", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
        const r = await res.json();
        $("stockResult").textContent = r.started ? "" : ` ✗ ${r.error || res.status}`;
        $("stockResult").className = r.started ? "" : "down";
      } catch (e) { $("stockResult").textContent = ` ✗ ${e}`; $("stockResult").className = "down"; }
      stockTimer = setTimeout(loadStocklist, 1500);
    });
    if (t.busy) stockTimer = setTimeout(loadStocklist, 2000);                       // follow a running update
  }
  loadStocklist();
  setInterval(() => { if (!document.hidden && !($("stockNow") || {}).disabled) loadStocklist(); }, 60_000);
  // Dhan request budget (shared by the app, history.py, universe.py) and the nightly history backfill.
  let backfillTimer = null;
  async function loadBackfill() {
    clearTimeout(backfillTimer);
    let t;
    try { t = await (await fetch("/api/backfill", { cache: "no-store" })).json(); } catch { return; }
    const el = $("backfillPanel");
    el.hidden = false;
    const n = (x) => Number(x || 0).toLocaleString("en-IN");
    const u = t.budget;
    let usage = "";
    if (u && u.available) {
      const row = (w, label) => {
        const pct = Math.min(100, 100 * u.used[w] / u.caps[w]);
        const bg = w === "day" ? `${n(u.background_caps.day)}, its own ≤ ${n(u.background_day_max)}` : n(u.background_caps[w]);
        return `<tr><td>${label}</td><td>${n(u.used[w])}</td><td>${n(u.caps[w])}</td><td>${bg}</td><td>${n(u.limits[w])}</td>
          <td><span class="meter ${pct >= 80 ? "warn" : ""}"><span style="width:${pct.toFixed(0)}%"></span></span></td></tr>`;
      };
      const hold = u.holding && u.holding !== "second"
        ? `<br><span class="warn">Requests are waiting (${esc(u.holding)}) until about ${esc(u.resume_at)}.</span>` : "";
      const days = (u.days || []).map((d) => `${esc(d.day.slice(5))}: ${n(d.requests)}${d.background ? ` (${n(d.background)} background)` : ""}${d.refused ? `, <span class="down">${n(d.refused)} refused</span>` : ""}`).join(" · ");
      usage = `<p><strong>Dhan request limits.</strong> The app, <code>history.py</code> and <code>universe.py</code> count their Dhan data requests together
        (${esc(u.file)}) and wait for room instead of being refused. After a refusal every request pauses (2 s, doubling up to the maximum).${hold}</p>
        <table class="usage"><tr><th>Window</th><th>Used</th><th>App cap</th><th>Background cap</th><th>Dhan limit</th><th></th></tr>
        ${row("second", "This second")}${row("minute", "Last minute")}${row("hour", "Last hour")}${row("day", "Today (IST)")}</table>
        <p class="muted">Background today: ${n(u.background_today)} of ${n(u.background_day_max)} · refused by Dhan: ${n(u.refused_10m)} of ${n(u.sent_10m)} sent in the last 10 min, ${n(u.refused_hour)} in the last hour, ${n(u.refused_today)} today${u.last_refusal ? ` (last ${esc(u.last_refusal)})` : ""}
        ${u.paused_s > 0 ? ` · <span class="down">paused ${Math.ceil(u.paused_s)} s</span>` : ""}${u.waits ? ` · this app waited ${n(u.waits)} times (${n(Math.round(u.waited_s))} s)` : ""}${days ? `<br>Last days: ${days}` : ""}</p>`;
    } else if (u) {
      usage = `<p><strong>Dhan request limits.</strong> <span class="muted">${esc(u.reason || "unavailable")}</span></p>`;
    }
    if (!t.available) {
      el.innerHTML = `${usage}<p><strong>History backfill.</strong> <span class="muted">${esc(t.reason)}</span></p>`;
      return;
    }
    const last = t.last;
    const p = t.progress;
    const plan = !t.enabled ? "The nightly backfill is <strong>off</strong> (group below)."
      : !t.valid ? `<span class="down">Start and stop times are not valid.</span>`
      : `Every night after a trading day, <strong>${esc(t.start)}–${esc(t.stop)}</strong> IST: the day's candles for every stock the screener follows, plus NIFTY 50 and the sector indices
         (${esc(t.intervals.join("/"))}-min for ${n(t.intraday_days)} days, daily for ${n(t.daily_days)} days; ${esc(t.workers)} at once).
         ${t.up_to_date ? `Up to date with the session that closed ${esc(t.last_session_close)}; next start ${esc(t.next)}.` : `Next: ${esc(t.next || "—")}.`}`;
    const running = p ? `<br><span class="warn">Running</span> since ${esc(p.started.slice(11, 16))}: ${n(p.done)} of ${p.total === null ? "…" : n(p.total)} series${p.current ? ` (latest ${esc(p.current)})` : ""}${p.refused ? `, ${n(p.refused)} refused and queued again` : ""}${t.stop_at ? `; stops at ${esc(t.stop_at)}` : ""}.` : "";
    const res = last ? `<br>Last: <span class="${last.ok ? "up" : last.stopped ? "warn" : "down"}">${last.ok ? "done" : last.stopped ? "paused" : "incomplete"}</span>
        at ${esc(last.time)} (${esc(last.reason)}): ${esc(last.message)}${last.failed && last.failed.length ? `<br><span class="muted">Failed: ${last.failed.map(esc).join(", ")}${last.failed_count > last.failed.length ? ", …" : ""}</span>` : ""}` : "";
    el.innerHTML = `${usage}<p><strong>History backfill.</strong> ${plan}${running}${res}</p>
      <p><button id="backfillRun" ${t.busy ? "disabled" : ""}>Run now</button> <button id="backfillStop" ${t.busy ? "" : "disabled"}>Stop</button>
      <span class="muted">Only downloads what <code>data/market.sqlite</code> doesn't have yet, as background work: it uses a smaller share of Dhan's limits than the screener. Same as <code>python history.py backfill</code>.</span>
      <span id="backfillResult"></span></p>`;
    const act = async (what) => {
      $("backfillRun").disabled = $("backfillStop").disabled = true; $("backfillResult").textContent = what === "run" ? " starting…" : " stopping…";
      try {
        const r0 = await fetch(`/api/backfill/${what}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
        const r = await r0.json();
        $("backfillResult").textContent = r.ok ? "" : ` ✗ ${r.error || r0.status}`;
        $("backfillResult").className = r.ok ? "" : "down";
      } catch (e) { $("backfillResult").textContent = ` ✗ ${e}`; $("backfillResult").className = "down"; }
      backfillTimer = setTimeout(loadBackfill, 1500);
    };
    $("backfillRun").addEventListener("click", () => act("run"));
    $("backfillStop").addEventListener("click", () => act("stop"));
    if (t.busy) backfillTimer = setTimeout(loadBackfill, 5000);                    // follow a running backfill
    if (location.hash === "#backfillPanel" && !loadBackfill.shown) { loadBackfill.shown = true; el.scrollIntoView(); }
  }
  loadBackfill();
  setInterval(() => { if (!document.hidden) loadBackfill(); }, 30_000);
  window.addEventListener("beforeunload", (e) => { if (Object.keys(pending).length) { e.preventDefault(); e.returnValue = ""; } });
  load();
})();
