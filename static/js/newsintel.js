// News Intelligence (screener/news_intelligence/): the 📰 icon with the number of unread alerts and its window. The
// window has the alerts, the stocks the news may concern, one event in detail, the events by region and kind, every
// headline (World and India news, news.js: moved here from the dashboard's tabs) and the switch. ✕ or E puts it back
// to the icon; it is only hidden, so it reopens where it was. The badge comes with every dashboard push, from the
// alerts saved in the database. Feed texts are untrusted: everything goes through esc(), only http(s) links are used.
(() => {
  const icon = document.getElementById("newsIcon");
  if (!icon) return;
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const num = (v, d = 2) => (v === null || v === undefined) ? "—" : Number(v).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d });
  const sgn = (v, suf = "") => (v === null || v === undefined) ? "—" : `<span class="${v > 0 ? "up" : v < 0 ? "down" : ""}">${v > 0 ? "+" : ""}${num(v)}${suf}</span>`;
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
  };
  const web = (u) => (/^https?:\/\//i.test(u || "") ? esc(u) : "#");
  const TABS = [["alerts", "Alerts"], ["stocks", "Possible stocks"], ["detail", "News details"], ["high", "High impact"], ["india", "India"], ["global", "Global"],
    ["company", "Company"], ["sector", "Sector"], ["headlines", "All headlines"], ["settings", "Settings"]];
  const STATUS = { confirmed: "happened", reported: "reported", proposed: "planned or proposed, not done", expected: "expected, not confirmed", speculation: "speculation", rumour: "unconfirmed report",
    analyst: "an analyst's view", historical: "about the past", denied: "denied" };
  const EVIDENCE = { official: "official source", reported: "reported by the press", unverified: "unverified" };
  const STATE = { detected: "News detected", pending: "Market confirmation pending", positive: "Market confirms", negative: "Market disagrees", expired: "Expired" };
  const PARTS = { business: "Direct business relevance", company: "Company-specific relationship", event: "Event significance", financial: "Financial impact potential", source: "Source credibility", freshness: "Freshness" };
  const S = { open: false, tab: store.get("niTab") || "alerts", rev: null, events: [], status: {}, now: "", sel: null, only: null, q: "", cat: "", prio: "", market: "", low: store.get("niLow") === "1",
    unread: 0, latest: null, known: null, busy: false, msg: "", seen: new Set(), chime: store.get("niChime") !== "0" };
  if (!TABS.some(([k]) => k === S.tab)) S.tab = "alerts";

  // ---------------------------------------------------------------- the window (built once, then only hidden and shown)
  const win = document.createElement("section");
  win.id = "niWin"; win.className = "niw"; win.hidden = true; win.setAttribute("aria-label", "News Intelligence");
  win.innerHTML = `<div class="niw-head" id="niHead"><span class="niw-title">📰 News Intelligence</span><span id="niCount" class="niw-count"></span><span id="niState" class="muted"></span>
      <button id="niAll" title="Mark every alert as read">Mark all as read</button><button id="niClose" class="tclose" title="Back to the icon (E)" aria-label="Minimise to the icon">–</button></div>
    <div class="niw-body" id="niBody"><nav class="tabs niw-tabs" role="tablist" id="niTabs"></nav>
      <div class="niw-filters" id="niFilters"><input id="niQ" type="search" placeholder="Search a stock, company or word" autocomplete="off">
        <select id="niCat"><option value="">All categories</option></select>
        <select id="niPrio"><option value="">Any priority</option><option value="critical">Critical</option><option value="high">High and up</option><option value="medium">Medium and up</option></select>
        <select id="niMarket"><option value="">Any market status</option><option value="positive">Market confirms</option><option value="negative">Market disagrees</option><option value="pending">Pending</option></select>
        <label id="niLowBox"><input type="checkbox" id="niLow"> also low priority</label><button id="niClear" title="Read and expired alerts leave this tab">Clear old</button><span id="niMsg" class="muted"></span></div>
      <div id="niView"></div><div id="niNews" hidden></div></div>`;
  document.body.appendChild(win);
  const $ = (id) => document.getElementById(id);
  const fw = window.FloatWin(win, $("niHead"), $("niBody"), { key: "niPos", side: "right", initial: { x: 16, top: 76 }, maxShare: 0.8, ignore: "button" });

  // ---------------------------------------------------------------- icon and badge
  function badge() {
    const n = S.unread;
    $("newsBadge").textContent = n > 99 ? "99+" : String(n);
    icon.classList.toggle("has", n > 0);
    icon.classList.toggle("off", S.status.enabled === false);
    icon.title = `News Intelligence: ${n} unread alert${n === 1 ? "" : "s"}${S.status.enabled === false ? " (off)" : ""}. Click or press E to open`;
    icon.setAttribute("aria-label", icon.title);
    $("niCount").textContent = n ? `${n} unread` : "no unread alerts";
    $("niAll").disabled = !n;
  }
  function placeIcon(where) {
    const w = ["left", "right"].includes(where) ? where : "header";
    if (icon.dataset.place === w) return;
    icon.dataset.place = w;
    if (w === "header") $("newsIconSlot").appendChild(icon); else document.body.appendChild(icon);
  }

  // ---------------------------------------------------------------- pieces
  const day = (t) => (t.slice(0, 10) === S.now.slice(0, 10) ? "" : new Date(t.replace(" ", "T")).toLocaleDateString("en-IN", { day: "numeric", month: "short" }) + " ");
  const when = (t) => day(t) + t.slice(11, 16);
  const impact = (w) => `<span class="ni-imp ${/Positive/.test(w) ? "up" : /Negative/.test(w) ? "down" : "muted"}">${esc(w)}</span>`;
  const sym = (s) => (s.market && s.market.label !== "Not scanned" ? `<a class="sym" href="#" data-sym="${esc(s.symbol)}" title="${esc(s.company)}: open the chart">${esc(s.symbol)}</a>` : `<b title="${esc(s.company)}: not in the screener's scan">${esc(s.symbol)}</b>`);
  const market = (m) => `<span class="ni-mk ${esc((m.state || "pending"))}" title="${esc(m.why || "")}">${esc(m.label || "Pending")}</span>`;
  const prio = (p) => `<span class="ni-pr ${esc(p)}">${esc(p)}</span>`;
  const known = (e) => `${STATUS[e.status] || e.status} · ${EVIDENCE[e.evidence]}${e.facts.filing ? " (exchange filing)" : ""}`;
  const sources = (e) => { const s = [...new Set(e.articles.map((a) => a.source))]; return `${esc(s[0])}${s.length > 1 ? ` <span class="muted" title="${esc(s.slice(1).join(", "))}">+${s.length - 1} more</span>` : ""}`; };

  function card(e) {
    const unread = (e.alert && e.alert.unread) || S.seen.has(e.id), top = e.stocks.slice(0, 5);
    return `<article class="ni-card ${unread ? "unread" : ""} ${e.state === "expired" ? "old" : ""}" data-id="${e.id}">
      <div class="ni-top">${prio(e.priority)}<span class="muted">${e.region === "India" ? "India" : "Global"} · ${esc(e.categories.slice(0, 2).join(", ") || e.label)} · ${sources(e)} · ${esc(when(e.published))}</span>${unread ? '<span class="anw-new">new</span>' : ""}</div>
      <button class="ni-hl" data-detail="${e.id}" title="Open the details">${esc(e.title)}</button>
      <div class="ni-line"><b>${esc(e.label)}</b> · ${esc(known(e))} · ${impact(e.impact)} · <span class="ni-state ${esc(e.state)}">${esc(STATE[e.state])}</span></div>
      ${top.length ? `<table class="ni-mini"><tbody>${top.map((s) => `<tr><td>${sym(s)}</td><td>${s.score}<span class="muted"> ${esc(s.level)}</span></td><td>${impact(s.impact)}</td><td>${market(s.market)}</td><td class="ni-rel" title="${esc(s.why)}">${esc(s.relationship)}${s.direct ? "" : ' <span class="muted">(indirect)</span>'}</td></tr>`).join("")}</tbody></table>
        <p class="ni-why">${esc(top[0].symbol)}: ${esc(top[0].why)}</p>` : '<p class="ni-why muted">No listed company is clearly concerned.</p>'}
      <div class="ni-btns"><a href="${web(e.articles[0].link)}" target="_blank" rel="noopener noreferrer" class="btnlink">Read article ↗</a>
        ${e.stocks.length ? `<button data-stocks="${e.id}">View stocks</button>` : ""}<button data-detail="${e.id}">Details</button>${e.alert && e.alert.unread ? `<button data-read="${e.id}">Mark as read</button>` : ""}</div></article>`;
  }

  const RANK = ["critical", "high", "medium", "low"];
  const inTab = { alerts: (e) => !!e.alert, high: (e) => RANK.indexOf(e.priority) <= 1, india: (e) => e.region === "India", global: (e) => e.region !== "India", company: (e) => e.scope === "company", sector: (e) => e.scope === "sector" };
  function match(e) {
    if (S.cat && !e.categories.includes(S.cat)) return false;
    if (S.prio && RANK.indexOf(e.priority) > RANK.indexOf(S.prio)) return false;
    if (S.market && e.state !== S.market) return false;
    if (!S.q) return true;
    const hay = [e.title, e.summary, e.label, ...e.categories, ...e.themes, ...e.articles.map((a) => a.source), ...e.stocks.flatMap((s) => [s.symbol, s.company])].join(" ").toLowerCase();
    return S.q.toLowerCase().split(/\s+/).filter(Boolean).every((w) => hay.includes(w));
  }
  const listed = (tab) => S.events.filter((e) => inTab[tab](e) && (tab === "alerts" || S.low || e.priority !== "low") && match(e));

  function cards(tab) {
    const l = listed(tab);
    if (tab === "alerts") l.sort((a, b) => (b.alert.unread - a.alert.unread) || b.alert.at.localeCompare(a.alert.at));
    if (l.length) return `<div class="ni-cards">${l.slice(0, 120).map(card).join("")}</div>`;
    return `<p class="muted ni-none">${S.q || S.cat || S.prio || S.market ? "Nothing matches the filters." : tab === "alerts" ? "No alerts yet. The other tabs show every event found, also those not important enough for an alert." : "Nothing here yet."}</p>`;
  }

  // every stock the current news may concern, once, with its best event first
  function stocks() {
    const by = new Map();
    S.events.filter((e) => (S.only ? e.id === S.only : e.state !== "expired" && (S.low || e.priority !== "low")) && (S.only || match(e))).forEach((e) => e.stocks.forEach((s) => {
      const r = by.get(s.symbol) || { ...s, list: [] };
      if (s.score > r.score) Object.assign(r, s);
      r.list.push({ e, s }); by.set(s.symbol, r);
    }));
    const rows = [...by.values()].sort((a, b) => b.score - a.score || b.list.length - a.list.length);
    const ev = S.only && S.events.find((e) => e.id === S.only);
    const head = ev ? `<p class="ni-only">Only: <b>${esc(ev.title)}</b> <button data-only="">Show all</button></p>${ev.peers ? `<p class="ni-peers">${esc(ev.peers)}</p>` : ""}` : "";
    if (!rows.length) return `${head}<p class="muted ni-none">No listed company is concerned by the current news.</p>`;
    return `${head}<div class="table-wrap"><table class="ni-table"><thead><tr><th>Stock</th><th>Company</th><th>Relevance</th><th>Expected impact</th><th>Market</th><th>LTP</th><th>Chg %</th><th>RVOL</th><th>Exposure</th><th>News</th></tr></thead><tbody>
      ${rows.slice(0, 200).map((r) => { const m = r.market || {}; r.list.sort((a, b) => b.s.score - a.s.score); return `<tr data-stock="${esc(r.symbol)}"><td>${sym(r)}</td><td class="ni-co">${esc(r.company)}</td>
        <td><b>${r.score}</b> <span class="muted">${esc(r.level)}</span></td><td>${impact(r.impact)}</td><td>${market(m)}</td><td>${num(m.ltp)}</td><td>${sgn(m.chg_pct, "%")}</td>
        <td>${m.rvol ? `<span class="${m.unusual_volume ? "rv-hot" : ""}">${num(m.rvol, 1)}×</span>` : "—"}</td><td title="${esc(r.why)}">${r.named ? "Named in the news" : esc(r.relationship)}${r.direct ? "" : ' <span class="muted">(indirect)</span>'}</td>
        <td class="ni-news">${r.list.slice(0, 2).map(({ e }) => `<button class="ni-link" data-detail="${e.id}">${esc(e.title)}</button>`).join("")}${r.list.length > 2 ? `<span class="muted">+${r.list.length - 2} more</span>` : ""}</td></tr>`; }).join("")}</tbody></table></div>
      <p class="muted ni-foot">Relevance says how much the news concerns the company, not whether its price will rise. "Named in the news" is what the text says; every other link is inferred from the company's business.</p>`;
  }

  function detail() {
    const e = S.events.find((x) => x.id === S.sel) || S.events.filter((x) => x.alert)[0] || S.events[0];
    if (!e) return '<p class="muted ni-none">No news event yet.</p>';
    S.sel = e.id;
    const f = e.facts, chips = [["Amounts", f.values.map((v) => v.text)], ["Quantities", f.quantities], ["Places", f.places], ["Countries", f.countries], ["Bodies", f.bodies], ["Dates", f.dates], ["Companies named", f.companies.map((c) => `${c.name} (${c.symbol})`)], ["Themes", e.themes]]
      .filter(([, v]) => v && v.length).map(([k, v]) => `<div><span>${k}</span>${v.map(esc).join(" · ")}</div>`).join("");
    const near = S.events.filter((x) => x.id !== e.id && x.priority !== "low").slice(0, 12);
    return `<div class="ni-detail"><div><div class="ni-top">${prio(e.priority)}<span class="muted">${esc(e.region)} · ${esc(e.categories.join(", ") || "—")} · ${esc({ company: "company-specific", sector: "sector", market: "market-wide", global: "global" }[e.scope])}</span></div>
      <h3>${esc(e.title)}</h3>${e.summary ? `<p>${esc(e.summary)}</p>` : ""}
      <div class="kv ni-kv"><div><span>What</span><b>${esc(e.label)}</b></div><div><span>Certainty</span>${esc(known(e))}</div><div><span>Expected impact</span>${impact(e.impact)}</div><div><span>Status</span>${esc(STATE[e.state])}</div>
        <div><span>First published</span>${e.articles[0].dated === false ? "no time given; first seen " : ""}${esc(when(e.published))} IST</div><div><span>Alert until</span>${esc(when(e.expires))}</div><div title="How sure the rules are about what happened"><span>Reading confidence</span>${e.confidence}%</div>${chips}</div>
      ${e.stocks.length ? `<h4>Stocks it may concern</h4>${e.peers ? `<p class="ni-peers">${esc(e.peers)}</p>` : ""}<ul class="ni-stocks">${e.stocks.map((s) => `<li>${sym(s)} <span class="muted">${esc(s.company)}</span> · <b title="${esc(Object.entries(s.parts).map(([k, v]) => `${PARTS[k]}: ${v}`).join("\n"))}">${s.score}</b> ${esc(s.level)} · ${impact(s.impact)} · ${market(s.market)}
        <div>${esc(s.why)}</div><div class="muted">${esc(s.market.why || "")}</div></li>`).join("")}</ul>` : ""}
      <h4>Reported by ${e.articles.length} article${e.articles.length === 1 ? "" : "s"}</h4><ul class="ni-src">${e.articles.map((a) => `<li><a href="${web(a.link)}" target="_blank" rel="noopener noreferrer">${esc(a.title)} ↗</a>
        <span class="muted">${esc(a.source)}${a.official ? " · OFFICIAL" : ""} · ${a.dated === false ? "no time given, seen" : "published"} ${esc(when(a.published))}${a.updated_at ? " · changed later by the publisher" : ""} · collected ${esc((a.fetched_at || "").slice(11, 16))}</span></li>`).join("")}
        ${f.filing ? `<li><a href="${web(f.filing.link)}" target="_blank" rel="noopener noreferrer">NSE filing: ${esc(f.filing.subject)} ↗</a> <span class="muted">${esc(f.filing.symbol)} · ${esc(when(f.filing.published))}</span></li>` : ""}</ul>
      ${e.alert && e.alert.unread ? `<button data-read="${e.id}">Mark as read</button>` : ""}</div>
      <aside><h4>Latest events</h4>${near.map((x) => `<button class="ni-link" data-detail="${x.id}">${esc(when(x.published))} ${esc(x.title)}</button>`).join("")}</aside></div>`;
  }

  function settings() {
    const st = S.status, sv = st.service || st;
    return `<div class="ni-set"><label class="rk-main"><input type="checkbox" id="niOn" ${st.enabled ? "checked" : ""}> <strong>Enable News Intelligence</strong></label>
      <p class="muted">${st.enabled ? `Running: checks the news every ${st.poll_minutes} min; last check ${esc((st.last_fetch || "—").slice(11, 16))}.` : "Off: no collecting, no analysis, no new alerts. Unread alerts are kept, and the market feed and the scanner go on."}${st.state === "ERROR" ? ` <span class="down">${esc(st.error)}</span>` : ""}</p>
      <div class="rk-row"><label>Check every <input id="niPoll" type="number" min="1" max="720" step="1" value="${st.poll_minutes}"> minutes</label>
        <label>Alert from <select id="niMinP">${RANK.map((p) => `<option ${st.config && st.config.alert_min_priority === p ? "selected" : ""}>${p}</option>`).join("")}</select> priority</label>
        <label>Read when <select id="niPolicy"><option value="open" ${st.read_policy === "open" ? "selected" : ""}>the window opens</option><option value="manual" ${st.read_policy === "manual" ? "selected" : ""}>I mark it</option></select></label>
        <label>Icon <select id="niPlace">${[["header", "in the header"], ["left", "left edge"], ["right", "right edge"]].map(([k, t]) => `<option value="${k}" ${st.icon_place === k ? "selected" : ""}>${t}</option>`).join("")}</select></label>
        <label><input type="checkbox" id="niChime" ${S.chime ? "checked" : ""}> sound on a new alert</label></div>
      <p><a href="/settings#News">All news settings</a> · the sources and how each is doing: <button class="ni-link" data-tab-go="headlines">All headlines → Sources</button></p>
      ${[...(st.errors_in_file || []), ...(st.sources_error ? [`news_sources.json: ${st.sources_error}`] : [])].map((x) => `<p class="down">${esc(x)}</p>`).join("")}
      <p class="muted">Your own feeds: <code>news_sources.json</code>. Themes and which companies they concern: <code>company_relationships.json</code> (${sv.themes || "—"} themes). Both are read again while the app runs.</p>
      <p class="muted">Rules read the headlines and the short summaries of public feeds. They can misread a story: open the article before relying on it. For learning, not advice.</p></div>`;
  }

  // ---------------------------------------------------------------- rendering
  function render() {
    badge();
    if (!S.open) return;
    const st = S.status, body = $("niBody"), top = body.scrollTop;
    $("niState").textContent = st.enabled === false ? "off" : st.state === "ERROR" ? "error" : st.last_fetch ? `checked ${st.last_fetch.slice(11, 16)}` : "starting…";
    $("niTabs").innerHTML = TABS.map(([k, t]) => { const n = inTab[k] ? S.events.filter((e) => inTab[k](e) && (k === "alerts" || S.low || e.priority !== "low")).length : null;
      return `<button role="tab" data-ni="${k}" aria-selected="${S.tab === k}">${t}${n === null ? "" : `<span class="n">${n}</span>`}</button>`; }).join("");
    const plain = !["headlines", "settings", "detail"].includes(S.tab);
    $("niFilters").hidden = !plain; $("niClear").hidden = S.tab !== "alerts"; $("niLowBox").hidden = S.tab === "alerts"; $("niMsg").textContent = S.msg;
    const cats = [...new Set(S.events.flatMap((e) => e.categories))].sort(), sig = cats.join("|");
    if ($("niCat")._sig !== sig) { $("niCat").innerHTML = '<option value="">All categories</option>' + cats.map((c) => `<option>${esc(c)}</option>`).join(""); $("niCat")._sig = sig; $("niCat").value = S.cat; }
    $("niView").hidden = S.tab === "headlines";
    if (S.tab === "headlines") window.NewsTab.show($("niNews")); else window.NewsTab.hide();
    if (S.tab === "settings" && $("niView").contains(document.activeElement) && document.activeElement.type === "number") return;    // typing
    const html = S.tab === "stocks" ? stocks() : S.tab === "detail" ? detail() : S.tab === "settings" ? settings() : S.tab === "headlines" ? "" : cards(S.tab);
    if ($("niView")._html !== html) { $("niView").innerHTML = html; $("niView")._html = html; body.scrollTop = top; }
  }

  async function post(path, body = {}) {
    try {
      const res = await fetch(`/api/news-intel/${path}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      const d = await res.json();
      S.msg = res.ok ? "" : d.error || Object.values(d.errors || {}).join("; ") || `HTTP ${res.status}`;
      if (res.ok && d.unread !== undefined) S.unread = d.unread;
      return res.ok ? d : null;
    } catch (e) { S.msg = String(e); return null; }
  }
  async function load() {
    if (S.busy) { S.again = true; return; }
    S.busy = true;
    try {
      const res = await fetch(`/api/news-intel${S.rev === null ? "" : `?rev=${S.rev}`}`, { cache: "no-store" });
      if (res.status === 404) { icon.hidden = true; return; }
      const d = await res.json();
      S.status = d.status; S.unread = d.status.unread;
      if (!d.unchanged) { S.rev = d.rev; S.events = d.events; S.now = d.now; }
      placeIcon(d.status.icon_place);
      // "open" policy: what the Alerts tab shows counts as read; it stays highlighted until the window closes
      if (S.open && S.tab === "alerts" && d.status.read_policy === "open" && !document.hidden) {
        const ids = S.events.filter((e) => e.alert && e.alert.unread).map((e) => e.id);
        if (ids.length) { ids.forEach((i) => S.seen.add(i)); S.events.forEach((e) => { if (e.alert) e.alert.unread = false; }); await post("read", { ids }); S.rev = null; }
      }
    } catch { /* the app restarts: the next push tries again */ } finally { S.busy = false; }
    render();
    if (S.again) { S.again = false; load(); }
  }

  function setOpen(on) {
    S.open = on; win.hidden = !on; icon.setAttribute("aria-expanded", String(on));
    if (on) { fw.place(); fw.raise(); load(); } else { S.seen.clear(); window.NewsTab.hide(); }
    render();
  }
  function go(tab, extra = {}) { Object.assign(S, extra); S.tab = tab; store.set("niTab", tab); $("niBody").scrollTop = 0; render(); if (tab === "alerts") load(); }

  icon.addEventListener("click", () => setOpen(!S.open));
  $("niClose").addEventListener("click", () => setOpen(false));
  $("niAll").addEventListener("click", async () => { await post("read", { all: true }); S.rev = null; load(); });
  $("niClear").addEventListener("click", async () => { const r = await post("clear"); if (r) S.msg = `${r.cleared} cleared`; S.rev = null; load(); });
  win.addEventListener("click", async (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.ni) go(b.dataset.ni, { only: null });
    else if (b.dataset.tabGo) go(b.dataset.tabGo);
    else if (b.dataset.detail) go("detail", { sel: Number(b.dataset.detail) });
    else if (b.dataset.stocks) go("stocks", { only: Number(b.dataset.stocks) });
    else if (b.dataset.only !== undefined) go("stocks", { only: null });
    else if (b.dataset.read) { S.seen.delete(Number(b.dataset.read)); await post("read", { ids: [Number(b.dataset.read)] }); S.rev = null; load(); }
  });
  $("niQ").addEventListener("input", (e) => { S.q = e.target.value.trim(); render(); });
  win.addEventListener("change", async (e) => {
    const t = e.target, set = { niPoll: ["NEWS_POLL_MINUTES", Number], niMinP: ["NEWS_ALERT_MIN_PRIORITY", String], niPolicy: ["NEWS_READ_POLICY", String], niPlace: ["NEWS_ICON_PLACE", String] }[t.id];
    if (t.id === "niCat") S.cat = t.value; else if (t.id === "niPrio") S.prio = t.value; else if (t.id === "niMarket") S.market = t.value;
    else if (t.id === "niLow") { S.low = t.checked; store.set("niLow", S.low ? "1" : "0"); } else if (t.id === "niChime") { S.chime = t.checked; store.set("niChime", S.chime ? "1" : "0"); }
    else if (t.id === "niOn") { await post(t.checked ? "enable" : "disable"); return load(); } else if (set) { t.blur(); await post("config", { changes: { [set[0]]: set[1](t.value) } }); return load(); } else return;
    render();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key.toLowerCase() !== "e" || e.ctrlKey || e.metaKey || e.altKey || /^(input|select|textarea)$/i.test(e.target.tagName) || e.target.isContentEditable) return;
    setOpen(!S.open);
  });
  $("niLow").checked = S.low;

  window.NewsWindow = {
    open: () => setOpen(true), close: () => setOpen(false), state: S,
    // app.js hands over the brief of every dashboard push: {unread, latest, rev, on, updated, place}
    updated(b) {
      if (!b || b.unread === undefined) { icon.hidden = true; return; }
      icon.hidden = false;
      const fresh = S.latest !== null && b.latest > S.latest;
      S.latest = Math.max(S.latest || 0, b.latest || 0);
      S.unread = b.unread; S.status.enabled = b.on;
      placeIcon(b.place);
      if (fresh) { icon.classList.remove("flash"); void icon.offsetWidth; icon.classList.add("flash"); if (S.chime && window.ScreenerSound) window.ScreenerSound.beep("up"); }
      badge();
      if (S.open && b.rev !== S.pushRev) { S.pushRev = b.rev; load(); }
      if (window.NewsTab) window.NewsTab.updated(b.updated);
    },
  };
  badge();
})();
