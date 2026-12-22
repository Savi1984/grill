// Switch account: continue a Claude Code session under another signed-in account (server side: switch_account.py).
// Adds a "Switch account" button to each session in Sessions, to the bar of an open session tab and to Running;
// it opens a list of the signed-in accounts.
(function () {
  const list = document.getElementById("sessions");
  if (!list) return;

  const dlg = document.createElement("dialog");
  dlg.className = "dlg";
  dlg.id = "switchDlg";
  dlg.innerHTML = `<form method="dialog" id="switchForm">
      <h2>Switch account</h2>
      <p class="hint" id="switchWhat"></p>
      <div class="sw-list" id="switchList" role="radiogroup" aria-label="Accounts"></div>
      <p class="hint lim-warn" id="switchWarn" hidden></p>
      <p class="hint">The conversation is copied to the account you pick and resumed there; the original stays in the old account.
        <a href="#" id="switchAdd">Sign in to another account…</a></p>
      <div class="dlg-actions">
        <button type="button" class="btn" id="switchCancel">Cancel</button>
        <button type="submit" class="btn primary" id="switchGo" disabled>Switch and resume</button>
      </div>
    </form>`;
  document.body.appendChild(dlg);
  const css = document.createElement("style");
  css.textContent = `
    .sw-list { display: grid; gap: 6px; }
    .sw-opt { display: flex; gap: 10px; align-items: center; padding: 8px 10px; border: 1px solid var(--border);
      border-radius: 8px; cursor: pointer; }
    .sw-opt:has(input:checked) { border-color: var(--accent, #e8833a); }
    .sw-opt.off { opacity: 0.55; cursor: default; }
    .sw-opt .who { flex: 1; min-width: 0; }
    .sw-opt .who b { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .sw-opt .lim { font-variant-numeric: tabular-nums; white-space: nowrap; }`;
  document.head.appendChild(css);
  const $id = (x) => document.getElementById(x);

  let current = null, profiles = [];
  const peak = (p) => { const v = Object.values(p.limits || {}).map((l) => l.pct); return v.length ? Math.max(...v) : null; };
  const isWork = (label) => /work|enterprise|team/i.test(label || "");

  async function open(sid) {
    const s = (typeof sessions !== "undefined" ? sessions : []).find((x) => x.sessionId === sid);
    if (!s) return;
    let st;
    try { st = await (await fetch("/api/settings", { cache: "no-store" })).json(); } catch (e) { return toast("Couldn't load accounts", true); }
    profiles = st.profiles || [];
    current = s;
    const title = s.title || (s.firstPrompt || "").slice(0, 60) || "this session";
    $id("switchWhat").innerHTML = `<b>${esc(title)}</b> now uses <b>${esc(s.identity)}</b>.` +
      (s.runningPid ? " It's running: it will be stopped and resumed under the new account." : "");
    const distro = (p) => (p.wsl && p.wsl.distro) || null;
    const others = profiles.filter((p) => p.dir !== s.configDir && distro(p) === (s.wsl || null));
    $id("switchList").innerHTML = others.length ? others.map((p) => {
      const pk = peak(p), off = !p.signedIn || p.offline;
      return `<label class="sw-opt${off ? " off" : ""}">
          <input type="radio" name="swProfile" value="${esc(p.dir)}" ${off ? "disabled" : ""}>
          <span class="who"><b>${esc(p.offline ? p.identity + " (WSL not running)" : p.signedIn ? p.identity : "not signed in")}</b>
            <span class="small">${esc(p.name)}${p.plan ? " · " + esc(p.plan) : ""}${p.label && p.signedIn ? " · " + esc(p.label) : ""}${p.accountId === s.accountId ? " · same account" : ""}</span></span>
          <span class="lim small">${off ? "" : pk != null ? `${pk}% of limit used` : "no usage reading"}</span>
        </label>`;
    }).join("") : `<div class="empty">No other Claude account is set up${s.wsl ? ` in WSL ${esc(s.wsl)}` : ""}. Add one with "Sign in to another account".</div>`;
    // preselect the signed-in account with the most room
    const best = others.filter((p) => p.signedIn && !p.offline && p.accountId !== s.accountId).sort((a, b) => (peak(a) ?? 0) - (peak(b) ?? 0))[0];
    if (best) dlg.querySelector(`input[value="${CSS.escape(best.dir)}"]`).checked = true;
    update();
    dlg.showModal();
  }

  function update() {
    const pick = dlg.querySelector("input[name=swProfile]:checked");
    $id("switchGo").disabled = !pick;
    const p = pick && profiles.find((x) => x.dir === pick.value);
    const warn = $id("switchWarn");
    if (p && isWork(p.label) !== isWork(current.label)) {
      warn.textContent = `⚠︎ This copies the whole conversation from a ${current.label || "different"} account to a ${p.label || "different"} account.`;
      warn.hidden = false;
    } else warn.hidden = true;
  }
  dlg.addEventListener("change", update);
  $id("switchCancel").onclick = () => dlg.close();
  $id("switchAdd").onclick = (e) => { e.preventDefault(); dlg.close(); showView("settings"); toast("Add or sign in to an account under Claude accounts."); };

  $id("switchForm").onsubmit = async (e) => {
    e.preventDefault();
    const pick = dlg.querySelector("input[name=swProfile]:checked");
    if (!pick || !current) return;
    const go = $id("switchGo"), oldTab = current.terminalId;
    go.disabled = true;
    go.textContent = current.runningPid ? "Stopping and switching…" : "Switching…";
    try {
      const r = await post("/api/session/switch", { sessionId: current.sessionId, profileDir: pick.value });
      dlg.close();
      toast(r.message);
      if (r.terminalId) await openTerminalTab(r.terminalId);
      // the session's old tab has ended and the new one replaces it
      if (oldTab && oldTab !== r.terminalId && terms.has(oldTab)) closeTerminal(oldTab, true);
      for (const ms of [800, 2500, 5000, 9000, 15000]) setTimeout(async () => { await poll(); await loadSessions(true); }, ms);
    } catch (err) {
      toast("Couldn't switch: " + err.message, true);
    } finally {
      go.disabled = false;
      go.textContent = "Switch and resume";
    }
  };

  function decorate() {
    for (const art of list.querySelectorAll("article.sess")) {
      const acts = art.querySelector(".sess-actions");
      const det = acts && acts.querySelector("[data-open]");
      if (!det || acts.querySelector("[data-switch]")) continue;
      const sid = det.dataset.open;
      const s = (typeof sessions !== "undefined" ? sessions : []).find((x) => x.sessionId === sid);
      if (!s || s.starting || !s.cwdExists) continue;
      const b = document.createElement("button");
      b.className = "btn sm";
      b.dataset.switch = sid;
      b.textContent = "Switch account";
      b.title = "Continue this session under another signed-in Claude account";
      b.onclick = () => open(sid);
      det.before(b);
    }
  }
  new MutationObserver(decorate).observe(list, { childList: true });
  decorate();

  // ---------------- open session tabs and Running
  function button(onclick) {
    const b = document.createElement("button");
    b.className = "btn sm";
    b.dataset.switchLive = "1";
    b.textContent = "Switch account";
    b.title = "Continue this session under another signed-in Claude account";
    b.onclick = onclick;
    return b;
  }
  async function openLive(find) {
    await loadSessions(true);
    const s = sessions.find(find);
    if (!s) return toast("Nothing to move yet: send a message in this session first, then try again in a minute.", true);
    if (!s.cwdExists) return toast("This session's folder no longer exists: " + s.cwd, true);
    open(s.sessionId);
  }
  function decorateTabs() {
    for (const t of terms.values()) {
      const acts = t.info.kind === "claude" && t.pane.querySelector(".term-actions");
      if (!acts || acts.querySelector("[data-switch-live]")) continue;
      acts.querySelector('[data-act="stop"]').before(button(() => {
        // the session running in this tab now (it changes after /clear), else the one the tab was opened for
        const live = (state?.agents || []).find((a) => a.terminalId === t.info.id && a.sessionId);
        const sid = live ? live.sessionId : t.info.sessionId;
        openLive((s) => (sid ? s.sessionId === sid : s.terminalId === t.info.id));
      }));
    }
  }
  function decorateRunning() {
    for (const stop of document.querySelectorAll("#agentRows [data-stop]")) {
      const a = (state?.agents || []).find((x) => x.pid === +stop.dataset.stop);
      if (!a || a.kind !== "claude-code" || !a.sessionId || stop.parentElement.querySelector("[data-switch-live]")) continue;
      stop.before(button(() => openLive((s) => s.sessionId === a.sessionId)));
    }
  }
  decorateTabs();
  setInterval(decorateTabs, 700);
  const rows = document.getElementById("agentRows");
  if (rows) new MutationObserver(decorateRunning).observe(rows, { childList: true });
  decorateRunning();
})();
