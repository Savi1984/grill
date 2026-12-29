"use strict";
// In-app terminals: xterm.js panes connected to pty processes on the server (terminals.py).
// Output of all tabs arrives over one Server-Sent Events stream; keystrokes are POSTed in order (one request in flight).

const terms = new Map(); // id -> { info, xt, fit, pane, tab, opened, ended, inbox, sending, watched, loaded }
let currentView = "dashboard";
const native = () => (window.pywebview && window.pywebview.api) || null;

const TERM_THEME = {
  background: "#0c0c0c", foreground: "#e6e6e6", cursor: "#e6e6e6", selectionBackground: "#264f78",
  black: "#0c0c0c", red: "#e05561", green: "#3fb950", yellow: "#d4a72c", blue: "#4c9aff", magenta: "#c678dd",
  cyan: "#2bc2c2", white: "#d0d0d0", brightBlack: "#6e7681", brightRed: "#ff6b74", brightGreen: "#56d364",
  brightYellow: "#e3b341", brightBlue: "#79b8ff", brightMagenta: "#d2a8ff", brightCyan: "#56d4dd", brightWhite: "#ffffff",
};

// ---------------- views
const VIEW_TITLES = { dashboard: "Dashboard", running: "Running agents", sessions: "Sessions", accounts: "Accounts",
  rag: "Local RAG", usage: "Usage", settings: "Settings" };

function showView(view) {
  if (!view.startsWith("term:") && !VIEW_TITLES[view]) view = "dashboard";
  currentView = view;
  const isTerm = view.startsWith("term:");
  document.querySelectorAll(".content > .view").forEach((v) => (v.hidden = v.id !== "view-" + (isTerm ? "terms" : view)));
  document.querySelectorAll(".nav-item[data-view]").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
  $("viewTitle").textContent = isTerm ? "Session" : VIEW_TITLES[view];
  for (const [id, t] of terms) {
    const on = view === "term:" + id;
    t.pane.hidden = !on;
    t.tab.classList.toggle("active", on);
    if (on) {
      $("viewTitle").textContent = t.info.title;
      if (!t.opened) { t.xt.open(t.pane.querySelector(".term-host")); t.opened = true; }
      requestAnimationFrame(() => { fitTerm(t); t.xt.focus(); });
    }
  }
  if (view === "settings" && typeof loadSettings === "function") loadSettings();
  if (view === "rag" && typeof loadRag === "function") loadRag();
  if (view === "usage" || view === "dashboard") { lastHistoryAt = null; if (state) render(); } // charts need a visible size
}
document.querySelectorAll(".nav-item[data-view]").forEach((b) => (b.onclick = () => showView(b.dataset.view)));
document.querySelectorAll("[data-goto]").forEach((a) => (a.onclick = (e) => { e.preventDefault(); showView(a.dataset.goto); }));

function fitTerm(t) {
  if (!t.opened || t.pane.hidden) return;
  try { t.fit.fit(); } catch (e) { /* not measurable yet */ }
}
window.addEventListener("resize", () => {
  const t = terms.get(currentView.slice(5));
  if (t) fitTerm(t);
});

// ---------------- sync with server
async function syncTerminals() {
  let list;
  try {
    const r = await fetch("/api/terms", { cache: "no-store" });
    list = (await r.json()).terminals;
  } catch (e) { return; }
  const ids = new Set(list.map((t) => t.id));
  for (const info of list) {
    if (!terms.has(info.id)) attachTerminal(info);
    else { terms.get(info.id).info = info; watchTerminal(terms.get(info.id)); } // no-op unless its watch failed
  }
  for (const id of [...terms.keys()]) if (!ids.has(id)) removeTerminal(id);
  $("openLabel").hidden = terms.size === 0;
  updateTermTabs();
}
setInterval(syncTerminals, 5000);
syncTerminals();

