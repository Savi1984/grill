// Restore tabs (server side: restore.py): "From last time" in the sidebar - the sessions that were open when the app closed.
(function () {
  const tabsEl = document.getElementById("termTabs");
  if (!tabsEl) return;
  const style = document.createElement("style");
  style.textContent = `
#rt-box { display: grid; grid-template-columns: minmax(0, 1fr); gap: 2px; }
#rt-box .rt-item { min-width: 0; }
#rt-box .rt-item .go, #rt-box .rt-item .x { flex: none; }
#rt-box[hidden] { display: none; }
#rt-box .rt-item { opacity: 0.8; }
#rt-box .rt-item:hover { opacity: 1; }
#rt-box .rt-item .dot { background: transparent; border: 1.5px solid var(--text-secondary); width: 7px; height: 7px; }
#rt-box .rt-item .label { font-style: italic; }
#rt-box .rt-item .go { margin-left: auto; color: var(--accent); font-size: 11px; padding-left: 6px; }
#rt-box .rt-actions { display: flex; gap: 6px; padding: 4px 6px 8px; }
#rt-box .rt-actions .btn { flex: 1; }
`;
  document.head.appendChild(style);

  const box = document.createElement("div");
  box.id = "rt-box";
  box.hidden = true;
  tabsEl.after(box);
  let items = [];

  function render() {
    box.hidden = !items.length;
    if (!items.length) { box.innerHTML = ""; return; }
    box.innerHTML = `<div class="nav-label" title="Sessions that were open when gRill closed">From last time</div>` +
      items.map((t) => `<button class="tab term rt-item" data-rt="${esc(t.key)}"
          title="Resume: ${esc(t.title || "")}\n${esc(t.cwd || "")}${t.identity ? "\n" + esc(t.identity) : ""}${t.wsl ? "\nWSL " + esc(t.wsl) : ""}">
          <span class="dot"></span><span class="label">${esc(t.title || (t.kind === "copilot" ? "Copilot session" : "Claude session"))}</span>
          <span class="go">Resume</span><span class="x" data-rt-x="${esc(t.key)}" title="Remove from the list" aria-label="Remove">×</span></button>`).join("") +
      `<div class="rt-actions"><button class="btn sm" data-rt-all>Resume all</button><button class="btn sm" data-rt-dismiss>Dismiss</button></div>`;
  }

  async function load() {
    try {
      const r = await post("/api/restore/list", {});
      items = r.tabs || [];
      render();
      return r;
    } catch (_) { return null; }
  }

  async function resume(key) {
    try {
      const r = await post("/api/restore/resume", { key });
      items = items.filter((t) => t.key !== key);
      render();
      toast(r.message || "Resumed");
      if (r.terminalId && typeof openTerminalTab === "function") openTerminalTab(r.terminalId);
    } catch (err) {
      toast("Couldn't resume: " + err.message, true);
    }
  }

  box.addEventListener("click", async (e) => {
    const x = e.target.closest("[data-rt-x]");
    if (x) {
      e.stopPropagation();
      await post("/api/restore/dismiss", { key: x.dataset.rtX }).catch(() => {});
      items = items.filter((t) => t.key !== x.dataset.rtX);
      return render();
    }
    const it = e.target.closest("[data-rt]");
    if (it) return resume(it.dataset.rt);
    if (e.target.closest("[data-rt-all]")) {
      for (const t of [...items]) { await resume(t.key); await new Promise((r) => setTimeout(r, 600)); }
      return;
    }
    if (e.target.closest("[data-rt-dismiss]")) {
      await post("/api/restore/dismiss", { all: true }).catch(() => {});
      items = [];
      render();
    }
  });

  (async () => {
    const r = await load();
    if (r && r.autoResume && items.length) {
      for (const t of [...items]) { await resume(t.key); await new Promise((res) => setTimeout(res, 600)); }
    }
  })();
  setInterval(load, 15000);   // drop ones resumed elsewhere (e.g. from Sessions)
})();
