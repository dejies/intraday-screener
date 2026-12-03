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
    $("notes").innerHTML = `<p><strong>How this works.</strong> Changes are checked together on the server and apply to the running screener from its
      next refresh, except those marked <span class="tag restart">restart</span>, which take effect when you restart <code>app.py</code>.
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
  function report(r) {
    const parts = [];
    if (r.applied && r.applied.length) parts.push(`applied live: ${r.applied.length}`);
    if (r.restart && r.restart.length) parts.push(`restart app.py for: ${r.restart.join(", ")}`);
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
  window.addEventListener("beforeunload", (e) => { if (Object.keys(pending).length) { e.preventDefault(); e.returnValue = ""; } });
  load();
})();
