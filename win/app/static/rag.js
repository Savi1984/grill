"use strict";
// Local RAG: dashboard panel (status + Update now) and the per-account section in Settings.
// The vaults and their pipeline live in WSL (server side: rag.py). Status never starts a stopped distro:
// it then shows the last known values.

let ragState = null;

async function loadRag() {
  try {
    ragState = await (await fetch("/api/rag", { cache: "no-store" })).json();
  } catch (e) { return; }
  renderRagPanel();
  if (currentView === "settings" && $("ragSettings")) renderRagSettings();
  if (typeof renderDashboard === "function" && state) renderDashboard();
}
setInterval(() => {
  const busy = ragState && ((ragState.jobs || []).some((j) => !j.done) || ragState.vaults.some((v) => v.updating || v.queued));
  if (currentView === "dashboard" || currentView === "settings" || busy) loadRag();
}, 8000);
loadRag();

function jobCards() {
  return ((ragState && ragState.jobs) || []).map((j) => {
    const pct = Math.round((Math.min(j.step, j.steps.length) / j.steps.length) * 100);
    const state = j.error ? `<div class="rag-err">Failed at “${esc(j.steps[j.step])}”: ${esc(j.error)}</div>
        <div><button class="btn sm primary" data-rag-retry='${esc(JSON.stringify({ name: j.name, path: j.path, profileDir: j.profileDir || "" }))}'>Retry</button></div>`
      : j.done ? `<div class="small">${ok(true)} Created. The first update is indexing it now.</div>`
      : `<div class="small"><span class="dot busy" style="display:inline-block"></span> Step ${j.step + 1} of ${j.steps.length}: ${esc(j.steps[j.step])}${j.note ? ` (${esc(j.note)})` : ""}</div>`;
    return `<div class="acct rag">
      <div class="acct-head"><div style="min-width:0"><div class="who">${esc(j.name)}</div><div class="meta path">${esc(j.path)}</div></div>
        <div class="chips"><span class="chip">${j.done ? (j.error ? "Failed" : "Ready") : "Creating…"}</span></div></div>
      <div class="meter"><span>Setup</span><div class="track"><div class="fill ${j.error ? "crit" : ""}" style="width:${j.error ? 100 : pct}%"></div></div><span class="pct">${j.error ? "!" : pct + "%"}</span></div>
      ${state}
    </div>`;
  }).join("");
}

function wireJobButtons(root) {
  root.querySelectorAll("[data-rag-retry]").forEach((b) => (b.onclick = async () => {
    b.disabled = true;
    try { toast((await post("/api/rag/create", JSON.parse(b.dataset.ragRetry))).message); }
    catch (e) { toast("Couldn't retry: " + e.message, true); }
    loadRag();
  }));
}

function ragSyncLine(v) {
  const s = v.lastSync;
  if (v.updating || (s && s.running)) return `<span class="status"><span class="dot busy"></span>Updating now…</span>`;
  if (v.queued) return `<span class="status"><span class="dot waiting"></span>Update queued (a session just ended)</span>`;
  if (!s) return `<span class="small">No sync has run yet</span>`;
  return `Last updated <b>${esc(ago(s.start))}</b>${s.seconds != null ? ` <span class="small">(took ${s.seconds}s)</span>` : ""}`;
}

