"use strict";
// Settings view: per-computer setup (claude path, account profiles incl. WSL ones + sign-in, labels, where
// sessions open, start with Windows, notifications, Copilot profiles). Sign-in always happens in the tool's own login flow;
// no passwords pass through here.

let cfg = null;          // last payload from GET /api/settings
let draft = null;        // editable copy of cfg.settings
const LABEL_CHOICES = ["Personal", "Work", "School"];

async function loadSettings(withTools = true) {
  try {
    cfg = await (await fetch("/api/settings" + (withTools ? "?tools=1" : ""), { cache: "no-store" })).json();
  } catch (e) {
    $("settingsRoot").innerHTML = `<div class="banner">Couldn't load settings.</div>`;
    return;
  }
  draft = JSON.parse(JSON.stringify(cfg.settings));
  renderSettings();
}

const ok = (b) => `<span class="ok ${b ? "yes" : "no"}">${b ? "✓" : "✗"}</span>`;
const tilde = (p) => (cfg && p && p.toLowerCase().startsWith(cfg.paths.home.toLowerCase()) ? "~" + p.slice(cfg.paths.home.length) : p);
let wslDetected = null; // result of Detect for the WSL option in Add account

function setupChecks() {
  const claude = cfg.tools?.claude || { path: cfg.detectedClaude };
  const wslClaude = cfg.profiles.find((p) => p.wsl && p.wsl.claude);
  return [
    [!!claude.path || !!wslClaude, "Claude Code is installed", claude.path ? `${claude.version || ""} ${claude.path}`
      : wslClaude ? `In WSL ${wslClaude.wsl.distro}: ${wslClaude.wsl.claude}` : "Install Claude Code (on Windows, or inside WSL: curl -fsSL https://claude.ai/install.sh | bash), or set its location below"],
    [cfg.requirements.pywinpty, "In-app session tabs (pywinpty)", cfg.requirements.pywinpty ? "Ready" : "Run Install.ps1 in the app folder (or: python -m pip install --user pywinpty)"],
    [cfg.profiles.some((p) => p.signedIn), "At least one Claude account signed in", cfg.profiles.filter((p) => p.signedIn).map((p) => p.identity).join(", ") || "Use “Sign in” under Claude accounts"],
  ];
}

