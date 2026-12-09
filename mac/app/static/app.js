"use strict";
// Surface unexpected script errors instead of failing silently.
window.addEventListener("error", (e) => toast("Error: " + (e.message || e.error), true));
window.addEventListener("unhandledrejection", (e) => toast("Error: " + ((e.reason && e.reason.message) || e.reason), true));
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const fmtNum = (n) => {
  if (n == null) return "–";
  const a = Math.abs(n);
  if (a >= 1e9) return (n / 1e9).toFixed(1) + "B";
  if (a >= 1e6) return (n / 1e6).toFixed(a >= 1e7 ? 0 : 1) + "M";
  if (a >= 1e3) return (n / 1e3).toFixed(a >= 1e4 ? 0 : 1) + "k";
  return String(Math.round(n));
};
const fmtBytes = (b) => (b >= 1e9 ? (b / 1e9).toFixed(1) + " GB" : b > 0 ? Math.round(b / 1e6) + " MB" : "–");
const fmtDur = (ms) => {
  if (ms == null || ms < 0) return "–";
  const m = Math.floor(ms / 60000), h = Math.floor(m / 60), d = Math.floor(h / 24);
  return d ? `${d}d ${h % 24}h` : h ? `${h}h ${m % 60}m` : `${m}m`;
};
const ago = (ts) => (ts ? fmtDur(Date.now() - ts) + " ago" : "–");
const until = (ts) => (ts ? (ts < Date.now() ? "reset passed" : "resets in " + fmtDur(ts - Date.now())) : "");
const shortModel = (m) => (m || "").replace(/^claude-/, "").replace(/-\d{8}$/, "");
const tokSum = (t) => (t ? t.input + t.output + t.cacheWrite : 0);

let state = null;
let lastHistoryAt = null;
const expanded = new Set();
const seriesColor = {}; // accountId -> css var, assigned in fixed order, never repainted

// ---------------- theme
const THEMES = ["auto", "light", "dark"];
let theme = localStorage.getItem("ad-theme") || "auto";
function applyTheme() {
  if (theme === "auto") document.documentElement.removeAttribute("data-theme");
  else document.documentElement.setAttribute("data-theme", theme);
  $("themeBtn").textContent = "Theme: " + theme;
}
$("themeBtn").onclick = () => {
  theme = THEMES[(THEMES.indexOf(theme) + 1) % 3];
  localStorage.setItem("ad-theme", theme);
  applyTheme();
};
applyTheme();

// ---------------- polling
async function poll() {
  try {
    const r = await fetch("/api/state", { cache: "no-store" });
    state = await r.json();
    $("live").classList.remove("stale");
    render();
  } catch (e) {
    $("live").classList.add("stale");
    $("sub").textContent = new URLSearchParams(location.search).get("app") === "desktop"
      ? "Lost connection to the scanner. Restart gRill."
      : "Can't reach the dashboard server. Is server.py still running?";
  }
}
let pollTimer = setInterval(poll, 4000);
function setPollSeconds(sec) {
  clearInterval(pollTimer);
  pollTimer = setInterval(poll, Math.max(2, +sec || 4) * 1000);
}
poll();
["fVendor", "fAccount", "fHideIde"].forEach((id) => $(id).addEventListener("change", render));

// ---------------- render
function accountById(id) {
  return (state.accounts || []).find((a) => a.id === id);
}

function assignColors() {
  const ids = [...(state.history?.accounts || []).map((a) => a.accountId), ...(state.accounts || []).map((a) => a.id)];
  for (const id of ids) {
    if (!(id in seriesColor)) seriesColor[id] = `var(--series-${(Object.keys(seriesColor).length % 8) + 1})`;
  }
}

function render() {
  if (!state) return;
  assignColors();
  $("sub").textContent = `updated ${new Date(state.scannedAt || Date.now()).toLocaleTimeString()}`;
  $("hostName").textContent = state.host || "This Mac";
  const err = $("error");
  err.hidden = !state.error;
  err.textContent = state.error || "";
  renderAccounts();
  renderFilters();
  renderAgents();
  if (typeof updateTermTabs === "function") updateTermTabs();
  if (typeof renderDashboard === "function") renderDashboard();
  if (state.history && state.history.scannedAt !== lastHistoryAt) {
    lastHistoryAt = state.history.scannedAt;
    renderChart();
  }
}

