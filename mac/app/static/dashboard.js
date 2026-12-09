"use strict";
// Dashboard: live session cards, KPI row, mini charts, recent activity, recent sessions. Plus sidebar badges.

const ICONS = {
  bot: '<svg class="ico" viewBox="0 0 24 24"><rect x="4" y="8" width="16" height="12" rx="3"/><path d="M12 8V4M9 14h.01M15 14h.01"/></svg>',
  token: '<svg class="ico" viewBox="0 0 24 24"><path d="M4 20V10M10 20V4M16 20v-7M22 20H2"/></svg>',
  list: '<svg class="ico" viewBox="0 0 24 24"><path d="M4 5h16M4 12h16M4 19h10"/></svg>',
  book: '<svg class="ico" viewBox="0 0 24 24"><path d="M4 4h11a3 3 0 0 1 3 3v13H7a3 3 0 0 1-3-3z"/><path d="M4 17a3 3 0 0 1 3-3h11"/></svg>',
};

function avatarFor(accountId, fallbackText) {
  const acc = (state && state.accounts || []).find((a) => a.id === accountId);
  const txt = ((acc && acc.label) || fallbackText || "?").trim().slice(0, 1).toUpperCase();
  const bg = accountId && seriesColor[accountId] ? seriesColor[accountId] : "var(--axis)";
  return `<span class="avatar" style="background:${bg}">${esc(txt)}</span>`;
}
const isToday = (ts) => ts && new Date(ts).toDateString() === new Date().toDateString();
const dayKey = (ts) => { const d = new Date(ts); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`; };

function renderDashboard() {
  if (!state) return;
  renderBadges();
  renderLiveCards();
  renderKpis();
  renderMiniCharts();
  renderActivity();
  renderRecentSessions();
}

// ---------------- sidebar badges
function renderBadges() {
  const agents = state.agents.filter(isAgent);
  const busy = agents.filter((a) => a.status === "busy" || a.status === "active").length;
  const lb = $("liveBadge");
  lb.hidden = !busy;
  lb.textContent = `${busy} live`;
  const rb = $("runningBadge");
  rb.hidden = !agents.length;
  rb.textContent = agents.length;
  const gb = $("ragBadge");
  const upd = ragState && ragState.vaults.some((v) => v.updating || v.queued || (v.lastSync && v.lastSync.running));
  const creating = ragState && (ragState.jobs || []).some((j) => !j.done);
  gb.hidden = !(upd || creating);
  gb.textContent = creating ? "setup" : "sync";
}

// ---------------- live session cards
function renderLiveCards() {
  const agents = state.agents.filter(isAgent)
    .sort((a, b) => (b.status === "busy") - (a.status === "busy") || (b.vendor === "Anthropic") - (a.vendor === "Anthropic") || (b.startedAt || 0) - (a.startedAt || 0));
  const shown = agents.slice(0, 4);
  $("liveMore").textContent = agents.length > 4 ? `${agents.length - 4} more running` : agents.length ? "View all" : "";
  if (!shown.length) {
    $("liveCards").innerHTML = `<div class="empty-card">No AI agents are running. Start one with <b>+ New session</b> or resume one from Sessions.</div>`;
    return;
  }
  $("liveCards").innerHTML = shown.map((a) => {
    const acc = (state.accounts || []).find((x) => x.id === a.accountId);
    const who = a.kind === "claude-code" ? `Claude Code${acc ? " · " + acc.label : ""}` : a.name;
    const busy = a.status === "busy";
    const statusText = { busy: "Working", active: "Active", idle: "Idle", waiting: "Needs input" }[a.status] || a.status;
    const task = a.title || (a.cwd ? baseName(a.cwd) || a.cwd : a.category);
    const since = a.statusSince ? fmtDur(Date.now() - a.statusSince) : a.startedAt ? fmtDur(Date.now() - a.startedAt) : "";
    return `<div class="lcard ${busy ? "busy" : ""}" role="button" tabindex="0" data-pid="${a.pid}" ${a.terminalId ? `data-term="${esc(a.terminalId)}"` : ""} title="${esc(a.cwd || a.exe || "")}">
      <div class="lcard-head">${avatarFor(a.accountId, a.vendor)}<span class="who">${esc(who)}</span>
        <span class="status" style="margin-left:auto"><span class="dot ${esc(a.status)}"></span><span class="small">${esc(statusText)}</span></span></div>
      <div class="lcard-task"><span>${esc(task)}</span></div>
      <div class="lcard-foot"><span>${esc(a.model ? shortModel(a.model) : a.entrypointLabel || a.vendor)}${a.tokens ? " · " + fmtNum(tokSum(a.tokens) + tokSum(a.subagentTokens)) + " tokens" : ""}</span>
        <span>${a.terminalId ? "in app · " : ""}${esc(busy ? "working " + since : (a.status === "idle" && a.statusSince ? "idle " : "up ") + since)}</span></div>
    </div>`;
  }).join("");
  $("liveCards").querySelectorAll(".lcard").forEach((c) => {
    c.onclick = () => {
      if (c.dataset.term) return showView("term:" + c.dataset.term);
      expanded.add(+c.dataset.pid);
      showView("running");
      renderAgents();
    };
    c.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); c.click(); } };
  });
}

// ---------------- KPI row
function renderKpis() {
  const agents = state.agents.filter(isAgent);
  const busy = agents.filter((a) => a.status === "busy" || a.status === "active").length;
  const h = state.history;
  const today = h?.accounts?.reduce((s, a) => s + (a.days.at(-1)?.tokens || 0), 0) || 0;
  const week = h?.accounts?.reduce((s, a) => s + a.days.slice(-7).reduce((x, d) => x + d.tokens, 0), 0) || 0;
  const sessToday = (sessions || []).filter((s) => isToday(s.end)).length;
  const sessWeek = (sessions || []).filter((s) => s.end && Date.now() - s.end < 7 * 864e5).length;
  let ragVal = "–", ragFoot = "Not set up";
  if (ragState && ragState.vaults.length) {
    ragVal = fmtNum(ragState.vaults.reduce((s, v) => s + (v.notes || 0), 0));
    const running = ragState.vaults.find((v) => v.updating || (v.lastSync && v.lastSync.running));
    const last = Math.max(0, ...ragState.vaults.map((v) => (v.lastSync && v.lastSync.start) || 0));
    ragFoot = running ? "Updating now…" : last ? `${ragState.vaults.length} vault${ragState.vaults.length > 1 ? "s" : ""} · updated ${ago(last)}` : "Never updated";
  }
  $("kpis").innerHTML = [
    [agents.length, "Agents running", `${busy} working, ${agents.length - busy} idle`, ICONS.bot],
    [fmtNum(today), "Claude tokens today", `${fmtNum(week)} in the last 7 days`, ICONS.token],
    [sessToday, "Sessions today", `${sessWeek} in the last 7 days`, ICONS.list],
    [ragVal, "Notes in Local RAG", ragFoot, ICONS.book],
  ].map(([v, l, f, i]) => `<div class="kpi">${i}<div class="value">${esc(v)}</div><div class="label">${esc(l)}</div><div class="foot">${esc(f)}</div></div>`).join("");
}

// ---------------- mini charts (stacked bars per account, last 14 days)
function renderMiniCharts() {
  const h14 = state.history ? { ...state.history, days: (state.history.days || []).slice(-14),
    accounts: (state.history.accounts || []).map((a) => ({ ...a, days: a.days.slice(-14) })) } : null;
  const days = (h14 && h14.days) || [];
  if (!days.length) return;
  const hist = h14.accounts || [];
  const tokenSeries = hist.map((a) => ({ id: a.accountId, label: a.label, values: a.days.map((d) => d.tokens) }));
  const byAcc = (pick) => {
    const m = {};
    for (const s of sessions || []) {
      if (!s.end) continue;
      const i = days.indexOf(dayKey(s.end));
      if (i < 0) continue;
      (m[s.accountId] = m[s.accountId] || { id: s.accountId, label: s.label, values: days.map(() => 0) }).values[i] += pick(s);
    }
    return Object.values(m);
  };
  drawMini("mcTokens", "mlTokens", days, tokenSeries, fmtNum);
  drawMini("mcSessions", "mlSessions", days, byAcc(() => 1), (v) => String(v));
  drawMini("mcTools", "mlTools", days, byAcc((s) => s.toolCalls || 0), fmtNum);
}

function drawMini(elId, legendId, days, series, fmt) {
  const el = $(elId);
  series = series.filter((s) => s.values.some((v) => v > 0));
  $(legendId).innerHTML = series.length > 1
    ? series.map((s) => `<span><i style="background:${seriesColor[s.id] || "var(--axis)"}"></i>${esc(s.label)}</span>`).join("") : "";
  if (!series.length) { el.innerHTML = `<div class="empty" style="padding:40px 0">No data yet</div>`; return; }
  const W = el.clientWidth || 320, H = 150, m = { l: 2, r: 2, t: 6, b: 20 };
  const iw = W - m.l - m.r, ih = H - m.t - m.b, n = days.length;
  const totals = days.map((_, i) => series.reduce((s, a) => s + a.values[i], 0));
  const max = Math.max(...totals, 1);
  const y = (v) => m.t + ih - (v / max) * ih;
  const band = iw / n, bw = Math.max(4, Math.min(22, band * 0.6));
  let svg = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(elId)} per day">`;
  svg += `<line class="baseline" x1="${m.l}" x2="${W - m.r}" y1="${y(0)}" y2="${y(0)}"/>`;
  days.forEach((day, i) => {
    const x = m.l + band * i + (band - bw) / 2;
    let acc = 0;
    const segs = series.map((s) => ({ s, v: s.values[i] })).filter((o) => o.v > 0);
    segs.forEach((o, j) => {
      const y0 = y(acc), y1 = y(acc + o.v);
      acc += o.v;
      const gap = j > 0 ? 2 : 0, hgt = Math.max(1.5, y0 - y1 - gap);
      const r = j === segs.length - 1 ? Math.min(3, hgt / 2, bw / 2) : 0;
      svg += `<path class="seg" data-i="${i}" fill="${seriesColor[o.s.id] || "var(--axis)"}" d="${roundTop(x, y0 - gap, bw, hgt, r)}"/>`;
    });
    if (i === 0 || i === n - 1 || i === Math.floor(n / 2)) {
      const d = new Date(day + "T00:00");
      svg += `<text class="tick" x="${x + bw / 2}" y="${H - 4}" text-anchor="middle">${d.getMonth() + 1}/${d.getDate()}</text>`;
    }
    svg += `<rect class="hit" data-i="${i}" x="${m.l + band * i}" y="${m.t}" width="${band}" height="${ih}"/>`;
  });
  el.innerHTML = svg + "</svg>";
  const tip = $("mtip"), wrap = el.closest(".mini-charts");
  el.querySelectorAll(".hit").forEach((r) => {
    r.onmouseenter = () => {
      const i = +r.dataset.i;
      el.classList.add("hovering");
      el.querySelectorAll(".seg").forEach((s) => s.classList.toggle("on", s.dataset.i === String(i)));
      const d = new Date(days[i] + "T00:00");
      tip.innerHTML = `<div class="t">${d.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" })}</div>` +
        series.map((s) => `<div class="r"><span><i style="background:${seriesColor[s.id] || "var(--axis)"}"></i>${esc(s.label)}</span><span>${esc(fmt(s.values[i]))}</span></div>`).join("");
      tip.hidden = false;
      const wr = wrap.getBoundingClientRect(), rr = r.getBoundingClientRect();
      let left = rr.left - wr.left + rr.width / 2 + 10;
      if (left + 180 > wr.width) left = rr.left - wr.left - 180;
      tip.style.left = Math.max(4, left) + "px";
      tip.style.top = rr.top - wr.top + 10 + "px";
    };
    r.onmouseleave = () => { el.classList.remove("hovering"); tip.hidden = true; };
  });
}

