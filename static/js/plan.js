// "Stop loss & target" strip in the stock chart panel. The server sends the measurements with the chart
// (/api/chart `plan`: ATR, chart levels, rule numbers; screener/trade_plan.py); compute() turns them, the entry and
// the risk : reward ratio into a stop and a target, and chart.js draws the lines. It never places an order.
(() => {
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch {} },
  };
  const fmt = (v) => Number(v).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const cap = (s) => s[0].toUpperCase() + s.slice(1);
  // Prices move in steps: the stock's own (`tick`, from Dhan's instrument list), or NSE's band for the price
  // (the same bands as screener/ticks.py).
  const BANDS = [[250, 0.01], [1000, 0.05], [5000, 0.1], [10000, 0.5], [20000, 1]];
  const stepOf = (m, price) => (m && m.tick > 0 ? m.tick : (BANDS.find(([limit]) => price < limit) || [0, 5])[1]);

  // {entry, stop, target, risk, reward, why, blocker} or {error}. `m` is the server's block (may be null).
  function compute(m, { side, entry, rr, method, manual }) {
    const g = side === "sell" ? -1 : 1, atr = m && m.atr, p = (m && m.params) || {};
    if (!(entry > 0)) return { error: "Type an entry price." };
    if (!(rr > 0)) return { error: "Type a risk : reward ratio above 0." };
    const levels = ((m && m.levels) || []).map((l) => ({ ...l, dist: (entry - l.price) * g }));   // > 0: on the stop's side
    const step = stepOf(m, entry), tick = (v) => Number((Math.round(v / step) * step).toFixed(4));
    let stop, why;
    if (method === "manual") {
      if (!(manual > 0)) return { error: "Type your stop price." };
      stop = manual; why = "your own price";
    } else {
      if (!(atr > 0)) return { error: "Not enough candles to measure the ATR. Choose “My own price” for the stop." };
      stop = entry - g * p.fallback_atr * atr;
      why = `${p.fallback_atr} × ATR (${fmt(atr)}) from the entry`;
      if (method === "auto") {
        const near = levels.filter((l) => l.dist >= p.min_atr * atr && l.dist <= p.max_atr * atr).sort((a, b) => a.dist - b.dist)[0];
        if (near) {
          stop = near.price - g * p.cushion_atr * atr;
          why = `${near.name} ${fmt(near.price)}, ${g > 0 ? "minus" : "plus"} a ${p.cushion_atr} × ATR cushion (ATR ${fmt(atr)})`;
        } else why = `no chart level ${p.min_atr}–${p.max_atr} × ATR away, so ${why}`;
      }
      stop = tick(stop);
    }
    const risk = (entry - stop) * g;
    if (!(stop > 0) || !(risk > 0.0001)) return { error: `The stop must be ${g > 0 ? "below" : "above"} the entry for a ${g > 0 ? "Buy" : "Sell"}.` };
    const target = tick(entry + g * risk * rr), reward = (target - entry) * g;
    if (!(target > 0)) return { error: "The target would be below zero: use a smaller ratio or a closer stop." };
    const blocker = levels.filter((l) => -l.dist > (p.cushion_atr || 0) * (atr || 0) && -l.dist < reward).sort((a, b) => b.dist - a.dist)[0] || null;
    return { side, entry, stop, target, risk, reward, rr, why, blocker };
  }

  let S = null;                                   // the open stock's strip
  const $ = (id) => document.getElementById(id);
  const savedRr = () => { const v = Number(store.get("planRR")); return v > 0 ? v : 2; };
  const savedMethod = () => (["auto", "atr"].includes(store.get("planMethod")) ? store.get("planMethod") : "auto");

  function html() {
    return `<section class="plan" aria-label="Stop loss and target">
      <div class="plan-row"><strong>Stop loss &amp; target</strong>
        <span class="plan-side" role="group" aria-label="Buy or sell"><button data-side="buy">Buy</button><button data-side="sell">Sell</button></span>
        <label>Entry ₹ <input id="planEntry" type="number" min="0" step="any" inputmode="decimal"></label>
        <button id="planLive" class="plan-live" title="Go back to the current price" hidden>↺ current price</button>
        <label>Risk : reward 1 : <input id="planRR" class="short" type="number" min="0.1" step="0.5" inputmode="decimal"></label>
        <label>Stop from <select id="planMethod"><option value="auto">Auto (chart level + ATR)</option><option value="atr">ATR only</option><option value="manual">My own price</option></select></label>
        <label id="planManualBox" hidden>Stop ₹ <input id="planManual" type="number" min="0" step="any" inputmode="decimal"></label>
        <label><input id="planLines" type="checkbox"> Lines on chart</label></div>
      <div class="plan-out" id="planOut" aria-live="polite"></div><div class="plan-why" id="planWhy"></div></section>`;
  }

  // `onChange(plan | null)` redraws the chart with the lines (null: none).
  function mount(onChange) {
    S = { side: "buy", typed: false, price: null, m: null, onChange, plan: null };
    $("planRR").value = savedRr(); $("planMethod").value = savedMethod(); $("planLines").checked = store.get("planLines") !== "0";
    document.querySelectorAll(".plan-side button").forEach((b) => b.addEventListener("click", () => {
      S.side = b.dataset.side; $("planManual").value = ""; prefillManual(); update();
    }));
    $("planEntry").addEventListener("input", () => { S.typed = true; update(); });
    $("planEntry").addEventListener("change", () => { if ($("planEntry").value === "") live(); });
    $("planLive").addEventListener("click", live);
    $("planRR").addEventListener("input", () => { const v = Number($("planRR").value); if (v > 0) store.set("planRR", String(v)); update(); });
    $("planMethod").addEventListener("change", () => { store.set("planMethod", $("planMethod").value); prefillManual(); update(); });
    $("planManual").addEventListener("input", update);
    $("planLines").addEventListener("change", () => { store.set("planLines", $("planLines").checked ? "1" : "0"); update(); });
    update();
  }
  function live() { S.typed = false; showPrice(); update(); }
  function showPrice() { if (!S.typed && S.price) $("planEntry").value = S.price.toFixed(2); }
  const input = (method) => ({ side: S.side, entry: Number($("planEntry").value), rr: Number($("planRR").value), method, manual: Number($("planManual").value) });
  // "My own price" starts from the automatic stop, to adjust from there.
  function prefillManual() {
    if ($("planMethod").value !== "manual" || $("planManual").value !== "") return;
    const a = compute(S.m, input("auto"));
    if (!a.error) $("planManual").value = a.stop.toFixed(2);
  }

  // Intraday: a trade must be opened by `last_entry` and closed by `exit`, with time to reach the target.
  function timeNote(r) {
    const d = S.m && S.m.intraday;
    if (!d) return "";
    const warn = d.late ? `Too late for a new intraday trade: no entries after ${d.last_entry}, square-off by ${d.exit}.`
      : S.m.atr > 0 && r.reward / S.m.atr > d.reach_atr ? `The target is ${(r.reward / S.m.atr).toFixed(1)} × ATR away: hard to reach before the ${d.exit} square-off.` : "";
    return warn ? ` <span class="plan-warn">⚠ ${esc(warn)}</span>` : ` Intraday: square off by ${esc(d.exit)}.`;
  }

  function update() {
    if (!S || !$("planOut")) return;
    const method = $("planMethod").value;
    document.querySelectorAll(".plan-side button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.side === S.side)));
    $("planManualBox").hidden = method !== "manual";
    $("planLive").hidden = !S.typed;
    const waiting = !S.m && !S.price;
    const r = waiting ? { error: "" } : compute(S.m, input(method));
    if (r.error !== undefined) {
      $("planOut").innerHTML = `<span class="${r.error ? "down" : "muted"}">${esc(r.error || "Waiting for the chart…")}</span>`;
      $("planWhy").textContent = "";
      S.plan = null;
    } else {
      const pct = (v) => `<span class="muted">${(v / r.entry * 100).toFixed(2)}% away</span>`;
      $("planOut").innerHTML = `<span>Stop loss <b class="down" id="planStop">${fmt(r.stop)}</b> ${pct(r.risk)}</span>`
        + `<span>Target <b class="up" id="planTarget">${fmt(r.target)}</b> ${pct(r.reward)}</span>`
        + `<span>Risk ₹${fmt(r.risk)} · Reward ₹${fmt(r.reward)} per share</span>`;
      $("planWhy").innerHTML = `Stop: ${esc(r.why)}.`
        + (r.blocker ? ` <span class="plan-warn">⚠ ${esc(cap(r.blocker.name))} ${fmt(r.blocker.price)} is in the way of the target.</span>` : "") + timeNote(r);
      S.plan = r;
    }
    S.onChange($("planLines").checked ? S.plan : null);
  }
  // New candles (levels, ATR) or a new price. A typed entry stays; otherwise the entry follows the price.
  function setChart(data) {
    if (!S) return;
    S.m = data.plan || null;
    const c = data.candles || [];
    if (!S.price && c.length) S.price = c[c.length - 1][4];
    showPrice(); prefillManual(); update();
  }
  function setPrice(p) {
    if (!S || !(p > 0) || p === S.price) return;
    S.price = p;
    if (!S.typed) { showPrice(); update(); }
  }

  window.TradePlan = { compute, html, mount, setChart, setPrice };
})();