function isAgent(a) {
  return !(a.category === "IDE" || (a.kind === "claude-code" && !a.sessionId));
}

function labelChip(label) {
  return `<span class="chip">${esc(label || "Unknown")}</span>`;
}

function renderAccounts() {
  const accs = [...(state.accounts || [])].sort((a, b) => b.running - a.running);
  const hist = Object.fromEntries((state.history?.accounts || []).map((h) => [h.accountId, h]));
  $("accounts").innerHTML = accs.map((a) => {
    const h = hist[a.id];
    const d1 = h ? h.days.at(-1).tokens : null;
    const d7 = h ? h.days.slice(-7).reduce((s, d) => s + d.tokens, 0) : null;
    const meters = Object.values(a.limits || {}).map((l) => {
      const stale = l.resetsAt && l.resetsAt < Date.now();
      const cls = stale ? "stale" : l.pct >= 90 ? "crit" : l.pct >= 75 ? "warn" : "";
      const foot = stale ? "window has reset since this was cached (out of date)" : until(l.resetsAt);
      return `<div class="meter ${stale ? "is-stale" : ""}"><span>${esc(l.name)}</span>
        <div class="track" role="meter" aria-valuenow="${l.pct}" aria-valuemin="0" aria-valuemax="100" aria-label="${esc(l.name)} limit used"><div class="fill ${cls}" style="width:${Math.min(100, l.pct)}%"></div></div>
        <span class="pct">${l.pct}%</span></div>
        <div class="meter-foot" style="margin:-6px 0 0 96px">${esc(foot)}</div>`;
    }).join("");
    const org = a.org && !/'s Organization$/.test(a.org) ? a.org : null;
    return `<div class="acct">
      <div class="acct-head">
        <div>
          <div class="who">${esc(a.identity)}</div>
          <div class="meta">${esc([a.product, org, a.plan && a.plan + " plan", a.role].filter(Boolean).join(" · "))}</div>
        </div>
        <div class="chips">${labelChip(a.label)}<span class="chip"><span class="sw" style="background:${seriesColor[a.id]}"></span>${esc(a.provider)}</span></div>
      </div>
      <div class="running-count"><b>${a.running}</b> running ${a.running === 1 ? "agent" : "agents"}
        ${d7 != null ? ` · <b>${fmtNum(d1)}</b> tokens today · <b>${fmtNum(d7)}</b> 7d` : ""}</div>
      ${meters}
      ${meters && a.limitsFetchedAt ? `<div class="meter-foot">Plan usage as last cached by Claude Code, ${esc(ago(a.limitsFetchedAt))}</div>` : ""}
    </div>`;
  }).join("") || `<div class="empty">No accounts found.</div>`;
}

function renderFilters() {
  const fill = (sel, items) => {
    const cur = sel.value;
    const opts = `<option value="">All</option>` + items.map(([v, t]) => `<option value="${esc(v)}">${esc(t)}</option>`).join("");
    if (sel.dataset.opts !== opts) { sel.innerHTML = opts; sel.dataset.opts = opts; sel.value = cur; }
  };
  fill($("fVendor"), [...new Set(state.agents.map((a) => a.vendor))].sort().map((v) => [v, v]));
  fill($("fAccount"), (state.accounts || []).map((a) => [a.id, `${a.identity} (${a.label})`]));
}

function statusCell(a) {
  const s = a.status || "idle";
  const text = { busy: "Working", active: "Active", idle: "Idle", waiting: "Needs input" }[s] || s;
  const since = a.statusSince ? ` <span class="small">${esc(fmtDur(Date.now() - a.statusSince))}</span>` : "";
  return `<span class="status"><span class="dot ${esc(s)}"></span>${esc(text)}</span>${since}`;
}

