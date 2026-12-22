// Subagents: listed under each open session in the left menu, with a read-only view of each one's conversation.
// Right-click a session to ask for one (the request goes into that session's input box; you send it).
// Server side: subagents.py.
(function () {
  const dlg = $("subDlg"), root = $("subagentRoot");
  if (!dlg || !root) return;
  VIEW_TITLES.subagent = "Subagent";
  const STATUS = { working: "working", done: "finished", stopped: "stopped before finishing" };
  const lists = new Map();      // terminal id -> { el, html }
  const expanded = new Set();   // terminals whose finished subagents are unfolded
  let data = {};                // terminal id -> subagents, newest first
  let viewed = null;            // { tid, sessionId, id }
  let shownJson = "";

  // ---------------- left menu
  let loading = null;   // one request at a time: reading from WSL can be slow
  const load = () => loading || (loading = doLoad().finally(() => { loading = null; }));
  async function doLoad() {
    if (terms.size) {
      try {
        const r = await fetch("/api/subagents", { cache: "no-store" });
        if (r.ok) data = (await r.json()).terminals;
      } catch (e) { return; }
    } else data = {};
    render();
  }

  const row = (a) => `<button class="sub-row${isViewed(a) ? " active" : ""}" data-sub="${esc(a.id)}"
      title="${esc(`${a.name}\n${[a.type, shortModel(a.model), STATUS[a.status]].filter(Boolean).join(" · ")}\n(right-click to rename)`)}">
      <span class="sub-mark ${a.status}">${{ working: "", done: "✓", stopped: "–" }[a.status]}</span><span class="sub-name">${esc(a.name)}</span></button>`;
  const isViewed = (a) => currentView === "subagent" && viewed && viewed.id === a.id && viewed.sessionId === a.sessionId;

  function render() {
    for (const [id, l] of lists) if (!terms.has(id)) { l.el.remove(); lists.delete(id); expanded.delete(id); }
    for (const [id, t] of terms) {
      const subs = data[id] || [];
      let l = lists.get(id);
      if (!l) {
        if (!subs.length) continue;
        l = { el: document.createElement("div"), html: "" };
        l.el.className = "sub-list";
        l.el.dataset.term = id;
        lists.set(id, l);
        t.tab.after(l.el);
      }
      const working = subs.filter((a) => a.status === "working"), rest = subs.filter((a) => a.status !== "working");
      const open = expanded.has(id);
      const html = working.map(row).join("") + (rest.length ? `<button class="sub-more" aria-expanded="${open}">
        ${open ? "▾" : "▸"} ${rest.length} earlier subagent${rest.length === 1 ? "" : "s"}</button>` : "") + (open ? rest.map(row).join("") : "");
      if (html !== l.html) { l.html = html; l.el.innerHTML = html; }
    }
  }

  const tabs = $("termTabs");
  const subOf = (el) => {
    const b = el.closest("[data-sub]"), tid = b && b.closest(".sub-list").dataset.term;
    return b ? { tid, a: (data[tid] || []).find((x) => x.id === b.dataset.sub) } : null;
  };
  tabs.addEventListener("click", (e) => {
    const more = e.target.closest(".sub-more");
    if (more) {
      const id = more.closest(".sub-list").dataset.term;
      expanded.has(id) ? expanded.delete(id) : expanded.add(id);
      return render();
    }
    const s = subOf(e.target);
    if (s && s.a) openSub(s.tid, s.a);
  });

  // ---------------- right-click menu
  const menu = document.createElement("div");
  menu.className = "ctx-menu";
  menu.setAttribute("role", "menu");
  menu.hidden = true;
  document.body.appendChild(menu);
  const closeMenu = () => { menu.hidden = true; };
  function openMenu(e, items) {
    e.preventDefault();
    menu.innerHTML = "";
    for (const [label, fn] of items) {
      const b = document.createElement("button");
      b.setAttribute("role", "menuitem");
      b.textContent = label;
      b.onclick = () => { closeMenu(); fn(); };
      menu.appendChild(b);
    }
    menu.hidden = false;
    menu.style.left = Math.min(e.clientX, innerWidth - menu.offsetWidth - 6) + "px";
    menu.style.top = Math.min(e.clientY, innerHeight - menu.offsetHeight - 6) + "px";
    menu.firstChild.focus();
  }
  document.addEventListener("pointerdown", (e) => { if (!menu.contains(e.target)) closeMenu(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeMenu(); });
  window.addEventListener("blur", closeMenu);
  tabs.addEventListener("contextmenu", (e) => {
    const s = subOf(e.target);
    if (s && s.a) return openMenu(e, [["Open", () => openSub(s.tid, s.a)], ["Rename…", () => rename(s.a)]]);
    const tab = e.target.closest(".tab.term");
    const t = tab && [...terms.values()].find((x) => x.tab === tab);
    if (!t) return;
    const items = [["Rename session…", () => tab.dispatchEvent(new MouseEvent("dblclick"))]];
    if (t.info.kind === "claude" && !t.ended) items.unshift(["Ask for a subagent…", () => openAsk(t)]);
    openMenu(e, items);
  });

  async function rename(a) {
    const name = prompt("Name for this subagent (empty: Claude's own name):", a.name);
    if (name === null || name.trim() === a.name) return;
    try {
      toast((await post("/api/subagent/rename", { sessionId: a.sessionId, agentId: a.id, name })).message);
      if (loading) await loading;   // that one may still have the old name
      await load();
      if (currentView === "subagent") loadView();
    } catch (err) { toast("Couldn't rename: " + err.message, true); }
  }

  // ---------------- ask for a subagent
  let askFor = null;
  async function openAsk(t) {
    askFor = t;
    $("subFor").textContent = `In “${t.info.title}”`;
    $("subName").value = $("subTask").value = "";
    $("subType").innerHTML = `<option value="">Let Claude choose</option>`;
    dlg.showModal();
    $("subName").focus();
    try {
      const r = await (await fetch(`/api/subagents/types?term=${t.info.id}`, { cache: "no-store" })).json();
      if (askFor === t) $("subType").insertAdjacentHTML("beforeend", (r.types || []).map((x) => `<option>${esc(x)}</option>`).join(""));
    } catch (e) { /* "Let Claude choose" still works */ }
  }
  $("subCancel").onclick = () => dlg.close();
  $("subForm").onsubmit = (e) => {
    e.preventDefault();
    const t = askFor;
    // no control characters: they would act as keys in the terminal
    const plain = (s) => s.replace(/\r\n?/g, "\n").replace(/[\x00-\x09\x0b-\x1f\x7f-\x9f]/g, " ").trim();
    const name = plain($("subName").value).replace(/["\n]/g, " "), task = plain($("subTask").value), type = $("subType").value;
    if (!name || !task) return;
    if (!terms.has(t.info.id) || t.ended) { dlg.close(); return toast("That session has ended", true); }
    const agent = ((state && state.agents) || []).find((a) => a.terminalId === t.info.id);
    if (agent && agent.status === "waiting") return toast("That session is waiting for your answer. Answer it first, then ask for the subagent.", true);
    let text = `Use a subagent${type ? ` of type ${type}` : ""} for this task, with the description "${name}":\n${task}`;
    // without paste mode a line break would send the message early
    if (!t.xt.modes.bracketedPasteMode) text = text.replace(/\n+/g, " ");
    dlg.close();
    showView("term:" + t.info.id);
    t.xt.paste(text);
    toast("The request is in the session's input box. Press Enter to send it.");
  };

  // ---------------- conversation view (read-only)
  function openSub(tid, a) {
    viewed = { tid, sessionId: a.sessionId, id: a.id };
    shownJson = "";
    root.innerHTML = `<div class="empty">Loading…</div>`;
    showView("subagent");
    $("view-subagent").scrollTop = 0;
    render();
    loadView();
  }

  const item = (m, i) => m.kind === "tool"
    ? `<details class="sub-tool" data-i="${i}"><summary><b>${esc(m.tool)}</b> <span>${esc(m.brief)}</span>${m.error ? ` <em>error</em>` : ""}</summary>
        <pre>${esc(m.input)}</pre>${m.result ? `<pre>${esc(m.result)}</pre>` : ""}</details>`
    : `<div class="sub-msg ${m.kind}"><h4>${{ task: "Task", text: "Subagent", result: "Result sent to the session" }[m.kind]}</h4><div class="sub-text">${esc(m.text)}</div></div>`;

  async function loadView() {
    const v = viewed;
    if (!v) return;
    let r, j;
    try {
      r = await fetch(`/api/subagent?session=${encodeURIComponent(v.sessionId)}&id=${encodeURIComponent(v.id)}`, { cache: "no-store" });
      j = await r.json();
    } catch (e) { return; }
    if (v !== viewed) return;   // another one was opened meanwhile
    if (!r.ok) {
      if (!shownJson) root.innerHTML = `<div class="empty">${esc(j.error || "Couldn't load this subagent")}</div>`;
      return;
    }
    const json = JSON.stringify(j);
    if (json === shownJson) return;
    const box = $("view-subagent"), first = !shownJson, a = j.agent;
    const atEnd = !first && box.scrollHeight - box.scrollTop - box.clientHeight < 40, top = box.scrollTop;
    const open = new Set([...root.querySelectorAll("details[open]")].map((d) => d.dataset.i));
    shownJson = json;
    const meta = [a.type, shortModel(a.model), STATUS[a.status], a.start && a.end ? fmtDur(a.end - a.start) : null,
      `${a.toolCalls} tool call${a.toolCalls === 1 ? "" : "s"}`, `${fmtNum(a.tokens)} tokens`].filter(Boolean).join("  ·  ");
    root.innerHTML = `<div class="sub-head"><div><h2>${esc(a.name)}</h2><p class="small">${esc(meta)}</p></div>
      <div class="sub-acts"><button class="btn sm" data-act="rename">Rename</button><button class="btn sm" data-act="back">Go to session</button></div></div>
      <p class="hint">Read-only. To follow up, ask in the session that started it.</p>
      ${j.hidden ? `<p class="hint">${j.hidden} older entries not shown.</p>` : ""}
      <div class="sub-items">${j.items.map((m, i) => item(m, i + j.hidden)).join("") || `<div class="empty">Nothing yet.</div>`}</div>`;
    root.querySelectorAll("details").forEach((d) => { d.open = open.has(d.dataset.i); });
    root.querySelector('[data-act="rename"]').onclick = () => rename(a);
    root.querySelector('[data-act="back"]').onclick = () => showView("term:" + v.tid);
    if (!first) box.scrollTop = atEnd ? box.scrollHeight : top;
  }

  load();
  setInterval(() => { load(); if (currentView === "subagent") loadView(); }, 4000);
  // the highlighted row follows the view (showView is called from many places)
  new MutationObserver(render).observe($("view-subagent"), { attributes: true, attributeFilter: ["hidden"] });
})();
