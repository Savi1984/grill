"use strict";
// Scroll bar at the right edge of each terminal tab (attachTerminal in terminal.js calls addScrollbar).
// - Ordinary output: xterm.js keeps the history, so this is a normal scroll bar.
// - Full-screen programs (Claude's fullscreen mode, vim, less): the program keeps the history and doesn't say where
//   it is, so no position is shown. The handle is a spring: hold it above or below the middle to scroll, further
//   away is faster. Clicking the track sends PgUp/PgDn; the end buttons send Ctrl+Home/Ctrl+End.

function addScrollbar(t) {
  const { xt } = t;
  const bar = t.pane.querySelector(".term-scroll");
  bar.innerHTML = `<button type="button" data-to="top" tabindex="-1" title="Go to the start" aria-label="Go to the start">▲</button>
    <div class="term-track"><div class="term-thumb"></div></div>
    <button type="button" data-to="end" tabindex="-1" title="Go to the latest" aria-label="Go to the latest">▼</button>`;
  const track = bar.querySelector(".term-track"), thumb = bar.querySelector(".term-thumb");
  const inApp = () => xt.buffer.active.type === "alternate";
  const send = (keys) => { if (!t.ended) xt.input(keys, false); };
  let drag = null, timer = null, queued = false;

  function draw() {
    queued = false;
    const app = inApp(), base = xt.buffer.active.baseY, h = track.clientHeight;
    bar.classList.toggle("app", app);
    bar.classList.toggle("off", app ? t.ended : base === 0);
    if (!h) return;
    const size = app ? 44 : Math.max(28, h * xt.rows / (base + xt.rows));
    const room = Math.max(0, h - size);
    let top = app ? room / 2 : base ? room * xt.buffer.active.viewportY / base : 0;
    if (app && drag) top = Math.min(room, Math.max(0, top + drag.dy));
    thumb.style.height = size + "px";
    thumb.style.top = top + "px";
    thumb.title = app ? "Hold and pull up or down to scroll; further is faster" : "";
  }
  const redraw = () => { if (!queued) { queued = true; requestAnimationFrame(draw); } };
  t.redrawScroll = redraw;

  // Scroll a full-screen program as the mouse wheel does. Without mouse support xterm.js would turn the wheel into
  // arrow keys (prompt history in Claude), so send PgUp/PgDn then.
  function wheel(dir, n) {
    if (t.ended || t.sending || t.inbox) return; // the program is behind: don't pile up scrolling
    if (xt.modes.mouseTrackingMode === "none") return send(dir < 0 ? "\x1b[5~" : "\x1b[6~");
    const box = xt.element.getBoundingClientRect();
    for (let i = 0; i < n; i++) {
      xt.element.dispatchEvent(new WheelEvent("wheel", { deltaY: dir, deltaMode: 1, bubbles: true, cancelable: true,
        clientX: box.left + box.width / 2, clientY: box.top + box.height / 3 }));
    }
  }
  function page(dir) {
    if (inApp()) send(dir < 0 ? "\x1b[5~" : "\x1b[6~"); else xt.scrollPages(dir);
  }
  function stop() { clearInterval(timer); clearTimeout(timer); timer = drag = null; bar.classList.remove("drag"); redraw(); }

  bar.addEventListener("mousedown", (e) => e.preventDefault()); // typing stays in the terminal
  bar.addEventListener("click", (e) => {
    const to = e.target.dataset.to;
    if (!to) return;
    if (inApp()) send(to === "top" ? "\x1b[1;5H" : "\x1b[1;5F");
    else if (to === "top") xt.scrollToTop(); else xt.scrollToBottom();
    xt.focus();
  });
  bar.addEventListener("wheel", (e) => {
    e.preventDefault();
    const dir = Math.sign(e.deltaY);
    if (!dir) return;
    if (inApp()) wheel(dir, 1); else xt.scrollLines(dir * 3);
  }, { passive: false });

  track.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    track.setPointerCapture(e.pointerId);
    if (e.target !== thumb) { // beside the handle: a page at a time, repeated while held
      const dir = e.clientY < thumb.getBoundingClientRect().top ? -1 : 1;
      const past = () => { const r = thumb.getBoundingClientRect(); return dir < 0 ? e.clientY >= r.top : e.clientY <= r.bottom; };
      page(dir);
      timer = setTimeout(() => {
        timer = setInterval(() => { if (!inApp() && past()) stop(); else if (!t.sending) page(dir); }, 120);
      }, 400);
      return;
    }
    drag = { y: e.clientY, line: xt.buffer.active.viewportY, dy: 0 };
    bar.classList.add("drag");
    if (!inApp()) return;
    let tick = 0;
    timer = setInterval(() => {
      const far = Math.abs(drag.dy);
      if (far < 4 || (far < 25 && tick++ % 3)) return;
      wheel(Math.sign(drag.dy), Math.min(8, 1 + Math.floor(far / 30)));
    }, 60);
  });
  track.addEventListener("pointermove", (e) => {
    if (!drag) return;
    drag.dy = e.clientY - drag.y;
    if (!inApp()) {
      const room = track.clientHeight - thumb.offsetHeight;
      if (room > 0) xt.scrollToLine(Math.round(Math.min(1, Math.max(0,
        (drag.line / (xt.buffer.active.baseY || 1)) + drag.dy / room)) * xt.buffer.active.baseY));
    }
    redraw();
  });
  for (const ev of ["pointerup", "pointercancel", "lostpointercapture"]) track.addEventListener(ev, () => { if (timer || drag) stop(); });

  xt.onRender(redraw);          // new output, scrolling, switching between the two modes
  xt.onResize(redraw);
  new ResizeObserver(redraw).observe(track);
}