function renderAgents() {
  const v = $("fVendor").value, acc = $("fAccount").value, hide = $("fHideIde").checked;
  const rows = state.agents.filter((a) => (!v || a.vendor === v) && (!acc || a.accountId === acc) && (!hide || isAgent(a)));
  if (!rows.length) {
    $("agentRows").innerHTML = `<tr><td colspan="10" class="empty">No agents match.</td></tr>`;
    return;
  }
  $("agentRows").innerHTML = rows.map((a) => {
    const account = accountById(a.accountId);
    const via = [a.entrypointLabel, a.host && a.host !== a.entrypointLabel ? "in " + a.host : null].filter(Boolean).join(" · ");
    const accCell = account
      ? `<span class="chip"><span class="sw" style="background:${seriesColor[account.id]}"></span>${esc(account.label)}</span><div class="small">${esc(account.identity)}</div>`
      : `<span class="small">${esc(a.accountNote ? "Not readable" : "–")}</span>`;
    const work = a.cwd ? `<div class="path">${esc(a.cwd)}</div>${a.branch && a.branch !== "HEAD" ? `<div class="small">branch: ${esc(a.branch)}</div>` : ""}${a.title ? `<div class="small">${esc(a.title)}</div>` : ""}` : `<span class="small">${esc(a.category)}</span>`;
    const tokens = a.tokens ? fmtNum(tokSum(a.tokens) + tokSum(a.subagentTokens)) : "–";
    const open = expanded.has(a.pid);
    const row = `<tr class="row ${isAgent(a) ? "" : "dim"}" data-pid="${a.pid}" tabindex="0" aria-expanded="${open}">
      <td><div class="agent-name">${esc(a.name)}</div><div class="small">${esc(via || a.vendor)}</div></td>
      <td>${accCell}</td>
      <td>${statusCell(a)}</td>
      <td>${work}</td>
      <td>${a.model ? esc(shortModel(a.model)) : "<span class='small'>–</span>"}</td>
      <td class="num">${fmtDur(a.startedAt ? Date.now() - a.startedAt : null)}</td>
      <td class="num">${a.cpu.toFixed(1)}%</td>
      <td class="num">${fmtBytes(a.memory)}</td>
      <td class="num">${tokens}</td>
      <td class="row-actions">${a.terminalId ? `<button class="btn sm" data-term="${esc(a.terminalId)}">Open</button>` : ""}<button class="btn sm danger" data-stop="${a.pid}">Stop</button></td>
    </tr>`;
    return row + (open ? detailRow(a, account) : "");
  }).join("");
  document.querySelectorAll("tr.row").forEach((tr) => {
    const toggle = () => {
      const pid = +tr.dataset.pid;
      expanded.has(pid) ? expanded.delete(pid) : expanded.add(pid);
      renderAgents();
    };
    tr.onclick = (e) => { if (!e.target.closest("button")) toggle(); };
    tr.onkeydown = (e) => { if (e.target === tr && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); toggle(); } };
  });
  document.querySelectorAll("#agentRows [data-stop]").forEach((b) => (b.onclick = () => stopAgent(+b.dataset.stop)));
  document.querySelectorAll("#agentRows [data-term]").forEach((b) => (b.onclick = () => showView("term:" + b.dataset.term)));
}

// ---------------- actions
async function post(url, body) {
  const r = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Agent-Dashboard": "1" },
    body: JSON.stringify(body),
  });
  const j = await r.json().catch(() => ({ error: "bad response" }));
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
}
let toastTimer;
function toast(msg, isErr) {
  const t = $("toast");
  t.textContent = msg;
  t.classList.toggle("err", !!isErr);
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.hidden = true), 6000);
}
async function stopAgent(pid) {
  const a = state.agents.find((x) => x.pid === pid);
  if (!a) return;
  const what = a.title || a.cwd || a.category;
  const warn = a.status === "busy" ? "\n\nIt is WORKING right now, so the current task will be interrupted." : "";
  const self = a.launchedByDashboard ? "\n\nThe terminal window the dashboard opened for it will close."
    : a.kind === "claude-code" ? "\n\nIf this is the session you're chatting in, it will close too." : "";
  if (!confirm(`Stop ${a.name} (PID ${pid})?\n${what}${warn}${self}\n\nThis force-closes the process and its children.`)) return;
  try {
    const r = await post("/api/stop", { pid, startedAt: a.startedAt });
    toast(r.message);
    poll(); loadSessions(true);
  } catch (e) { toast("Couldn't stop: " + e.message, true); }
}
const pendingResume = new Set();
async function resumeSession(id) {
  pendingResume.add(id);
  renderSessions(); // flip the button to "Starting…" immediately
  try {
    const r = await post("/api/resume", { sessionId: id });
    toast(r.message);
    if (r.terminalId) openTerminalTab(r.terminalId);
    // check quickly until claude shows up, then the card switches to Running + Stop
    for (const ms of [1500, 3000, 5000, 8000, 12000, 18000, 25000]) {
      setTimeout(async () => { await poll(); await loadSessions(true); }, ms);
    }
    setTimeout(() => { pendingResume.delete(id); renderSessions(); }, 2000);
  } catch (e) {
    pendingResume.delete(id);
    renderSessions();
    toast("Couldn't resume: " + e.message, true);
  }
}