// ---------------- output stream (one for all tabs: the browser allows only 6 connections to the server, and a
// stream per tab used them all up at 6 sessions, which froze typing and every button)
let streamId = null; // null while (re)connecting
function connectStream() {
  const es = new EventSource("/api/terms/stream");
  const on = (event, fn) => es.addEventListener(event, (e) => {
    const m = JSON.parse(e.data), t = terms.get(m.id);
    if (t) fn(t, m.data);
  });
  es.addEventListener("hello", (e) => {
    streamId = JSON.parse(e.data).stream;
    for (const t of terms.values()) watchTerminal(t);
  });
  on("replay", (t, data) => { t.loaded = true; t.xt.reset(); t.xt.write(data); });
  on("data", (t, data) => t.xt.write(data));
  on("exit", (t, code) => markEnded(t, code));
  es.onerror = () => {
    streamId = null; // the browser reconnects by itself, then "hello" asks for every tab again
    if (es.readyState === EventSource.CLOSED) setTimeout(connectStream, 2000);
  };
}
connectStream();

async function watchTerminal(t) {
  const sid = streamId;
  if (!sid || t.watched === sid || (t.ended && t.loaded)) return;
  t.watched = sid;
  try { await post(`/api/term/${t.info.id}/watch`, { stream: sid }); }
  catch (e) { if (t.watched === sid) t.watched = null; } // syncTerminals tries again
}

