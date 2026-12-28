// Floating windows (News, Announcements, My watchlist and its news window): dragged by the title bar, the place remembered
// per window, a double-click on the bar puts it back. Where it opens depends on where you left it: in the top half of
// the screen it opens downwards (the title bar stays put), in the bottom half upwards, and its height is limited to
// the room there, so the title bar never leaves the screen and the window can always be closed again.
//   const fw = FloatWin(win, head, body, { key: "anwPos", side: "right", ignore: "#anwSound" });
//   fw.place() after opening / closing;  fw.justDragged() in the title button's click handler;  fw.raise() to bring
//   it in front of the other floating windows (a click anywhere in it does that too)
window.FloatWin = function FloatWin(win, head, body, opts) {
  const side = opts.side === "left" ? "left" : "right", other = side === "left" ? "right" : "left";
  const GAP = 8;
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
  };
  let pos = null;
  try {
    const p = JSON.parse(store.get(opts.key) || "null");
    if (p && typeof p === "object") {
      const x = p.x ?? p[side];                                   // older versions saved {right|left, bottom}
      if (Number.isFinite(x) && (Number.isFinite(p.top) || Number.isFinite(p.bottom))) {
        pos = Number.isFinite(p.top) ? { x, top: p.top } : { x, bottom: p.bottom };
      }
    }
  } catch { pos = null; }
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  const dockH = () => parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--dock-h")) || 42;

  function place() {
    const vw = window.innerWidth, vh = window.innerHeight, w = Math.min(win.offsetWidth || 400, vw);
    const hh = head.offsetHeight || 38, floor = vh - dockH() - GAP;     // keep clear of the alert bar
    const p = pos || opts.initial || null;
    win.style[other] = "";
    if (p) { p.x = clamp(p.x, 0, Math.max(0, vw - w)); win.style[side] = `${p.x}px`; } else win.style[side] = "";
    let room;
    if (p && Number.isFinite(p.top)) {                           // anchored by the title bar: opens downwards
      p.top = clamp(p.top, 0, Math.max(0, floor - hh));
      win.style.top = `${p.top}px`; win.style.bottom = "auto";
      room = floor - p.top - hh;
    } else {                                                      // anchored at the bottom: opens upwards
      win.style.top = "";
      if (p) { p.bottom = clamp(p.bottom, 0, Math.max(0, vh - hh - GAP)); win.style.bottom = `${p.bottom}px`; } else win.style.bottom = "";
      const b = p ? p.bottom : parseFloat(getComputedStyle(win).bottom) || 54;
      room = vh - b - hh - GAP;
    }
    body.style.maxHeight = `${Math.max(0, Math.min(vh * (opts.maxShare || 0.75), room))}px`;
  }

  let drag = null, dragged = false;
  head.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 || (opts.ignore && e.target.closest(opts.ignore))) return;
    drag = { x: e.clientX, y: e.clientY, r: win.getBoundingClientRect(), moved: false, id: e.pointerId };
  });
  window.addEventListener("pointermove", (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (!drag.moved && Math.abs(dx) + Math.abs(dy) < 5) return;
    if (!drag.moved) { drag.moved = true; win.classList.add("dragging"); try { head.setPointerCapture(drag.id); } catch { /* ok */ } }
    const vw = window.innerWidth, vh = window.innerHeight, hh = head.offsetHeight || 38;
    const x = side === "right" ? vw - (drag.r.right + dx) : drag.r.left + dx;
    const top = drag.r.top + dy;                                  // the title bar is the window's top edge
    pos = top + hh / 2 < vh / 2 ? { x, top } : { x, bottom: vh - (top + win.offsetHeight) };
    place();
  });
  const endDrag = () => {
    if (!drag) return;
    if (drag.moved) {
      store.set(opts.key, JSON.stringify(pos));
      win.classList.remove("dragging");
      dragged = true; setTimeout(() => { dragged = false; }, 0);    // the click that ends a drag doesn't toggle
    }
    drag = null;
  };
  window.addEventListener("pointerup", endDrag);
  window.addEventListener("pointercancel", endDrag);
  head.addEventListener("dblclick", (e) => { if (!e.target.closest("button")) { pos = null; store.set(opts.key, "null"); place(); } });
  window.addEventListener("resize", place);
  // The window you last touched (or that opened itself for news) goes in front, so two windows left in the same
  // place never hide each other's title bar for good
  const raise = () => {
    document.querySelectorAll(".fw-front").forEach((el) => { if (el !== win) el.classList.remove("fw-front"); });
    win.classList.add("fw-front");
  };
  win.addEventListener("pointerdown", raise, true);
  return { place, raise, justDragged: () => dragged };
};

// The header icon a window opens from and goes back to: a badge with the unread count, and a flash when something new
// arrives.   const icon = HeaderIcon("annIcon", "Announcements", "N");  icon.count(3);  icon.open(true);  icon.flash()
window.HeaderIcon = function HeaderIcon(id, name, key) {
  const el = document.getElementById(id), badge = el.querySelector(".ni-badge");
  return {
    el,
    count(n, extra = "") {
      badge.textContent = n > 99 ? "99+" : String(n);
      el.classList.toggle("has", n > 0);
      el.title = `${name}: ${n} unread${extra ? ` · ${extra}` : ""}. Click or press ${key} to open or close`;
      el.setAttribute("aria-label", el.title);
    },
    open(on) { el.setAttribute("aria-expanded", String(on)); },
    flash() { el.classList.remove("flash"); void el.offsetWidth; el.classList.add("flash"); },
  };
};