function renderRagPanel() {
  const box = $("ragPanel");
  if (!box || !ragState) return;
  const vs = (ragState.vaults || []).filter((v) => !(ragState.jobs || []).some((j) => !j.done && j.path.toLowerCase() === v.path.toLowerCase()));
  if (!vs.length && !(ragState.jobs || []).length) {
    box.innerHTML = ragState.pipelineInstalled
      ? `<div class="empty-card">No Local RAG vault yet. Create one in <a href="#" id="ragGoSettings">Settings</a>; it gives Claude a searchable memory of your notes and past sessions.</div>`
      : `<div class="empty-card">No Local RAG vault was found. The pipeline runs inside WSL: install it there with <code>install-wsl.sh</code>
          from the gRill package (it sets up <code>~/Work/ClaudeVault/Scripts</code> and the Local-RAG-Win vault), then link an account in <a href="#" id="ragGoSettings">Settings</a>.</div>`;
    $("ragGoSettings").onclick = (e) => { e.preventDefault(); showView("settings"); };
    return;
  }
  box.innerHTML = jobCards() + vs.map((v) => {
    const s = v.lastSync || {};
    const busy = v.updating || s.running;
    const next = v.schedule && v.schedule.next ? `next automatic update ${until(v.schedule.next).replace("resets in", "in")}` : "no automatic schedule";
    return `<div class="acct rag">
      <div class="acct-head">
        <div style="min-width:0"><div class="who">${esc(v.name)}</div><div class="meta path">${esc(v.path)}</div></div>
        <div class="chips">${v.wsl ? `<span class="chip" title="The vault and its pipeline run in WSL">WSL · ${esc(v.wsl.distro)}</span>` : ""}${v.profiles.length > 1 ? `<span class="chip">Shared</span>` : ""}<span class="chip">${esc(v.mcpName)}</span><span class="chip">${fmtNum(v.notes)} notes</span></div>
      </div>
      <div class="running-count">${ragSyncLine(v)} · <span class="small">${esc(next)}</span></div>
      ${v.wsl && !v.wsl.running ? `<div class="small">WSL (${esc(v.wsl.distro)}) isn't running: showing the last known status. Update now starts it.</div>` : ""}
      ${!v.exists ? `<div class="rag-err">The vault folder doesn't exist yet: ${esc(v.path)}</div>` : ""}
      ${v.watcherRunning === false ? `<div class="small">${v.launchAgent && v.launchAgent.installed
        ? `The vault watcher isn't running in WSL (scheduled task ${esc(v.launchAgent.label)} starts it at logon). Notes are re-indexed only by Update now until then.`
        : "No vault watcher is set up: notes are re-indexed only by Update now."}
        <button class="btn sm" data-rag-agent="${esc(v.path)}">${v.launchAgent && v.launchAgent.installed ? "Start watcher" : "Set up watcher"}</button></div>` : ""}
      ${s.summary && s.summary.length && !busy ? `<ul class="rag-sum">${s.summary.map((l) => `<li>${esc(l)}</li>`).join("")}</ul>` : ""}
      ${s.errors && s.errors.length ? `<div class="rag-err">${s.errors.map(esc).join("<br>")}</div>` : ""}
      <div class="small">Used by: ${v.profiles.length ? v.profiles.map((p) => `<span class="chip">${esc(p.name)} · ${esc(p.identity)}</span>`).join(" ") : "no Claude account. Link one in Settings"}</div>
      <div class="small" title="${esc((v.importDirs || []).join("\n"))}">Imports sessions from: ${esc((v.importDirs || []).map(ragDirLabel).join(", ") || "no account")}${ragState.updateOnSessionEnd ? " · updates when a linked session ends" : ""}</div>
      <div class="row-actions">
        <button class="btn sm primary" data-rag-update="${esc(v.path)}" ${busy || !v.syncable ? "disabled" : ""}>${busy ? "Updating…" : "Update now"}</button>
        <button class="btn sm" data-rag-open="${esc(v.path)}">Open vault</button>
        <button class="btn sm" data-rag-log="${esc(v.path)}">View log</button>
      </div>
    </div>`;
  }).join("");
  wireJobButtons(box);
  box.querySelectorAll("[data-rag-update]").forEach((b) => (b.onclick = async () => {
    b.disabled = true; b.textContent = "Updating…";
    try { toast((await post("/api/rag/update", { path: b.dataset.ragUpdate })).message); }
    catch (e) { toast("Couldn't update: " + e.message, true); }
    for (const ms of [2000, 6000, 15000, 30000, 60000]) setTimeout(loadRag, ms);
  }));
  box.querySelectorAll("[data-rag-agent]").forEach((b) => (b.onclick = async () => {
    b.disabled = true;
    try { toast((await post("/api/rag/agent", { path: b.dataset.ragAgent })).message); }
    catch (e) { toast("Couldn't start the watcher: " + e.message, true); }
    setTimeout(loadRag, 3000);
  }));
  const api = native();
  box.querySelectorAll("[data-rag-open]").forEach((b) => (b.onclick = () => api ? api.open_path(b.dataset.ragOpen) : toast(b.dataset.ragOpen)));
  box.querySelectorAll("[data-rag-log]").forEach((b) => (b.onclick = () => {
    const v = (ragState.vaults || []).find((x) => x.path === b.dataset.ragLog);
    const p = v && v.logPath;
    if (p) api ? api.open_path(p) : toast(p);
  }));
}

// ---------------- Settings: which RAG each Claude account uses
function ragSettingsHtml() {
  return `<div class="card" id="ragSettings"><div class="empty">Loading Local RAG…</div></div>`;
}