function attachTerminal(info) {
  const xt = new Terminal({
    fontFamily: '"SF Mono", Menlo, Monaco, "Cascadia Mono", monospace', fontSize: 13, lineHeight: 1.1,
    cursorBlink: true, scrollback: 10000, allowProposedApi: true, theme: TERM_THEME, macOptionIsMeta: true,
    cols: 120, rows: 32, // same as the server's initial PTY size, so replayed output lines up before fit()
  });
  const fit = new FitAddon.FitAddon();
  xt.loadAddon(fit);
  xt.loadAddon(new Unicode11Addon.Unicode11Addon());
  xt.unicode.activeVersion = "11";
  xt.loadAddon(new WebLinksAddon.WebLinksAddon((e, uri) => {
    const api = native();
    if (api && api.open_url) api.open_url(uri); else window.open(uri, "_blank");
  }));

  const pane = document.createElement("section");
  pane.className = "term-pane";
  pane.hidden = true;
  pane.innerHTML = `
    <div class="term-bar">
      <div class="term-title"><b></b> <span class="small term-meta"></span></div>
      <div class="term-actions">
        <button class="btn sm" data-act="folder" title="Open the folder in Explorer">Open folder</button>
        <button class="btn sm danger" data-act="stop">Stop</button>
        <button class="btn sm" data-act="close" title="Close this tab">Close tab</button>
      </div>
    </div>
    <div class="term-body"><div class="term-host"></div><div class="term-scroll"></div></div>
    <div class="term-ended" hidden></div>`;
  $("view-terms").appendChild(pane);

  const tab = document.createElement("button");
  tab.className = "tab term";
  tab.innerHTML = `<span class="dot"></span><span class="label"></span><span class="x" title="Close tab" aria-label="Close tab">×</span>`;
  tab.onclick = (e) => (e.target.classList.contains("x") ? closeTerminal(info.id) : showView("term:" + info.id));
  $("termTabs").appendChild(tab);

  const t = { info, xt, fit, pane, tab, opened: false, ended: !info.alive, inbox: "", sending: false,
    watched: null, loaded: false };
  terms.set(info.id, t);

  // keystrokes -> server, strictly in order
  xt.onData((d) => { t.inbox += d; pumpInput(t); });
  let rz;
  xt.onResize(({ rows, cols }) => {
    clearTimeout(rz);
    rz = setTimeout(() => post(`/api/term/${info.id}/resize`, { rows, cols }).catch(() => {}), 80);
  });
  // Clipboard, Windows style (as in Windows Terminal): Ctrl+C copies when text is selected (otherwise it goes
  // to the program as an interrupt), Ctrl+V pastes, right-click copies the selection or pastes.
  const copySel = () => {
    const text = xt.getSelection();
    if (!text) return false;
    // 1) right away, while this is still part of the key press / click (the browser allows copying then)
    const ta = document.createElement("textarea");
    ta.value = text; ta.setAttribute("readonly", ""); ta.style.position = "fixed"; ta.style.opacity = "0";
    document.body.appendChild(ta); ta.select();
    let ok = false;
    try { ok = document.execCommand("copy"); } catch (_) { ok = false; }
    ta.remove(); xt.focus();
    // 2) and through the app to the Windows clipboard (works even when the browser refuses)
    post("/api/clipboard/copy", { text }).then((r) => { if (r && r.ok) ok = true; }).catch(() => {})
      .finally(() => { if (!ok && navigator.clipboard) navigator.clipboard.writeText(text).catch(() => {}); });
    xt.clearSelection();
    if (typeof toast === "function") toast("Copied");
    return true;
  };
  const pasteClip = () => {  // right-click: the Windows clipboard through the app, else the browser's
    const viaBrowser = () => (navigator.clipboard && navigator.clipboard.readText
      ? navigator.clipboard.readText().then((txt) => { if (txt) xt.paste(txt); })
      : Promise.reject()).catch(() => { if (typeof toast === "function") toast("Press Ctrl+V to paste"); });
    post("/api/clipboard/paste", {}).then((r) => { if (r && typeof r.text === "string") { if (r.text) xt.paste(r.text); } else viaBrowser(); })
      .catch(viaBrowser);
  };
  pane.addEventListener("contextmenu", (e) => {
    if (!e.target.closest || !e.target.closest(".xterm")) return;
    e.preventDefault();
    if (!copySel()) pasteClip();
  });
  xt.attachCustomKeyEventHandler((ev) => {
    if (ev.type !== "keydown") return true;
    const k = ev.key.toLowerCase();
    if ((ev.metaKey || ev.ctrlKey) && !ev.altKey && k === "c" && (ev.shiftKey || ev.metaKey || xt.hasSelection())) {
      copySel();                                          // with nothing selected, plain Ctrl+C reaches the program
      return false;
    }
    if ((ev.metaKey || ev.ctrlKey) && !ev.altKey && k === "v") return false;   // the browser pastes (xterm picks up the paste event)
    if (ev.metaKey && k === "a") { xt.selectAll(); return false; }
    if (ev.metaKey && k === "k") { xt.clear(); return false; }
    if (ev.shiftKey && ev.key === "Enter") {              // newline in Claude's prompt (same as VS Code /terminal-setup)
      t.inbox += "\x1b\r"; pumpInput(t); return false;
    }
    return true;
  });

  pane.querySelector('[data-act="folder"]').onclick = () => {
    const api = native();
    if (api) api.open_path(t.info.cwd); else toast(t.info.cwd);
  };
  pane.querySelector('[data-act="stop"]').onclick = () => stopTerminal(info.id);
  pane.querySelector('[data-act="close"]').onclick = () => closeTerminal(info.id);

  addScrollbar(t); // scrollbar.js
  watchTerminal(t);
  $("openLabel").hidden = false;
  updateTermTabs();
  return t;
}

async function pumpInput(t) {
  if (t.sending || !t.inbox || t.ended) return;
  t.sending = true;
  try {
    while (t.inbox) {
      const chunk = t.inbox;
      t.inbox = "";
      await post(`/api/term/${t.info.id}/input`, { data: chunk });
    }
  } catch (e) { /* terminal gone */ }
  t.sending = false;
}

function markEnded(t, code) {
  t.ended = true;
  t.info.alive = false;
  t.redrawScroll();
  const box = t.pane.querySelector(".term-ended");
  const canResume = t.info.kind === "claude" && t.info.sessionId;
  box.innerHTML = `<span>Session ended${code != null ? ` (exit code ${esc(code)})` : ""}.</span>
    ${canResume ? `<button class="btn sm primary" data-act="again">Resume again</button>` : ""}
    <button class="btn sm" data-act="close2">Close tab</button>`;
  box.hidden = false;
  const again = box.querySelector('[data-act="again"]');
  if (again) again.onclick = async () => { await closeTerminal(t.info.id, true); resumeSession(t.info.sessionId); };
  box.querySelector('[data-act="close2"]').onclick = () => closeTerminal(t.info.id, true);
  t.pane.querySelector('[data-act="stop"]').disabled = true;
  updateTermTabs();
}

