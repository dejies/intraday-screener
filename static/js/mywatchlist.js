// Floating violet "My watchlist" window (screener/mywatchlist.py): your own stocks, separate from watchlist.csv, as rows
// with the screener's indicators (the same cells as the main tables, live with every push: app.js draws them). The 📢
// link next to a symbol opens that stock's news in its own window: its NSE filings (any that isn't routine) and the
// headlines of the news feeds that name it. The push carries a brief (your symbols, unread count, newest item); a new item
// flashes the ★ icon in the header (its badge = unread) and plays its own chime; it opens the news too, if you ticked that. Stocks are added with the ☆ on a stock's chart panel or
// an Announcements card, or with the box here. The icon or W opens it, – puts it back. Both windows are dragged by
// their title bars (floatwin.js).
(() => {
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
  };
  const SENT = { bullish: ["▲", "BULLISH"], bearish: ["▼", "BEARISH"], watch: ["●", "WATCH"], other: ["·", "FILING"] };
  const FILTERS = [["all", "All"], ["filing", "Filings"], ["news", "Headlines"]];

  let open = false, sound = store.get("mwSound") !== "0", autoOpen = store.get("mwAutoOpen") === "1";
  let data = null, brief = null, known = null, busy = false, timer = null, again = false, loadedFor = "";
  let editing = null, focusEditor = false, message = "", symbols = new Set(), rows = [];
  const NEWS = { open: false, sym: null, filter: store.get("mwFilter") || "all" };

  // ---------------------------------------------------------------- the main window
  const win = document.createElement("section");
  win.id = "mwWin"; win.className = "mww open"; win.hidden = true;
  win.setAttribute("aria-label", "My watchlist: your own stocks");
  win.innerHTML = `
    <div class="mww-head" id="mwHead" title="Drag to move">
      <span class="mww-title">★ My watchlist</span>
      <span class="mww-counts" id="mwCounts"></span>
      <button class="mww-icon" id="mwSound" title="Chime for news about your stocks (uses the dashboard's sound switch)">🔔</button>
      <button id="mwRead" class="win-read" title="Mark all the news about your stocks as read">Mark all as read</button>
      <button class="tclose" id="mwClose" title="Back to the icon (W)" aria-label="Minimise to the icon">–</button>
    </div>
    <div class="mww-body" id="mwBody">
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
  const fw = window.FloatWin(win, head, body, { key: "mwPos", side: "left", ignore: "button", initial: { x: 16, top: 76 } });
  const icon = window.HeaderIcon("mwIcon", "My watchlist", "W");

  // ---------------------------------------------------------------- the news window (one stock, or all of them)
  const nwin = document.createElement("section");
  nwin.id = "mwNews"; nwin.className = "mww mwn open"; nwin.hidden = true;
  nwin.setAttribute("aria-label", "News about a stock on My watchlist");
  nwin.innerHTML = `
    <div class="mww-head" id="mwnHead" title="Drag to move">
      <span class="mww-title mwn-title" id="mwnTitle">📢 News</span>
      <span class="mww-counts" id="mwnCounts"></span>
      <button class="mww-icon" id="mwnClose" title="Close (marks these read)">×</button>
    </div>
    <div class="mww-body" id="mwnBody"><div id="mwnView"></div></div>`;
  document.body.appendChild(nwin);
  const nhead = nwin.querySelector("#mwnHead"), nbody = nwin.querySelector("#mwnBody"), nview = nwin.querySelector("#mwnView");
  const fwn = window.FloatWin(nwin, nhead, nbody, { key: "mwNewsPos", side: "right", ignore: "#mwnClose", initial: { x: 24, top: 64 } });

  // ---------------------------------------------------------------- open / close
  const startTimer = () => { if (!timer) timer = setInterval(() => { if (!document.hidden && (open || NEWS.open)) load(); }, 60000); };
  const stopTimer = () => { if (!open && !NEWS.open) { clearInterval(timer); timer = null; } };
  function setOpen(v, byUser = false) {
    open = v;
    win.hidden = !v;                                      // hidden, never rebuilt: it reopens as it was
    icon.open(v);
    if (v) { load(); startTimer(); } else stopTimer();
    if (byUser && !v) editing = null;
    if (v) { fw.place(); fw.raise(); }
  }
  icon.el.addEventListener("click", () => setOpen(!open, true));
  win.querySelector("#mwClose").addEventListener("click", () => setOpen(false, true));
  win.querySelector("#mwRead").addEventListener("click", () => markRead(null));
  function openNews(sym) {
    NEWS.open = true; NEWS.sym = sym || null;
    nwin.hidden = false;
    renderNews();
    fwn.place(); fwn.raise();
    if (!data || !data.items) load();
    startTimer();
  }
  function closeNews() {
    if (newsItems().some((i) => i.unread)) markRead(NEWS.sym);      // closing = "I've read these"
    NEWS.open = false; nwin.hidden = true;
    stopTimer();
  }
  nwin.querySelector("#mwnClose").addEventListener("click", closeNews);
  const renderSound = () => {
    const b = win.querySelector("#mwSound"), on = window.ScreenerSound && window.ScreenerSound.on();
    b.textContent = sound ? "🔔" : "🔕";
    b.title = !sound ? "My watchlist chime off: click to switch on"
      : on ? "My watchlist chime on: click to switch off" : "Chime on, but the dashboard's sound is off: switch it on in the ⚙ menu or the alert bar";
    b.classList.toggle("waiting", sound && !on);
  };
  win.querySelector("#mwSound").addEventListener("click", (e) => { e.stopPropagation(); sound = !sound; store.set("mwSound", sound ? "1" : "0"); renderSound(); });
  document.addEventListener("keydown", (e) => {
    const t = e.target;
    if (t && (t.isContentEditable || ["INPUT", "SELECT", "TEXTAREA"].includes(t.tagName))) return;
    if (e.metaKey || e.ctrlKey || e.altKey || icon.el.hidden) return;
    if (e.key === "w" || e.key === "W") setOpen(!open, true);
    else if (e.key === "Escape" && NEWS.open && document.getElementById("detail").hidden) closeNews();
  });

  // ---------------------------------------------------------------- data
  async function post(action, payload) {
    const res = await fetch(`/api/mywatchlist/${action}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload || {}) });
    const out = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(out.error || `HTTP ${res.status}`);
    return out;
  }
  async function load() {
    if (busy) { again = true; return; }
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
    renderNews();
    if (again) { again = false; load(); }                  // asked for meanwhile: this answer may be older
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
      render(); renderNews();
      return true;
    } catch (e) {
      message = e.message; render();
      return false;
    }
  }
  async function markRead(sym) {
    try { brief = { ...(brief || {}), ...(await post("read", sym ? { symbol: sym } : {})) }; } catch { /* next load shows them again */ }
    if (data && data.items) data.items.forEach((i) => { if (!sym || i.symbol === sym) i.unread = false; });
    if (data && data.stocks) data.stocks.forEach((s) => { if (!sym || s.symbol === sym) s.unread = 0; });
    if (data) data.unread = ((data.items || []).filter((i) => i.unread)).length;
    renderHead(); render(); renderNews();
    if (busy) again = true;
  }
  async function alertNew() {
    if (sound && window.ScreenerSound && window.ScreenerSound.watch) window.ScreenerSound.watch();
    icon.flash();
    if (open) { win.classList.remove("flash"); void win.offsetWidth; win.classList.add("flash"); }
    await load();
    if (autoOpen) {
      const syms = [...new Set(((data && data.items) || []).filter((i) => i.unread).map((i) => i.symbol))];
      openNews(syms.length === 1 ? syms[0] : null);
      nwin.classList.remove("flash"); void nwin.offsetWidth; nwin.classList.add("flash");
    }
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

  // ---------------------------------------------------------------- rendering: the main window
  const stockOf = (sym) => ((data && data.stocks) || []).find((s) => s.symbol === sym);
  function renderHead() {
    const b = brief || {}, n = (b.symbols || []).length;
    icon.count(b.unread || 0, n ? `${n} stock${n === 1 ? "" : "s"}` : "no stocks yet");
    win.querySelector("#mwRead").disabled = !b.unread;
    win.querySelector("#mwCounts").innerHTML = b.unread
      ? `<span class="mww-new" title="New filings and headlines about your stocks">${b.unread} new</span>`
      : `<span class="muted">${n ? `${n} stock${n === 1 ? "" : "s"}` : "add stocks with ☆"}</span>`;
    renderSound();
  }
  // next to each symbol (app.js puts it in the Symbol cell): 📢 its news count and the unread ones, ✎ for its words
  function symbolExtra(sym) {
    const s = stockOf(sym) || {}, n = s.items || 0, u = s.unread || 0, days = data ? data.days : 3;
    const tip = n ? `${n} filing${n === 1 ? "" : "s"} or headline${n === 1 ? "" : "s"} about ${sym}, last ${days} days: open them in a window`
      : `No filings or headlines about ${sym} in the last ${days} days: open the window`;
    return ` <a href="#" class="mw-news ${u ? "has-new" : ""} ${n ? "" : "none"}" data-news="${esc(sym)}" title="${esc(tip)}">📢 ${n}${u ? ` · ${u} new` : ""}</a>`
      + `<button class="mwc-btn" data-edit="${esc(sym)}" title="${esc(`Words that find its headlines: ${(s.words || []).join(", ")}`)}">✎</button>`;
  }
  function renderRows() {
    const t = view.querySelector("#mwTable");
    if (!open || !t || !data || !data.stocks || !window.ScreenerTable) return;
    const by = new Map(rows.map((r) => [r.symbol, r]));
    const list = data.stocks.map((s) => by.get(s.symbol) || { symbol: s.symbol, _missing: true, company: s.company, sector: s.sector });
    window.ScreenerTable.renderWatch(t, list, symbolExtra);
  }
  function render() {
    renderHead();
    if (!open || !data) return;
    if (!data.available) { view.innerHTML = `<p class="muted mww-pad">${esc(data.reason || "My watchlist isn't available.")}</p>`; return; }
    const stocks = data.stocks || [], ed = editing && stocks.find((s) => s.symbol === editing), src = data.sources || {};
    const typing = ed && view.querySelector("#mwWords");          // a reload while you edit keeps what you typed
    const typed = typing && typing.dataset.for === ed.symbol ? { value: typing.value, focused: document.activeElement === typing } : null;
    view.innerHTML = `
      ${message ? `<div class="mww-msg">${esc(message)}</div>` : ""}
      ${ed ? `<form class="mww-words" id="mwWordsForm"><label>Headlines about <b>${esc(ed.symbol)}</b> contain:
          <input id="mwWords" data-for="${esc(ed.symbol)}" value="${esc(ed.words.join(", "))}" placeholder="${esc(ed.company || "")}" spellcheck="false"></label>
          <button type="submit">Save</button> <button type="button" id="mwWordsReset" ${ed.custom_words ? "" : "disabled"}>Company name</button> <button type="button" id="mwWordsClose">Cancel</button>
          <div class="muted">Comma-separated, any case, whole words (e.g. <i>TCS, Tata Consultancy</i>). The symbol in capitals always counts.</div></form>` : ""}
      ${stocks.length ? '<div class="table-wrap mww-table"><table id="mwTable"></table></div>'
        : '<p class="muted mww-pad">No stocks yet. Add one above, or with ☆ on a stock\'s chart panel or an Announcements card.</p>'}
      <div class="mww-foot muted">
        ${stocks.length ? `<a href="#" id="mwAllNews" data-news="">📢 all news${data.unread ? ` · ${data.unread} new` : ""}</a>` : ""}
        <label title="Open the news when something new arrives"><input type="checkbox" id="mwAuto" ${autoOpen ? "checked" : ""}> open on new news</label>
        <span>Indicators as in the screener's tables (a stock it doesn't scan shows news only). News: ${[src.filings ? "NSE filings" : "", src.news ? "news headlines" : ""].filter(Boolean).join(" and ") || "off"}, last ${data.days} days. Not advice.</span>
      </div>`;
    renderRows();
    const w = ed && view.querySelector("#mwWords");
    if (w && typed) { w.value = typed.value; if (typed.focused) w.focus(); }
    else if (w && focusEditor) w.focus();
    focusEditor = false;
    fw.place();
  }
  view.addEventListener("click", async (e) => {
    const nl = e.target.closest("[data-news]");
    if (nl) { e.preventDefault(); openNews(nl.dataset.news || null); return; }
    const rm = e.target.closest("[data-remove]");
    if (rm) { if (editing === rm.dataset.remove) editing = null; await change("remove", rm.dataset.remove); return; }
    const ed = e.target.closest("[data-edit]");
    if (ed) { editing = editing === ed.dataset.edit ? null : ed.dataset.edit; focusEditor = true; render(); return; }
    if (e.target.id === "mwWordsClose") { editing = null; render(); return; }
    if (e.target.id === "mwWordsReset") { const s = editing; editing = null; await change("words", s, { words: [] }); return; }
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

  // ---------------------------------------------------------------- rendering: the news window
  const newsItems = () => ((data && data.items) || []).filter((i) => !NEWS.sym || i.symbol === NEWS.sym);
  function itemHtml(i) {
    const filing = i.kind === "filing", [icon, word] = SENT[i.sentiment] || SENT.other;
    const badge = filing ? `<span class="sbadge s-${esc(i.sentiment || "other")}">${icon} ${word}</span>` : '<span class="mwi-badge">NEWS</span>';
    const st = stockOf(i.symbol);
    const sym = st && st.in_scan ? `<a class="sym" href="#" data-sym="${esc(i.symbol)}">${esc(i.symbol)}</a>` : `<b>${esc(i.symbol)}</b>`;
    const meta = filing
      ? [i.rules && i.rules.length ? esc(i.rules.join(" · ")) : "", i.copies ? `+${i.copies} cop${i.copies === 1 ? "y" : "ies"} folded` : ""].filter(Boolean).join(" · ")
      : `${esc(i.source)}${i.matched ? ` · matched “${esc(i.matched)}”` : ""}`;
    return `<article class="mwi ${filing ? `s-${esc(i.sentiment || "other")}` : "news"} ${i.unread ? "unread" : ""}">
      <div class="mwi-top">${badge} ${sym} ${i.unread ? '<span class="mww-new">new</span>' : ""}<span class="mwi-time">${esc(i.time)}</span></div>
      <div class="mwi-title"><b>${esc(i.title)}</b></div>
      ${i.text ? `<div class="mwi-text">${esc(i.text)}</div>` : ""}
      <div class="muted mwi-meta">${meta}${meta ? " · " : ""}<a href="${esc(i.link)}" target="_blank" rel="noopener noreferrer">${filing ? "filing on NSE ↗" : "read ↗"}</a></div></article>`;
  }
  function renderNews() {
    if (!NEWS.open) return;
    const st = NEWS.sym && stockOf(NEWS.sym);
    nwin.querySelector("#mwnTitle").innerHTML = NEWS.sym
      ? `📢 ${esc(NEWS.sym)}${st && st.company ? ` <span class="muted mwn-co">${esc(st.company)}</span>` : ""}` : "📢 News about your stocks";
    if (!data || !data.available) { nview.innerHTML = `<p class="muted mww-pad">${data ? esc(data.reason || "") : "Loading…"}</p>`; return; }
    if (NEWS.sym && !st) { nview.innerHTML = `<p class="muted mww-pad">${esc(NEWS.sym)} is no longer on My watchlist.</p>`; return; }
    const items = newsItems(), f = NEWS.filter;
    const n = { all: items.length, filing: items.filter((i) => i.kind === "filing").length, news: items.filter((i) => i.kind === "news").length };
    const shown = items.filter((i) => f === "all" || i.kind === f), unread = items.filter((i) => i.unread).length;
    const words = st ? st.words.concat(st.symbol.length >= 3 ? [st.symbol] : []) : [];
    nwin.querySelector("#mwnCounts").innerHTML = unread ? `<span class="mww-new">${unread} new</span>` : "";
    nview.innerHTML = `
      <div class="mww-bar"><span class="wseg" role="group" aria-label="Show">${FILTERS.map(([k, t]) => `<button data-f="${k}" aria-pressed="${f === k}">${t} <span class="n">${n[k]}</span></button>`).join("")}</span>
        ${st && st.in_scan ? `<a class="sym" href="#" data-sym="${esc(st.symbol)}" title="Open ${esc(st.symbol)}'s chart">chart</a>` : ""}</div>
      <div class="mww-list">${shown.map(itemHtml).join("") || `<p class="muted mww-pad">No ${f === "news" ? "headlines" : f === "filing" ? "filings" : "filings or headlines"} about ${NEWS.sym ? esc(NEWS.sym) : "your stocks"} in the last ${data.days} day${data.days === 1 ? "" : "s"}.</p>`}</div>
      <div class="mww-foot muted"><button id="mwnRead" ${unread ? "" : "disabled"}>Mark as read</button>
        <span>Filings: every one that isn't routine. Headlines: ${st ? `those containing ${esc(words.join(", "))}` : "those naming the stock"}. Keyword matches, not advice.</span></div>`;
    fwn.place();
  }
  nview.addEventListener("click", (e) => {
    const b = e.target.closest(".wseg button");
    if (b) { NEWS.filter = b.dataset.f; store.set("mwFilter", NEWS.filter); renderNews(); return; }
    if (e.target.id === "mwnRead") markRead(NEWS.sym);
  });

  window.MyWatchlist = {
    // app.js calls this with every snapshot: null = not available on the server
    updated(b) {
      icon.el.hidden = !b;
      if (!b) { if (open) setOpen(false); nwin.hidden = true; return; }
      brief = b;
      setSymbols(b.symbols);
      if (known === null) { known = b.latest || ""; renderHead(); return; }    // first look: what was there doesn't chime
      if ((b.latest || "") > known) { known = b.latest; alertNew(); }
      else if ((open || NEWS.open) && loadedFor && loadedFor !== `${b.latest}|${b.items}|${b.unread}`) load();
      renderHead();
    },
    // app.js, on every snapshot and after a sort: your stocks' rows with the screener's indicators
    rowsUpdated(list) { rows = list || []; renderRows(); },
    has: (sym) => symbols.has(String(sym || "").toUpperCase()),
    toggle: (sym) => change(symbols.has(String(sym).toUpperCase()) ? "remove" : "add", String(sym).toUpperCase()),
  };
})();