function renderRagSettings() {
  const el = $("ragSettings");
  if (!el || !ragState) return;
  const vs = ragState.vaults || [];
  const using = {};
  for (const v of vs) for (const p of v.profiles) using[p.dir.toLowerCase()] = v.path;
  el.innerHTML = `
    <h3>Local RAG</h3>
    <p class="hint">Choose which Local RAG vault each Claude account can search. Pick the same vault for several accounts to <b>share</b> it,
      or different vaults to keep them <b>separate</b> (for example, keep work notes out of your personal vault).
      A vault imports the sessions listed under “Imports sessions from” on the Local RAG page (its <code>vault.json</code> in WSL).</p>
    <table class="stable"><thead><tr><th>Claude account</th><th>Uses Local RAG</th></tr></thead><tbody>
      ${ragState.profiles.map((p) => `<tr>
        <td><b>${esc(p.name)}</b> <span class="small">${esc(p.identity)}</span></td>
        <td><select data-rag-link="${esc(p.dir)}">
          <option value="">Off</option>
          ${vs.map((v) => `<option value="${esc(v.path)}" ${using[p.dir.toLowerCase()] === v.path ? "selected" : ""}>${esc(v.name)}</option>`).join("")}
        </select></td></tr>`).join("")}
    </tbody></table>
    <label class="check"><input type="checkbox" id="ragAuto" ${ragState.updateOnSessionEnd ? "checked" : ""}>
      Update an account's vault when one of its Claude sessions stops or closes</label>
    ${jobCards() ? `<div class="accounts">${jobCards()}</div>` : ""}
    <p class="small">Pipeline folder${ragState.distro ? ` (WSL ${esc(ragState.distro)})` : ""}: <code>${esc(ragState.scripts)}</code>${ragState.venvReady ? "" : ` · ${ok(false)} not set up yet: run <code>install-wsl.sh</code> from the gRill package inside WSL`}</p>
    <details class="add-profile" ${ragState.venvReady ? "" : "hidden"}>
      <summary>Create a new vault</summary>
      <p class="hint">Adds a vault that shares the pipeline (same code, Python environment and embedding model) with its own notes,
        index, MCP search tool and watcher (a scheduled task, starts at logon), all inside WSL. Give a Linux folder (<code>/home/…</code>) or a <code>\\wsl.localhost\…</code> one.
        Which accounts' sessions it imports is set by <code>sessionDirs</code> in its <code>vault.json</code>.</p>
      <div class="grid2">
        <label class="field">Name<input id="nvName" placeholder="Work RAG"></label>
        <label class="field">Folder (new or empty)<div class="hrow"><input id="nvPath" placeholder="${esc(ragVaultParent())}/Work-RAG"><button class="btn" id="nvBrowse">Browse…</button></div></label>
      </div>
      <label class="field">Link to account
        <select id="nvProfile"><option value="">None for now</option>${ragState.profiles.map((p) => `<option value="${esc(p.dir)}">${esc(p.name)}: ${esc(p.identity)}</option>`).join("")}</select>
      </label>
      <button class="btn primary" id="nvCreate">Create vault</button>
    </details>`;
  el.querySelectorAll("[data-rag-link]").forEach((s) => (s.onchange = async () => {
    s.disabled = true;
    try { toast((await post("/api/rag/link", { profileDir: s.dataset.ragLink, path: s.value })).message); }
    catch (e) { toast("Couldn't change: " + e.message, true); }
    await loadRag();
  }));
  wireJobButtons(el);
  const api = native();
  $("ragAuto").onchange = async (e) => {
    try { await post("/api/settings", { settings: { ragUpdateOnSessionEnd: e.target.checked } }); toast("Saved"); loadRag(); }
    catch (err) { toast(err.message, true); }
  };
  $("nvBrowse").onclick = async () => { if (api) { const p = await api.pick_folder(ragVaultParentWin()); if (p) $("nvPath").value = p; } };
  $("nvCreate").onclick = async () => {
    try {
      const r = await post("/api/rag/create", { name: $("nvName").value.trim() || $("nvName").placeholder,
        path: $("nvPath").value.trim() || $("nvPath").placeholder, profileDir: $("nvProfile").value });
      toast(r.message);
      loadRag();
    } catch (e) { toast("Couldn't create: " + e.message, true); }
  };
}

// Linux parent folder for new vaults (next to the first vault, else next to the pipeline folder).
function ragVaultParent() {
  const v = ragState && ragState.vaults && ragState.vaults[0];
  if (v && v.linuxPath) return v.linuxPath.replace(/\/[^/]+$/, "");
  if (ragState && ragState.scripts && ragState.scripts.startsWith("/")) return ragState.scripts.replace(/\/[^/]+$/, "");
  return "~/Work/ClaudeVault";
}

// The same folder as Windows sees it (for the folder picker).
function ragVaultParentWin() {
  const v = ragState && ragState.vaults && ragState.vaults[0];
  return v ? v.path.replace(/\\[^\\]+$/, "") : "";
}

// "C:\Users\me\.claude-work\projects (Work account)" -> "Work account"; "/home/me/.claude/projects" -> ".claude (WSL)"
function ragDirLabel(d) {
  const m = String(d).match(/\(([^)]+)\)\s*$/);
  if (m) return m[1];
  const parts = String(d).replace(/[\\/]projects\/?$/, "").split(/[\\/]/);
  return (parts.pop() || d) + (String(d).startsWith("/") ? " (WSL)" : "");
}