function removeTerminal(id) {
  const t = terms.get(id);
  if (!t) return;
  t.xt.dispose();
  t.pane.remove();
  t.tab.remove();
  terms.delete(id);
  $("openLabel").hidden = terms.size === 0;
  if (currentView === "term:" + id) showView("dashboard");
}

async function closeTerminal(id, noConfirm) {
  const t = terms.get(id);
  if (!t) return;
  if (!noConfirm && !t.ended && !confirm(`Close "${t.info.title}"?\n\nThe session is still running and will be stopped. You can resume it later from Past sessions.`)) return;
  try { await post(`/api/term/${id}/close`, {}); } catch (e) {}
  removeTerminal(id);
  updateTermTabs();
  setTimeout(() => { poll(); loadSessions(true); }, 1500);
}

async function stopTerminal(id) {
  const t = terms.get(id);
  if (!t || t.ended) return;
  if (!confirm(`Stop "${t.info.title}"?\n\nThis ends Claude in this tab. You can resume the session later.`)) return;
  try { await post("/api/stop", { pid: t.info.pid }); } catch (e) { toast("Couldn't stop: " + e.message, true); }
  setTimeout(() => { poll(); loadSessions(true); }, 1500);
}

function updateTermTabs() {
  const byTerm = {};
  for (const a of (state && state.agents) || []) if (a.terminalId) byTerm[a.terminalId] = a;
  for (const [id, t] of terms) {
    const a = byTerm[id];
    if (a) {  // the live account / folder (the tab's own values are from when it opened; a /login changes them)
      const acc = a.accountId && accountById(a.accountId);
      if (acc && acc.identity && !/unknown|not signed/.test(acc.identity)) t.info.identity = acc.identity;
      if (a.cwd) t.info.cwd = a.cwd;
    }
    const status = t.ended ? "ended" : a ? a.status : "idle";
    t.tab.querySelector(".label").textContent = t.info.title;
    t.tab.title = `${t.info.title}\n${t.info.cwd || ""}${t.info.identity ? "\n" + t.info.identity : ""}`;
    t.tab.querySelector(".dot").className = "dot " + (status === "busy" ? "busy" : status === "waiting" ? "waiting" : t.ended ? "ended" : "");
    t.tab.classList.toggle("ended", t.ended);
    t.pane.querySelector(".term-title b").textContent = t.info.title;
    const statusText = t.ended ? "ended" : { busy: "working", waiting: "needs input", idle: "idle" }[status] || status;
    t.pane.querySelector(".term-meta").textContent =
      [t.info.cwd, t.info.identity, a && a.model ? shortModel(a.model) : null, statusText].filter(Boolean).join("  ·  ");
  }
}

// Open a terminal tab by id (after Resume / New session), waiting for it to appear.
async function openTerminalTab(id) {
  for (let i = 0; i < 20 && !terms.has(id); i++) {
    await syncTerminals();
    if (!terms.has(id)) await new Promise((r) => setTimeout(r, 150));
  }
  if (terms.has(id)) showView("term:" + id);
}

// Deep link: #view=settings | #view=term:t3 (handy for testing / future tray menu)
const deepView = new URLSearchParams(location.search).get("view") ||
  (location.hash.startsWith("#view=") ? decodeURIComponent(location.hash.slice(6)) : null);
if (deepView) {
  setTimeout(() => (deepView.startsWith("term:") ? openTerminalTab(deepView.slice(5)) : showView(deepView)), 300);
}