function renderSettings() {
  const s = draft;
  const checks = setupChecks();
  const allGood = checks.every((c) => c[0]);
  const others = (cfg.accounts || []).filter((a) => a.provider !== "Anthropic" && a.identity && !/unknown/.test(a.identity));
  const tools = Object.entries(cfg.tools || {}).filter(([k]) => k !== "claude");
  const hasWt = !!(cfg.tools && cfg.tools.wt && cfg.tools.wt.path);

  $("settingsRoot").innerHTML = `
    <div class="settings-head">
      <div><h2>Settings</h2><p class="hint">Saved for this PC only: <code>${esc(tilde(cfg.paths.settings))}</code></p></div>
      <div class="hrow"><button class="btn" id="sReload">Re-detect</button><button class="btn primary" id="sSave">Save settings</button></div>
    </div>

    ${cfg.firstRun || !allGood ? `<div class="card welcome">
      <h3>${cfg.firstRun ? "Welcome, let's set up gRill on this PC" : "Setup checklist"}</h3>
      <ul class="checks">${checks.map(([b, t, d]) => `<li>${ok(b)} <b>${esc(t)}</b> <span class="small">${esc(d)}</span></li>`).join("")}</ul>
      ${cfg.firstRun ? `<p class="hint">Review the settings below, then press <b>Save settings</b>.</p>` : ""}
    </div>` : ""}

    <div class="card">
      <h3>Claude Code program (Windows)</h3>
      <label class="field"><span>Location of <code>claude.exe</code></span>
        <div class="hrow">
          <input id="sClaudePath" value="${esc(s.claudePath)}" placeholder="${esc(cfg.detectedClaude || "Not found. Browse to the claude program")}">
          <button class="btn" id="sClaudeBrowse">Browse…</button>
        </div>
      </label>
      <p class="hint">Leave empty to auto-detect (PATH, <code>~\\.local\\bin</code>, npm). Accounts inside WSL use the Claude Code installed in that distro (found with Detect). ${cfg.tools?.claude?.path ? `Using ${ok(true)} <code>${esc(cfg.tools.claude.path)}</code> ${esc(cfg.tools.claude.version || "")}` : `${ok(false)} Claude Code for Windows not found (fine if you only use it in WSL).`}</p>
    </div>

    <div class="card">
      <h3>Claude accounts</h3>
      <p class="hint">Each account lives in its own config folder (<code>CLAUDE_CONFIG_DIR</code>), so a personal and a work account can run side by side.
        <b>Sign in</b> opens Claude Code's own browser login. gRill never asks for or stores passwords or tokens.
        The ticked account is picked first when you start a new session.</p>
      <table class="stable">
        <thead><tr><th title="Used for new sessions">New sessions</th><th>Profile</th><th>Signed in as</th><th>Label</th><th>Folder</th><th></th></tr></thead>
        <tbody>
        ${cfg.profiles.map((p) => `<tr>
          <td><input type="radio" name="defProf" value="${esc(p.dir)}" aria-label="Use ${esc(p.name)} for new sessions"
            ${(cfg.settings.defaultProfile ? cfg.settings.defaultProfile === p.dir : p.isDefault) ? "checked" : ""}></td>
          <td>${p.isDefault ? "<b>Default</b>" : p.saved ? `<input class="pname" data-dir="${esc(p.dir)}" value="${esc(p.name)}">` : `<b>${esc(p.name)}</b> <span class="small">(auto-found)</span>`}
            <div class="small">${p.wsl ? `WSL · ${esc(p.wsl.distro)}${p.offline ? " · not running (last known)" : ""}` : "Windows"}</div></td>
          <td>${p.signedIn ? `${ok(true)} ${esc(p.identity)}<div class="small">${esc([p.plan && p.plan + " plan", p.org && !/'s Organization$/.test(p.org) ? p.org : null].filter(Boolean).join(" · "))}</div>` : `${ok(false)} <span class="small">Not signed in</span>`}</td>
          <td>${p.signedIn ? labelInput(p.identity, p.label) : ""}</td>
          <td><span class="path" title="${esc(p.dir)}">${p.wsl ? esc(p.wsl.linuxDir || p.wsl.configDir || p.wsl.home + "/.claude") : esc(tilde(p.dir))}</span>${p.wsl && !p.wsl.claude ? `<div class="small">${ok(false)} claude not installed in this distro</div>` : ""}</td>
          <td class="row-actions">
            <button class="btn sm ${p.signedIn ? "" : "primary"}" data-login="${esc(p.dir)}">${p.signedIn ? "Switch account" : "Sign in"}</button>
            ${p.saved ? `<button class="btn sm danger" data-remove="${esc(p.dir)}" title="Remove from the list (the folder is kept)">Remove</button>` : ""}
          </td></tr>`).join("")}
        </tbody>
      </table>
      <details class="add-profile" ${cfg.profiles.length < 2 ? "open" : ""}>
        <summary>Add another account (for example a work account, or Claude Code inside WSL)</summary>
        <fieldset class="radios"><legend>Where does Claude Code run for this account?</legend>
          <label><input type="radio" name="apKind" value="win" checked> <b>Windows</b> <span class="small">Claude Code for Windows</span></label>
          <label><input type="radio" name="apKind" value="wsl"> <b>WSL (Linux)</b> <span class="small">Claude Code installed inside a WSL distro</span></label>
        </fieldset>
        <div class="grid2">
          <label class="field">Name<input id="apName" placeholder="Work"></label>
          <label class="field" id="apDirBox">Config folder
            <div class="hrow"><input id="apDir" placeholder="${esc(cfg.paths.home)}\\.claude-work"><button class="btn" id="apBrowse">Browse…</button></div>
          </label>
          <div id="apWslBox" hidden>
            <label class="field">WSL distro
              <div class="hrow"><select id="apDistro"><option value="">Loading…</option></select><button class="btn" id="apDetect" type="button">Detect</button></div>
            </label>
            <p class="small" id="apWslInfo">Press Detect: it starts the distro if needed and finds your Linux user and Claude Code.</p>
            <label class="field">Config folder in WSL
              <input id="apCfgDir" placeholder="~/.claude">
              <span class="small">Each Claude account needs its own folder (<code>CLAUDE_CONFIG_DIR</code>). The first WSL account uses <code>~/.claude</code>; another one (e.g. Work) uses <code>~/.claude-work</code>.</span>
            </label>
          </div>
        </div>
        <fieldset class="radios" id="apRagBox"><legend>Local RAG for this account</legend>
          <label><input type="radio" name="apRag" value="none" checked> <b>No Local RAG</b></label>
          ${((ragState && ragState.vaults) || []).map((v) => `<label><input type="radio" name="apRag" value="use:${esc(v.path)}"> <b>Use “${esc(v.name)}”</b> <span class="small">${esc(tilde(v.path))}</span></label>`).join("")}
          ${ragState && ragState.venvReady ? `<label><input type="radio" name="apRag" value="new"> <b>Create a new vault</b> <span class="small">keeps this account's notes and sessions separate</span></label>
          <div class="grid2" id="apRagNew" hidden>
            <label class="field">Vault name<input id="apRagName" placeholder="Work RAG"></label>
            <label class="field">Vault folder (new or empty)
              <div class="hrow"><input id="apRagPath" placeholder="${esc(defaultVaultParent())}/Work-RAG"><button class="btn" id="apRagBrowse">Browse…</button></div>
            </label>
          </div>` : ""}
        </fieldset>
        <button class="btn primary" id="apAdd">Add &amp; sign in</button>
      </details>
    </div>

    ${typeof ragSettingsHtml === "function" ? ragSettingsHtml() : ""}

    ${typeof chatSettingsHtml === "function" ? chatSettingsHtml() : ""}

    <div class="card">
      <h3>GitHub Copilot CLI profiles</h3>
      <p class="hint">Each profile is its own <code>COPILOT_HOME</code> folder with its own GitHub sign-in, and shows up in New session.
        The default profile (<code>~/.copilot</code>) can use your <code>gh</code> sign-in; another profile signs in first when you start it.
        Profiles run Copilot inside WSL (the distro of your first WSL Claude account) unless you pick Windows.</p>
      <table class="stable"><thead><tr><th>Name</th><th>Runs in</th><th>COPILOT_HOME</th><th>Signed in as</th><th></th></tr></thead><tbody id="cpRows">
        ${(s.copilotProfiles || []).map((p, i) => {
          const live = ((state && state.copilotProfiles) || []).find((x) => x.name === p.name);
          const where = p.distro === "windows" ? "Windows" : "WSL" + ((live && live.distro) || p.distro ? " · " + esc((live && live.distro) || p.distro) : "");
          return `<tr><td><b>${esc(p.name)}</b></td><td class="small">${where}</td><td><span class="path">${esc(p.home)}</span></td>
            <td class="small">${live && live.login ? esc(live.login) + (live.viaGh ? " (gh sign-in)" : "") : "not signed in"}</td>
            <td class="row-actions">${p.home === "~/.copilot" ? "" : `<button class="btn sm danger" data-cp-remove="${i}" title="Remove from the list (the folder is kept)">Remove</button>`}</td></tr>`;
        }).join("")}
      </tbody></table>
      <div class="grid2">
        <label class="field">Name<input id="cpName" placeholder="Work"></label>
        <label class="field">Folder<input id="cpHome" placeholder="~/.copilot-work"></label>
        <label class="field">Runs in<select id="cpWhere"><option value="">WSL</option><option value="windows">Windows</option></select></label>
      </div>
      <div><button class="btn" id="cpAdd">Add Copilot profile</button></div>
    </div>

    ${others.length ? `<div class="card">
      <h3>Other accounts</h3>
      <p class="hint">Found from other AI tools on this PC. Sign in or out of these in the tools themselves.</p>
      <table class="stable"><thead><tr><th>Tool</th><th>Account</th><th>Label</th></tr></thead><tbody>
        ${others.map((a) => `<tr><td>${esc(a.profileName || a.product)}</td><td>${esc(a.identity)}</td><td>${labelInput(a.identity, a.label)}</td></tr>`).join("")}
      </tbody></table>
    </div>` : ""}

    <div class="card">
      <h3>Sessions</h3>
      <fieldset class="radios"><legend>Open resumed and new sessions</legend>
        ${[["app", "Inside this app", "a tab next to Dashboard"],
           ["tab", hasWt ? "Windows Terminal tab" : "Windows Terminal tab (not installed: opens a new window)", "a new tab in your most recent Windows Terminal window"],
           ["window", "New window", "a new console window"]].map(([v, t, d]) =>
          `<label><input type="radio" name="openIn" value="${v}" ${s.openSessionsIn === v ? "checked" : ""}> <b>${t}</b> <span class="small">${d}</span></label>`).join("")}
      </fieldset>
      <label class="field">Default folder for new sessions
        <div class="hrow"><input id="sDefaultFolder" value="${esc(s.defaultFolder)}" placeholder="Most recent session folder"><button class="btn" id="sFolderBrowse">Browse…</button></div>
      </label>
      <label class="check"><input type="checkbox" id="sAutoResume" ${s.autoResume ? "checked" : ""}> Reopen the sessions that were open when the app closed (otherwise they're listed under “From last time”)</label>
    </div>

    <div class="card">
      <h3>When a session needs you</h3>
      <p class="hint">Orange = a Claude session needs your input, green = it finished and you haven't looked yet. When the app isn't in front:</p>
      <label class="check"><input type="checkbox" id="sNotify" ${s.notifications ? "checked" : ""}> Show a Windows notification</label>
      <label class="check"><input type="checkbox" id="sBounce" ${s.dockBounce ? "checked" : ""}> Flash the taskbar button</label>
      <p class="small">Notifications come from gRill's tray icon. If they don't show, check Windows Settings → System → Notifications (and Do not disturb / Focus).</p>
    </div>

    <div class="card">
      <h3>Phone alerts (ntfy)</h3>
      <p class="hint">Free, no account: install the <b>ntfy</b> app on your phone and subscribe to the topic below. gRill posts a short message to it when a session needs you.</p>
      <label class="check"><input type="checkbox" id="sPhone" ${s.phoneAlerts ? "checked" : ""}> Send phone alerts</label>
      <label class="field">Topic
        <div class="hrow"><input id="sNtfyTopic" value="${esc(s.ntfyTopic)}" placeholder="click New random topic" spellcheck="false" autocomplete="off">
          <button class="btn" id="sNtfyNew" type="button">New random topic</button><button class="btn" id="sNtfyCopy" type="button">Copy</button></div>
      </label>
      <p class="small" id="sNtfySaved">${s.ntfyTopic ? `Sending to: <code>${esc(s.ntfyServer.replace(/^https?:\/\//, ""))}/${esc(s.ntfyTopic)}</code> (saved)` : "No topic saved yet."}</p>
      <p class="small">Anyone who knows the topic name can read these alerts, so a long random one is safer. In the ntfy app: + → this topic.
        The app then lists it as <code>${esc((s.ntfyServer || "https://ntfy.sh").replace(/^https?:\/\//, ""))}/&lt;topic&gt;</code>: that's server + topic, which is right.</p>
      <label class="field">Server <input id="sNtfyServer" value="${esc(s.ntfyServer)}" placeholder="https://ntfy.sh" spellcheck="false"></label>
      <div class="checks-row">
        <span class="small">Send when:</span>
        <label class="check"><input type="checkbox" id="sPhoneInput" ${s.phoneOnInput ? "checked" : ""}> a session needs input</label>
        <label class="check"><input type="checkbox" id="sPhoneDone" ${s.phoneOnDone ? "checked" : ""}> a session finishes</label>
        <label class="check"><input type="checkbox" id="sPhoneLimit" ${s.phoneOnLimit ? "checked" : ""}> a plan limit is close</label>
      </div>
      <fieldset class="radios"><legend>Only when</legend>
        <label><input type="radio" name="phoneWhen" value="away" ${s.phoneWhen !== "always" ? "checked" : ""}> <b>gRill isn't in front</b> <span class="small">(you're away from the PC)</span></label>
        <label><input type="radio" name="phoneWhen" value="always" ${s.phoneWhen === "always" ? "checked" : ""}> <b>Always</b></label>
      </fieldset>
      <fieldset class="radios"><legend>Detail</legend>
        <label><input type="radio" name="phoneDetail" value="short" ${s.phoneDetail !== "name" ? "checked" : ""}> <b>Short</b> <span class="small">“Work session needs your input”</span></label>
        <label><input type="radio" name="phoneDetail" value="name" ${s.phoneDetail === "name" ? "checked" : ""}> <b>With session name</b> <span class="small">“Work: PETS needs your input” (the name passes through ntfy's server)</span></label>
      </fieldset>
      <div class="hrow" style="flex-wrap:wrap"><button class="btn" id="sPhoneTest" type="button">Send test alert</button>
        <button class="btn" id="sPhoneCheck" type="button" title="Opens what ntfy received for this topic in the last hour">Check what ntfy received</button></div>
      <p class="small">Test didn't arrive? <b>Check what ntfy received</b>: if the message is listed there, gRill's part worked and the phone is holding it back
        (allow notifications for the ntfy app, Do not disturb / Focus, and on Android turn off battery optimisation for ntfy and use instant delivery).</p>
    </div>

    <div class="card">
      <h3>Plan limits and system tray</h3>
      <label class="field inline">Warn when an account reaches <input type="number" id="sLimitWarn" min="0" max="100" value="${esc(s.limitWarnPct)}"> % of a plan limit</label>
      <p class="small">One Windows notification per limit (5-hour, weekly, monthly spend; also to your phone if phone alerts are on), naming another signed-in account that still has room. The New session dialog shows the same hint. 0 turns it off. gRill never switches accounts for you.</p>
      <label class="check"><input type="checkbox" id="sMenuBar" ${s.menuBar ? "checked" : ""}> Show gRill in the system tray (sessions waiting for you, plan usage)</label>
      <p class="small">New tray icons start hidden under <b>^</b> next to the clock: drag the gRill icon onto the taskbar to keep it visible. Hover it for the details, right-click for the menu.</p>
    </div>

    <div class="card">
      <h3>App</h3>
      <label class="check"><input type="checkbox" id="sStartup" ${cfg.startAtLogin ? "checked" : ""}> Start gRill with Windows</label>
      <label class="field inline">Refresh every <input type="number" id="sRefresh" min="2" max="60" value="${esc(s.refreshSeconds)}"> seconds</label>
    </div>

    ${tools.length ? `<div class="card">
      <h3>Other tools on this PC</h3>
      <ul class="checks">${tools.map(([, t]) => `<li>${ok(!!t.path)} <b>${esc(t.name)}</b> <span class="small">${esc(t.path || "not installed")}</span></li>`).join("")}</ul>
    </div>` : ""}

    <div class="card">
      <h3>This app</h3>
      <p class="small">Version <b>${esc(cfg.app.version)}</b> · installed in <code>${esc(tilde(cfg.app.folder))}</code><br>
        Your settings, session names and saved choices are kept on this PC in <code>${esc(tilde(cfg.paths.data))}</code>, not in the app folder,
        so updating the app only replaces its code.</p>
      <div class="pkg-actions">
        <div><button class="btn primary" id="pkgExport">Copy app to another PC…</button>
          <p class="hint">Saves <b>gRill-win-${esc(cfg.app.version)}.zip</b> (code only, nothing personal) to a folder you pick.
            On the other PC: unzip it and run <code>Install.ps1</code>. Instructions are inside.</p></div>
        <div><button class="btn" id="pkgUpdate">Update from package…</button>
          <p class="hint">Pick a newer AgentDashboard zip. The code is replaced, any new packages are installed, and your settings stay as they are.</p></div>
      </div>
      <div class="hrow" style="flex-wrap:wrap"><button class="btn sm" id="sOpenData">Open data folder</button><button class="btn sm" id="sOpenApp">Open app folder</button></div>
    </div>`;

  // ---- wiring
  if (typeof renderRagSettings === "function") { renderRagSettings(); loadRag(); }
  if (typeof renderChatSettings === "function") renderChatSettings();
  const api = native();
  const pick = async (input, start) => {
    if (!api) return toast("Browsing is only available in the app window", true);
    const p = await api.pick_folder(start || $(input).value || cfg.paths.home);
    if (p) $(input).value = p;
  };
  $("sSave").onclick = saveSettings;
  $("sReload").onclick = () => loadSettings(true);
  $("sClaudeBrowse").onclick = async () => {
    if (!api) return toast("Browsing is only available in the app window", true);
    const p = await api.pick_file(cfg.paths.home + "\\.local\\bin");
    if (p) $("sClaudePath").value = p;
  };
  $("sFolderBrowse").onclick = () => pick("sDefaultFolder");
  $("apBrowse").onclick = () => pick("apDir", cfg.paths.home);
  $("apName").oninput = () => {
    const raw = $("apName").value.trim();
    const slug = raw.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
    $("apDir").placeholder = `${cfg.paths.home}\\.claude-${slug || "work"}`;
    $("apCfgDir").placeholder = wslSuggest();
    if ($("apRagName")) {
      $("apRagName").placeholder = `${raw || "Work"} RAG`;
      $("apRagPath").placeholder = `${defaultVaultParent()}/${(raw || "Work").replace(/[^A-Za-z0-9]+/g, "-")}-RAG`;
    }
  };
  document.querySelectorAll('input[name="apRag"]').forEach((r) => (r.onchange = () => {
    if ($("apRagNew")) $("apRagNew").hidden = r.value !== "new" || !r.checked;
  }));
  if ($("apRagBrowse")) $("apRagBrowse").onclick = () => pick("apRagPath", defaultVaultParent());
  $("apAdd").onclick = addProfile;
  document.querySelectorAll('input[name="apKind"]').forEach((r) => (r.onchange = () => {
    const isWsl = (document.querySelector('input[name="apKind"]:checked') || {}).value === "wsl";
    $("apWslBox").hidden = !isWsl;
    $("apDirBox").hidden = isWsl;
    if (isWsl) loadDistros();
  }));
  $("apDistro").onchange = () => { wslDetected = null; $("apWslInfo").textContent = "Press Detect for this distro."; };
  $("apDetect").onclick = detectWsl;
  $("cpAdd").onclick = () => {
    const name = $("cpName").value.trim(), home = $("cpHome").value.trim() || $("cpHome").placeholder;
    if (!name) return toast("Give the Copilot profile a name", true);
    collect();
    const where = $("cpWhere").value;
    draft.copilotProfiles = [...(draft.copilotProfiles || []), where ? { name, home, distro: where } : { name, home }];
    saveSettings();
  };
  document.querySelectorAll("[data-cp-remove]").forEach((b) => (b.onclick = () => {
    collect();
    draft.copilotProfiles = draft.copilotProfiles.filter((_, i) => i !== +b.dataset.cpRemove);
    saveSettings();
  }));
  $("sOpenData").onclick = () => api ? api.open_path(cfg.paths.data) : toast(cfg.paths.data);
  $("sOpenApp").onclick = () => api ? api.open_path(cfg.app.folder) : toast(cfg.app.folder);
  $("pkgExport").onclick = async () => {
    if (!api) return toast("Only available in the app window", true);
    const dest = await api.pick_folder(cfg.paths.home + "\\Desktop");
    if (!dest) return;
    try {
      const r = await post("/api/package/export", { dest });
      toast(r.message);
      api.open_path(dest);
    } catch (e) { toast("Couldn't create the package: " + e.message, true); }
  };
  $("pkgUpdate").onclick = async () => {
    if (!api) return toast("Only available in the app window", true);
    const zip = await api.pick_zip("");
    if (!zip) return;
    const b = $("pkgUpdate");
    b.disabled = true; b.textContent = "Updating…";
    try {
      const r = await post("/api/package/update", { zip });
      const live = [...terms.values()].filter((t) => !t.ended).length;
      if (confirm(`${r.message}\n\nRestart gRill now?` + (live ? `\n\n${live} session(s) running inside the app will be stopped (you can resume them).` : ""))) {
        api.restart();
      } else {
        toast("Updated. The new version starts next time you open the app.");
      }
    } catch (e) { toast("Update failed: " + e.message, true); }
    b.disabled = false; b.textContent = "Update from package…";
  };
  $("sStartup").onchange = async (e) => {
    try { await post("/api/settings", { startAtLogin: e.target.checked }); toast(e.target.checked ? "Will start with Windows" : "Won't start with Windows"); }
    catch (err) { toast(err.message, true); }
  };
  const quick = (id, key, on, off) => ($(id).onchange = async (e) => {
    try { await post("/api/settings", { settings: { [key]: e.target.checked } }); draft[key] = cfg.settings[key] = e.target.checked; toast(e.target.checked ? on : off); }
    catch (err) { toast(err.message, true); }
  });
  quick("sNotify", "notifications", "Notifications on", "Notifications off");
  quick("sBounce", "dockBounce", "Taskbar flashing on", "Taskbar flashing off");
  quick("sMenuBar", "menuBar", "Tray icon on", "Tray icon off");
  // Phone alerts
  const showSaved = () => {
    const t = cfg.settings.ntfyTopic, srv = (cfg.settings.ntfyServer || "https://ntfy.sh").replace(/^https?:\/\//, "");
    $("sNtfySaved").innerHTML = t ? `Sending to: <code>${esc(srv)}/${esc(t)}</code> (saved)` : "No topic saved yet.";
  };
  // Save one key, then take the phone fields from what the server saved, so an older value in this page can't
  // be saved again later by the whole-form Save.
  const saveKey = async (key, val, msg) => {
    try {
      const r = await post("/api/settings", { settings: { [key]: val } });
      for (const k of ["phoneAlerts", "ntfyTopic", "ntfyServer", "phoneOnInput", "phoneOnDone", "phoneOnLimit", "phoneWhen", "phoneDetail"])
        draft[k] = cfg.settings[k] = r.settings[k];
      showSaved();
      if (msg) toast(msg);
      return true;
    } catch (err) { toast(err.message, true); return false; }
  };
  const readable = (t) => !t || !/\d/.test(t) || t.replace(/^grill-/, "").length < 12;
  $("sPhone").onchange = async (e) => {
    if (e.target.checked && !$("sNtfyTopic").value.trim()) {
      $("sNtfyTopic").value = "grill-" + Array.from(crypto.getRandomValues(new Uint8Array(10)), (b) => "abcdefghijkmnpqrstuvwxyz23456789"[b % 32]).join("");
      await saveKey("ntfyTopic", $("sNtfyTopic").value);
    }
    saveKey("phoneAlerts", e.target.checked, e.target.checked ? "Phone alerts on" : "Phone alerts off");
  };
  let topicTimer = null;
  $("sNtfyTopic").oninput = (e) => {  // saves as you type (the Mac only saved on Enter / leaving the box)
    clearTimeout(topicTimer);
    $("sNtfySaved").textContent = "Saving…";
    topicTimer = setTimeout(() => {
      const v = e.target.value.trim();
      if (v && !/^[A-Za-z0-9_-]{1,64}$/.test(v)) { $("sNtfySaved").textContent = "Only letters, numbers, - and _ (up to 64)."; return; }
      saveKey("ntfyTopic", v);
    }, 600);
  };
  $("sNtfyTopic").onchange = (e) => { clearTimeout(topicTimer); saveKey("ntfyTopic", e.target.value.trim(), "Topic saved. Subscribe to it in the ntfy app."); };
  $("sPhoneCheck").onclick = () => {
    const t = cfg.settings.ntfyTopic, srv = (cfg.settings.ntfyServer || "https://ntfy.sh").replace(/\/+$/, "");
    if (!t) return toast("Save a topic first", true);
    const url = `${srv}/${encodeURIComponent(t)}/json?poll=1&since=1h`;
    if (api && api.open_url) api.open_url(url); else window.open(url, "_blank");
  };
  $("sNtfyServer").onchange = (e) => saveKey("ntfyServer", e.target.value.trim(), "Server saved");
  $("sNtfyNew").onclick = (skipAsk) => {
    if (skipAsk !== true && $("sNtfyTopic").value && !confirm("Make a new random topic? Your phone must then subscribe to the new one.")) return;
    $("sNtfyTopic").value = "grill-" + Array.from(crypto.getRandomValues(new Uint8Array(14)), (b) => "abcdefghijkmnpqrstuvwxyz23456789"[b % 32]).join("");
    saveKey("ntfyTopic", $("sNtfyTopic").value, "New topic saved. Subscribe to it in the ntfy app.");
  };
  $("sNtfyCopy").onclick = async () => {
    try { await navigator.clipboard.writeText($("sNtfyTopic").value); toast("Topic copied"); } catch (e) { $("sNtfyTopic").select(); }
  };
  quick("sPhoneInput", "phoneOnInput", "Alerts when a session needs input", "No alerts for input");
  quick("sPhoneDone", "phoneOnDone", "Alerts when a session finishes", "No alerts when finished");
  quick("sPhoneLimit", "phoneOnLimit", "Alerts for plan limits", "No plan-limit alerts");
  document.querySelectorAll('input[name="phoneWhen"], input[name="phoneDetail"]').forEach((r) => (r.onchange = async () => {
    await saveKey(r.name, r.value, r.name === "phoneWhen" ? (r.value === "always" ? "Phone alerts: always" : "Phone alerts: only when gRill isn't in front")
      : (r.value === "name" ? "Alerts include the session name" : "Short alerts (no session names)"));
    // session names (often project names) on a guessable topic can be read by anyone: offer a random one
    if (r.name === "phoneDetail" && r.value === "name" && readable(cfg.settings.ntfyTopic) &&
        confirm("Your topic looks easy to guess, and alerts will now carry session names.\n\nMake a new random topic? (Your phone must then subscribe to the new one.)"))
      $("sNtfyNew").onclick(true);
  }));
  $("sPhoneTest").onclick = async (e) => {
    e.target.disabled = true;
    try { toast((await post("/api/phone/test", { ntfyTopic: $("sNtfyTopic").value.trim(), ntfyServer: $("sNtfyServer").value.trim() })).message); }
    catch (err) { toast(err.message, true); }
    e.target.disabled = false;
  };
  $("sLimitWarn").onchange = async (e) => {
    const v = Math.max(0, Math.min(100, Math.round(+e.target.value || 0)));
    e.target.value = v;
    try { await post("/api/settings", { settings: { limitWarnPct: v } }); draft.limitWarnPct = cfg.settings.limitWarnPct = v; toast(v ? `Warns at ${v}%` : "Limit warnings off"); }
    catch (err) { toast(err.message, true); }
  };
  quick("sAutoResume", "autoResume", "Sessions reopen at start", "Sessions are listed under “From last time”");
  document.querySelectorAll("[data-login]").forEach((b) => (b.onclick = () => signIn(b.dataset.login)));
  document.querySelectorAll("[data-remove]").forEach((b) => (b.onclick = () => {
    if (!confirm("Remove this profile from gRill?\n\nIts folder and sign-in are kept on disk; it just won't be listed (unless its folder is named .claude-*).")) return;
    collect();
    draft.claudeProfiles = draft.claudeProfiles.filter((p) => p.dir !== b.dataset.remove);
    saveSettings();
  }));
}

function labelInput(identity, label) {
  return `<input class="label-in" list="labelChoices" data-identity="${esc(identity)}" value="${esc(label || "")}" size="10">
    <datalist id="labelChoices">${LABEL_CHOICES.map((l) => `<option value="${l}">`).join("")}</datalist>`;
}

function collect() {
  const s = draft;
  s.claudePath = $("sClaudePath").value.trim();
  s.defaultFolder = $("sDefaultFolder").value.trim();
  s.refreshSeconds = +$("sRefresh").value || 4;
  s.openSessionsIn = (document.querySelector('input[name="openIn"]:checked') || {}).value || "app";
  if ($("sNtfyTopic")) { s.ntfyTopic = $("sNtfyTopic").value.trim(); s.ntfyServer = $("sNtfyServer").value.trim() || "https://ntfy.sh"; }
  document.querySelectorAll(".label-in").forEach((i) => {
    const id = i.dataset.identity.toLowerCase();
    if (i.value.trim()) s.labels[id] = i.value.trim(); else delete s.labels[id];
  });
  const def = document.querySelector('input[name="defProf"]:checked');
  if (def) s.defaultProfile = def.value;
  // keep names of saved profiles
  document.querySelectorAll(".pname").forEach((i) => {
    const p = s.claudeProfiles.find((x) => x.dir === i.dataset.dir);
    if (p) p.name = i.value.trim() || p.name;
  });
  return s;
}

async function saveSettings() {
  try {
    cfg = await post("/api/settings", { settings: collect() });
    cfg.tools = cfg.tools || (await (await fetch("/api/settings?tools=1")).json()).tools;
    draft = JSON.parse(JSON.stringify(cfg.settings));
    renderSettings();
    setPollSeconds(cfg.settings.refreshSeconds);
    toast("Settings saved");
    poll();
  } catch (e) { toast("Couldn't save: " + e.message, true); }
}

// Suggested parent folder for new vaults: next to the existing vault(s), else ~/ClaudeVault.
function defaultVaultParent() {
  if (typeof ragVaultParent === "function") return ragVaultParent();
  const v = ragState && ragState.vaults && ragState.vaults[0];
  if (v) return v.path.replace(/\/[^/]+$/, "");
  if (ragState && ragState.scripts) return ragState.scripts.replace(/\/[^/]+$/, "");
  return cfg ? cfg.paths.home + "/ClaudeVault" : "";
}

function wslProfiles() { return ((cfg && cfg.profiles) || []).filter((p) => p.wsl); }

// the first WSL account of a Linux user is ~/.claude; later ones need their own folder
function wslSuggest() {
  const slug = ($("apName") && $("apName").value.trim().toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "")) || "work";
  return wslProfiles().length ? "~/.claude-" + slug : "~/.claude";
}

async function loadDistros() {
  const sel = $("apDistro");
  if (!sel || sel.dataset.loaded) return;
  try {
    const r = await (await fetch("/api/wsl", { cache: "no-store" })).json();
    if (!r.available || !r.distros.length) {
      sel.innerHTML = `<option value="">WSL isn't installed</option>`;
      return;
    }
    sel.innerHTML = r.distros.map((d) => `<option value="${esc(d.name)}" ${d.default ? "selected" : ""}>${esc(d.name)} (${esc(d.state)})</option>`).join("");
    sel.dataset.loaded = "1";
  } catch (e) { sel.innerHTML = `<option value="">Couldn't list WSL distros</option>`; }
}

async function detectWsl() {
  const distro = $("apDistro").value;
  if (!distro) return toast("Pick a distro first", true);
  $("apWslInfo").textContent = `Starting ${distro} and looking for Claude Code…`;
  try {
    wslDetected = await post("/api/wsl/detect", { distro });
    $("apWslInfo").innerHTML = wslDetected.claude
      ? `${ok(true)} User <b>${esc(wslDetected.user)}</b> · Claude Code ${esc(wslDetected.version || "")} at <code>${esc(wslDetected.claude)}</code>`
      : `${ok(false)} User <b>${esc(wslDetected.user)}</b>, but Claude Code isn't installed in ${esc(distro)}. Install it there with <code>curl -fsSL https://claude.ai/install.sh | bash</code>, then Detect again.`;
    if (!$("apName").value.trim()) $("apName").value = `WSL ${distro}`;
    $("apCfgDir").placeholder = wslSuggest();
  } catch (e) {
    wslDetected = null;
    $("apWslInfo").textContent = "Detect failed: " + e.message;
  }
}

async function addProfile() {
  const isWsl = (document.querySelector('input[name="apKind"]:checked') || {}).value === "wsl";
  const ragChoice = (document.querySelector('input[name="apRag"]:checked') || {}).value || "none";
  let name, dir, entry;
  if (isWsl) {
    if (!wslDetected || wslDetected.distro !== $("apDistro").value) return toast("Press Detect first so gRill can find your Linux user and Claude Code.", true);
    if (!wslDetected.claude) return toast(`Claude Code isn't installed in ${wslDetected.distro} yet.`, true);
    const home = wslDetected.home.replace(/\/+$/, "");
    let cd = ($("apCfgDir").value.trim() || wslSuggest()).replace(/\/+$/, "");
    if (cd.startsWith("~")) cd = home + cd.slice(1);
    if (!/^\/[\w.\/-]+$/.test(cd) || cd.includes("/../")) return toast("Config folder: use a Linux path like ~/.claude-work", true);
    dir = `\\\\wsl.localhost\\${wslDetected.distro}${cd.replace(/\//g, "\\")}`;
    if (wslProfiles().some((p) => p.dir.toLowerCase() === dir.toLowerCase()))
      return toast(cd === home + "/.claude" ? `${wslDetected.distro} already has an account in ~/.claude. Give this one its own folder, e.g. ~/.claude-work.` : "An account already uses that folder.", true);
    name = $("apName").value.trim() || `WSL ${wslDetected.distro}`;
    entry = { name, dir, wsl: { distro: wslDetected.distro, user: wslDetected.user, home, claude: wslDetected.claude, configDir: cd } };
  } else {
    name = $("apName").value.trim() || "Work";
    dir = $("apDir").value.trim() || $("apDir").placeholder;
    entry = { name, dir };
  }
  collect();
  draft.claudeProfiles.push(entry);
  try {
    cfg = await post("/api/settings", { settings: draft });
    draft = JSON.parse(JSON.stringify(cfg.settings));
    const full = (cfg.settings.claudeProfiles.find((p) => p.name === name) || {}).dir || dir;
    if (isWsl && !cfg.settings.claudeProfiles.some((p) => (p.dir || "").toLowerCase() === full.toLowerCase()))
      throw new Error("the account wasn't saved");
    await signIn(full); // creates the profile folder and opens Claude's own login
    if (ragChoice.startsWith("use:")) {
      toast((await post("/api/rag/link", { profileDir: full, path: ragChoice.slice(4) })).message);
    } else if (ragChoice === "new") {
      toast((await post("/api/rag/create", { name: $("apRagName").value.trim() || $("apRagName").placeholder,
        path: $("apRagPath").value.trim() || $("apRagPath").placeholder, profileDir: full })).message);
    }
    loadSettings(false);
    loadRag();
  } catch (e) { toast("Couldn't finish adding the account: " + e.message, true); }
}

async function signIn(dir) {
  try {
    const r = await post("/api/profile/login", { profileDir: dir });
    toast(r.message);
    if (r.terminalId) openTerminalTab(r.terminalId);
    // refresh the profile list a few times while the user signs in
    for (const ms of [5000, 15000, 30000, 60000]) setTimeout(() => { if (currentView === "settings") loadSettings(false); }, ms);
  } catch (e) { toast("Couldn't open sign-in: " + e.message, true); }
}

// First run on this PC (no settings file yet) -> a banner offers Settings with the welcome checklist.
(async () => {
  try {
    const s = await (await fetch("/api/settings", { cache: "no-store" })).json();
    setPollSeconds(s.settings.refreshSeconds);
    if (s.firstRun || (!s.detectedClaude && !(s.profiles || []).some((p) => p.wsl && p.wsl.claude))) {
      const b = $("setupBanner");
      b.innerHTML = `${s.firstRun ? "First time on this PC? " : "Claude Code wasn't found. "}<a href="#" id="goSetup">Open Settings</a> to finish setup.`;
      b.hidden = false;
      $("goSetup").onclick = (e) => { e.preventDefault(); showView("settings"); };
    }
  } catch (e) {}
})();