// ---------------- recent activity (built from sessions, agents and Local RAG syncs)
function renderActivity() {
  const ev = [];
  for (const s of (sessions || []).slice(0, 30)) {
    const title = s.title || (s.firstPrompt || "").slice(0, 60) || "a session";
    if (s.runningPid) ev.push({ t: s.start, acc: s.accountId, html: `<b>${esc(s.label)}</b> working on <b>${esc(title)}</b>`, d: s.cwd });
    else if (s.end) ev.push({ t: s.end, acc: s.accountId, html: `<b>${esc(s.label)}</b> finished <b>${esc(title)}</b>`,
      d: [s.prompts && `${s.prompts} prompt${s.prompts === 1 ? "" : "s"}`, s.fileCount && `${s.fileCount} file${s.fileCount === 1 ? "" : "s"} changed`, s.toolCalls && `${s.toolCalls} tool calls`].filter(Boolean).join(" · "),
      sid: s.sessionId });
  }
  for (const v of (ragState && ragState.vaults) || []) {
    const s = v.lastSync;
    if (s && s.start) ev.push({ t: s.start, icon: "R", html: `<b>${esc(v.name)}</b> ${s.running ? "is updating" : "updated"}`,
      d: (s.summary || []).join(" · ") || (s.errors || []).join(" · "), view: "rag" });
  }
  for (const a of state.agents.filter(isAgent)) {
    if (a.kind !== "claude-code" && a.startedAt) ev.push({ t: a.startedAt, acc: a.accountId, icon: a.vendor, html: `<b>${esc(a.name)}</b> started`, d: (state.accounts.find((x) => x.id === a.accountId) || {}).identity || a.category, view: "running" });
  }
  ev.sort((a, b) => b.t - a.t);
  $("activity").innerHTML = ev.slice(0, 8).map((e, i) => `
    <div class="li click" data-i="${i}">
      ${e.acc ? avatarFor(e.acc, e.icon) : `<span class="avatar" style="background:var(--series-3)">${esc((e.icon || "?").slice(0, 1))}</span>`}
      <div class="li-main"><div class="t">${e.html}</div>${e.d ? `<div class="d">${esc(e.d)}</div>` : ""}</div>
      <span class="li-time">${esc(ago(e.t))}</span>
    </div>`).join("") || `<div class="empty">Nothing yet.</div>`;
  const top = ev.slice(0, 8);
  $("activity").querySelectorAll(".li").forEach((el) => (el.onclick = () => {
    const e = top[+el.dataset.i];
    if (e.sid) return openSessionDetails(e.sid);
    showView(e.view || "sessions");
  }));
}