// ---------------- New session dialog
const dlg = $("newDlg");
$("newSessionBtn").onclick = async () => {
  let s;
  try { s = await (await fetch("/api/settings", { cache: "no-store" })).json(); } catch (e) { return toast("Couldn't load settings", true); }
  const profiles = s.profiles || [];
  $("newProfile").innerHTML = profiles.map((p) =>
    `<option value="${esc(p.dir)}">${esc(p.name)}: ${esc(p.signedIn ? p.identity : "not signed in")}${p.label && p.signedIn ? ` (${esc(p.label)})` : ""}</option>`).join("");
  if (s.settings.defaultProfile && profiles.some((p) => p.dir === s.settings.defaultProfile)) $("newProfile").value = s.settings.defaultProfile;
  newLimitProfiles = profiles;
  newLimitPct = s.settings.limitWarnPct || 0;
  showLimitWarn();
  const folders = [...new Set((sessions || []).map((x) => x.cwd).filter(Boolean))];
  $("recentFolders").innerHTML = folders.map((f) => `<option value="${esc(f)}">`).join("");
  $("newCwd").value = s.settings.defaultFolder || folders[0] || s.paths.home;
  const where = { app: "in a tab inside this app", tab: "in a Windows Terminal tab", window: "in a new window" }[s.settings.openSessionsIn];
  $("newWhere").textContent = `Opens ${where}. Change this in Settings.`;
  dlg.showModal();
  $("newCwd").select();
};
// Plan-limit hint: the picked account is near a limit -> name one with room (you choose; nothing switches by itself)
let newLimitProfiles = [], newLimitPct = 0;
const LIMIT_NAMES = { five_hour: "5-hour limit", seven_day: "weekly limit", seven_day_opus: "weekly Opus limit",
  seven_day_sonnet: "weekly Sonnet limit", spend: "monthly spend limit" };
const peakOf = (p) => { const v = Object.values(p.limits || {}).map((l) => l.pct); return v.length ? Math.max(...v) : null; };
function showLimitWarn() {
  const box = $("newLimitWarn");
  const cur = newLimitProfiles.find((p) => p.dir === $("newProfile").value);
  const hot = cur && newLimitPct ? Object.entries(cur.limits || {}).filter(([, l]) => l.pct >= newLimitPct).sort((a, b) => b[1].pct - a[1].pct)[0] : null;
  if (!hot) { box.hidden = true; box.innerHTML = ""; return; }
  const [key, l] = hot;
  const alt = newLimitProfiles.filter((p) => p.signedIn && p.accountId !== cur.accountId && (peakOf(p) ?? 0) < newLimitPct)
    .sort((a, b) => (peakOf(a) ?? 0) - (peakOf(b) ?? 0))[0];
  const left = l.resetsAt && !l.resetsEstimated ? ` (resets in ${fmtDur(l.resetsAt - Date.now())})` : "";
  box.innerHTML = `⚠︎ ${esc(cur.label || cur.name)} is at ${l.pct}% of its ${LIMIT_NAMES[key] || "limit"}${esc(left)}.` +
    (alt ? ` <button type="button" class="btn sm" id="newUseAlt">Use ${esc(alt.label || alt.name)} instead</button>
      <span class="small">${peakOf(alt) != null ? `${peakOf(alt)}% used` : "no usage reading yet"}</span>` : "");
  box.hidden = false;
  if (alt) $("newUseAlt").onclick = () => { $("newProfile").value = alt.dir; showLimitWarn(); };
}
$("newProfile").addEventListener("change", showLimitWarn);
$("newCancel").onclick = () => dlg.close();
$("newBrowse").onclick = async () => {
  const api = native();
  if (!api) return toast("Folder picker is only available in the desktop app", true);
  const p = await api.pick_folder($("newCwd").value);
  if (p) $("newCwd").value = p;
};
$("newForm").onsubmit = async (e) => {
  e.preventDefault();
  $("newStart").disabled = true;
  try {
    const r = await post("/api/session/new", { cwd: $("newCwd").value.trim(), profileDir: $("newProfile").value });
    dlg.close();
    toast(r.message);
    if (r.terminalId) openTerminalTab(r.terminalId);
  } catch (err) {
    toast("Couldn't start: " + err.message, true);
  } finally {
    $("newStart").disabled = false;
  }
};
