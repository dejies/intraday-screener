// Floating "Announcements" window: NSE corporate filings labelled bullish / bearish by announcement_rules.json,
// one card per stock and session (GET /api/announcements). The dashboard push carries a brief (newest alert id,
// unread count); a new alert beeps (the dashboard's sound switch), flashes the window and opens it. The window can
// be dragged by its title bar, opened / closed with N, and remembers where it was. Closing it marks what it
// showed as read. Symbols the screener follows open the stock detail panel (app.js handles a.sym clicks). The search
// box at the top finds a stock or a word in the session's filings: symbol, company, sector, subject, text, rule.
(() => {
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const num = (v, d = 2) => (v === null || v === undefined || Number.isNaN(v)) ? "—"
    : Number(v).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d });
  const signed = (v) => (v === null || v === undefined) ? "" : `${v > 0 ? "+" : ""}${num(v)}%`;
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
  };
  const SENT = { bullish: ["▲", "BULLISH"], bearish: ["▼", "BEARISH"], mixed: ["◆", "MIXED"], watch: ["●", "WATCH"], other: ["·", "OTHER"] };
  const STRENGTH = (n) => (n >= 3 ? "strong" : n === 2 ? "moderate" : n === 1 ? "weak" : "");
  const FILTERS = [["alerts", "Alerts"], ["bullish", "Bullish"], ["bearish", "Bearish"], ["other", "Other"]];

  let data = null, day = "", filter = store.get("anwFilter") || "alerts", showOut = false, showRules = false;
  let open = store.get("anwOpen") === "1", sound = store.get("anwSound") !== "0", autoOpen = store.get("anwAutoOpen") !== "0";
  let known = null, brief = null, timer = null, busy = false, fresh = new Set(), message = "", query = "";
  let pos = null;
  try { pos = JSON.parse(store.get("anwPos") || "null"); } catch { pos = null; }

  const win = document.createElement("section");
  win.id = "annWin"; win.className = "anw"; win.hidden = true;
  win.setAttribute("aria-label", "NSE corporate announcements");
  win.innerHTML = `
    <div class="anw-head" id="anwHead" title="Drag to move">
      <button class="anw-title" id="anwToggle" aria-expanded="false" aria-controls="anwBody" title="Open or close (keyboard: N)"><span class="chev">▲</span> 📢 Announcements</button>
      <span class="anw-counts" id="anwCounts"></span>
      <button class="anw-icon" id="anwSound" title="Sound for new announcement alerts (uses the dashboard's sound switch)">🔔</button>
    </div>
    <div class="anw-body" id="anwBody" hidden>
      <div class="anw-search" id="anwSearchRow" hidden>
        <input id="anwSearch" type="search" placeholder="Search symbol, company or filing text" autocomplete="off" spellcheck="false"
          aria-label="Search the announcements">
      </div>
      <div id="anwView"></div>
    </div>`;
  document.body.appendChild(win);
  const head = win.querySelector("#anwHead"), body = win.querySelector("#anwBody");
  // The search box stays put while the rest re-renders (every minute), so typing is never interrupted
  const view = win.querySelector("#anwView"), search = win.querySelector("#anwSearch");

  // ---------------------------------------------------------------- position (anchored to the bottom-right corner)
  function place() {
    const vw = window.innerWidth, vh = window.innerHeight, w = win.offsetWidth || 400, hh = head.offsetHeight || 38;
    if (pos) {
      pos.right = Math.max(0, Math.min(pos.right, vw - Math.min(w, vw)));
      pos.bottom = Math.max(0, Math.min(pos.bottom, vh - hh));
      win.style.right = `${pos.right}px`; win.style.bottom = `${pos.bottom}px`;
    } else { win.style.right = ""; win.style.bottom = ""; }
    const bottom = pos ? pos.bottom : parseFloat(getComputedStyle(win).bottom) || 54;
    body.style.maxHeight = `${Math.max(140, Math.min(vh * 0.7, vh - bottom - hh - 12))}px`;
  }
  let drag = null;
  head.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 || e.target.closest("#anwSound")) return;
    const r = win.getBoundingClientRect();
    drag = { x: e.clientX, y: e.clientY, r, moved: false, id: e.pointerId };
  });
  window.addEventListener("pointermove", (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (!drag.moved && Math.abs(dx) + Math.abs(dy) < 5) return;
    if (!drag.moved) { drag.moved = true; win.classList.add("dragging"); try { head.setPointerCapture(drag.id); } catch { /* ok */ } }
    pos = { right: window.innerWidth - (drag.r.right + dx), bottom: window.innerHeight - (drag.r.bottom + dy) };
    place();
  });
  const endDrag = () => {
    if (!drag) return;
    if (drag.moved) { store.set("anwPos", JSON.stringify(pos)); win.classList.remove("dragging"); win._justDragged = true; setTimeout(() => { win._justDragged = false; }, 0); }
    drag = null;
  };
  window.addEventListener("pointerup", endDrag);
  window.addEventListener("pointercancel", endDrag);
  head.addEventListener("dblclick", (e) => { if (!e.target.closest("button")) { pos = null; store.set("anwPos", "null"); place(); } });
  window.addEventListener("resize", place);

  // ---------------------------------------------------------------- open / close
  function setOpen(v, byUser = false) {
    if (open && !v && byUser) markShownRead();          // closing = "I've seen these"
    open = v;
    store.set("anwOpen", v ? "1" : "0");
    win.classList.toggle("open", v);
    body.hidden = !v;
    win.querySelector("#anwToggle").setAttribute("aria-expanded", String(v));
    if (v) { load(); if (!timer) timer = setInterval(() => { if (!document.hidden && open) load(); }, 60000); }
    else { clearInterval(timer); timer = null; fresh.clear(); }
    place();
  }
  win.querySelector("#anwToggle").addEventListener("click", () => { if (!win._justDragged) setOpen(!open, true); });
  const renderSound = () => {
    const b = win.querySelector("#anwSound");
    const on = window.ScreenerSound && window.ScreenerSound.on();
    b.textContent = sound ? "🔔" : "🔕";
    b.title = !sound ? "Announcement sound off: click to switch on"
      : on ? "Announcement sound on: click to switch off" : "Announcement sound on, but the dashboard's sound is off: switch it on in the alert bar";
    b.classList.toggle("waiting", sound && !on);
  };
  win.querySelector("#anwSound").addEventListener("click", (e) => { e.stopPropagation(); sound = !sound; store.set("anwSound", sound ? "1" : "0"); renderSound(); });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "n" && e.key !== "N") return;
    if (e.metaKey || e.ctrlKey || e.altKey || win.hidden) return;
    const t = e.target;
    if (t && (t.isContentEditable || ["INPUT", "SELECT", "TEXTAREA"].includes(t.tagName))) return;
    setOpen(!open, true);
  });

  // ---------------------------------------------------------------- data
  async function post(url, payload) {
    const res = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload || {}) });
    return res.json();
  }
  async function fetchView(d) {
    const res = await fetch(`/api/announcements${d ? `?day=${encodeURIComponent(d)}` : ""}`, { cache: "no-store" });
    return res.json();
  }
  async function load(notify = false) {
    if (busy) return;
    busy = true;
    try {
      data = await fetchView(day);
      if (notify) {
        const cur = !day || day === data.current ? data : await fetchView("");
        const news = (cur.cards || []).filter((c) => c.alert && c.notify_id && c.notify_id > (known || 0));
        known = Math.max(known || 0, ...news.map((c) => c.notify_id), (brief && brief.latest) || 0);
        if (news.length) alertNew(news);
      }
    } catch (e) {
      data = data || { available: false, reason: `Couldn't load the announcements: ${e}` };
    } finally { busy = false; }
    render();
  }
  function alertNew(cards) {
    cards.forEach((c) => fresh.add(c.key));
    const bull = cards.some((c) => c.sentiment === "bullish" || c.sentiment === "mixed");
    if (sound && window.ScreenerSound) window.ScreenerSound.beep(bull ? "up" : "down");
    win.classList.remove("flash"); void win.offsetWidth; win.classList.add("flash");
    if (autoOpen && !open) setOpen(true);
  }
  const words = () => query.toLowerCase().split(/\s+/).filter(Boolean);
  function haystack(c) {                                // what the search looks in, built once per card
    if (c._hay === undefined) {
      c._hay = [c.symbol, c.company, c.sector, ...(c.events || []).flatMap((e) =>
        [e.subject, e.text, ...(e.rules || []).map((r) => r.label)])].map((x) => String(x ?? "").toLowerCase()).join("\u0001");
    }
    return c._hay;
  }
  const inTab = (c, f) => (f === "alerts" ? c.alert
    : f === "bullish" ? c.sentiment === "bullish" || c.sentiment === "mixed"
      : f === "bearish" ? c.sentiment === "bearish" || c.sentiment === "mixed"
        : c.sentiment === "watch" || c.sentiment === "other");
  function visibleCards(f = filter) {
    const cards = (data && data.cards) || [], w = words();
    return cards.filter((c) => {
      // a search also finds stocks outside your price band: you asked for that stock
      if (w.length) { const h = haystack(c); if (!w.every((x) => h.includes(x))) return false; }
      else if (c.in_band === false && !showOut) return false;
      return inTab(c, f);
    });
  }
  async function markRead(ids) {
    if (!ids.length) return;
    try { await post("/api/announcements/seen", { ids }); } catch { /* next load shows them again */ }
  }
  function markShownRead() {
    if (!data || !data.cards) return;
    const ids = data.cards.filter((c) => c.unseen).flatMap((c) => c.ids);
    if (ids.length) { markRead(ids); data.cards.forEach((c) => { if (c.unseen) c.unseen = false; }); if (brief) brief.unseen = 0; renderHead(); }
  }

  // ---------------------------------------------------------------- rendering
  function renderHead() {
    const b = brief || {};
    const parts = [];
    if (b.bullish) parts.push(`<span class="up" title="Bullish alerts">▲${b.bullish}</span>`);
    if (b.bearish) parts.push(`<span class="down" title="Bearish alerts">▼${b.bearish}</span>`);
    if (b.unseen) parts.push(`<span class="anw-new" title="Unread alerts">${b.unseen} new</span>`);
    if (b.problem) parts.push('<span class="anw-warn" title="The last check failed or the rules file has a problem: open the window">!</span>');
    if (!parts.length) parts.push(`<span class="muted">${b.active ? "checking" : "paused"}${b.next ? ` · next ${esc(b.next)}` : ""}</span>`);
    win.querySelector("#anwCounts").innerHTML = parts.join(" ");
    renderSound();
  }
  function priceHtml(c) {
    const p = c.price || {};
    const v = p.ltp ?? p.pdc;
    if (v === null || v === undefined) return "";
    const chg = p.chg_pct === null || p.chg_pct === undefined ? "" : ` <span class="${p.chg_pct >= 0 ? "up" : "down"}">${signed(p.chg_pct)}</span>`;
    return `<span class="anc-px">₹${num(v)}${chg}</span>`;
  }
  function eventHtml(e) {
    const rules = (e.rules || []).filter((r) => r.sentiment).map((r) => `${esc(r.label)}${r.weight ? ` (${r.sentiment === "bearish" ? "−" : "+"}${r.weight})` : ""}`).join(" · ");
    const copies = (e.copies || []).map((x) => `<a href="${esc(x.link)}" target="_blank" rel="noopener noreferrer">${esc(x.time)}${x.xbrl ? " XBRL" : ""}</a>`).join(", ");
    return `<li class="${e.unread ? "unread" : ""}"><span class="sdot s-${esc(e.sentiment)}" title="${esc(e.sentiment)}">${esc((SENT[e.sentiment] || ["·"])[0])}</span>
      <span class="anc-t">${esc(e.time)}</span> <b>${esc(e.subject || "Filing")}</b>
      <div class="anc-text">${esc(e.text)} <a href="${esc(e.link)}" target="_blank" rel="noopener noreferrer" title="The filing on NSE">filing ↗</a></div>
      ${rules || copies ? `<div class="muted">${rules}${rules && copies ? " · " : ""}${copies ? `also filed ${copies} (duplicate${e.copies.length === 1 ? "" : "s"}, folded)` : ""}</div>` : ""}</li>`;
  }
  function cardHtml(c) {
    const [icon, word] = SENT[c.sentiment] || SENT.other;
    const symbol = c.in_scan ? `<a class="sym" href="#" data-sym="${esc(c.symbol)}">${esc(c.symbol)}</a>` : `<b>${esc(c.symbol)}</b>`;
    const strength = STRENGTH(c.strength);
    const n = c.events.length;
    const meta = [esc(c.company || ""), esc(c.sector || ""), c.series && c.series !== "EQ" ? `series ${esc(c.series)}` : "",
      `${n} filing${n === 1 ? "" : "s"}`, strength && (c.sentiment === "bullish" || c.sentiment === "bearish" || c.sentiment === "mixed")
        ? `${strength} (${c.score > 0 ? "+" : ""}${c.score})` : "", c.routine ? `+${c.routine} routine` : ""].filter(Boolean).join(" · ");
    const mw = window.MyWatchlist && window.MY_WATCHLIST_ON, on = mw && window.MyWatchlist.has(c.symbol);
    const star = mw ? `<button class="anc-star ${on ? "on" : ""}" data-star="${esc(c.symbol)}" title="${on ? "On My watchlist: click to take it off" : "Add to My watchlist (the violet window follows its filings and headlines)"}">${on ? "★" : "☆"}</button>` : "";
    return `<article class="anc s-${esc(c.sentiment)} ${c.unseen ? "unseen" : ""} ${fresh.has(c.key) ? "fresh" : ""} ${c.alert ? "" : "quiet"}" data-key="${esc(c.key)}">
      <div class="anc-top"><span class="sbadge s-${esc(c.sentiment)}">${icon} ${word}</span> ${symbol}${star} ${priceHtml(c)}
        ${c.unseen ? '<span class="anw-new">new</span>' : ""}<span class="anc-time">${esc(c.updated)}</span></div>
      <div class="muted anc-meta">${meta}</div>
      ${c.band_note ? `<div class="anc-band">${esc(c.band_note)}</div>` : ""}
      <ul class="anc-ev">${c.events.map(eventHtml).join("")}</ul></article>`;
  }
  function statusHtml() {
    const s = data.schedule || {}, l = data.last;
    const parts = [];
    if (l && l.ok) {
      parts.push(`Checked ${esc(l.time)}${l.reason === "manual" ? " (Check now)" : ""}: ${l.new} new filing${l.new === 1 ? "" : "s"} for listed stocks` +
        `${l.copies ? `, ${l.copies} duplicate${l.copies === 1 ? "" : "s"} folded` : ""}`);
    } else if (l) parts.push(`<span class="anw-err">Check at ${esc(l.time)} failed: ${esc(l.error)}</span>`);
    else parts.push("Not checked yet");
    if (!s.enabled) parts.push("scheduled checks are off (Settings → Announcements)");
    else if (s.active) parts.push(`next check ${esc(s.next || "—")}`);
    else parts.push(`paused (${esc(s.paused === "market hours" ? "market hours" : s.paused === "night" ? "night" : "outside the check times")}) · next check ${esc(s.next || "—")}`);
    return parts.join(" · ");
  }
  function rulesHtml() {
    const r = data.rules || {};
    const rows = (r.list || []).filter((x) => x.sentiment !== "ignore").map((x) => `<tr><td><span class="sdot s-${esc(x.sentiment)}">${esc((SENT[x.sentiment] || ["·"])[0])}</span> ${esc(x.label)}</td>
      <td>${esc(x.sentiment)}</td><td>${x.weight ? (x.sentiment === "bearish" ? "−" : "+") + x.weight : ""}</td></tr>`).join("");
    const ignored = (r.list || []).filter((x) => x.sentiment === "ignore").map((x) => esc(x.label)).join(" · ");
    return `<div class="anw-rules"><p class="muted"><b>${esc(r.file)}</b>: ${r.count} rules, loaded ${esc(r.loaded || "—")}. Edit the file to change them; the app reloads it at the next check and re-labels what it has.
      A filing's score adds the bullish weights and subtracts the bearish ones. These are keyword rules: they tell what kind of news it is, not how big; open the filing.</p>
      <table><thead><tr><th>Rule</th><th>Label</th><th>Weight</th></tr></thead><tbody>${rows}</tbody></table>
      <p class="muted">Routine, not shown: ${ignored}</p></div>`;
  }
  function render() {
    if (!open || !data) { renderHead(); return; }
    if (!data.available) {
      win.querySelector("#anwSearchRow").hidden = true;
      view.innerHTML = `<p class="muted anw-pad">${esc(data.reason || "Announcements aren't available.")}</p>`; return;
    }
    win.querySelector("#anwSearchRow").hidden = false;
    const cards = visibleCards(), c = data.counts || {};
    const n = Object.fromEntries(FILTERS.map(([k]) => [k, visibleCards(k).length]));
    const st = data.settings || {};
    const days = (data.days || []).map((d) => `<option value="${esc(d)}" ${d === data.day ? "selected" : ""}>${esc(d === data.current ? `${d} (now)` : d)}</option>`).join("");
    const errors = (data.rules && data.rules.errors) || [];
    const gap = data.last && data.last.gap;
    const elsewhere = FILTERS.filter(([k]) => k !== filter && n[k]).map(([k, t]) => `${n[k]} under ${t}`).join(" · ");
    const empty = words().length
      ? `No ${filter === "alerts" ? "alert" : "filing"} here matches “${esc(query)}”${elsewhere ? `: ${elsewhere}` : " in this session (try another session)"}.`
      : filter === "alerts"
        ? `No alerts for this session yet${n.bullish + n.bearish ? ` (${n.bullish + n.bearish} weaker bullish / bearish filings under the other tabs)` : ""}.`
        : "Nothing here.";
    view.innerHTML = `
      <div class="anw-bar"><span class="wseg" role="group" aria-label="Show">${FILTERS.map(([k, t]) => `<button data-f="${k}" aria-pressed="${filter === k}">${t} <span class="n">${n[k]}</span></button>`).join("")}</span>
        <select id="anwDay" title="Session: filings made after one session opens belong to the next">${days}</select></div>
      <div class="anw-status muted">${statusHtml()} <button id="anwCheck" ${data.busy ? "disabled" : ""} title="Check the NSE feed now (works outside the check times too)">Check now</button>${message ? ` <span>${esc(message)}</span>` : ""}</div>
      ${errors.length ? `<div class="banner error anw-pad">Rules file problem: ${errors.map(esc).join("; ")}</div>` : ""}
      ${gap ? `<div class="banner anw-pad">${esc(gap)}</div>` : ""}
      ${c.outside_band && !words().length ? `<div class="muted anw-pad">${c.outside_band} stock${c.outside_band === 1 ? "" : "s"} outside your price band (₹${num(st.min_price, 0)}–${st.max_price ? "₹" + num(st.max_price, 0) : "any"}) ${showOut ? "shown" : "hidden"} · <a href="#" id="anwOut">${showOut ? "hide" : "show"}</a></div>` : ""}
      <div class="anw-list">${cards.map(cardHtml).join("") || `<p class="muted anw-pad">${empty}</p>`}</div>
      <div class="anw-foot muted">
        <button id="anwRead" ${c.unseen ? "" : "disabled"}>Mark all read</button>
        <label title="Open this window when a new alert arrives"><input type="checkbox" id="anwAuto" ${autoOpen ? "checked" : ""}> open on new alerts</label>
        <a href="#" id="anwRulesBtn">${showRules ? "hide rules" : "rules"}</a> · <a href="/settings#Announcements">settings</a>
        <span>Alerts: ${esc((st.alert_on || []).join(", ") || "none")}, score ≥ ${esc(st.min_weight)}. From ${esc(data.source)}. Keyword rules, not advice.</span>
      </div>
      ${showRules ? rulesHtml() : ""}`;
    renderHead();
  }
  body.addEventListener("click", async (e) => {
    const st = e.target.closest("[data-star]");
    if (st) { st.disabled = true; if (window.MyWatchlist) await window.MyWatchlist.toggle(st.dataset.star); render(); return; }
    const f = e.target.closest(".wseg button");
    if (f) { filter = f.dataset.f; store.set("anwFilter", filter); render(); return; }
    if (e.target.id === "anwCheck") {
      e.target.disabled = true; message = "checking…"; render();
      try { const r = await post("/api/announcements/refresh", {}); message = r.ok ? `done: ${r.new} new` : (r.message || r.error || "failed"); }
      catch (err) { message = `failed: ${err}`; }
      await load(true); setTimeout(() => { message = ""; render(); }, 8000); return;
    }
    if (e.target.id === "anwRead") { markShownRead(); render(); return; }
    if (e.target.id === "anwRulesBtn") { e.preventDefault(); showRules = !showRules; render(); return; }
    if (e.target.id === "anwOut") { e.preventDefault(); showOut = !showOut; render(); return; }
    const card = e.target.closest(".anc");
    if (card && !e.target.closest("a")) {
      const c = (data.cards || []).find((x) => x.key === card.dataset.key);
      if (c && c.unseen) { markRead(c.ids); c.unseen = false; fresh.delete(c.key); if (brief && brief.unseen) brief.unseen--; render(); }
    }
  });
  window.addEventListener("mywatchlist-change", () => { if (open) render(); });     // the ☆ on the cards
  search.addEventListener("input", () => { query = search.value.trim(); render(); });
  search.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && search.value) { e.stopPropagation(); search.value = ""; query = ""; render(); }
  });
  body.addEventListener("change", (e) => {
    if (e.target.id === "anwDay") { day = e.target.value === (data && data.current) ? "" : e.target.value; load(); }
    if (e.target.id === "anwAuto") { autoOpen = e.target.checked; store.set("anwAutoOpen", autoOpen ? "1" : "0"); }
  });

  window.AnnounceWindow = {
    // app.js calls this with every snapshot: null = announcements switched off on the server
    updated(b) {
      if (!b) { win.hidden = true; return; }
      if (win.hidden) { win.hidden = false; setOpen(open); }
      brief = b;
      if (known === null) { known = b.latest || 0; renderHead(); return; }    // first look: old alerts don't beep
      if ((b.latest || 0) > known) load(true);
      else renderHead();
    },
  };
})();
