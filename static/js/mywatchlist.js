// Floating violet "My watchlist" window (screener/mywatchlist.py, GET /api/mywatchlist): your own stocks, separate
// from watchlist.csv, and the news about them: their NSE filings (any that isn't routine) and the World news
// headlines that name them. The dashboard push carries a brief (your symbols, unread count, newest item); a new
// item flashes the window, opens it and plays its own chime (the dashboard's sound switch). Stocks are added with
// the ☆ on a stock's chart panel or an Announcements card, or with the box here. W opens / closes it; it can be
// dragged by its title bar and remembers where it was. Closing it marks what it showed as read.
(() => {
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const num = (v, d = 2) => (v === null || v === undefined || Number.isNaN(v)) ? "—"
    : Number(v).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d });
  const signed = (v) => (v === null || v === undefined) ? "" : `${v > 0 ? "+" : ""}${num(v)}%`;
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
  };
  const SENT = { bullish: ["▲", "BULLISH"], bearish: ["▼", "BEARISH"], watch: ["●", "WATCH"], other: ["·", "FILING"] };
  const FILTERS = [["all", "All"], ["filing", "Filings"], ["news", "Headlines"]];

  let open = store.get("mwOpen") === "1", sound = store.get("mwSound") !== "0", autoOpen = store.get("mwAutoOpen") !== "0";
  let filter = store.get("mwFilter") || "all", data = null, brief = null, known = null, busy = false, timer = null;
  let editing = null, focusEditor = false, message = "", symbols = new Set(), loadedFor = "";
  let pos = null;
  try { pos = JSON.parse(store.get("mwPos") || "null"); } catch { pos = null; }

  const win = document.createElement("section");
  win.id = "mwWin"; win.className = "mww"; win.hidden = true;
  win.setAttribute("aria-label", "My watchlist: news about your stocks");
  win.innerHTML = `
    <div class="mww-head" id="mwHead" title="Drag to move">
      <button class="mww-title" id="mwToggle" aria-expanded="false" aria-controls="mwBody" title="Open or close (keyboard: W)"><span class="chev">▲</span> ★ My watchlist</button>
      <span class="mww-counts" id="mwCounts"></span>
      <button class="mww-icon" id="mwSound" title="Chime for news about your stocks (uses the dashboard's sound switch)">🔔</button>
    </div>
    <div class="mww-body" id="mwBody" hidden>
      <form class="mww-add" id="mwAddForm" autocomplete="off">
        <input id="mwAdd" type="search" list="mwSug" placeholder="Add a stock: symbol or company" spellcheck="false" aria-label="Add a stock to My watchlist">
        <datalist id="mwSug"></datalist>
        <button type="submit">Add</button>
      </form>
      <div id="mwView"></div>
    </div>`;
  document.body.appendChild(win);
  const head = win.querySelector("#mwHead"), body = win.querySelector("#mwBody"), view = win.querySelector("#mwView");
  const input = win.querySelector("#mwAdd"), sug = win.querySelector("#mwSug");

  // ---------------------------------------------------------------- position (anchored to the bottom-left corner)
  function place() {
    const vw = window.innerWidth, vh = window.innerHeight, w = win.offsetWidth || 400, hh = head.offsetHeight || 38;
    if (pos) {
      pos.left = Math.max(0, Math.min(pos.left, vw - Math.min(w, vw)));
      pos.bottom = Math.max(0, Math.min(pos.bottom, vh - hh));
      win.style.left = `${pos.left}px`; win.style.bottom = `${pos.bottom}px`;
    } else { win.style.left = ""; win.style.bottom = ""; }
    const bottom = pos ? pos.bottom : parseFloat(getComputedStyle(win).bottom) || 54;
    body.style.maxHeight = `${Math.max(140, Math.min(vh * 0.7, vh - bottom - hh - 12))}px`;
  }
  let drag = null;
  head.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 || e.target.closest("#mwSound")) return;
    drag = { x: e.clientX, y: e.clientY, r: win.getBoundingClientRect(), moved: false, id: e.pointerId };
  });
  window.addEventListener("pointermove", (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (!drag.moved && Math.abs(dx) + Math.abs(dy) < 5) return;
    if (!drag.moved) { drag.moved = true; win.classList.add("dragging"); try { head.setPointerCapture(drag.id); } catch { /* ok */ } }
    pos = { left: drag.r.left + dx, bottom: window.innerHeight - (drag.r.bottom + dy) };
    place();
  });
  const endDrag = () => {
    if (!drag) return;
    if (drag.moved) { store.set("mwPos", JSON.stringify(pos)); win.classList.remove("dragging"); win._justDragged = true; setTimeout(() => { win._justDragged = false; }, 0); }
    drag = null;
  };
  window.addEventListener("pointerup", endDrag);
  window.addEventListener("pointercancel", endDrag);
  head.addEventListener("dblclick", (e) => { if (!e.target.closest("button")) { pos = null; store.set("mwPos", "null"); place(); } });
  window.addEventListener("resize", place);

  // ---------------------------------------------------------------- open / close
  function setOpen(v, byUser = false) {
    if (open && !v && byUser && brief && brief.unread) markRead();       // closing = "I've seen these"
    open = v;
    store.set("mwOpen", v ? "1" : "0");
    win.classList.toggle("open", v);
    body.hidden = !v;
    win.querySelector("#mwToggle").setAttribute("aria-expanded", String(v));
    if (v) { load(); if (!timer) timer = setInterval(() => { if (!document.hidden && open) load(); }, 60000); }
    else { clearInterval(timer); timer = null; }
    place();
  }
  win.querySelector("#mwToggle").addEventListener("click", () => { if (!win._justDragged) setOpen(!open, true); });
  const renderSound = () => {
    const b = win.querySelector("#mwSound"), on = window.ScreenerSound && window.ScreenerSound.on();
    b.textContent = sound ? "🔔" : "🔕";
    b.title = !sound ? "My watchlist chime off: click to switch on"
      : on ? "My watchlist chime on: click to switch off" : "Chime on, but the dashboard's sound is off: switch it on in the ⚙ menu or the alert bar";
    b.classList.toggle("waiting", sound && !on);
  };
  win.querySelector("#mwSound").addEventListener("click", (e) => { e.stopPropagation(); sound = !sound; store.set("mwSound", sound ? "1" : "0"); renderSound(); });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "w" && e.key !== "W") return;
    if (e.metaKey || e.ctrlKey || e.altKey || win.hidden) return;
    const t = e.target;
    if (t && (t.isContentEditable || ["INPUT", "SELECT", "TEXTAREA"].includes(t.tagName))) return;
    setOpen(!open, true);
  });

  // ---------------------------------------------------------------- data
  async function post(action, payload) {
    const res = await fetch(`/api/mywatchlist/${action}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload || {}) });
    const out = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(out.error || `HTTP ${res.status}`);
    return out;
  }
  async function load() {
    if (busy) return;
    busy = true;
    try {
      const res = await fetch("/api/mywatchlist", { cache: "no-store" });
      data = await res.json();
      if (data.available) setSymbols(data.stocks.map((s) => s.symbol));
    } catch (e) {
      data = data || { available: false, reason: `Couldn't load My watchlist: ${e}` };
    } finally { busy = false; }
    loadedFor = brief ? `${brief.latest}|${brief.items}|${brief.unread}` : "";
    render();
  }
  function setSymbols(list) {
    const next = new Set(list || []);
    if (next.size === symbols.size && [...next].every((s) => symbols.has(s))) return;
    symbols = next;
    window.dispatchEvent(new CustomEvent("mywatchlist-change", { detail: { symbols: [...symbols] } }));
  }
  async function change(action, sym, extra) {
    try {
      const v = await post(action, { symbol: sym, ...(extra || {}) });
      if (v && v.stocks) { data = { available: true, ...v }; setSymbols(v.stocks.map((s) => s.symbol)); }
      message = "";
      if (open) render();
      return true;
    } catch (e) {
      message = e.message; if (open) render();
      return false;
    }
  }
  async function markRead() {
    try { brief = { ...(brief || {}), ...(await post("read", {})) }; } catch { /* next load shows them again */ }
    if (data && data.items) data.items.forEach((i) => { i.unread = false; });
    renderHead();
    if (open) render();
  }
  function alertNew() {
    if (sound && window.ScreenerSound && window.ScreenerSound.watch) window.ScreenerSound.watch();
    win.classList.remove("flash"); void win.offsetWidth; win.classList.add("flash");
    if (autoOpen && !open) setOpen(true);
    else if (open) load();
    if (document.hidden && "Notification" in window && Notification.permission === "granted") {
      try { new Notification("★ My watchlist", { body: `${brief.unread || "New"} new filing${brief.unread === 1 ? "" : "s"} or headline${brief.unread === 1 ? "" : "s"} about your stocks` }); } catch { /* ok */ }
    }
  }

  // ---------------------------------------------------------------- the add box (suggestions as you type)
  let sugTimer = null, sugFor = "", lastHits = [];
  input.addEventListener("input", () => {
    clearTimeout(sugTimer);
    const q = input.value.trim();
    if (q.length < 2 || q === sugFor) return;
    sugTimer = setTimeout(async () => {
      sugFor = q;
      try {
        const r = await (await fetch(`/api/mywatchlist/find?q=${encodeURIComponent(q)}`, { cache: "no-store" })).json();
        lastHits = r.results || [];
        sug.innerHTML = lastHits.map((h) => `<option value="${esc(h.symbol)}">${esc(h.company || "")}${h.watched ? " (on the list)" : ""}</option>`).join("");
      } catch { /* typing still works */ }
    }, 150);
  });
  input.addEventListener("keydown", (e) => { if (e.key === "Escape" && input.value) { e.stopPropagation(); input.value = ""; } });
  win.querySelector("#mwAddForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    let q = input.value.trim();
    if (!q) return;
    const exact = lastHits.find((h) => h.symbol === q.toUpperCase());
    if (!exact && lastHits.length && q.length >= 2 && sugFor && q.toLowerCase().startsWith(sugFor.toLowerCase().slice(0, 2))) q = lastHits[0].symbol;
    if (await change("add", q.toUpperCase())) { input.value = ""; sug.innerHTML = ""; lastHits = []; sugFor = ""; }
  });

  // ---------------------------------------------------------------- rendering
  function renderHead() {
    const b = brief || {};
    const n = (b.symbols || []).length;
    win.querySelector("#mwCounts").innerHTML = b.unread
      ? `<span class="mww-new" title="New filings and headlines about your stocks">${b.unread} new</span>`
      : `<span class="muted">${n ? `${n} stock${n === 1 ? "" : "s"}${b.items ? ` · ${b.items} item${b.items === 1 ? "" : "s"}` : ""}` : "add stocks with ☆"}</span>`;
    renderSound();
  }
  function stockHtml(s) {
    const p = s.price || {}, v = p.ltp ?? p.pdc;
    const px = v === null || v === undefined ? "" : ` <span class="mwc-px">₹${num(v)}${p.chg_pct === null || p.chg_pct === undefined ? "" : ` <span class="${p.chg_pct >= 0 ? "up" : "down"}">${signed(p.chg_pct)}</span>`}</span>`;
    const sym = s.in_scan ? `<a class="sym" href="#" data-sym="${esc(s.symbol)}">${esc(s.symbol)}</a>` : `<b title="Not in the screener's scan: news only">${esc(s.symbol)}</b>`;
    return `<span class="mwc ${editing === s.symbol ? "editing" : ""}" title="${esc(s.company || "")}${s.sector ? " · " + esc(s.sector) : ""}">${sym}${px}${s.items ? ` <span class="mwc-n" title="Filings and headlines">${s.items}</span>` : ""}
      <button class="mwc-btn" data-edit="${esc(s.symbol)}" title="Words that find its headlines: ${esc(s.words.join(", "))}">✎</button><button class="mwc-btn" data-remove="${esc(s.symbol)}" title="Remove from My watchlist">×</button></span>`;
  }
  function itemHtml(i) {
    const filing = i.kind === "filing", [icon, word] = SENT[i.sentiment] || SENT.other;
    const badge = filing ? `<span class="sbadge s-${esc(i.sentiment || "other")}">${icon} ${word}</span>` : '<span class="mwi-badge">NEWS</span>';
    const sym = symbols.has(i.symbol) && data.stocks.find((s) => s.symbol === i.symbol && s.in_scan)
      ? `<a class="sym" href="#" data-sym="${esc(i.symbol)}">${esc(i.symbol)}</a>` : `<b>${esc(i.symbol)}</b>`;
    const meta = filing
      ? [i.rules && i.rules.length ? esc(i.rules.join(" · ")) : "", i.copies ? `+${i.copies} cop${i.copies === 1 ? "y" : "ies"} folded` : ""].filter(Boolean).join(" · ")
      : `${esc(i.source)}${i.matched ? ` · matched “${esc(i.matched)}”` : ""}`;
    return `<article class="mwi ${filing ? `s-${esc(i.sentiment || "other")}` : "news"} ${i.unread ? "unread" : ""}">
      <div class="mwi-top">${badge} ${sym} ${i.unread ? '<span class="mww-new">new</span>' : ""}<span class="mwi-time">${esc(i.time)}</span></div>
      <div class="mwi-title"><b>${esc(i.title)}</b></div>
      ${i.text ? `<div class="mwi-text">${esc(i.text)}</div>` : ""}
      <div class="muted mwi-meta">${meta}${meta ? " · " : ""}<a href="${esc(i.link)}" target="_blank" rel="noopener noreferrer">${filing ? "filing on NSE ↗" : "read ↗"}</a></div></article>`;
  }
  function render() {
    renderHead();
    if (!open || !data) return;
    if (!data.available) { view.innerHTML = `<p class="muted mww-pad">${esc(data.reason || "My watchlist isn't available.")}</p>`; return; }
    const items = data.items || [], stocks = data.stocks || [];
    const n = { all: items.length, filing: items.filter((i) => i.kind === "filing").length, news: items.filter((i) => i.kind === "news").length };
    const shown = items.filter((i) => filter === "all" || i.kind === filter);
    const ed = editing && stocks.find((s) => s.symbol === editing);
    const src = data.sources || {};
    const typing = ed && view.querySelector("#mwWords");          // a reload while you edit keeps what you typed
    const typed = typing && typing.dataset.for === ed.symbol ? { value: typing.value, focused: document.activeElement === typing } : null;
    view.innerHTML = `
      ${message ? `<div class="mww-msg">${esc(message)}</div>` : ""}
      <div class="mww-stocks">${stocks.map(stockHtml).join("") || '<span class="muted">No stocks yet. Add one above, or with ☆ on a stock\'s chart panel or an Announcements card.</span>'}</div>
      ${ed ? `<form class="mww-words" id="mwWordsForm"><label>Headlines about <b>${esc(ed.symbol)}</b> contain:
          <input id="mwWords" data-for="${esc(ed.symbol)}" value="${esc(ed.words.join(", "))}" placeholder="${esc(ed.company || "")}" spellcheck="false"></label>
          <button type="submit">Save</button> <button type="button" id="mwWordsReset" ${ed.custom_words ? "" : "disabled"}>Company name</button> <button type="button" id="mwWordsClose">Cancel</button>
          <div class="muted">Comma-separated, any case, whole words (e.g. <i>TCS, Tata Consultancy</i>). The symbol in capitals always counts.</div></form>` : ""}
      ${stocks.length ? `<div class="mww-bar"><span class="wseg" role="group" aria-label="Show">${FILTERS.map(([k, t]) => `<button data-f="${k}" aria-pressed="${filter === k}">${t} <span class="n">${n[k]}</span></button>`).join("")}</span></div>
      <div class="mww-list">${shown.map(itemHtml).join("") || `<p class="muted mww-pad">No ${filter === "news" ? "headlines" : filter === "filing" ? "filings" : "filings or headlines"} about these stocks in the last ${data.days} day${data.days === 1 ? "" : "s"}.</p>`}</div>` : ""}
      <div class="mww-foot muted">
        <button id="mwRead" ${data.unread ? "" : "disabled"}>Mark all read</button>
        <label title="Open this window when news about your stocks arrives"><input type="checkbox" id="mwAuto" ${autoOpen ? "checked" : ""}> open on new items</label>
        <span>From ${[src.filings ? "NSE filings" : "", src.news ? "the World news headlines" : ""].filter(Boolean).join(" and ") || "nothing (Announcements and World news are off)"}, last ${data.days} days. Keyword matches, not advice.</span>
      </div>`;
    const w = ed && view.querySelector("#mwWords");
    if (w && typed) { w.value = typed.value; if (typed.focused) w.focus(); }
    else if (w && focusEditor) w.focus();
    focusEditor = false;
  }
  view.addEventListener("click", async (e) => {
    const f = e.target.closest(".wseg button");
    if (f) { filter = f.dataset.f; store.set("mwFilter", filter); render(); return; }
    const rm = e.target.closest("[data-remove]");
    if (rm) { if (editing === rm.dataset.remove) editing = null; await change("remove", rm.dataset.remove); return; }
    const ed = e.target.closest("[data-edit]");
    if (ed) { editing = editing === ed.dataset.edit ? null : ed.dataset.edit; focusEditor = true; render(); return; }
    if (e.target.id === "mwWordsClose") { editing = null; render(); return; }
    if (e.target.id === "mwWordsReset") { const s = editing; editing = null; await change("words", s, { words: [] }); return; }
    if (e.target.id === "mwRead") { markRead(); }
  });
  view.addEventListener("submit", async (e) => {
    if (e.target.id !== "mwWordsForm") return;
    e.preventDefault();
    const s = editing, words = view.querySelector("#mwWords").value;
    editing = null;
    await change("words", s, { words });
  });
  view.addEventListener("change", (e) => {
    if (e.target.id === "mwAuto") { autoOpen = e.target.checked; store.set("mwAutoOpen", autoOpen ? "1" : "0"); }
  });

  window.MyWatchlist = {
    // app.js calls this with every snapshot: null = not available on the server
    updated(b) {
      if (!b) { win.hidden = true; return; }
      if (win.hidden) { win.hidden = false; setOpen(open); }
      brief = b;
      setSymbols(b.symbols);
      if (known === null) { known = b.latest || ""; renderHead(); return; }    // first look: what was there doesn't chime
      if ((b.latest || "") > known) { known = b.latest; alertNew(); }
      if (open && loadedFor && loadedFor !== `${b.latest}|${b.items}|${b.unread}`) load();
      renderHead();
    },
    has: (sym) => symbols.has(String(sym || "").toUpperCase()),
    toggle: (sym) => change(symbols.has(String(sym).toUpperCase()) ? "remove" : "add", String(sym).toUpperCase()),
    open: () => { if (!win.hidden && !open) setOpen(true); },
  };
})();
