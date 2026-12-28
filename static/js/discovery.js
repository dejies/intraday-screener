// Stock Discovery page (screener/discovery/, screener/financial_results/). GET /api/discovery?since=REV gives only the rows that changed, and only cells
// whose text changed are rewritten. The page shows, sorts and filters; every score and stage comes from the server.
(() => {
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const has = (v) => v !== null && v !== undefined;
  const fix = (v, d = 2) => has(v) ? Number(v).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d }) : "—";
  const sgn = (v, d = 2, u = "") => has(v) ? `<span class="${v > 0 ? "up" : v < 0 ? "down" : ""}">${v > 0 ? "+" : ""}${fix(v, d)}${u}</span>` : "—";
  const web = (u) => /^https?:\/\//i.test(u || "") ? esc(u) : "#";
  const store = { get(k) { try { return JSON.parse(localStorage.getItem(k)); } catch { return null; } }, set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* private mode */ } } };
  const TABS = [["overview", "Overview"], ["early", "Early movers"], ["momentum", "Momentum confirmed"], ["ready", "Entry ready"], ["news", "Catalysts"], ["results", "Quarterly results"], ["watch", "My watchlist"], ["outcomes", "What happened after"]];
  const NOTES = {
    overview: "Every scanned stock, best score first. Score = five signals: catalyst, volume, breakout, relative strength, participation. What isn't known is left out, not counted against the stock.",
    early: "Unusual volume with strength building, or fresh company news, before a confirmed breakout. The earliest stage and the least certain.",
    momentum: "A completed 5-min candle closed beyond a level, on at least twice the usual volume, with direction and strength vs Nifty agreeing.",
    ready: "From the Trade setups module: a confirmed signal waiting for its trigger, or a trade being followed. An entry price appears only once the trigger was crossed.",
    news: "Company filings, news events and quarterly results of the last three days. The score counts only what is known; the size of an order is compared with a year's revenue where both are known.",
    results: "The latest reporting period of each company, from its own filing on NSE. Revenue and profit in ₹ crore. N/A = not in the filing or nothing to compare with.",
    watch: "Your saved stocks. They stay here whatever their score. Click a row for notes, tags and alerts.",
    outcomes: "What the price did after each stock first reached a stage today, and how the finds of the last 60 days went. The honest test of this page." };
  const STAGE = { early: "Early", momentum: "Momentum", ready: "Entry ready", trade: "In a trade" };
  const BREAK = { PRE_BREAKOUT: ["Near a level", ""], BREAKOUT_CONFIRMED: ["Breakout", "up"], BREAKDOWN_CONFIRMED: ["Breakdown", "down"], FALSE_BREAKOUT: ["False break", "warn"] };
  const S = { tab: "overview", rows: new Map(), rev: null, status: null, data: {}, sel: null, detail: null, sort: {}, f: {}, stars: new Set(), busy: false, nature: "", shown: 0 };
  Object.assign(S, store.get("discView") || {});
  if (location.hash.length > 1 && TABS.some(([k]) => k === location.hash.slice(1))) S.tab = location.hash.slice(1);
  if (!TABS.some(([k]) => k === S.tab)) S.tab = "overview";
  const keep = () => store.set("discView", { tab: S.tab, sort: S.sort, f: S.f, nature: S.nature });

  async function call(url, body) {
    const r = await fetch(url, body === undefined ? { cache: "no-store" } : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || Object.values(j.errors || {}).join("; ") || `HTTP ${r.status}`);
    return j;
  }
  let toastT;
  function toast(t) { $("dToast").textContent = t; $("dToast").hidden = false; clearTimeout(toastT); toastT = setTimeout(() => { $("dToast").hidden = true; }, 2600); }

  // ---------------------------------------------------------------- cells
  const star = (r) => { const on = S.stars.has(r.symbol); return `<button class="d-star ${on ? "on" : ""}" data-star="${esc(r.symbol)}" aria-pressed="${on}" title="${on ? "Remove from My watchlist" : "Add to My watchlist"}">${on ? "★" : "☆"}</button>`; };
  const sym = (r) => `${star(r)}<b title="${esc(r.company)}">${esc(r.symbol)}</b>`;
  const dir = (d) => d === "bullish" ? '<span class="up">▲ bullish</span>' : d === "bearish" ? '<span class="down">▼ bearish</span>' : '<span class="muted">– neutral</span>';
  const stage = (r) => r.stage ? `<span class="pill ${r.stage} ${r.direction === "bearish" ? "down" : ""}" title="${esc((r.stage_why || []).join("\n"))}">${STAGE[r.stage]}</span>` : '<span class="muted">—</span>';
  const brk = (r) => { const b = BREAK[r.breakout]; const l = (r.levels || []).filter((x) => x.state === r.breakout).map((x) => `${x.name} ${fix(x.price)}${x.at ? ` at ${x.at}` : ""}`).join("\n"); return b ? `<span class="${b[1]}" title="${esc(l)}">${b[0]}</span>` : "—"; };
  const SIG = () => (S.status || {}).signals || {};
  const bars = (r) => `<span class="d-bar" title="${esc(Object.entries(r.points || {}).map(([k, [p, of, why]]) => `${(SIG()[k] || {}).name || k}: ${p === null ? "not measured" : `${p} / ${of}`}${why.length ? ` (${why.join("; ")})` : ""}`).join("\n"))}">${Object.entries(r.points || {}).map(([, [p, of]]) => p === null ? '<i class="na"></i>' : `<i style="--v:${Math.round(100 * p / of)}%"></i>`).join("")}</span>`;
  const score = (r) => has(r.score) && r.of !== 0 ? `<b>${r.score}</b> <span class="muted">${esc(r.label)}</span>` : '<span class="muted">not enough data</span>';
  const cat = (c) => c ? `<span class="${c.direction === "bullish" ? "up" : c.direction === "bearish" ? "down" : ""}" title="${esc(`${c.source}, ${c.published}\nScore ${c.score}`)}">${esc(c.category)}</span>${c.fresh ? ' <span class="pill early">new</span>' : ""}` : "—";
  const grow = (g) => !g ? "N/A" : has(g.pct) ? sgn(g.pct, 1, "%") : `<span class="muted" title="${esc(g.note)}">${/loss|profit/.test(g.note) ? esc(g.note) : "N/A"}</span>`;
  const cr = (v, d = 2) => has(v) ? fix(v / 1e7, d) : "N/A";
  const gv = (g) => g && has(g.pct) ? g.pct : null;
  // [title, html, sort value, "l" = left]
  const C = {
    sym: ["Symbol", sym, (r) => r.symbol, "l"], company: ["Company", (r) => esc(r.company), (r) => r.company, "l"], sector: ["Sector", (r) => esc(r.sector || "—"), (r) => r.sector, "l"], dir: ["Direction", (r) => dir(r.direction), (r) => r.direction, "l"],
    score: ["Discovery score", score, (r) => r.score], bars: ["Signals", bars, (r) => r.score], stage: ["Stage", stage, (r) => ["trade", "ready", "momentum", "early"].indexOf(r.stage), "l"], ltp: ["Price", (r) => fix(r.ltp), (r) => r.ltp],
    chg: ["Chg %", (r) => sgn(r.chg_pct, 2, "%"), (r) => r.chg_pct], rvol: ["RVOL day · 5m", (r) => `<span title="${esc(r.band)}">${has(r.rvol) ? fix(r.rvol, 1) + "×" : "—"}</span> · ${has(r.candle_rvol) ? fix(r.candle_rvol, 1) + "×" : "—"}`, (r) => r.rvol],
    brk: ["Breakout", brk, (r) => r.breakout], rsn: ["vs Nifty", (r) => sgn(r.rs_nifty), (r) => r.rs_nifty], rss: ["vs sector", (r) => sgn(r.rs_sector), (r) => r.rs_sector], adx: ["ADX", (r) => fix(r.adx, 0), (r) => r.adx],
    cat: ["Catalyst", (r) => cat(r.catalyst), (r) => (r.catalyst || {}).score, "l"], why: ["Why", (r) => esc((r.stage_why || []).join(" · ")), null, "l wrap"],
    strat: ["Strategy", (r) => esc((r.setup || {}).strategy_name), (r) => (r.setup || {}).strategy_name, "l"], est: ["Entry status", (r) => `<span class="pill ${(r.setup || {}).group === "active" ? "trade" : "ready"}">${esc((r.setup || {}).status)}</span>`, (r) => (r.setup || {}).group, "l"],
    trig: ["Entry trigger", (r) => fix((r.setup || {}).trigger), null], entry: ["Entry price", (r) => has((r.setup || {}).entry) ? fix(r.setup.entry) : '<span class="muted">not entered</span>', null], sl: ["Stop-loss", (r) => `<span class="down">${fix((r.setup || {}).stop)}</span>`, null],
    t: ["Targets 1 · 2 · 3", (r) => ["t1", "t2", "t3"].map((k) => `<span class="up">${fix((r.setup || {})[k])}</span>`).join(" · "), null],
  };
  const COLS = {
    overview: [C.sym, C.dir, C.score, C.bars, C.stage, C.ltp, C.chg, C.rvol, C.brk, C.rsn, C.rss, C.adx, C.cat, C.sector], early: [C.sym, C.dir, C.score, C.bars, C.why, C.ltp, C.chg, C.rvol, C.rsn, C.rss, C.cat, C.sector],
    momentum: [C.sym, C.dir, C.score, C.bars, C.brk, C.why, C.ltp, C.chg, C.rvol, C.rsn, C.rss, C.adx, C.sector], ready: [C.sym, C.dir, C.score, C.strat, C.est, C.ltp, C.trig, C.entry, C.sl, C.t, C.chg, C.rvol],
    news: [C.sym, ["Published", (r) => esc(r.published), (r) => r.published, "l"], ["Direction", (r) => dir(r.direction), (r) => r.direction, "l"], ["Score", (r) => `<b title="${esc(Object.entries(r.parts).map(([k, [p, of, n]]) => `${k.replace("_", " ")}: ${p} / ${of}${n ? ` (${n})` : ""}`).join("\n"))}">${r.score}</b>`, (r) => r.score],
      ["Category", (r) => `${esc(r.category)}${r.fresh ? ' <span class="pill early">new</span>' : ""}`, (r) => r.category, "l"], ["Headline", (r) => esc(r.headline), null, "l wrap"], ["How certain", (r) => esc(r.certainty), (r) => r.certainty, "l"], ["Amount ₹ cr", (r) => has(r.crore) ? fix(r.crore, 0) : "—", (r) => r.crore],
      ["Source", (r) => `<a href="${web(r.link)}" target="_blank" rel="noopener noreferrer">${esc(r.source)} ↗</a>`, (r) => r.source, "l"], C.sector],
    results: [C.sym, C.company, C.sector, ["Period", (r) => `<b>${esc(r.period)}</b> <span class="muted">${esc(r.end)}</span>`, (r) => r.end, "l"], ["Published", (r) => esc(r.time_known ? r.published : r.published.slice(0, 10)), (r) => r.published, "l"],
      ["Type", (r) => `${r.nature === "consolidated" ? "Consolidated" : "Standalone"}${r.revision ? ' <span class="pill warnp" title="' + esc(r.note || "A corrected filing") + '">revised</span>' : ""}`, (r) => r.nature, "l"], ["Audit", (r) => r.audited === null ? "N/A" : r.audited ? "Audited" : "Unaudited", (r) => String(r.audited), "l"],
      ["Revenue", (r) => cr(r.revenue), (r) => r.revenue], ["Rev YoY", (r) => grow(r.revenue_yoy), (r) => gv(r.revenue_yoy)], ["Rev QoQ", (r) => grow(r.revenue_qoq), (r) => gv(r.revenue_qoq)], ["EBITDA*", (r) => cr(r.ebitda), (r) => r.ebitda], ["Margin", (r) => has(r.margin) ? fix(r.margin, 1) + "%" : "N/A", (r) => r.margin],
      ["Net profit", (r) => cr(r.pat), (r) => r.pat], ["PAT YoY", (r) => grow(r.pat_yoy), (r) => gv(r.pat_yoy)], ["PAT QoQ", (r) => grow(r.pat_qoq), (r) => gv(r.pat_qoq)], ["EPS ₹", (r) => has(r.eps) ? fix(r.eps) : "N/A", (r) => r.eps], ["Result", (r) => `<span title="${esc((r.verdict.why || []).join("\n") || "nothing to compare with yet")}">${dir(r.verdict.direction)}</span>`, (r) => r.verdict.direction, "l"],
      ["Source", (r) => `<a href="${web(r.link)}" target="_blank" rel="noopener noreferrer">NSE filing ↗</a>`, null, "l"]],
    watch: [C.sym, C.company, C.sector, ["Added", (r) => esc((r.added || "").slice(0, 10)), (r) => r.added, "l"], ["Price", (r) => r.scanned ? fix(r.ltp) : '<span class="muted">not scanned</span>', (r) => r.ltp], C.chg, C.score, C.dir, C.stage, C.cat, C.rvol, C.rsn, C.rss, C.adx,
      ["Latest result", (r) => esc(r.result || "—"), (r) => r.result, "l"], ["Rev YoY", (r) => grow(r.revenue_yoy), (r) => gv(r.revenue_yoy)], ["PAT YoY", (r) => grow(r.pat_yoy), (r) => gv(r.pat_yoy)], C.brk, ["Tags", (r) => (r.tags || []).map((t) => `<span class="pill">${esc(t)}</span>`).join(" ") || "—", null, "l"], ["Notes", (r) => esc(r.notes), null, "l wrap"]],
    outcomes: [["Time", (r) => esc(r.at.slice(11, 16)), (r) => r.at, "l"], C.sym, C.dir, ["Stage", (r) => `<span class="pill ${r.stage} ${r.direction === "bearish" ? "down" : ""}">${STAGE[r.stage]}</span>`, (r) => r.stage, "l"], ["Score then", (r) => r.score, (r) => r.score], ["Price then", (r) => fix(r.price), (r) => r.price],
      ["Now", (r) => sgn((r.last_price / r.price - 1) * 100 * (r.direction === "bullish" ? 1 : -1), 2, "%"), (r) => (r.last_price / r.price - 1) * (r.direction === "bullish" ? 1 : -1)], ["Best", (r) => sgn(r.best_pct, 2, "%"), (r) => r.best_pct], ["Worst", (r) => sgn(r.worst_pct, 2, "%"), (r) => r.worst_pct], ["Why", (r) => esc((r.reasons || []).join(" · ")), null, "l wrap"]],
  };
  const FIRST = { news: ["Published", -1], results: ["Published", -1], outcomes: ["Time", -1] };
  const keyOf = { news: (r) => `${r.symbol}|${r.link}|${r.category}`, outcomes: (r) => `${r.symbol}|${r.direction}|${r.stage}` };

  // ---------------------------------------------------------------- filters
  const num = (k, t, p = "") => [k, t, "number", p];
  const FILTERS = { overview: ["dir", "sector", "cap", num("score", "Score ≥"), num("rvol", "RVOL ≥"), num("pmin", "₹ from"), num("pmax", "to"), "brk", "entry", "fresh"], news: ["dir", "cat", "sector", num("score", "Score ≥"), "fresh"],
    results: ["q", "period", "fy", "nature", "audit", "sector", "from", "to", "avail"], watch: ["q", "sector", "cdir", "fin"], outcomes: ["dir"] };
  FILTERS.early = FILTERS.momentum = FILTERS.overview; FILTERS.ready = ["dir", "sector"];
  const opt = (k, first, list) => `<select data-f="${k}" aria-label="${first}"><option value="">${first}</option>${list.map(([v, t]) => `<option value="${esc(v)}"${(S.f[k] || "") === v ? " selected" : ""}>${esc(t)}</option>`).join("")}</select>`;
  const uniq = (rows, f) => [...new Set(rows.map(f).filter(Boolean))].sort();
  function filterBar(rows) {
    const mk = { dir: () => opt("dir", "Bullish and bearish", [["bullish", "Bullish"], ["bearish", "Bearish"]]), sector: () => opt("sector", "All sectors", uniq(rows, (r) => r.sector).map((x) => [x, x])), cap: () => opt("cap", "Any size", [["Large", "Large (top 100)"], ["Mid", "Mid (101-250)"], ["Small", "Small"]]),
      brk: () => opt("brk", "Any breakout state", [["confirmed", "Any confirmed break"]].concat(Object.entries(BREAK).map(([k, [t]]) => [k, t]))), entry: () => opt("entry", "Any stage", Object.entries(STAGE)), fresh: () => `<label><input type="checkbox" data-f="fresh"${S.f.fresh ? " checked" : ""}> fresh news only</label>`, cat: () => opt("cat", "All categories", uniq(rows, (r) => r.category).map((x) => [x, x])),
      q: () => `<input type="search" data-f="q" placeholder="Symbol or company" value="${esc(S.f.q || "")}">`, period: () => opt("period", "Latest of each company", uniq(rows, (r) => r.end).reverse().map((x) => [x, `Period ending ${x}`])), fy: () => opt("fy", "Any year", uniq(rows, (r) => r.period.slice(-4)).reverse().map((x) => [x, x])),
      nature: () => `<select id="dNature" aria-label="Type"><option value="">Consolidated if there is one</option><option value="consolidated"${S.nature === "consolidated" ? " selected" : ""}>Consolidated only</option><option value="standalone"${S.nature === "standalone" ? " selected" : ""}>Standalone only</option></select>`,
      audit: () => opt("audit", "Audited or not", [["true", "Audited"], ["false", "Unaudited"]]), from: () => `<label>Published <input type="date" data-f="from" value="${esc(S.f.from || "")}"></label>`, to: () => `<label>to <input type="date" data-f="to" value="${esc(S.f.to || "")}"></label>`,
      avail: () => opt("avail", "With or without growth", [["yoy", "With a year-ago comparison"], ["none", "Without any comparison"]]), cdir: () => opt("cdir", "Any catalyst", [["bullish", "Bullish catalyst"], ["bearish", "Bearish catalyst"]]), fin: () => opt("fin", "Any results", [["bullish", "Improving results"], ["bearish", "Worsening results"]]) };
    return (FILTERS[S.tab] || []).map((k) => Array.isArray(k) ? `<label>${k[1]} <input type="number" step="any" data-f="${k[0]}" value="${esc(S.f[k[0]] ?? "")}" style="width:5em"></label>` : mk[k]()).join("") + '<button id="dClear">Clear</button><span id="dInfo" class="muted"></span>';
  }
  function pass(r) {
    const f = S.f, on = (k) => (FILTERS[S.tab] || []).some((x) => x === k || x[0] === k) && f[k] !== undefined && f[k] !== "" && f[k] !== false;
    if (on("dir") && r.direction !== f.dir) return false;
    if (on("sector") && r.sector !== f.sector) return false;
    if (on("cap") && r.cap !== f.cap) return false;
    if (on("score") && !(r.score >= +f.score)) return false;
    if (on("rvol") && !(r.rvol >= +f.rvol)) return false;
    if (on("pmin") && !(r.ltp >= +f.pmin)) return false;
    if (on("pmax") && !(r.ltp <= +f.pmax)) return false;
    if (on("brk") && (f.brk === "confirmed" ? !/CONFIRMED/.test(r.breakout) : r.breakout !== f.brk)) return false;
    if (on("entry") && r.stage !== f.entry) return false;
    if (on("fresh") && !(S.tab === "news" ? r.fresh : (r.catalyst || {}).fresh)) return false;
    if (on("cat") && r.category !== f.cat) return false;
    if (on("q") && !`${r.symbol} ${r.company} ${(r.tags || []).join(" ")}`.toLowerCase().includes(f.q.toLowerCase())) return false;
    if (on("period") && r.end !== f.period) return false;
    if (on("fy") && r.period.slice(-4) !== f.fy) return false;
    if (on("audit") && String(r.audited) !== f.audit) return false;
    if (on("from") && r.published.slice(0, 10) < f.from) return false;
    if (on("to") && r.published.slice(0, 10) > f.to) return false;
    if (on("avail") && (f.avail === "yoy") !== (has(gv(r.revenue_yoy)) || has(gv(r.pat_yoy)))) return false;
    if (on("cdir") && (r.catalyst || {}).direction !== f.cdir) return false;
    if (on("fin") && r.verdict !== f.fin) return false;
    return true;
  }

  // ---------------------------------------------------------------- the table
  function table(all) {
    const cols = COLS[S.tab], [d0, d1] = S.sort[S.tab] || FIRST[S.tab] || ["Discovery score", -1], kf = keyOf[S.tab] || ((r) => r.symbol);
    const val = (cols.find(([t]) => t === d0) || C.score)[2] || ((r) => r.symbol);
    const rows = all.filter(pass).sort((a, b) => { const x = val(a), y = val(b), ex = !has(x) || x === "", ey = !has(y) || y === ""; return ex !== ey ? (ex ? 1 : -1) : (x < y ? -1 : x > y ? 1 : 0) * d1 || (a.symbol < b.symbol ? -1 : 1); });
    let t = $("dTable");
    if (!t || t.dataset.tab !== S.tab) { $("dBody").innerHTML = `<div class="table-wrap"><table class="d-t" id="dTable" data-tab="${S.tab}"><thead><tr></tr></thead><tbody></tbody></table></div><p id="dEmpty" class="muted"></p>`; t = $("dTable"); }
    const h = cols.map(([n, , v, c]) => `<th class="${c || ""}"${v ? ` data-sort="${esc(n)}" tabindex="0" aria-sort="${n === d0 ? (d1 < 0 ? "descending" : "ascending") : "none"}"` : ""}>${esc(n)}${n === d0 ? (d1 < 0 ? " ▾" : " ▴") : ""}</th>`).join(""), hr = t.tHead.rows[0], body = t.tBodies[0];
    if (hr._h !== h) { hr.innerHTML = h; hr._h = h; }
    const have = new Map([...body.rows].map((tr) => [tr.dataset.k, tr]));
    let at = body.firstChild;
    for (const r of rows.slice(0, 600)) {
      const k = kf(r);
      let tr = have.get(k);
      have.delete(k);
      if (!tr) { tr = document.createElement("tr"); tr.dataset.k = k; tr.dataset.stock = r.symbol; cols.forEach((c) => { tr.insertCell().className = c[3] || ""; }); }
      tr.classList.toggle("sel", r.symbol === S.sel);
      cols.forEach((c, n) => { const x = c[1](r), td = tr.cells[n]; if (td._h !== x) { td.innerHTML = x; td._h = x; } });
      if (tr === at) at = at.nextSibling; else body.insertBefore(tr, at);
    }
    for (const tr of have.values()) tr.remove();
    $("dInfo").textContent = rows.length === all.length ? `${all.length} shown` : `${rows.length} of ${all.length}`;
    const st = S.status || {};
    const none = { ready: st.setups_on ? "No setup is waiting for its trigger or open right now." : "This list needs the Trade setups module, which is off. Switch it on in the dashboard's Trade setups tab.", news: "No company news in the last three days, or it hasn't been read yet.",
      results: "No results saved yet. New filings are collected as companies publish them; for past quarters use the import above.", watch: "Nothing on your list yet. Click ☆ next to any stock.", outcomes: "No stock has reached a stage today." };
    $("dEmpty").textContent = rows.length ? "" : all.length ? "Nothing matches the filters." : none[S.tab] || (st.enabled ? "No stock at this stage right now." : "Stock Discovery is off.");
  }

  const live = () => [...S.rows.values()];
  function rowsNow() {
    if (S.tab === "overview") return live();
    if (S.tab === "early" || S.tab === "momentum") return live().filter((r) => r.stage === S.tab);
    if (S.tab === "ready") return live().filter((r) => r.stage === "ready" || r.stage === "trade");
    return S.data[S.tab] || [];
  }
  function extra() {
    const st = S.status || {}, c = st.counts || {}, r = st.results || {};
    if (S.tab === "overview") {
      const card = (n, t, tab, f) => `<button class="d-card" data-go="${tab || ""}" data-set='${esc(JSON.stringify(f || {}))}'><b>${has(n) ? Number(n).toLocaleString("en-IN") : "—"}</b><span>${t}</span></button>`;
      return `<div class="d-cards">${card(st.scanned, "stocks scanned")}${card(c.early, "early movers", "early")}${card(c.strong, "score 70 or more", "overview", { score: 70 })}${card(c.breakouts, "confirmed breaks", "overview", { brk: "confirmed" })}${card((c.ready || 0) + (c.trade || 0), "entry ready or in a trade", "ready")}${card(c.bullish, "bullish, score 50+", "overview", { dir: "bullish", score: 50 })}${card(c.bearish, "bearish, score 50+", "overview", { dir: "bearish", score: 50 })}${card(c.fresh_news, "with fresh news", "news", { fresh: true })}</div>`;
    }
    if (S.tab === "results") return `<p>${r.enabled ? `Last check ${esc(r.last_check || "—")}${r.ok === false ? ` failed: ${esc(r.error)}` : ""} · ${r.companies} companies, ${r.filings} filings${r.waiting ? ` · ${r.waiting} still to read` : ""}${r.unlisted ? ` · ${r.unlisted} skipped: not in your stock list` : ""}${r.failed ? ` · ${r.failed} couldn't be read` : ""}` : "Collecting is off (Settings → Stock Discovery and results)."} <button id="dRefresh">Check now</button></p>
      ${r.gap ? '<p class="banner">The last check found only new filings: NSE\'s feed holds the 20 newest, so some may have been missed in between. Import the list below to fill the gap.</p>' : ""}
      <details class="d-import"${r.companies < 50 ? " open" : ""}><summary>Add past quarters (needed for growth vs last year)</summary><ol><li>Open NSE's <a href="https://www.nseindia.com/companies-listing/corporate-filings-financial-results" target="_blank" rel="noopener noreferrer">results page ↗</a> or <a href="https://www.nseindia.com/companies-listing/corporate-integrated-filing" target="_blank" rel="noopener noreferrer">integrated filings ↗</a> (March 2025 and later) in your browser.</li><li>Choose the period and download the list as CSV.</li><li>Choose that file here. The app reads the filings it links to, about one a second, in the background.</li></ol><input type="file" id="dFile" accept=".csv,.txt,text/csv"> <span id="dImp" class="muted"></span></details>`;
    if (S.tab === "watch") return '<p><input id="dAdd" placeholder="Add a symbol" size="14" autocapitalize="characters"> <button id="dAddGo">Add</button> <a class="btnlink" href="/api/discovery/watchlist.csv">Export to CSV</a></p>';
    if (S.tab === "outcomes" && S.sum) return `<h3>Last 60 days</h3>${S.sum.length ? `<div class="table-wrap"><table class="d-t"><thead><tr><th class="l">Stage</th><th class="l">Direction</th><th>Finds</th><th>Days</th><th>Average at the end of the day</th><th>Best on the way</th><th>Worst on the way</th><th>Reached +2%</th></tr></thead><tbody>${S.sum.map((x) => `<tr><td class="l">${STAGE[x.stage]}</td><td class="l">${dir(x.direction)}</td><td>${x.n}</td><td>${x.days}</td><td>${sgn(x.close_pct, 2, "%")}</td><td>${sgn(x.best, 2, "%")}</td><td>${sgn(x.worst, 2, "%")}</td><td>${fix(x.reached_2, 0)}%</td></tr>`).join("")}</tbody></table></div><p class="muted">Moves in the find's direction, before costs (about 0.15% a trade). Under about 20 days this says little.</p>` : '<p class="muted">Nothing yet: it fills up day by day.</p>'}<h3>Today</h3>`;
    return "";
  }

  function render() {
    const st = S.status || {}, words = { RUNNING: "running", INITIALIZING: "starting…", ERROR: "error", STOPPED: "stopped", STOPPING: "stopping…", DISABLED: "off" };
    $("dOn").checked = !!st.enabled; $("dOn").disabled = S.busy || st.available === false;
    $("dState").textContent = S.err || st.reason || [words[st.state], st.error, st.note, st.enabled && st.last_run && `scored ${st.last_run}`, st.candles_waiting ? `${st.candles_waiting} stocks still to check for this candle` : "", st.delivery_error ? "delivery data: " + st.delivery_error : ""].filter(Boolean).join(" · ");
    const c = st.counts || {}, n = { early: c.early, momentum: c.momentum, ready: (c.ready || 0) + (c.trade || 0) || (has(c.ready) ? 0 : undefined), watch: S.stars.size };
    const t = TABS.map(([k, name]) => `<button role="tab" data-tab="${k}" aria-selected="${k === S.tab}">${name}${has(n[k]) ? `<span class="n">${n[k]}</span>` : ""}</button>`).join("");
    if ($("dTabs")._h !== t) { $("dTabs").innerHTML = t; $("dTabs")._h = t; }
    $("dNote").textContent = NOTES[S.tab] + (S.tab === "results" ? " *EBITDA is calculated: profit before exceptional items and tax + finance costs + depreciation − other income." : "");
    const all = rowsNow(), sig = `${S.tab}|${S.nature}|${uniq(all, (r) => r.sector).length}|${S.tab === "results" || S.tab === "news" ? all.length : ""}`;
    if ($("dFilters")._sig !== sig && !$("dFilters").contains(document.activeElement)) { $("dFilters")._sig = sig; $("dFilters").innerHTML = filterBar(all); }
    else if (!$("dInfo")) $("dFilters").innerHTML = filterBar(all);
    if (!$("dBody")) $("dView").innerHTML = '<div id="dTop"></div><div id="dBody"></div>';
    const x = extra();
    if ($("dTop")._h !== x && !$("dTop").contains(document.activeElement && document.activeElement.matches("input") ? document.activeElement : null)) { $("dTop").innerHTML = x; $("dTop")._h = x; }
    table(all);
  }

  // ---------------------------------------------------------------- charts: one series each, value on every bar
  function bar(title, hist, f, unit) {
    const v = hist.map(f), known = v.filter(has);
    if (known.length < 2) return "";
    const W = 260, H = 118, top = 16, bot = 18, max = Math.max(0, ...known), min = Math.min(0, ...known), span = max - min || 1, y = (x) => top + (max - x) / span * (H - top - bot), w = W / v.length;
    return `<figure class="d-chart" style="margin:0"><b>${title}</b> <span class="muted">${unit}</span><svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(title)}: ${esc(hist.map((h, i) => `${h.period} ${has(v[i]) ? fix(v[i], 1) : "N/A"}`).join(", "))}"><line class="axis" x1="0" x2="${W}" y1="${y(0)}" y2="${y(0)}"/>${v.map((x, i) => { const cx = i * w + w / 2; return has(x)
      ? `<g><title>${esc(hist[i].period)}: ${fix(x, 2)} ${esc(unit)}${hist[i].derived ? " (half-year minus Q2)" : ""}</title><rect class="${x < 0 ? "neg" : "pos"}" x="${cx - Math.min(12, w * .36)}" width="${2 * Math.min(12, w * .36)}" y="${Math.min(y(0), y(x))}" height="${Math.max(1, Math.abs(y(x) - y(0)))}" rx="2"/>${v.length < 7 || i === v.length - 1 ? `<text class="v" x="${cx}" y="${(x < 0 ? y(x) + 10 : y(x) - 3)}" text-anchor="middle">${fix(x, Math.abs(x) >= 100 ? 0 : 1)}</text>` : ""}</g>` : `<text x="${cx}" y="${y(0) - 3}" text-anchor="middle">N/A</text>`; }).join("")}${hist.map((h, i) => v.length < 7 || i % 2 === (v.length - 1) % 2 ? `<text x="${i * w + w / 2}" y="${H - 5}" text-anchor="middle">${esc(h.period.replace(" FY", " "))}</text>` : "").join("")}</svg></figure>`;
  }
  function resultsHtml(r) {
    if (!r) return '<p class="muted">No results saved for this company yet.</p>';
    const h = r.history, cur = h[h.length - 1], at = (p) => p && h.find((x) => x.period === p), prev = at(r.previous), year = at(r.year_ago);
    const row = (t, k, f = cr) => `<tr><td>${t}</td><td>${f(cur[k])}</td><td>${prev ? f(prev[k]) : "N/A"}</td><td>${year ? f(year[k]) : "N/A"}</td></tr>`;
    const pct = (v) => has(v) ? fix(v, 1) + "%" : "N/A", eps = (v) => has(v) ? fix(v) : "N/A";
    return `<p><b>${esc(r.period)}</b> (to ${esc(r.end)}) · ${r.nature} · ${r.audited === null ? "audit status N/A" : r.audited ? "audited" : "unaudited"} · published ${esc(r.time_known ? r.published : r.published.slice(0, 10))}${r.revision ? ` · <span class="pill warnp">revised</span> ${esc(r.note)}` : ""}<br>${dir(r.verdict.direction)} ${esc((r.verdict.why || []).join("; ") || "nothing to compare with yet")}</p>
      ${r.natures.length > 1 ? `<p>${r.natures.map((n) => `<button data-nature="${n}"${n === r.nature ? " disabled" : ""}>${n}</button>`).join(" ")}</p>` : ""}
      <table><thead><tr><th>₹ crore</th><th>${esc(r.period)}</th><th>${esc(r.previous || "Previous")}</th><th>${esc(r.year_ago || "Year ago")}</th></tr></thead><tbody>${row("Revenue from operations", "revenue")}${row("Other income", "other_income")}${row("Total income", "total_income")}${row("Expenses", "expenses")}${row("Depreciation", "depreciation")}${row("Finance costs", "finance_costs")}
      ${row("EBITDA (calculated)", "ebitda")}${row("EBITDA margin", "margin", pct)}${row("Exceptional items", "exceptional")}${row("Profit before tax", "pbt")}${row("Net profit", "pat")}${row("EPS ₹", "eps", eps)}</tbody></table>
      <p class="muted">${prev && prev.derived ? `${esc(prev.period)} is worked out as half-year minus ${esc(r.period)}. ` : ""}The company reports in ₹ ${esc((r.rounding || "").toLowerCase() || "?")}. EBITDA is ${esc(r.ebitda_note)}.</p>
      <div class="d-charts">${bar("Revenue", h, (x) => has(x.revenue) ? x.revenue / 1e7 : null, "₹ crore")}${bar("Net profit", h, (x) => has(x.pat) ? x.pat / 1e7 : null, "₹ crore")}${bar("EBITDA margin", h, (x) => x.margin, "%")}${bar("Revenue growth", h, (x) => gv(x.revenue_yoy) ?? null, "% vs last year")}${bar("Profit growth", h, (x) => gv(x.pat_yoy) ?? null, "% vs last year")}</div>
      <details><summary>Filings (${r.documents.length})</summary><ul>${r.documents.map((d) => `<li><a href="${web(d.link)}" target="_blank" rel="noopener noreferrer">${esc(d.period)} ${esc(d.nature)} ↗</a> <span class="muted">${esc(d.published)}${d.revision ? " · revised" : ""}${d.note ? ` · ${esc(d.note)}` : ""}</span></li>`).join("")}</ul></details>`;
  }
  function detail() {
    const d = S.detail, el = $("dDetail");
    el.hidden = !S.sel; document.querySelector(".d-split").classList.toggle("open", !!S.sel);
    if (!S.sel) return;
    if (!d || d.symbol !== S.sel) { el.innerHTML = `<button class="d-close" data-x>Close</button><h2>${esc(S.sel)}</h2><p class="muted">Loading…</p>`; return; }
    const r = d.row, v = d.discovery, w = d.watch || {}, sig = SIG(), rules = S.rules || {}, x = v && v.setup;
    const html = `<button class="d-close" data-x>Close</button><h2>${star({ symbol: d.symbol })} ${esc(d.symbol)}</h2><p class="muted">${esc(r.company || "")}${r.sector ? ` · ${esc(r.sector)}` : ""}${v && v.cap ? ` · ${v.cap} cap` : ""} · <a href="/#stock=${encodeURIComponent(d.symbol)}">Chart ↗</a></p>
      <p><b>₹${fix(r.ltp)}</b> ${sgn(r.chg_pct, 2, "%")} ${v ? `· ${dir(v.direction)} ${stage(v)}` : ""}</p>
      ${v && Object.keys(v.points || {}).length ? `<h3>Discovery score ${v.of ? v.score : "—"} <span class="muted">${esc(v.label)}${v.of && v.of < 100 ? ` · ${v.of} of 100 points could be measured` : ""}</span></h3><table><tbody>${Object.entries(v.points).map(([k, [p, of, why]]) => `<tr><td>${esc((sig[k] || {}).name || k)}<div class="muted">${esc(why.join("; "))}</div></td><td>${p === null ? '<span class="muted">not known</span>' : `<b>${p}</b> / ${of}`}</td></tr>`).join("")}</tbody></table>` : '<p class="muted">Not scored now: outside the scan or too little data.</p>'}
      ${x ? `<h3>${esc(x.strategy_name)} <span class="pill ${x.group === "active" ? "trade" : "ready"}">${esc(x.status)}</span></h3><p>Entry ${has(x.entry) ? `<b>${fix(x.entry)}</b>` : `only if price crosses <b>${fix(x.trigger)}</b>`} · stop <span class="down">${fix(x.stop)}</span> · targets <span class="up">${fix(x.t1)}, ${fix(x.t2)}, ${fix(x.t3)}</span></p>` : ""}
      ${v && v.levels && v.levels.length ? `<h3>Levels</h3><ul>${v.levels.map((l) => `<li>${esc(l.name)} ${fix(l.price)}: ${esc(BREAK[l.state][0].toLowerCase())}${l.at ? ` at ${esc(l.at)}` : ""}</li>`).join("")}</ul>` : ""}
      <h3>Company news</h3>${d.catalysts.length ? `<ul>${d.catalysts.slice(0, 12).map((c) => `<li>${dir(c.direction)} <b>${c.score}</b> ${esc(c.category)}: <a href="${web(c.link)}" target="_blank" rel="noopener noreferrer">${esc(c.headline.slice(0, 220))} ↗</a> <span class="muted">${esc(c.source)} · ${esc(c.published)} · ${esc(c.certainty)}</span></li>`).join("")}</ul>` : '<p class="muted">None in the last three days.</p>'}
      <h3>Quarterly results</h3>${resultsHtml(S.res && S.res.symbol === d.symbol ? S.res : d.results)}
      <h3>Indicators now</h3><table><tbody><tr><td>RVOL day · 5 min · 1 min</td><td>${fix(r.rvol, 1)}× · ${fix(r.candle_rvol, 1)}× · ${fix(r.bar_rvol, 1)}×</td></tr><tr><td>vs Nifty · vs sector</td><td>${v ? sgn(v.rs_nifty) : "—"} · ${sgn((r.vs_sector || {}).day)}</td></tr><tr><td>ADX · +DI · −DI</td><td>${fix(r.adx, 0)}${r.adx_rising ? " ↑" : ""} · ${fix(r.plus_di, 0)} · ${fix(r.minus_di, 0)}</td></tr><tr><td>MACD</td><td>${esc((r.macd_state || "—").replace(/_/g, " "))} (${fix(r.macd_hist)})</td></tr><tr><td>RSI</td><td>${fix(r.rsi, 0)}</td></tr>
      <tr><td>VWAP</td><td>${fix(r.vwap)} (${sgn(r.vwap_dist_pct, 2, "%")})</td></tr><tr><td>EMA 9 · 20 · 50 · 200</td><td>${[r.ema9, r.ema20, r.ema50, r.ema200].map((e) => fix(e)).join(" · ")} (${esc(r.ema_stack || "—")})</td></tr></tbody></table>
      <h3>Delivery</h3>${d.delivery_stats ? `<p>${fix(d.delivery_stats.pct, 1)}% on ${esc(d.delivery_stats.day)} · 5-day average ${fix(d.delivery_stats.avg5, 1)}% · 20-day ${fix(d.delivery_stats.avg20, 1)}%${has(d.delivery_stats.qty_change) ? ` · delivered quantity ${sgn(d.delivery_stats.qty_change, 0, "%")} vs usual` : ""}</p>` : '<p class="muted">No delivery data.</p>'}
      ${d.history.length ? `<details><summary>Readings at each 5-min candle (${d.history.length})</summary><table><thead><tr><th>Time</th><th>Score</th><th>Price</th><th>RVOL</th><th>vs Nifty</th><th>ADX</th></tr></thead><tbody>${d.history.slice(-60).reverse().map((h) => `<tr><td>${esc(h.ts.slice(5, 16))}</td><td>${h.score}</td><td>${fix(h.ltp)}</td><td>${fix(h.rvol, 1)}×</td><td>${sgn(h.rs_nifty)}</td><td>${fix(h.adx, 0)}</td></tr>`).join("")}</tbody></table></details>` : ""}
      ${w.on_list ? `<h3>My notes and alerts</h3><form class="d-form" id="dForm"><textarea name="notes" rows="3" maxlength="2000" placeholder="Notes" aria-label="Notes">${esc(w.notes)}</textarea><input type="text" name="tags" placeholder="Tags, separated by commas" aria-label="Tags" value="${esc((w.tags || []).join(", "))}">${Object.entries(rules).map(([k, q]) => { const a = w.alerts[k]; return /above|below/i.test(q.name) && !/close above/i.test(q.name) ? `<label>${esc(q.name)} <input type="number" step="any" name="${k}" placeholder="off" value="${a === false ? "" : esc(a)}"></label>` : `<label>${esc(q.name)} <input type="checkbox" name="${k}"${a ? " checked" : ""}></label>`; }).join("")}<button class="primary">Save</button></form>` : '<p class="muted">Add it to My watchlist (☆) for notes, tags and alerts.</p>'}`;
    if (el._h !== html && !(el.querySelector("form") && el.querySelector("form").contains(document.activeElement))) { const y = el.scrollTop, open = [...el.querySelectorAll("details")].map((q) => q.open); el.innerHTML = html; el._h = html; el.querySelectorAll("details").forEach((q, i) => { q.open = !!open[i]; }); el.scrollTop = y; }
  }

  // ---------------------------------------------------------------- loading
  async function loadTab(tab = S.tab) {
    if (tab === "news") S.data.news = (await call("/api/discovery/news")).items;
    else if (tab === "results") { const j = await call(`/api/results${S.nature ? `?nature=${S.nature}` : ""}`); S.data.results = j.rows; if (S.status) S.status.results = j.status; }
    else if (tab === "watch") { const j = await call("/api/discovery/watchlist"); S.data.watch = j.rows; S.rules = j.rules; }
    else if (tab === "outcomes") { const j = await call("/api/discovery/outcomes"); S.data.outcomes = j.events; S.sum = j.summary; }
  }
  async function loadStock() {
    const s = S.sel;
    if (!s) return;
    if (!S.rules) S.rules = (await call("/api/discovery/watchlist")).rules;
    const d = await call(`/api/discovery/stock/${encodeURIComponent(s)}`);
    if (s === S.sel) { S.detail = d; detail(); }
  }
  let timer = null, going = false, beat = 0;
  async function poll() {
    if (going) return;
    going = true; clearTimeout(timer);
    try {
      const j = await call(`/api/discovery${S.rev === null ? "" : `?since=${S.rev}`}`), keys = new Set(j.keys);
      for (const k of [...S.rows.keys()]) if (!keys.has(k)) S.rows.delete(k);
      for (const [k, r] of Object.entries(j.rows)) S.rows.set(k, r);
      S.rev = keys.size === S.rows.size ? j.rev : null; S.status = j.status; S.err = "";
      if (beat % 5 === 0) S.stars = new Set((await call("/api/mywatchlist")).stocks?.map((x) => x.symbol) || []);
      if (beat % 3 === 0) { await loadTab(); await loadStock(); }
      beat++;
    } catch (e) { S.err = `Can't reach the app: ${e.message}`; }
    going = false; render();
    timer = setTimeout(poll, document.hidden ? 20000 : 3000);
  }
  async function again() { while (going) await new Promise((ok) => setTimeout(ok, 40)); beat = 0; await poll(); }
  async function open(tab) { S.tab = tab; history.replaceState(null, "", `#${tab}`); keep(); render(); try { await loadTab(tab); } catch (e) { S.err = e.message; } render(); }
  async function add(symbol, on) {
    try { await call(`/api/mywatchlist/${on ? "add" : "remove"}`, { symbol }); if (on) S.stars.add(symbol); else S.stars.delete(symbol); toast(on ? `${symbol} added to My watchlist` : `${symbol} removed from My watchlist`); await loadTab(); render(); await loadStock(); } catch (e) { toast(e.message); }
  }

  document.addEventListener("click", async (e) => {
    const t = e.target, q = (s) => t.closest(s);
    let x;
    if ((x = q("[data-star]"))) { e.stopPropagation(); add(x.dataset.star, !S.stars.has(x.dataset.star)); }
    else if ((x = q("[data-tab]")) && x.matches("button")) open(x.dataset.tab);
    else if ((x = q("[data-go]"))) { if (x.dataset.go) { S.f = JSON.parse(x.dataset.set); $("dFilters")._sig = ""; open(x.dataset.go); } }
    else if ((x = q("th[data-sort]"))) { const [c, d] = S.sort[S.tab] || FIRST[S.tab] || ["Discovery score", -1], n = x.dataset.sort; S.sort[S.tab] = [n, n === c ? -d : /Symbol|Company|Sector/.test(n) ? 1 : -1]; keep(); render(); }
    else if (q("[data-x]")) { S.sel = null; S.res = null; detail(); render(); }
    else if (t.id === "dClear") { S.f = {}; keep(); $("dFilters").innerHTML = filterBar(rowsNow()); render(); }
    else if (t.id === "dRefresh") { try { await call("/api/results/refresh", {}); toast("Checking NSE's feed…"); setTimeout(again, 4000); } catch (err) { toast(err.message); } }
    else if (t.id === "dAddGo") add($("dAdd").value.trim().toUpperCase(), true);
    else if ((x = q("[data-nature]"))) { try { S.res = await call(`/api/results/${encodeURIComponent(S.sel)}?nature=${x.dataset.nature}`); detail(); } catch (err) { toast(err.message); } }
    else if ((x = q("tr[data-stock]")) && !q("a")) { S.sel = S.sel === x.dataset.stock ? null : x.dataset.stock; S.res = null; detail(); render(); loadStock().catch((err) => toast(err.message)); }
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Enter" && e.target.id === "dAdd") $("dAddGo").click(); else if (e.key === "Enter" && e.target.matches("th[data-sort]")) e.target.click(); else if (e.key === "Escape" && S.sel) { S.sel = null; detail(); render(); } });
  document.addEventListener("input", (e) => { const k = e.target.dataset && e.target.dataset.f; if (k) { S.f[k] = e.target.type === "checkbox" ? e.target.checked : e.target.value; keep(); render(); } });
  document.addEventListener("change", async (e) => {
    const t = e.target, on = t.checked;
    if (t.id === "dOn") { S.busy = true; let m = ""; try { await call(`/api/discovery/${on ? "enable" : "disable"}`, {}); } catch (err) { m = err.message; } S.busy = false; await again(); if (m) toast(m); }
    else if (t.id === "dNature") { S.nature = t.value; keep(); open("results"); }
    else if (t.id === "dFile" && t.files[0]) { $("dImp").textContent = "Reading…"; try { const j = await call("/api/results/import", { text: await t.files[0].text() }); $("dImp").textContent = ""; toast(`${j.found} filings found, ${j.new} new: they are being read in the background`); t.value = ""; t.blur(); again(); } catch (err) { $("dImp").textContent = err.message; } }
  });
  document.addEventListener("submit", async (e) => {
    if (e.target.id !== "dForm") return;
    e.preventDefault();
    const f = e.target, alerts = {};
    for (const k of Object.keys(S.rules)) { const i = f.elements[k]; alerts[k] = i.type === "checkbox" ? i.checked : i.value === "" ? false : Number(i.value); }
    try { await call("/api/discovery/watch", { symbol: S.sel, notes: f.elements.notes.value, tags: f.elements.tags.value, alerts }); document.activeElement.blur(); toast("Saved"); await loadTab(); render(); await loadStock(); } catch (err) { toast(err.message); }
  });
  window.Discovery = { state: S };
  render(); poll();
})();
