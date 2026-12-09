// Session names: a Name field in New session, and Rename for tabs and sessions (server side: names.py).
(function () {
  const form = document.getElementById("newForm");
  const dlg = document.getElementById("newDlg");
  const btn = document.getElementById("newSessionBtn");
  if (!form || !dlg || !btn) return;

  // ---------------- New session: Name field (after Folder)
  const folderField = document.getElementById("newCwd")?.closest("label.field");
  const field = document.createElement("label");
  field.className = "field";
  field.innerHTML = `Name <span class="small">(optional)</span>
    <input id="newName" maxlength="60" autocomplete="off" placeholder="e.g. Fix login bug (default: the folder name)">`;
  (folderField || form.querySelector("h2")).after(field);
  const nameInput = field.querySelector("input");

  const origOpen = btn.onclick;
  btn.onclick = async (ev) => { nameInput.value = ""; await origOpen.call(btn, ev); };

  form.onsubmit = async (e) => {   // replaces the app's handler: same, plus the name
    e.preventDefault();
    const start = document.getElementById("newStart");
    start.disabled = true;
    try {
      const r = await post("/api/session/new", {
        cwd: document.getElementById("newCwd").value.trim(),
        profileDir: document.getElementById("newProfile").value,
        name: nameInput.value.trim(),
      });
      dlg.close();
      toast(r.message);
      if (r.terminalId) openTerminalTab(r.terminalId);
    } catch (err) {
      toast("Couldn't start: " + err.message, true);
    } finally {
      start.disabled = false;
    }
  };

  // ---------------- Rename
  async function rename(body, current) {
    const name = (prompt("Name for this session:", current || "") || "").trim();
    if (!name || name === current) return null;
    try {
      const r = await post("/api/session/rename", { ...body, name });
      toast(r.message);
      return r.name;
    } catch (err) {
      toast("Couldn't rename: " + err.message, true);
      return null;
    }
  }

  async function renameTab(t) {
    const n = await rename({ terminalId: t.info.id }, t.info.title);
    if (!n) return;
    t.info.title = n;
    if (typeof updateTermTabs === "function") updateTermTabs();
    if (typeof currentView !== "undefined" && currentView === "term:" + t.info.id) {
      const vt = document.getElementById("viewTitle");
      if (vt) vt.textContent = n;
    }
  }

  function decorateTabs() {
    if (typeof terms === "undefined") return;
    for (const t of terms.values()) {
      if (!t || !t.pane || t.pane.dataset.renamable) continue;
      t.pane.dataset.renamable = "1";
      const actions = t.pane.querySelector(".term-actions");
      if (actions) {
        const b = document.createElement("button");
        b.className = "btn sm";
        b.textContent = "Rename";
        b.title = "Rename this session";
        b.onclick = () => renameTab(t);
        actions.prepend(b);
      }
      if (t.tab) {
        t.tab.addEventListener("dblclick", (ev) => { ev.preventDefault(); renameTab(t); });
        t.tab.title = (t.tab.title || "") + "\n(double-click to rename)";
      }
    }
  }
  decorateTabs();
  setInterval(decorateTabs, 700);

  function decorateSessions() {
    for (const art of document.querySelectorAll("#sessions article.sess")) {
      const acts = art.querySelector(".sess-actions");
      const open = acts && acts.querySelector("[data-open]");
      if (!open || acts.querySelector("[data-rename]")) continue;
      const sid = open.dataset.open;
      const b = document.createElement("button");
      b.className = "btn sm";
      b.dataset.rename = sid;
      b.textContent = "Rename";
      b.onclick = async () => {
        const titleEl = art.querySelector(".sess-title");
        const n = await rename({ sessionId: sid }, titleEl ? titleEl.textContent : "");
        if (!n) return;
        if (titleEl) titleEl.textContent = n;
        if (typeof sessions !== "undefined" && Array.isArray(sessions)) {
          const s = sessions.find((x) => x.sessionId === sid);
          if (s) s.title = n;
        }
      };
      open.before(b);
    }
  }
  const list = document.getElementById("sessions");
  if (list) new MutationObserver(decorateSessions).observe(list, { childList: true });
  decorateSessions();
})();