// ---------------- past sessions
let sessions = [];
let sessionsKey = "";
const openSessions = new Set();
async function loadSessions(force) {
  try {
    const r = await fetch("/api/sessions", { cache: "no-store" });
    const j = await r.json();
    const key = JSON.stringify(j.sessions);
    if (force || key !== sessionsKey) {
      sessionsKey = key;
      sessions = j.sessions;
      renderSessions();
      if (typeof renderDashboard === "function" && state) renderDashboard();
    }
  } catch (e) { /* the state poll already reports connection problems */ }
}
setInterval(loadSessions, 10000);
loadSessions();
$("sSearch").addEventListener("input", renderSessions);
$("sAccount").addEventListener("change", renderSessions);

const ENTRY = { cli: "Terminal", "claude-vscode": "VS Code", "claude-desktop": "Claude Desktop", "sdk-ts": "Agent SDK", "sdk-py": "Agent SDK" };
const fmtWhen = (ts) => {
  if (!ts) return "–";
  const d = new Date(ts), today = new Date();
  const sameDay = d.toDateString() === today.toDateString();
  const yest = new Date(today - 864e5).toDateString() === d.toDateString();
  const time = d.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
  return sameDay ? `Today ${time}` : yest ? `Yesterday ${time}` : d.toLocaleDateString(undefined, { day: "numeric", month: "short" }) + " " + time;
};
const baseName = (p) => p.split(/[\\/]/).pop();

