// Stock detail chart: SVG candles with VWAP and EMA 9 / 20 / 50 / 200, volume with the "usual volume" line
// (same-slot RVOL baseline), an RVOL panel (volume ÷ usual), MACD, RSI and ADX / +DI / −DI panels, with a
// crosshair readout and time rows under the candles and at the bottom. Every value comes from /api/chart (computed on the server on completed candles); this
// file only draws. No third-party chart library is needed.
(() => {
  const NS = "http://www.w3.org/2000/svg";
  const fmt = (v, d = 2) => (v === null || v === undefined || !isFinite(v)) ? "—"
    : Number(v).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d });
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const ok = (v) => v !== null && v !== undefined && isFinite(v);
  const EMAS = [["ema9", "EMA 9"], ["ema20", "EMA 20"], ["ema50", "EMA 50"], ["ema200", "EMA 200"]];

  function extent(arrays, extra = []) {
    let lo = Infinity, hi = -Infinity;
    for (const a of arrays) for (const v of a) if (ok(v)) { if (v < lo) lo = v; if (v > hi) hi = v; }
    for (const v of extra) if (ok(v)) { if (v < lo) lo = v; if (v > hi) hi = v; }
    if (lo === Infinity) return [0, 1];
    if (lo === hi) return [lo - 1, hi + 1];
    const padv = (hi - lo) * 0.04;
    return [lo - padv, hi + padv];
  }
  function ticks(lo, hi, n = 4) {
    const raw = (hi - lo) / n, mag = Math.pow(10, Math.floor(Math.log10(raw)));
    const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw) || raw;
    const out = [];
    for (let v = Math.ceil(lo / step) * step; v <= hi; v += step) out.push(v);
    return out;
  }
  // `breaks`: indices where the line starts afresh (VWAP restarts each session, so it isn't joined across days).
  function linePath(vals, x, y, breaks) {
    let d = "", pen = false;
    vals.forEach((v, i) => {
      if (breaks && breaks.has(i)) pen = false;
      if (!ok(v)) { pen = false; return; }
      d += `${pen ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`;
      pen = true;
    });
    return d;
  }
  // A flat step per candle (the usual volume belongs to the whole slot), so "bar above the line" is exact.
  function stepPath(vals, x, y, step) {
    let d = "", pen = false;
    vals.forEach((v, i) => {
      if (!ok(v)) { pen = false; return; }
      const yy = y(v).toFixed(1);
      d += `${pen ? "L" : "M"}${(x(i) - step / 2).toFixed(1)},${yy}H${(x(i) + step / 2).toFixed(1)}`;
      pen = true;
    });
    return d;
  }
  const rvolOf = (vol, usual) => (ok(usual) && usual > 0 && ok(vol)) ? vol / usual : null;
  const lastOf = (a) => { for (let i = (a || []).length - 1; i >= 0; i--) if (ok(a[i])) return a[i]; return null; };

  function draw(el, data, readoutEl, plan) {          // plan: {side, entry, stop, target, ...} from plan.js, or null
    const c = data.candles || [];
    const s = data.series || {};
    if (!c.length) { el.innerHTML = '<p class="muted">No candles for this stock yet.</p>'; return; }
    const W = Math.max(320, Math.floor(el.clientWidth || 800));
    const pad = { l: 6, r: 62 };
    const panels = [["price", 300], ["vol", 70], ["rvol", 64], ["macd", 80], ["rsi", 70], ["adx", 70]];
    const GAP = 10, AXIS = 18, TAXIS = 16;            // TAXIS: the time row right under the candles
    let top = 6;
    const box = {};
    panels.forEach(([k, h]) => { box[k] = { t: top, h }; top += h + GAP + (k === "price" ? TAXIS : 0); });
    const H = top + AXIS;
    const timeRows = [box.price.t + box.price.h + 13, H - 5];   // under the candles, and at the bottom
    const n = c.length, plotW = W - pad.l - pad.r, step = plotW / n;
    const bw = Math.max(1, Math.min(9, step * 0.68));
    const x = (i) => pad.l + step * (i + 0.5);
    const scale = (b, lo, hi) => (v) => b.t + b.h - ((v - lo) / (hi - lo)) * b.h;
    const highs = c.map((r) => r[2]), lows = c.map((r) => r[3]), vols = c.map((r) => r[5]);
    // Price scale: the candles always fit; the lines widen it by at most 60% of the candle range, so a far-away
    // EMA 200 doesn't squash the candles (it is clipped, and the title says it is off the scale).
    const [clo, chi] = extent([highs, lows]);
    const [olo, ohi] = extent([highs, lows, s.vwap || [], ...EMAS.map(([k]) => s[k] || [])]);
    const room = (chi - clo) * 0.6;
    let plo = Math.max(olo, clo - room), phi = Math.min(ohi, chi + room);
    // The stop / target lines widen it too, by at most one candle range: a mistyped entry must not flatten the chart.
    if (plan) {
      const span = chi - clo, m = span * 0.12;
      [plan.entry, plan.stop, plan.target].forEach((v) => {
        if (v - m >= clo - span) plo = Math.min(plo, v - m);
        if (v + m <= chi + span) phi = Math.max(phi, v + m);
      });
    }
    const yP = scale(box.price, plo, phi);
    const usual = s.vol_usual || [];
    const hasUsual = usual.some(ok);
    const rv = data.rvol || {}, thr = rv.threshold || 2;
    const vmax = Math.max(1, ...vols, ...usual.filter(ok));
    const yV = (v) => box.vol.t + box.vol.h - (v / vmax) * box.vol.h;
    const rvols = c.map((r, i) => rvolOf(r[5], usual[i]));
    const rpeak = Math.max(0, ...rvols.filter(ok));
    const rtop = Math.max(thr * 1.25, Math.min(rpeak * 1.05, Math.max(thr * 2.5, 5)));   // tall spikes are capped
    const yRV = (v) => box.rvol.t + box.rvol.h - (Math.min(v, rtop) / rtop) * box.rvol.h;
    const [mlo, mhi] = extent([s.macd || [], s.signal || [], s.hist || []], [0]);
    const yM = scale(box.macd, mlo, mhi);
    const yR = scale(box.rsi, 0, 100);
    const [alo, ahi] = extent([s.adx || [], s.plus_di || [], s.minus_di || []], [0, 30]);
    const yA = scale(box.adx, Math.min(0, alo), ahi);
    const drawPlan = (p) => {
      const b = box.price, x1 = W - pad.r, x0 = x(Math.max(0, ...sessionStarts)) - step / 2;
      const clampY = (v) => Math.max(b.t, Math.min(b.t + b.h, yP(v)));
      [["target", p.target], ["stop", p.stop]].forEach(([k, v]) => {
        const y = clampY(v), e = clampY(p.entry);
        parts.push(`<rect class="pz-${k}" x="${x0.toFixed(1)}" width="${(x1 - x0).toFixed(1)}" y="${Math.min(y, e).toFixed(1)}" height="${Math.abs(y - e).toFixed(1)}"/>`);
      });
      const lines = [["target", p.target, `TARGET 1:${p.rr} +₹${fmt(p.reward)}`], ["entry", p.entry, `${p.side === "sell" ? "SELL" : "BUY"} entry`],
        ["stop", p.stop, `STOP LOSS −₹${fmt(p.risk)}`]].map(([k, v, t]) => ({ k, v, t, y: yP(v) })).sort((q, r) => q.y - r.y);
      const shown = lines.filter((l) => l.y >= b.t && l.y <= b.t + b.h);
      // Close together: the lines stay exact, their labels are spread so all can be read.
      shown.forEach((l, i) => { l.ly = i ? Math.max(l.y, shown[i - 1].ly + 17) : l.y; });
      for (let i = shown.length - 1, max = b.t + b.h + 6; i >= 0; i--, max -= 17) shown[i].ly = Math.min(shown[i].ly, max);
      shown.forEach((l) => parts.push(`<g class="pl pl-${l.k}" data-price="${l.v}"><line x1="${pad.l}" x2="${x1}" y1="${l.y.toFixed(1)}" y2="${l.y.toFixed(1)}"/>`
        + `<rect x="${x1 + 1}" y="${(l.ly - 8).toFixed(1)}" width="${pad.r - 2}" height="16" rx="3"/><text class="pl-tag" x="${x1 + 5}" y="${(l.ly + 4).toFixed(1)}">${fmt(l.v)}</text>`
        + `<text class="pl-name" x="${pad.l + 6}" y="${(l.ly - 4).toFixed(1)}">${l.t}</text></g>`));
      lines.filter((l) => !shown.includes(l)).forEach((l) => off.push(`${l.k} ${l.v > phi ? "above" : "below"} the scale (${fmt(l.v)})`));
    };
    const parts = [`<defs><clipPath id="pclip"><rect x="${pad.l}" y="${box.price.t}" width="${plotW}" height="${box.price.h}"/></clipPath></defs>`];
    // grid + right axis labels
    const axis = (b, yf, vals, f) => vals.forEach((v) => {
      const yy = yf(v);
      if (yy < b.t - 1 || yy > b.t + b.h + 1) return;
      parts.push(`<line class="grid" x1="${pad.l}" x2="${W - pad.r}" y1="${yy.toFixed(1)}" y2="${yy.toFixed(1)}"/>`,
        `<text x="${W - pad.r + 4}" y="${(yy + 3).toFixed(1)}">${typeof f === "function" ? f(v) : fmt(v, f)}</text>`);
    });
    axis(box.price, yP, ticks(plo, phi, 6), phi > 1000 ? 0 : 2);
    axis(box.macd, yM, [mlo * 0.8, 0, mhi * 0.8], 2);
    axis(box.rsi, yR, [30, 50, 70], 0);
    axis(box.adx, yA, [25, 50], 0);
    // session separators + time labels
    let prevDay = null, lastLabel = -99;
    const sessionStarts = new Set();
    c.forEach((r, i) => {
      const day = r[0].slice(0, 10), hm = r[0].slice(11, 16);
      if (prevDay !== null && day !== prevDay) {
        sessionStarts.add(i);
        parts.push(`<line class="sess" x1="${(x(i) - step / 2).toFixed(1)}" x2="${(x(i) - step / 2).toFixed(1)}" y1="2" y2="${H - AXIS}"/>`,
          ...timeRows.map((y) => `<text x="${(x(i) - step / 2 + 3).toFixed(1)}" y="${y}">${day.slice(8, 10)}/${day.slice(5, 7)}</text>`));
        lastLabel = i;
      } else if (i - lastLabel >= Math.max(8, Math.round(60 / step)) && (hm.endsWith("00") || hm.endsWith("30"))) {
        parts.push(...timeRows.map((y) => `<text x="${(x(i) - 12).toFixed(1)}" y="${y}">${hm}</text>`));
        lastLabel = i;
      }
      prevDay = day;
    });
    // candles, volume and RVOL bars
    let up = "", down = "", upW = "", downW = "", vu = "", vd = "", vuHi = "", vdHi = "", forming = "";
    let ru = "", rd = "", ruHi = "", rdHi = "", rForm = "", rCap = "";
    const rBase = box.rvol.t + box.rvol.h;
    c.forEach((r, i) => {
      const isUp = r[4] >= r[1];
      const xx = x(i), x0 = (xx - bw / 2).toFixed(1);
      const yo = yP(r[1]), yc = yP(r[4]);
      const yt = Math.min(yo, yc), hgt = Math.max(1, Math.abs(yc - yo));
      const body = `M${x0},${yt.toFixed(1)}h${bw.toFixed(1)}v${hgt.toFixed(1)}h${(-bw).toFixed(1)}Z`;
      const wick = `M${xx.toFixed(1)},${yP(r[2]).toFixed(1)}V${yP(r[3]).toFixed(1)}`;
      const vb = `M${x0},${yV(r[5]).toFixed(1)}h${bw.toFixed(1)}V${box.vol.t + box.vol.h}h${(-bw).toFixed(1)}Z`;
      if (r[6]) { forming += `<g class="forming ${isUp ? "up" : "down"}"><path d="${wick}"/><path d="${body}"/></g>`; }
      else if (isUp) { up += body; upW += wick; } else { down += body; downW += wick; }
      const ratio = rvols[i], hot = (ratio ?? 0) >= thr;                  // solid bar: RVOL at or above the threshold
      if (isUp) { if (hot) vuHi += vb; else vu += vb; } else if (hot) vdHi += vb; else vd += vb;
      if (ratio === null) return;
      const rb = `M${x0},${yRV(ratio).toFixed(1)}h${bw.toFixed(1)}V${rBase}h${(-bw).toFixed(1)}Z`;
      if (r[6]) rForm += rb;                                                // forming: volume so far vs the whole slot
      else if (isUp) { if (hot) ruHi += rb; else ru += rb; } else if (hot) rdHi += rb; else rd += rb;
      if (ratio > rtop) rCap += `M${x0},${(box.rvol.t + 1).toFixed(1)}h${bw.toFixed(1)}`;
    });
    parts.push(`<path class="up" d="${upW}" fill="none"/><path class="down" d="${downW}" fill="none"/>`,
      `<path class="up" d="${up}"/><path class="down" d="${down}"/>${forming}`,
      `<path class="vol-up" d="${vu}"/><path class="vol-down" d="${vd}"/><path class="vol-up-hi" d="${vuHi}"/><path class="vol-down-hi" d="${vdHi}"/>`);
    if (hasUsual) parts.push(`<path class="l-usual" d="${stepPath(usual, x, yV, step)}"/>`);
    // RVOL panel: 1× = a normal amount for that time of day; the threshold line marks the solid bars
    if (hasUsual) {
      [[1, "ref"], [thr, "ref ref-hi"]].forEach(([v, cls]) => {
        const yy = yRV(v).toFixed(1);
        parts.push(`<line class="${cls}" x1="${pad.l}" x2="${W - pad.r}" y1="${yy}" y2="${yy}"/>`,
          `<text x="${W - pad.r + 4}" y="${(yRV(v) + 3).toFixed(1)}">${fmt(v, v % 1 ? 1 : 0)}×</text>`);
      });
      parts.push(`<path class="vol-up" d="${ru}"/><path class="vol-down" d="${rd}"/><path class="vol-up-hi" d="${ruHi}"/>`,
        `<path class="vol-down-hi" d="${rdHi}"/><path class="rv-forming" d="${rForm}"/><path class="rv-cap" d="${rCap}"/>`);
    } else {
      parts.push(`<text x="${pad.l + 4}" y="${box.rvol.t + 34}">Needs ${rv.min_sessions ?? "more"} past sessions of this time slot; ${rv.sessions || 0} in the data.</text>`);
    }
    // overlays on the price panel (clipped to it)
    if (s.vwap) parts.push(`<path class="l-vwap" clip-path="url(#pclip)" d="${linePath(s.vwap, x, yP, sessionStarts)}"/>`);
    EMAS.forEach(([k]) => { if (s[k]) parts.push(`<path class="l-${k}" clip-path="url(#pclip)" d="${linePath(s[k], x, yP)}"/>`); });
    const off = EMAS.concat([["vwap", "VWAP"]]).map(([k, label]) => {
      const v = lastOf(s[k]);
      return v === null || (v >= plo && v <= phi) ? null : `${label} ${v > phi ? "above" : "below"} the scale (${fmt(v)})`;
    }).filter(Boolean);
    if (plan) drawPlan(plan);
    // MACD
    if (s.hist) {
      const y0 = yM(0);
      let hu = "", hd = "";
      s.hist.forEach((v, i) => {
        if (!ok(v)) return;
        const yy = yM(v), seg = `M${(x(i) - bw / 2).toFixed(1)},${Math.min(yy, y0).toFixed(1)}h${bw.toFixed(1)}v${Math.max(0.5, Math.abs(yy - y0)).toFixed(1)}h${(-bw).toFixed(1)}Z`;
        if (v >= 0) hu += seg; else hd += seg;
      });
      parts.push(`<path class="hist-up" d="${hu}"/><path class="hist-down" d="${hd}"/>`,
        `<path class="l-macd" d="${linePath(s.macd || [], x, yM)}"/><path class="l-signal" d="${linePath(s.signal || [], x, yM)}"/>`);
    }
    if (s.rsi) parts.push(`<path class="l-rsi" d="${linePath(s.rsi, x, yR)}"/>`);
    if (s.adx) parts.push(`<path class="l-pdi" d="${linePath(s.plus_di || [], x, yA)}"/><path class="l-mdi" d="${linePath(s.minus_di || [], x, yA)}"/>`,
      `<path class="l-adx" d="${linePath(s.adx, x, yA)}"/>`);
    // panel titles (shorter on a phone; the halo keeps them readable over the lines)
    const narrow = W < 600;
    [["price", `${data.interval}-min candles · VWAP · EMA 9 · 20 · 50 · 200${off.length ? ` · ${off.join(" · ")}` : ""}`],
     ["vol", !hasUsual ? "Volume" : narrow ? "Volume · line = usual" : "Volume · line = usual volume at this time"],
     ["rvol", narrow ? "RVOL (volume ÷ usual)" : `RVOL = volume ÷ usual at this time · solid = ${thr}× or more`],
     ["macd", narrow ? "MACD" : "MACD (hist, MACD line, signal)"], ["rsi", "RSI (30 · 50 · 70)"], ["adx", "ADX · +DI · −DI"]]
      .forEach(([k, t]) => parts.push(`<text class="ptitle" x="${pad.l + 4}" y="${box[k].t + 11}">${esc(t)}</text>`));
    parts.push(`<line class="xhair" id="xh" x1="0" x2="0" y1="2" y2="${H - AXIS}" visibility="hidden"/>`,
      ...timeRows.map((y) => `<g class="xtag" visibility="hidden" data-y="${y}"><rect height="14" rx="3" y="${y - 11}"/><text y="${y}" text-anchor="middle"></text></g>`),
      `<rect x="${pad.l}" y="0" width="${plotW}" height="${H}" fill="transparent" id="ov"/>`);
    el.innerHTML = `<svg class="chart" xmlns="${NS}" viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="img"
      aria-label="${esc(data.symbol)} ${data.interval}-minute chart">${parts.join("")}</svg>`;
    const svg = el.firstElementChild, xh = svg.querySelector("#xh"), ov = svg.querySelector("#ov");
    const tags = [...svg.querySelectorAll(".xtag")];
    const manyDays = c.length > 1 && c[0][0].slice(0, 10) !== c[n - 1][0].slice(0, 10);
    // The hovered candle's time, in a tag on both time rows (with the date when more than one session is shown).
    const tagAt = (i) => {
      const txt = manyDays ? `${c[i][0].slice(8, 10)}/${c[i][0].slice(5, 7)} ${c[i][0].slice(11, 16)}` : c[i][0].slice(11, 16);
      const w = txt.length * 6 + 10, cx = Math.max(pad.l + w / 2, Math.min(W - pad.r - w / 2, x(i)));
      tags.forEach((g) => {
        const r = g.firstElementChild, t = g.lastElementChild;
        r.setAttribute("x", (cx - w / 2).toFixed(1)); r.setAttribute("width", w);
        t.setAttribute("x", cx.toFixed(1)); t.textContent = txt;
        g.setAttribute("visibility", "visible");
      });
    };
    const show = (i) => {
      if (!readoutEl) return;
      if (i === null) { readoutEl.textContent = ""; xh.setAttribute("visibility", "hidden"); tags.forEach((g) => g.setAttribute("visibility", "hidden")); return; }
      const r = c[i], v = (k, d) => fmt(s[k] ? s[k][i] : null, d);
      const ratio = rvols[i];
      const rvTxt = ratio === null ? " · RVOL —" : ` · RVOL ${fmt(ratio, 2)}×${r[6] ? " so far" : ""} (usual ${fmt(usual[i], 0)})`;
      xh.setAttribute("x1", x(i)); xh.setAttribute("x2", x(i)); xh.setAttribute("visibility", "visible");
      tagAt(i);
      // Two fixed lines (price and volume; indicators), so the height doesn't jump as the mouse moves.
      readoutEl.innerHTML = `<div><strong>${esc(r[0].slice(5))}</strong>${r[6] ? " (forming)" : ""} · O ${fmt(r[1])} H ${fmt(r[2])} L ${fmt(r[3])} C ${fmt(r[4])}`
        + ` · Vol ${fmt(r[5], 0)}${rvTxt} · VWAP ${v("vwap")}</div>`
        + `<div>EMA 9 ${v("ema9")} · 20 ${v("ema20")} · 50 ${v("ema50")} · 200 ${v("ema200")}`
        + ` · MACD ${v("macd", 3)} / ${v("signal", 3)} (hist ${v("hist", 3)}) · RSI ${v("rsi", 1)} · ADX ${v("adx", 1)} (+DI ${v("plus_di", 1)} −DI ${v("minus_di", 1)})</div>`;
    };
    const at = (evt) => {
      const rect = svg.getBoundingClientRect();
      const mx = (evt.clientX - rect.left) * (W / rect.width);
      return Math.max(0, Math.min(n - 1, Math.floor((mx - pad.l) / step)));
    };
    ov.addEventListener("mousemove", (e) => show(at(e)));
    let lastDone = n - 1;
    while (lastDone > 0 && c[lastDone][6]) lastDone--;              // the forming candle has no indicator values yet
    ov.addEventListener("mouseleave", () => show(lastDone));
    ov.addEventListener("touchmove", (e) => { if (e.touches[0]) show(at(e.touches[0])); }, { passive: true });
    show(lastDone);
  }

  window.Charts = { draw };
})();