// ---------------- recent sessions
function renderRecentSessions() {
  const list = (sessions || []).slice(0, 6);
  $("recentSessions").innerHTML = list.map((s) => `
    <div class="li click" data-sid="${esc(s.sessionId)}">
      ${avatarFor(s.accountId, s.label)}
      <div class="li-main"><div class="t">${s.runningPid ? '<span class="dot busy" style="display:inline-block;margin-right:6px"></span>' : ""}<b>${esc(s.title || (s.firstPrompt || "Untitled").slice(0, 70))}</b></div>
        <div class="d">${esc(s.label)} · ${esc(s.cwd || "")} · ${fmtNum(tokSum(s.tokens))} tokens</div></div>
      <span class="li-time">${esc(fmtWhen(s.end))}</span>
    </div>`).join("") || `<div class="empty">No sessions yet.</div>`;
  $("recentSessions").querySelectorAll(".li").forEach((el) => (el.onclick = () => openSessionDetails(el.dataset.sid)));
}

function openSessionDetails(sid) {
  openSessions.add(sid);
  showView("sessions");
  renderSessions();
  const btn = document.querySelector(`#sessions [data-open="${CSS.escape(sid)}"]`);
  if (btn) btn.closest(".sess").scrollIntoView({ block: "start", behavior: "smooth" });
}

window.addEventListener("resize", () => { if (currentView === "dashboard") renderMiniCharts(); });