function renderSessions() {
  const sel = $("sAccount"), cur = sel.value;
  const accs = [...new Map(sessions.map((s) => [s.accountId, `${s.identity} (${s.label})`])).entries()];
  const opts = `<option value="">All</option>` + accs.map(([v, t]) => `<option value="${esc(v)}">${esc(t)}</option>`).join("");
  if (sel.dataset.opts !== opts) { sel.innerHTML = opts; sel.dataset.opts = opts; sel.value = cur; }

  const q = $("sSearch").value.trim().toLowerCase();
  const list = sessions.filter((s) => (!sel.value || s.accountId === sel.value) && (!q ||
    [s.title, s.firstPrompt, s.cwd, s.branch, s.lastText, ...(s.recentPrompts || []), ...(s.files || [])].join(" ").toLowerCase().includes(q)));
  if (!list.length) {
    $("sessions").innerHTML = `<div class="empty">${sessions.length ? "No sessions match." : "No Claude Code sessions in the last 90 days."}</div>`;
    return;
  }
  $("sessions").innerHTML = list.map((s) => {
    const open = openSessions.has(s.sessionId);
    const dur = s.start && s.end ? fmtDur(s.end - s.start) : null;
    const tools = Object.entries(s.toolCounts || {});
    const action = s.runningPid
      ? `<span class="running-badge"><span class="dot busy"></span>${s.terminalId ? "Running in app" : `Running · PID ${s.runningPid}`}</span>${s.terminalId ? `<button class="btn sm primary" data-term="${esc(s.terminalId)}">Open</button>` : ""}<button class="btn sm danger" data-stop="${s.runningPid}">Stop</button>`
      : s.starting || pendingResume.has(s.sessionId)
      ? `<span class="running-badge"><span class="dot waiting"></span>Starting…</span><button class="btn sm danger" disabled>Stop</button>`
      : `<button class="btn sm primary" data-resume="${esc(s.sessionId)}" ${s.cwdExists ? "" : `disabled title="Folder no longer exists"`}>Resume</button>`;
    const summary = [
      s.fileCount ? `changed ${s.fileCount} file${s.fileCount === 1 ? "" : "s"}` : null,
      s.toolCounts?.Bash ? `ran ${s.toolCounts.Bash} command${s.toolCounts.Bash === 1 ? "" : "s"}` : null,
      s.subagents ? `used ${s.subagents} subagent${s.subagents === 1 ? "" : "s"}` : null,
    ].filter(Boolean).join(", ");
    return `<article class="sess">
      <div class="sess-head">
        <div style="min-width:0">
          <div class="sess-title">${esc(s.title || s.firstPrompt?.slice(0, 90) || "Untitled session")}</div>
          <div class="sess-meta">
            <span class="chip"><span class="sw" style="background:${seriesColor[s.accountId] || "var(--axis)"}"></span>${esc(s.label)}</span>
            <span>${esc(fmtWhen(s.end))}${dur ? ` · ${esc(dur)}` : ""}</span>
            <span class="path">${esc(s.cwd || "")}</span>
            ${s.branch && s.branch !== "HEAD" ? `<span>branch: ${esc(s.branch)}</span>` : ""}
            <span>${s.prompts} prompt${s.prompts === 1 ? "" : "s"} · ${s.toolCalls} tool calls · ${fmtNum(tokSum(s.tokens))} tokens</span>
            ${s.models?.length ? `<span>${esc(s.models.map(shortModel).join(", "))}</span>` : ""}
          </div>
        </div>
        <div class="sess-actions">${action}<button class="btn sm" data-open="${esc(s.sessionId)}" aria-expanded="${open}">${open ? "Hide" : "Details"}</button></div>
      </div>
      <p class="sess-desc"><span class="q">Asked:</span> ${esc(s.firstPrompt || "–")}${summary ? ` <span class="q">→ ${esc(summary)}.</span>` : ""}</p>
      ${open ? `<div class="sess-body">
        ${s.recentPrompts?.length ? `<div><h4>Later requests (most recent last)</h4><ul>${s.recentPrompts.map((p) => `<li>${esc(p)}</li>`).join("")}</ul></div>` : ""}
        ${s.files?.length ? `<div><h4>Files changed${s.fileCount > s.files.length ? ` (top ${s.files.length} of ${s.fileCount})` : ""}</h4><ul>${s.files.map((f) => `<li><span class="path" title="${esc(f)}">${esc(baseName(f))}</span> <span class="small">${esc(f)}</span></li>`).join("")}</ul></div>` : ""}
        ${tools.length ? `<div><h4>Tools used</h4><div class="tools">${tools.map(([k, v]) => `<span class="chip">${esc(k)} × ${v}</span>`).join("")}</div></div>` : ""}
        ${s.lastText ? `<div><h4>Claude's last reply</h4><div class="reply">${esc(s.lastText)}</div></div>` : ""}
        <div class="small">Session <code>${esc(s.sessionId)}</code> · ${esc(ENTRY[s.entrypoint] || s.entrypoint || "")} · v${esc(s.version || "?")} · ${esc(s.identity)} · started ${esc(s.start ? new Date(s.start).toLocaleString() : "–")}</div>
      </div>` : ""}
    </article>`;
  }).join("");
  document.querySelectorAll("[data-open]").forEach((b) => (b.onclick = () => {
    const id = b.dataset.open;
    openSessions.has(id) ? openSessions.delete(id) : openSessions.add(id);
    renderSessions();
  }));
  document.querySelectorAll("#sessions [data-resume]").forEach((b) => (b.onclick = () => resumeSession(b.dataset.resume)));
  document.querySelectorAll("#sessions [data-stop]").forEach((b) => (b.onclick = () => stopAgent(+b.dataset.stop)));
  document.querySelectorAll("#sessions [data-term]").forEach((b) => (b.onclick = () => showView("term:" + b.dataset.term)));
}

