// attention: mark Claude sessions that finished or need your input, and tell you when you're away.
//   orange (pulsing) = needs your input   green = finished, not seen yet   (blue blinking = working, as before)
// Marks show on the session's tab, its dashboard card / Running row, and a summary at the top of the sidebar.
// When the app isn't in front: a Windows notification + a flashing taskbar button; the tray icon shows the count (server.py).
(function () {
  const css = `
.tab.att-input .dot, .dot.att-input { background: var(--serious) !important; animation: att-pulse 1s infinite !important; }
.tab.att-done .dot, .dot.att-done { background: var(--good) !important; animation: none !important; }
.tab.att-input .label, .tab.att-done .label { font-weight: 600; }
@keyframes att-pulse { 50% { opacity: 0.3; transform: scale(1.35); } }
.lcard { position: relative; }
.lcard.att-input { border-color: var(--serious) !important; box-shadow: 0 0 0 2px color-mix(in srgb, var(--serious) 35%, transparent) !important; }
.lcard.att-done { border-color: var(--good) !important; box-shadow: 0 0 0 2px color-mix(in srgb, var(--good) 30%, transparent) !important; }
.lcard.att-input::after, .lcard.att-done::after { position: absolute; top: -9px; right: 12px; font-size: 11px; font-weight: 600;
  padding: 1px 8px; border-radius: 999px; color: #fff; }
.lcard.att-input::after { content: "Needs your input"; background: var(--serious); }
.lcard.att-done::after { content: "Finished"; background: var(--good); }
tr.row.att-input > td:first-child { box-shadow: inset 4px 0 0 var(--serious); }
tr.row.att-done > td:first-child { box-shadow: inset 4px 0 0 var(--good); }
#att-summary { display: grid; gap: 4px; margin: 0 4px 6px; }
#att-summary[hidden] { display: none; }
#att-summary button { font: inherit; font-size: 12.5px; display: flex; align-items: center; gap: 8px; width: 100%; text-align: left;
  padding: 6px 9px; border-radius: 8px; cursor: pointer; color: var(--text-primary); border: 1px solid var(--border); background: var(--surface-1); }
#att-summary button .dot { width: 9px; height: 9px; }
#att-summary button span.n { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; flex: 1; min-width: 0; }
#att-summary .att-clear { justify-content: center; color: var(--text-secondary); font-size: 11.5px; border-style: dashed; }
@media (prefers-reduced-motion: reduce) { .tab.att-input .dot, .dot.att-input { animation: none !important; } }
`;
  const style = document.createElement("style");
  style.textContent = css;
  document.head.appendChild(style);

  const marks = new Map();   // session key -> {kind: "input"|"done", name, terminalId, pid}
  const prev = new Map();    // session key -> last status
  let primed = false;
  let lastSummary = "";

  const keyOf = (a) => a.sessionId || "pid:" + a.pid;
  const nameOf = (a) => a.title || (a.cwd ? String(a.cwd).split(/[\\/]/).filter(Boolean).pop() : "") || a.name || "Claude session";
  const appInFront = () => document.hasFocus() && document.visibilityState === "visible";
  const viewing = (a) => appInFront() && a.terminalId && typeof currentView !== "undefined" && currentView === "term:" + a.terminalId;

  function flag(a, kind, quiet) {
    if (viewing(a)) return;
    const k = keyOf(a);
    const was = marks.get(k);
    marks.set(k, { kind, name: nameOf(a), terminalId: a.terminalId || null, pid: a.pid });
    if (quiet || (was && was.kind === kind)) return;
    const label = kind === "input" ? "Needs your input" : "Finished";
    const away = !appInFront();
    if (!away && typeof toast === "function") toast(`${label}: ${nameOf(a)}`);
    // the server shows the Windows notification / taskbar flash only when away; phone alerts follow their own setting
    const acc = ((typeof state !== "undefined" && state && state.accounts) || []).find((x) => x.id === a.accountId);
    post("/api/attention/notify", {
      kind, name: nameOf(a), away, account: acc ? acc.label : "", sessionId: a.sessionId || "", accountId: a.accountId || "",
      detail: [acc && acc.label, a.terminalId ? "in the app" : a.entrypointLabel].filter(Boolean).join(" · "),
    }).catch(() => {});
  }

  function tick() {
    if (typeof state === "undefined" || !state || !Array.isArray(state.agents)) return;
    const present = new Set();
    for (const a of state.agents) {
      if (a.kind !== "claude-code") continue;   // only Claude reports working / waiting / idle
      const k = keyOf(a);
      present.add(k);
      const p = prev.get(k), s = a.status;
      prev.set(k, s);
      if (s === "busy") { marks.delete(k); continue; }
      if (s === "waiting" && (p !== "waiting" || !primed)) flag(a, "input", !primed);
      else if (s === "idle" && p === "busy") flag(a, "done", false);
      else if (s !== "waiting" && marks.get(k)?.kind === "input") marks.delete(k);   // answered elsewhere
      const m = marks.get(k);
      if (m) { m.terminalId = a.terminalId || m.terminalId; m.name = nameOf(a); if (viewing(a)) marks.delete(k); }
    }
    for (const k of [...prev.keys()]) if (!present.has(k)) { prev.delete(k); marks.delete(k); }
    primed = true;
    paint();
  }

  function byPid() {
    const out = {};
    for (const a of (state && state.agents) || []) { const m = marks.get(keyOf(a)); if (m) out[a.pid] = m.kind; }
    return out;
  }

  function paint() {
    const kinds = byPid();
    // tabs
    if (typeof terms !== "undefined") {
      const byTerm = {};
      for (const m of marks.values()) if (m.terminalId) byTerm[m.terminalId] = m.kind;
      for (const [id, t] of terms) {
        t.tab.classList.toggle("att-input", byTerm[id] === "input");
        t.tab.classList.toggle("att-done", byTerm[id] === "done");
      }
    }
    // dashboard cards and Running rows
    for (const el of document.querySelectorAll(".lcard[data-pid], tr.row[data-pid]")) {
      const k = kinds[el.dataset.pid];
      el.classList.toggle("att-input", k === "input");
      el.classList.toggle("att-done", k === "done");
    }
    // sidebar summary
    let box = document.getElementById("att-summary");
    if (!box) {
      box = document.createElement("div");
      box.id = "att-summary";
      const brand = document.querySelector(".side .side-brand");
      if (brand) brand.after(box); else return;
    }
    const items = [...marks.entries()].sort((x, y) => (x[1].kind === "input" ? 0 : 1) - (y[1].kind === "input" ? 0 : 1));
    box.hidden = !items.length;
    const html = items.slice(0, 6).map(([k, m]) =>
      `<button data-att="${encodeURIComponent(k)}" title="${m.kind === "input" ? "Needs your input" : "Finished"}: ${esc(m.name)}">
        <span class="dot att-${m.kind}"></span><span class="n">${esc(m.name)}</span></button>`).join("")
      + (items.length ? `<button class="att-clear" data-att-clear>Mark all as seen</button>` : "");
    if (box.dataset.html !== html) { box.innerHTML = html; box.dataset.html = html; }
    const nIn = items.filter((x) => x[1].kind === "input").length, nDone = items.length - nIn;
    const list = items.slice(0, 10).map(([, m]) => ({ kind: m.kind, name: m.name, terminalId: m.terminalId }));
    const sum = JSON.stringify([nIn, nDone, list]);   // the tray menu lists these sessions too
    if (sum !== lastSummary) { lastSummary = sum; post("/api/attention/summary", { input: nIn, done: nDone, items: list }).catch(() => {}); }
  }

  function open(k) {
    const m = marks.get(k);
    if (!m) return;
    if (m.kind === "done") marks.delete(k);
    if (m.terminalId && typeof openTerminalTab === "function") openTerminalTab(m.terminalId);
    else { showView("running"); }
    paint();
  }

  document.addEventListener("click", (e) => {
    const b = e.target.closest("#att-summary [data-att]");
    if (b) return open(decodeURIComponent(b.dataset.att));
    if (e.target.closest("#att-summary [data-att-clear]")) {
      for (const [k, m] of [...marks]) if (m.kind === "done") marks.delete(k);
      return paint();
    }
    const card = e.target.closest(".lcard[data-pid], tr.row[data-pid]");   // looking at it = seen
    if (card) {
      const a = ((state && state.agents) || []).find((x) => String(x.pid) === card.dataset.pid);
      if (a && marks.get(keyOf(a))?.kind === "done") { marks.delete(keyOf(a)); paint(); }
    }
  }, true);

  window.addEventListener("focus", () => setTimeout(tick, 50));
  setInterval(tick, 1000);
})();
