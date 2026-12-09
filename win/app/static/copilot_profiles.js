"use strict";
// GitHub Copilot CLI profiles in the New session dialog (was wsl_copilot.js). Load after terminal.js.
// Adds a "GitHub Copilot CLI" group to the Account list; its values ("copilot:<distro>:<profile>" for WSL,
// "copilot:<profile>" for Windows) go to the normal /api/session/new, which hands them to copilot.py.
(function () {
  const btn = document.getElementById("newSessionBtn");
  const sel = document.getElementById("newProfile");
  if (!btn || !sel) return;
  const title = document.querySelector("#newForm h2");
  const where = document.getElementById("newWhere");
  const e = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  let profiles = [];
  let claudeTitle = null;

  function sync() {
    const p = profiles.find((x) => x.key === sel.value);
    if (title) {
      if (claudeTitle === null) claudeTitle = title.textContent;
      title.textContent = p ? "New GitHub Copilot session" : claudeTitle;
    }
    if (!where) return;
    if (!p) { if (where.dataset.claude) where.textContent = where.dataset.claude; return; }
    where.textContent = (p.distro
      ? `Runs GitHub Copilot CLI in WSL ${p.distro} with profile ${p.name} (${p.home}). The folder can be a Linux path (/home/…) or a Windows folder. `
      : `Runs GitHub Copilot CLI on Windows with profile ${p.name} (${p.home}). `) +
      (p.login ? "" : "This profile isn't signed in yet: the tab asks you to sign in to GitHub first (browser + code). ") +
      (p.distro && !p.online ? `WSL ${p.distro} isn't running: starting the session starts it.` : "");
  }

  const orig = btn.onclick;
  btn.onclick = async (ev) => {
    if (orig) await orig.call(btn, ev);
    if (where) where.dataset.claude = where.textContent;
    let st;
    try { st = await (await fetch("/api/state", { cache: "no-store" })).json(); } catch (_) { return; }
    profiles = st.copilotProfiles || [];
    sel.querySelectorAll("optgroup[data-copilot]").forEach((g) => { [...g.children].forEach((o) => g.before(o)); g.remove(); });
    sel.querySelectorAll("option[data-copilot]").forEach((o) => o.remove());
    if (!profiles.length) return sync();
    const keep = sel.value;
    const gc = document.createElement("optgroup"); gc.label = "Claude Code"; gc.dataset.copilot = "1";
    [...sel.options].forEach((o) => gc.appendChild(o));
    const gp = document.createElement("optgroup"); gp.label = "GitHub Copilot CLI"; gp.dataset.copilot = "1";
    gp.innerHTML = profiles.map((p) =>
      `<option data-copilot="1" value="${e(p.key)}">Copilot ${e(p.name)}${p.distro ? ` [WSL ${e(p.distro)}]` : " [Windows]"}: ${
        p.login ? e(p.login) + (p.viaGh ? " (gh sign-in)" : "") : "not signed in (signs in first)"}</option>`).join("");
    sel.append(gc, gp);
    sel.value = keep;
    sync();
  };
  sel.addEventListener("change", sync);
})();