function detailRow(a, account) {
  const t = a.tokens, s = a.subagentTokens;
  const kv = [
    ["PID", `${a.pid} (${a.processes} process${a.processes === 1 ? "" : "es"} in tree)`],
    ["Started", a.startedAt ? new Date(a.startedAt).toLocaleString() : "–"],
    a.sessionId && ["Session", a.sessionId],
    a.sessionName && ["Session name", a.sessionName],
    a.version && ["Version", a.version],
    a.configDir && ["Config profile", a.configDir],
    account && ["Account", `${account.identity}${account.org ? " · " + account.org : ""}`],
    a.accountNote && ["Account", a.accountNote],
    a.models?.length && ["Models used", a.models.map(shortModel).join(", ")],
    a.prompts != null && ["Prompts / tool calls", `${a.prompts} / ${a.toolCalls}`],
    a.lastActivity && ["Last activity", ago(a.lastActivity)],
    t && ["Input / output", `${fmtNum(t.input)} / ${fmtNum(t.output)}`],
    t && ["Cache write / read", `${fmtNum(t.cacheWrite)} / ${fmtNum(t.cacheRead)}`],
    t && ["API responses", fmtNum(t.messages)],
    a.subagents ? ["Subagents", `${a.subagents} · ${fmtNum(tokSum(s))} tokens`] : null,
    a.extensions && ["AI extensions", a.extensions.join(", ") || "none"],
    a.exe && ["Executable", a.exe],
  ].filter(Boolean);
  return `<tr class="detail"><td colspan="10"><div class="kv">${kv.map(([k, v]) => `<div><span>${esc(k)}</span>${k === "Executable" || k === "Config profile" ? `<code>${esc(v)}</code>` : esc(v)}</div>`).join("")}</div></td></tr>`;
}

// ---------------- chart: stacked daily bars per account
// Usage period (7 / 14 / 30 days; usage_insights.js has the picker). The server keeps 30 days.
function usageSlice(h) {
  const n = Math.min(window.usagePeriod || 14, (h.days || []).length) || 0;
  return { ...h, days: (h.days || []).slice(-n), accounts: (h.accounts || []).map((s) => ({ ...s, days: s.days.slice(-n) })) };
}

