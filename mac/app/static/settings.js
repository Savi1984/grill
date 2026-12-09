"use strict";
// Settings view: per-computer setup (claude path, account profiles + sign-in, labels, where sessions open,
// start at login, notifications, Copilot profiles). Sign-in always happens in the tool's own login flow;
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
const tilde = (p) => (cfg && p && p.startsWith(cfg.paths.home) ? "~" + p.slice(cfg.paths.home.length) : p);

function setupChecks() {
  const claude = cfg.tools?.claude || { path: cfg.detectedClaude };
  return [
    [!!claude.path, "Claude Code is installed", claude.path ? `${claude.version || ""} ${claude.path}` : "Install Claude Code (curl -fsSL https://claude.ai/install.sh | bash), or set its location below"],
    [cfg.requirements.psutil, "Process scanner (psutil)", cfg.requirements.psutil ? "Ready" : "Run ./install.sh in the app folder (installs psutil); until then a slower ps-based scan is used"],
    [cfg.profiles.some((p) => p.signedIn), "At least one Claude account signed in", cfg.profiles.filter((p) => p.signedIn).map((p) => p.identity).join(", ") || "Use “Sign in” under Claude accounts"],
  ];
}

function renderSettings() {
  const s = draft;
  const checks = setupChecks();
  const allGood = checks.every((c) => c[0]);
  const others = (cfg.accounts || []).filter((a) => a.provider !== "Anthropic" && a.identity && !/unknown/.test(a.identity));
  const tools = Object.entries(cfg.tools || {}).filter(([k]) => k !== "claude");
  const hasIterm = !!(cfg.tools && cfg.tools.iterm && cfg.tools.iterm.path);

  $("settingsRoot").innerHTML = `
    <div class="settings-head">
      <div><h2>Settings</h2><p class="hint">Saved for this Mac only: <code>${esc(tilde(cfg.paths.settings))}</code></p></div>
      <div class="hrow"><button class="btn" id="sReload">Re-detect</button><button class="btn primary" id="sSave">Save settings</button></div>
    </div>

    ${cfg.firstRun || !allGood ? `<div class="card welcome">
      <h3>${cfg.firstRun ? "Welcome, let's set up gRill on this Mac" : "Setup checklist"}</h3>
      <ul class="checks">${checks.map(([b, t, d]) => `<li>${ok(b)} <b>${esc(t)}</b> <span class="small">${esc(d)}</span></li>`).join("")}</ul>
      ${cfg.firstRun ? `<p class="hint">Review the settings below, then press <b>Save settings</b>.</p>` : ""}
    </div>` : ""}

    <div class="card">
      <h3>Claude Code program</h3>
      <label class="field"><span>Location of <code>claude</code></span>
        <div class="hrow">
          <input id="sClaudePath" value="${esc(s.claudePath)}" placeholder="${esc(cfg.detectedClaude || "Not found. Browse to the claude program")}">
          <button class="btn" id="sClaudeBrowse">Browse…</button>
        </div>
      </label>
      <p class="hint">Leave empty to auto-detect (your login shell's PATH, <code>~/.local/bin</code>, Homebrew, npm). ${cfg.tools?.claude?.path ? `Using ${ok(true)} <code>${esc(cfg.tools.claude.path)}</code> ${esc(cfg.tools.claude.version || "")}` : `${ok(false)} Claude Code not found on this Mac.`}</p>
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
          <td>${p.isDefault ? "<b>Default</b>" : p.saved ? `<input class="pname" data-dir="${esc(p.dir)}" value="${esc(p.name)}">` : `<b>${esc(p.name)}</b> <span class="small">(auto-found)</span>`}</td>
          <td>${p.signedIn ? `${ok(true)} ${esc(p.identity)}<div class="small">${esc([p.plan && p.plan + " plan", p.org && !/'s Organization$/.test(p.org) ? p.org : null].filter(Boolean).join(" · "))}</div>` : `${ok(false)} <span class="small">Not signed in</span>`}</td>
          <td>${p.signedIn ? labelInput(p.identity, p.label) : ""}</td>
          <td><span class="path">${esc(tilde(p.dir))}</span></td>
          <td class="row-actions">
            <button class="btn sm ${p.signedIn ? "" : "primary"}" data-login="${esc(p.dir)}">${p.signedIn ? "Switch account" : "Sign in"}</button>
            ${p.saved ? `<button class="btn sm danger" data-remove="${esc(p.dir)}" title="Remove from the list (the folder is kept)">Remove</button>` : ""}
          </td></tr>`).join("")}
        </tbody>
      </table>
      <details class="add-profile" ${cfg.profiles.length < 2 ? "open" : ""}>
        <summary>Add another account (for example a work account)</summary>
        <div class="grid2">
          <label class="field">Name<input id="apName" placeholder="Work"></label>
          <label class="field" id="apDirBox">Config folder
            <div class="hrow"><input id="apDir" placeholder="${esc(cfg.paths.home)}/.claude-work"><button class="btn" id="apBrowse">Browse…</button></div>
          </label>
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
        The default profile (<code>~/.copilot</code>) can use your <code>gh</code> sign-in; another profile signs in first when you start it.</p>
      <table class="stable"><thead><tr><th>Name</th><th>COPILOT_HOME</th><th>Signed in as</th><th></th></tr></thead><tbody id="cpRows">
        ${(s.copilotProfiles || []).map((p, i) => {
          const live = ((state && state.copilotProfiles) || []).find((x) => x.name === p.name);
          return `<tr><td><b>${esc(p.name)}</b></td><td><span class="path">${esc(p.home)}</span></td>
            <td class="small">${live && live.login ? esc(live.login) + (live.viaGh ? " (gh sign-in)" : "") : "not signed in"}</td>
            <td class="row-actions">${p.home === "~/.copilot" ? "" : `<button class="btn sm danger" data-cp-remove="${i}" title="Remove from the list (the folder is kept)">Remove</button>`}</td></tr>`;
        }).join("")}
      </tbody></table>
      <div class="grid2">
        <label class="field">Name<input id="cpName" placeholder="Work"></label>
        <label class="field">Folder<input id="cpHome" placeholder="~/.copilot-work"></label>
      </div>
      <div><button class="btn" id="cpAdd">Add Copilot profile</button></div>
    </div>

    ${others.length ? `<div class="card">
      <h3>Other accounts</h3>
      <p class="hint">Found from other AI tools on this Mac. Sign in or out of these in the tools themselves.</p>
      <table class="stable"><thead><tr><th>Tool</th><th>Account</th><th>Label</th></tr></thead><tbody>
        ${others.map((a) => `<tr><td>${esc(a.profileName || a.product)}</td><td>${esc(a.identity)}</td><td>${labelInput(a.identity, a.label)}</td></tr>`).join("")}
      </tbody></table>
    </div>` : ""}

    <div class="card">
      <h3>Sessions</h3>
      <fieldset class="radios"><legend>Open resumed and new sessions</legend>
        ${[["app", "Inside this app", "a tab next to Dashboard"],
           ["tab", hasIterm ? "iTerm tab" : "iTerm tab (iTerm isn't installed: opens a Terminal window)", "a new tab in your current iTerm window"],
           ["window", "Terminal window", "a new Terminal.app window"]].map(([v, t, d]) =>
          `<label><input type="radio" name="openIn" value="${v}" ${s.openSessionsIn === v ? "checked" : ""}> <b>${t}</b> <span class="small">${d}</span></label>`).join("")}
      </fieldset>
      <p class="small">The first time a session opens in iTerm, macOS asks whether gRill may control it (Automation).</p>
      <label class="field">Default folder for new sessions
        <div class="hrow"><input id="sDefaultFolder" value="${esc(s.defaultFolder)}" placeholder="Most recent session folder"><button class="btn" id="sFolderBrowse">Browse…</button></div>
      </label>
      <label class="check"><input type="checkbox" id="sAutoResume" ${s.autoResume ? "checked" : ""}> Reopen the sessions that were open when the app closed (otherwise they're listed under “From last time”)</label>
    </div>

    <div class="card">
      <h3>When a session needs you</h3>
      <p class="hint">Orange = a Claude session needs your input, green = it finished and you haven't looked yet. When the app isn't in front:</p>
      <label class="check"><input type="checkbox" id="sNotify" ${s.notifications ? "checked" : ""}> Show a macOS notification</label>
      <label class="check"><input type="checkbox" id="sBounce" ${s.dockBounce ? "checked" : ""}> Bounce the Dock icon</label>
      <p class="small">Notifications come from “Script Editor” (macOS shows osascript's notifications under that name). Allow them in System Settings → Notifications → Script Editor. Focus modes can hide them.</p>
    </div>

    <div class="card">
      <h3>Phone alerts (ntfy)</h3>
      <p class="hint">Free, no account: install the <b>ntfy</b> app on your phone and subscribe to the topic below. gRill posts a short message to it when a session needs you.</p>
      <label class="check"><input type="checkbox" id="sPhone" ${s.phoneAlerts ? "checked" : ""}> Send phone alerts</label>
      <label class="field">Topic
        <div class="hrow"><input id="sNtfyTopic" value="${esc(s.ntfyTopic)}" placeholder="click New random topic" spellcheck="false" autocomplete="off">
          <button class="btn" id="sNtfyNew" type="button">New random topic</button><button class="btn" id="sNtfyCopy" type="button">Copy</button></div>
      </label>
      <p class="small">Anyone who knows the topic name can read these alerts, so a long random one is safer. In the ntfy app: + → this topic.</p>
      <label class="field">Server <input id="sNtfyServer" value="${esc(s.ntfyServer)}" placeholder="https://ntfy.sh" spellcheck="false"></label>
      <div class="checks-row">
        <span class="small">Send when:</span>
        <label class="check"><input type="checkbox" id="sPhoneInput" ${s.phoneOnInput ? "checked" : ""}> a session needs input</label>
        <label class="check"><input type="checkbox" id="sPhoneDone" ${s.phoneOnDone ? "checked" : ""}> a session finishes</label>
        <label class="check"><input type="checkbox" id="sPhoneLimit" ${s.phoneOnLimit ? "checked" : ""}> a plan limit is close</label>
      </div>
      <fieldset class="radios"><legend>Only when</legend>
        <label><input type="radio" name="phoneWhen" value="away" ${s.phoneWhen !== "always" ? "checked" : ""}> <b>gRill isn't in front</b> <span class="small">(you're away from the Mac)</span></label>
        <label><input type="radio" name="phoneWhen" value="always" ${s.phoneWhen === "always" ? "checked" : ""}> <b>Always</b></label>
      </fieldset>
      <fieldset class="radios"><legend>Detail</legend>
        <label><input type="radio" name="phoneDetail" value="short" ${s.phoneDetail !== "name" ? "checked" : ""}> <b>Short</b> <span class="small">“Work session needs your input”</span></label>
        <label><input type="radio" name="phoneDetail" value="name" ${s.phoneDetail === "name" ? "checked" : ""}> <b>With session name</b> <span class="small">“Work: PETS needs your input” (the name passes through ntfy's server)</span></label>
      </fieldset>
      <div><button class="btn" id="sPhoneTest" type="button">Send test alert</button></div>
    </div>

    <div class="card">
      <h3>Plan limits and menu bar</h3>
      <label class="field inline">Warn when an account reaches <input type="number" id="sLimitWarn" min="0" max="100" value="${esc(s.limitWarnPct)}"> % of a plan limit</label>
      <p class="small">One macOS notification per limit (5-hour, weekly, monthly spend; also to your phone if phone alerts are on), naming another signed-in account that still has room. The New session dialog shows the same hint. 0 turns it off. gRill never switches accounts for you.</p>
      <label class="check"><input type="checkbox" id="sMenuBar" ${s.menuBar ? "checked" : ""}> Show gRill in the menu bar (sessions waiting for you, plan usage)</label>
    </div>

    <div class="card">
      <h3>App</h3>
      <label class="check"><input type="checkbox" id="sStartup" ${cfg.startAtLogin ? "checked" : ""}> Start gRill when I log in to this Mac</label>
      <label class="field inline">Refresh every <input type="number" id="sRefresh" min="2" max="60" value="${esc(s.refreshSeconds)}"> seconds</label>
    </div>

    ${tools.length ? `<div class="card">
      <h3>Other tools on this Mac</h3>
      <ul class="checks">${tools.map(([, t]) => `<li>${ok(!!t.path)} <b>${esc(t.name)}</b> <span class="small">${esc(t.path || "not installed")}</span></li>`).join("")}</ul>
    </div>` : ""}

    <div class="card">
      <h3>This app</h3>
      <p class="small">Version <b>${esc(cfg.app.version)}</b> · installed in <code>${esc(tilde(cfg.app.folder))}</code><br>
        Your settings, session names and saved choices are kept on this Mac in <code>${esc(tilde(cfg.paths.data))}</code>, not in the app folder,
        so updating the app only replaces its code.</p>
      <div class="pkg-actions">
        <div><button class="btn primary" id="pkgExport">Copy app to another Mac…</button>
          <p class="hint">Saves <b>gRill-mac-${esc(cfg.app.version)}.zip</b> (code only, nothing personal) to a folder you pick.
            On the other Mac: unzip it and run <code>./install.sh</code>. Instructions are inside.</p></div>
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
    const p = await api.pick_file(cfg.paths.home + "/.local/bin");
    if (p) $("sClaudePath").value = p;
  };
  $("sFolderBrowse").onclick = () => pick("sDefaultFolder");
  $("apBrowse").onclick = () => pick("apDir", cfg.paths.home);
  $("apName").oninput = () => {
    const raw = $("apName").value.trim();
    const slug = raw.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
    $("apDir").placeholder = `${cfg.paths.home}/.claude-${slug || "work"}`;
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
  $("cpAdd").onclick = () => {
    const name = $("cpName").value.trim(), home = $("cpHome").value.trim() || $("cpHome").placeholder;
    if (!name) return toast("Give the Copilot profile a name", true);
    collect();
    draft.copilotProfiles = [...(draft.copilotProfiles || []), { name, home }];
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
    const dest = await api.pick_folder(cfg.paths.home + "/Desktop");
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
    try { await post("/api/settings", { startAtLogin: e.target.checked }); toast(e.target.checked ? "Will start when you log in" : "Won't start at login"); }
    catch (err) { toast(err.message, true); }
  };
  const quick = (id, key, on, off) => ($(id).onchange = async (e) => {
    try { await post("/api/settings", { settings: { [key]: e.target.checked } }); draft[key] = cfg.settings[key] = e.target.checked; toast(e.target.checked ? on : off); }
    catch (err) { toast(err.message, true); }
  });
  quick("sNotify", "notifications", "Notifications on", "Notifications off");
  quick("sBounce", "dockBounce", "Dock bounce on", "Dock bounce off");
  quick("sMenuBar", "menuBar", "Menu bar icon on", "Menu bar icon off");
  // Phone alerts
  const saveKey = async (key, val, msg) => {
    try { await post("/api/settings", { settings: { [key]: val } }); draft[key] = cfg.settings[key] = val; if (msg) toast(msg); return true; }
    catch (err) { toast(err.message, true); return false; }
  };
  $("sPhone").onchange = async (e) => {
    if (e.target.checked && !$("sNtfyTopic").value.trim()) {
      $("sNtfyTopic").value = "grill-" + Array.from(crypto.getRandomValues(new Uint8Array(10)), (b) => "abcdefghijkmnpqrstuvwxyz23456789"[b % 32]).join("");
      await saveKey("ntfyTopic", $("sNtfyTopic").value);
    }
    saveKey("phoneAlerts", e.target.checked, e.target.checked ? "Phone alerts on" : "Phone alerts off");
  };
  $("sNtfyTopic").onchange = (e) => saveKey("ntfyTopic", e.target.value.trim(), "Topic saved. Subscribe to it in the ntfy app.");
  $("sNtfyServer").onchange = (e) => saveKey("ntfyServer", e.target.value.trim(), "Server saved");
  $("sNtfyNew").onclick = () => {
    if ($("sNtfyTopic").value && !confirm("Make a new random topic? Your phone must then subscribe to the new one.")) return;
    $("sNtfyTopic").value = "grill-" + Array.from(crypto.getRandomValues(new Uint8Array(14)), (b) => "abcdefghijkmnpqrstuvwxyz23456789"[b % 32]).join("");
    saveKey("ntfyTopic", $("sNtfyTopic").value, "New topic saved. Subscribe to it in the ntfy app.");
  };
  $("sNtfyCopy").onclick = async () => {
    try { await navigator.clipboard.writeText($("sNtfyTopic").value); toast("Topic copied"); } catch (e) { $("sNtfyTopic").select(); }
  };
  quick("sPhoneInput", "phoneOnInput", "Alerts when a session needs input", "No alerts for input");
  quick("sPhoneDone", "phoneOnDone", "Alerts when a session finishes", "No alerts when finished");
  quick("sPhoneLimit", "phoneOnLimit", "Alerts for plan limits", "No plan-limit alerts");
  document.querySelectorAll('input[name="phoneWhen"], input[name="phoneDetail"]').forEach((r) => (r.onchange = () =>
    saveKey(r.name, r.value, r.name === "phoneWhen" ? (r.value === "always" ? "Phone alerts: always" : "Phone alerts: only when gRill isn't in front")
      : (r.value === "name" ? "Alerts include the session name" : "Short alerts (no session names)"))));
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
  const v = ragState && ragState.vaults && ragState.vaults[0];
  if (v) return v.path.replace(/\/[^/]+$/, "");
  if (ragState && ragState.scripts) return ragState.scripts.replace(/\/[^/]+$/, "");
  return cfg ? cfg.paths.home + "/ClaudeVault" : "";
}

async function addProfile() {
  const name = $("apName").value.trim() || "Work";
  const dir = $("apDir").value.trim() || $("apDir").placeholder;
  const ragChoice = (document.querySelector('input[name="apRag"]:checked') || {}).value || "none";
  collect();
  draft.claudeProfiles.push({ name, dir });
  try {
    cfg = await post("/api/settings", { settings: draft });
    draft = JSON.parse(JSON.stringify(cfg.settings));
    const full = (cfg.settings.claudeProfiles.find((p) => p.name === name) || {}).dir || dir;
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

// First run on this Mac (no settings file yet) -> a banner offers Settings with the welcome checklist.
(async () => {
  try {
    const s = await (await fetch("/api/settings", { cache: "no-store" })).json();
    setPollSeconds(s.settings.refreshSeconds);
    if (s.firstRun || !s.detectedClaude) {
      const b = $("setupBanner");
      b.innerHTML = `${s.firstRun ? "First time on this Mac? " : "Claude Code wasn't found. "}<a href="#" id="goSetup">Open Settings</a> to finish setup.`;
      b.hidden = false;
      $("goSetup").onclick = (e) => { e.preventDefault(); showView("settings"); };
    }
  } catch (e) {}
})();
