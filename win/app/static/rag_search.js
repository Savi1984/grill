// Local RAG page: search box over the vault (server side: rag_search.py; same index as Claude's search_vault).
(function () {
  const style = document.createElement("style");
  style.textContent = `
#ragSearch { margin-bottom: 22px; display: grid; gap: 12px; }
.rs-form { display: flex; align-items: center; gap: 8px; border: 1px solid var(--border); border-radius: 10px; padding: 6px 6px 6px 12px; background: var(--surface-1); }
.rs-form:focus-within { border-color: var(--accent, #6aa0ff); }
.rs-form svg { width: 16px; height: 16px; flex: none; stroke: var(--text-secondary); fill: none; stroke-width: 2; }
.rs-form input { flex: 1; min-width: 0; border: 0; outline: 0; background: transparent; color: var(--text-primary); font: inherit; font-size: 14px; padding: 6px 0; }
.rs-form select { flex: none; max-width: 180px; }
#rsResults { display: grid; gap: 10px; }
#rsResults .rs-meta { font-size: 12px; color: var(--text-secondary); }
.rs-hit { border: 1px solid var(--border); border-radius: 10px; padding: 11px 14px; background: var(--surface-1); display: grid; gap: 4px; min-width: 0; }
.rs-hit .rs-top { display: flex; align-items: baseline; gap: 8px; min-width: 0; }
.rs-hit .rs-title { font-weight: 600; font-size: 14px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
.rs-hit .rs-score { margin-left: auto; flex: none; font-size: 11.5px; color: var(--text-secondary); font-variant-numeric: tabular-nums; }
.rs-hit .rs-path { font-size: 11.5px; color: var(--text-secondary); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.rs-hit .rs-snip { font-size: 12.5px; color: var(--text-secondary); white-space: pre-wrap; overflow: hidden; display: -webkit-box; -webkit-line-clamp: 4; -webkit-box-orient: vertical; line-height: 1.45; }
.rs-hit .rs-snip.open { -webkit-line-clamp: unset; display: block; }
.rs-hit .rs-snip mark { background: color-mix(in srgb, var(--accent, #6aa0ff) 30%, transparent); color: var(--text-primary); border-radius: 2px; }
.rs-hit .rs-acts { display: flex; gap: 6px; flex-wrap: wrap; margin-top: 2px; }
`;
  document.head.appendChild(style);

  const form = $("rsForm"), input = $("rsQuery"), out = $("rsResults"), pick = $("rsVault");
  if (!form) return;
  let last = null;

  function highlight(text, q) {
    const words = [...new Set(q.toLowerCase().split(/\W+/).filter((w) => w.length > 2))];
    let html = esc(text);
    if (!words.length) return html;
    const re = new RegExp("\\b(" + words.map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|") + ")", "gi");
    return html.replace(re, "<mark>$1</mark>");
  }

  function render(r, q) {
    if (r.vaults && r.vaults.length > 1) {
      pick.hidden = false;
      if (!pick.options.length) pick.innerHTML = r.vaults.map((v) => `<option value="${esc(v.key)}">${esc(v.name)}</option>`).join("");
      pick.value = r.vault.key;
    }
    if (!r.hits.length) {
      out.innerHTML = `<div class="rs-meta">No matching notes in ${esc(r.vault.name)}.</div>`;
      return;
    }
    out.innerHTML = `<div class="rs-meta">${r.hits.length} notes from ${esc(r.vault.name)} · ${r.ms} ms · best matches first (by meaning, not exact words)</div>` +
      r.hits.map((h, i) => `<div class="rs-hit">
        <div class="rs-top"><span class="rs-title" title="${esc(h.title)}">${esc(h.title)}</span><span class="chip">${esc(h.kind)}</span>
          <span class="rs-score" title="How close the meaning is (100% = identical)">${Math.round(Math.max(0, h.score) * 100)}% match</span></div>
        <div class="rs-path" title="${esc(h.path)}">${esc(h.rel)}${h.heading && h.heading.includes(" > ") ? " · " + esc(h.heading.split(" > ").slice(1).join(" › ")) : ""}${h.more ? ` · ${h.more} more matching part${h.more > 1 ? "s" : ""}` : ""}</div>
        <div class="rs-snip" data-i="${i}">${highlight(h.snippet, q)}</div>
        <div class="rs-acts">
          ${r.obsidian ? `<button class="btn sm" data-rs-open="obsidian" data-path="${esc(h.path)}">Open in Obsidian</button>` : ""}
          <button class="btn sm" data-rs-open="open" data-path="${esc(h.path)}">${r.obsidian ? "Open in editor" : "Open"}</button>
          <button class="btn sm" data-rs-open="reveal" data-path="${esc(h.path)}">Show in Explorer</button>
          <button class="btn sm" data-rs-copy="${esc(h.path)}">Copy path</button>
        </div></div>`).join("");
  }

  async function run() {
    const q = input.value.trim();
    if (!q) { out.innerHTML = ""; return; }
    $("rsGo").disabled = true;
    out.innerHTML = `<div class="rs-meta"><span class="dot busy" style="display:inline-block"></span> Searching${last ? "" : " (the first search loads the index, a few seconds)"}…</div>`;
    try {
      const r = await post("/api/rag/search", { q, vault: pick.hidden ? "" : pick.value });
      last = r;
      render(r, q);
    } catch (e) {
      out.innerHTML = `<div class="rs-meta rag-err">${esc(e.message)}</div>`;
    } finally { $("rsGo").disabled = false; }
  }

  form.addEventListener("submit", (e) => { e.preventDefault(); run(); });
  pick.addEventListener("change", run);
  out.addEventListener("click", async (e) => {
    const o = e.target.closest("[data-rs-open]");
    if (o) {
      try { await post("/api/rag/open", { path: o.dataset.path, how: o.dataset.rsOpen }); }
      catch (err) { toast(err.message, true); }
      return;
    }
    const c = e.target.closest("[data-rs-copy]");
    if (c) {
      try { await navigator.clipboard.writeText(c.dataset.rsCopy); toast("Path copied"); } catch (err) { toast(c.dataset.rsCopy); }
      return;
    }
    const s = e.target.closest(".rs-snip");
    if (s) s.classList.toggle("open");
  });
  // Ctrl+F on the Local RAG page jumps to the search box
  document.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "f" && typeof currentView !== "undefined" && currentView === "rag") {
      e.preventDefault();
      input.focus();
      input.select();
    }
  });
})();
