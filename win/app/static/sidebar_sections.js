// sidebar_sections: the sidebar headings (Work, Claude chat, Open sessions) fold their section on click.
// The folded state is remembered. A folded heading shows how many items it hides, and for Open sessions
// an orange / green dot when a session inside needs your input / has finished (attention extension).
(function () {
  const nav = document.querySelector(".side .nav");
  if (!nav) return;
  const KEY = "sidebarSections.collapsed";
  const style = document.createElement("style");
  style.textContent = `
.nav > .ss-hidden { display: none !important; }
.nav > .nav-label.ss-head { cursor: pointer; user-select: none; display: flex; align-items: center; gap: 6px; border-radius: 6px; }
.nav > .nav-label.ss-head:hover { color: var(--text-primary); }
.nav > .nav-label.ss-head:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
.nav > .nav-label.ss-head::before { content: ""; width: 0; height: 0; border-left: 4px solid currentColor; border-top: 4px solid transparent;
  border-bottom: 4px solid transparent; transform: rotate(90deg); transition: transform .12s; flex: none; }
.nav > .nav-label.ss-head.ss-collapsed::before { transform: rotate(0deg); }
.nav > .nav-label .ss-count { margin-left: auto; font-size: 10.5px; letter-spacing: 0; text-transform: none; opacity: .8;
  display: inline-flex; align-items: center; gap: 5px; }
.nav > .nav-label .ss-count .dot { width: 7px; height: 7px; }
@media (prefers-reduced-motion: reduce) { .nav > .nav-label.ss-head::before { transition: none; } }
`;
  document.head.appendChild(style);

  let collapsed;
  try { collapsed = new Set(JSON.parse(localStorage.getItem(KEY) || "[]")); } catch (_) { collapsed = new Set(); }
  const save = () => localStorage.setItem(KEY, JSON.stringify([...collapsed]));
  const keyOf = (label) => label.dataset.ssKey || (label.dataset.ssKey = label.textContent.trim().toLowerCase().replace(/\s+/g, "-"));

  function sections() {
    const out = [];
    let cur = null;
    for (const el of nav.children) {
      if (el.classList.contains("nav-label")) { cur = { label: el, items: [] }; out.push(cur); }
      else if (cur) cur.items.push(el);
    }
    return out;
  }

  function countOf(items) {
    // visible entries inside the section: nav buttons, chat accounts, session tabs, "From last time" entries
    let n = 0;
    for (const it of items) {
      if (it.hidden || getComputedStyle(it).display === "none") continue;   // measured before folding
      if (it.matches(".nav-item")) n += 1;
      else n += it.querySelectorAll(".nav-item, .tab").length;
    }
    return n;
  }

  let busy = false;
  function apply() {
    if (busy) return;
    busy = true;
    try {
      for (const s of sections()) {
        const label = s.label;
        if (!label.classList.contains("ss-head")) {
          label.classList.add("ss-head");
          label.tabIndex = 0;
          label.setAttribute("role", "button");
          label.addEventListener("click", () => toggle(label));
          label.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(label); } });
        }
        // a hidden heading (e.g. Open sessions with no tabs) never hides its items
        const isCollapsed = collapsed.has(keyOf(label)) && !label.hidden;
        label.classList.toggle("ss-collapsed", isCollapsed);
        label.setAttribute("aria-expanded", String(!isCollapsed));
        let n = 0;
        if (isCollapsed) {   // count what's really there (not hidden by anything else), then fold
          for (const it of s.items) it.classList.remove("ss-hidden");
          n = countOf(s.items);
        }
        for (const it of s.items) it.classList.toggle("ss-hidden", isCollapsed);
        let badge = label.querySelector(".ss-count");
        if (isCollapsed) {
          const att = s.items.some((it) => it.querySelector?.(".att-input")) ? "input"
            : s.items.some((it) => it.querySelector?.(".att-done")) ? "done" : null;
          const html = (att ? `<span class="dot att-${att}"></span>` : "") + (n ? String(n) : "");
          if (!badge) { badge = document.createElement("span"); badge.className = "ss-count"; label.appendChild(badge); }
          if (badge.innerHTML !== html) badge.innerHTML = html;
        } else if (badge) badge.remove();
      }
    } finally { busy = false; }
  }

  function toggle(label) {
    const k = keyOf(label);
    collapsed.has(k) ? collapsed.delete(k) : collapsed.add(k);
    save();
    apply();
  }

  // new tabs / lists and shown-hidden headings right away; attention dots (class changes) every 1.5 s
  // (not watching "class" - measuring the count briefly unfolds, which would retrigger it endlessly)
  new MutationObserver(apply).observe(nav, { childList: true, subtree: true, attributes: true, attributeFilter: ["hidden"] });
  apply();
  setInterval(apply, 1500);
})();
