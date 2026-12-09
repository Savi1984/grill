// sidebar_resize: drag the left menu's right edge to make it wider or narrower.
// The width is remembered. Double-click the edge to go back to the default width.
// With the keyboard: focus the edge (Tab) and use the left / right arrow keys.
(function () {
  const side = document.querySelector(".shell > .side");
  if (!side) return;
  const KEY = "sidebar.width";
  const MIN = 180, MAX = 480, DEFAULT = 236;
  const root = document.documentElement;

  const style = document.createElement("style");
  style.textContent = `
.shell > .side { position: relative; }
.side-resizer { position: absolute; top: 0; right: -4px; width: 8px; height: 100%; cursor: col-resize; z-index: 5;
  touch-action: none; outline: none; }
.side-resizer::after { content: ""; position: absolute; top: 0; bottom: 0; left: 3px; width: 2px; background: transparent;
  transition: background .12s; }
.side-resizer:hover::after, .side-resizer.dragging::after, .side-resizer:focus-visible::after { background: var(--accent); }
body.side-resizing, body.side-resizing * { cursor: col-resize !important; user-select: none !important; }
@media (prefers-reduced-motion: reduce) { .side-resizer::after { transition: none; } }
`;
  document.head.appendChild(style);

  const clamp = (w) => Math.max(MIN, Math.min(MAX, Math.round(w)));
  let resizeTimer;
  function apply(w, save) {
    w = clamp(w);
    root.style.setProperty("--side-w", w + "px");
    handle.setAttribute("aria-valuenow", String(w));
    if (save) localStorage.setItem(KEY, String(w));
    // let open terminals (and charts) refit to the new space
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => window.dispatchEvent(new Event("resize")), 60);
  }

  const handle = document.createElement("div");
  handle.className = "side-resizer";
  handle.tabIndex = 0;
  handle.setAttribute("role", "separator");
  handle.setAttribute("aria-orientation", "vertical");
  handle.setAttribute("aria-label", "Resize menu");
  handle.setAttribute("aria-valuemin", String(MIN));
  handle.setAttribute("aria-valuemax", String(MAX));
  handle.title = "Drag to resize · double-click to reset";
  side.appendChild(handle);

  const saved = parseInt(localStorage.getItem(KEY), 10);
  apply(Number.isFinite(saved) ? saved : DEFAULT, false);

  handle.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    try { handle.setPointerCapture(e.pointerId); } catch (_) { /* synthetic events */ }
    handle.classList.add("dragging");
    document.body.classList.add("side-resizing");
    const left = side.getBoundingClientRect().left;
    const move = (ev) => apply(ev.clientX - left, false);
    const up = (ev) => {
      handle.removeEventListener("pointermove", move);
      handle.removeEventListener("pointerup", up);
      handle.removeEventListener("pointercancel", up);
      handle.classList.remove("dragging");
      document.body.classList.remove("side-resizing");
      apply(ev.clientX - left, true);
    };
    handle.addEventListener("pointermove", move);
    handle.addEventListener("pointerup", up);
    handle.addEventListener("pointercancel", up);
  });

  handle.addEventListener("dblclick", () => { localStorage.removeItem(KEY); apply(DEFAULT, false); });

  handle.addEventListener("keydown", (e) => {
    const cur = side.getBoundingClientRect().width;
    const step = e.shiftKey ? 40 : 10;
    if (e.key === "ArrowLeft") { e.preventDefault(); apply(cur - step, true); }
    else if (e.key === "ArrowRight") { e.preventDefault(); apply(cur + step, true); }
    else if (e.key === "Home") { e.preventDefault(); apply(MIN, true); }
    else if (e.key === "End") { e.preventDefault(); apply(MAX, true); }
  });
})();