function renderChart() {
  const h = usageSlice(state.history || {});
  const series = (h.accounts || []).filter((s) => s.days.some((d) => d.tokens > 0));
  const el = $("chart");
  if (!series.length) {
    el.innerHTML = `<div class="empty">No Claude Code usage in the last ${h.days.length} days.</div>`;
    $("legend").innerHTML = "";
    return;
  }
  $("chartTitle").textContent = series.length === 1
    ? `Claude Code tokens per day: ${series[0].identity}`
    : "Claude Code tokens per day, by account";
  $("legend").innerHTML = series.length > 1
    ? series.map((s) => `<span><i style="background:${seriesColor[s.accountId]}"></i>${esc(s.label)}: ${esc(s.identity)}</span>`).join("")
    : "";

  const W = el.clientWidth || 900, H = 240, m = { l: 48, r: 8, t: 10, b: 26 };
  const iw = W - m.l - m.r, ih = H - m.t - m.b, n = h.days.length;
  const totals = h.days.map((_, i) => series.reduce((s, a) => s + a.days[i].tokens, 0));
  const max = niceMax(Math.max(...totals, 1));
  const y = (v) => m.t + ih - (v / max) * ih;
  const band = iw / n, bw = Math.max(6, Math.min(36, band * 0.62));
  let svg = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Stacked bar chart of daily Claude Code tokens">`;
  for (let i = 0; i <= 4; i++) {
    const v = (max / 4) * i, yy = y(v);
    svg += `<line class="${i ? "gridline" : "baseline"}" x1="${m.l}" x2="${W - m.r}" y1="${yy}" y2="${yy}"/>`;
    svg += `<text class="tick" x="${m.l - 8}" y="${yy + 4}" text-anchor="end">${fmtNum(v)}</text>`;
  }
  h.days.forEach((day, i) => {
    const x = m.l + band * i + (band - bw) / 2;
    let acc = 0;
    const segs = series.map((s) => ({ s, v: s.days[i].tokens })).filter((o) => o.v > 0);
    segs.forEach((o, j) => {
      const y0 = y(acc), y1 = y(acc + o.v);
      acc += o.v;
      const top = j === segs.length - 1;
      const gap = j > 0 ? 2 : 0; // 2px surface gap between stacked fills
      const hgt = Math.max(1, y0 - y1 - gap);
      const r = top ? Math.min(4, hgt / 2, bw / 2) : 0;
      svg += `<path class="seg" data-i="${i}" fill="${seriesColor[o.s.accountId]}" d="${roundTop(x, y0 - gap, bw, hgt, r)}"/>`;
    });
    if (n <= 16 || i % 2 === n % 2) {
      const d = new Date(day + "T00:00");
      svg += `<text class="tick" x="${x + bw / 2}" y="${H - 8}" text-anchor="middle">${d.toLocaleDateString(undefined, { day: "numeric", month: "short" })}</text>`;
    }
    svg += `<rect class="hit" data-i="${i}" x="${m.l + band * i}" y="${m.t}" width="${band}" height="${ih}"/>`;
  });
  svg += "</svg>";
  el.innerHTML = svg;

  const tip = $("tooltip"), card = el.closest(".chart-card");
  el.querySelectorAll(".hit").forEach((r) => {
    r.addEventListener("mouseenter", () => {
      const i = +r.dataset.i;
      el.classList.add("hovering");
      el.querySelectorAll(".seg").forEach((s) => s.classList.toggle("on", s.dataset.i === String(i)));
      const d = new Date(h.days[i] + "T00:00");
      tip.innerHTML = `<div class="t">${d.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" })}</div>` +
        series.map((s) => `<div class="r"><span><i style="background:${seriesColor[s.accountId]}"></i>${esc(s.label)}</span><span>${fmtNum(s.days[i].tokens)}</span></div>`).join("") +
        (series.length > 1 ? `<div class="r" style="border-top:1px solid var(--grid);margin-top:4px;padding-top:4px"><span>Total</span><span>${fmtNum(totals[i])}</span></div>` : "") +
        `<div class="r small"><span>Responses</span><span>${series.reduce((s, a) => s + a.days[i].messages, 0)}</span></div>`;
      tip.hidden = false;
      const cr = card.getBoundingClientRect(), rr = r.getBoundingClientRect();
      let left = rr.left - cr.left + rr.width / 2 + 12;
      if (left + 190 > cr.width) left = rr.left - cr.left - 190;
      tip.style.left = Math.max(8, left) + "px";
      tip.style.top = "40px";
    });
    r.addEventListener("mouseleave", () => {
      el.classList.remove("hovering");
      tip.hidden = true;
    });
  });

  // table view (accessibility / exact numbers)
  $("chartTable").innerHTML = `<table><thead><tr><th>Day</th>${series.map((s) => `<th class="num">${esc(s.label)}: ${esc(s.identity)}</th>`).join("")}<th class="num">Total</th></tr></thead><tbody>` +
    h.days.map((d, i) => `<tr><td>${esc(d)}</td>${series.map((s) => `<td class="num">${s.days[i].tokens.toLocaleString()}</td>`).join("")}<td class="num">${totals[i].toLocaleString()}</td></tr>`).join("") +
    `</tbody></table>`;
}

function niceMax(v) {
  const p = Math.pow(10, Math.floor(Math.log10(v)));
  for (const k of [1, 2, 2.5, 5, 10]) if (k * p >= v) return k * p;
  return 10 * p;
}
function roundTop(x, yBottom, w, h, r) {
  const yt = yBottom - h;
  return `M${x},${yBottom}V${yt + r}Q${x},${yt} ${x + r},${yt}H${x + w - r}Q${x + w},${yt} ${x + w},${yt + r}V${yBottom}Z`;
}

$("tableToggle").onclick = () => {
  const show = $("chartTable").hidden;
  $("chartTable").hidden = !show;
  $("chart").hidden = show;
  $("legend").hidden = show;
  $("tableToggle").textContent = show ? "Show chart" : "Show table";
  $("tableToggle").setAttribute("aria-pressed", String(show));
};
window.addEventListener("resize", () => { lastHistoryAt = null; render(); });
