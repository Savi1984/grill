// WSL folders in the New session dialog: for a WSL account (Claude WSL profile or Copilot in WSL), Browse… opens
// inside the distro and fills in Linux paths, and the folder follows the chosen account (was the wsl_folders extension).
(function () {
  const btn = document.getElementById("newSessionBtn");
  const sel = document.getElementById("newProfile");
  const cwd = document.getElementById("newCwd");
  const browse = document.getElementById("newBrowse");
  const list = document.getElementById("recentFolders");
  const form = document.getElementById("newForm");
  if (!btn || !sel || !cwd || !browse) return;
  const e = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const LAST = "wslFolders.last."; // localStorage key per side: "win" or "wsl:<distro>"

  let targets = {};   // option value -> {distro, home} for WSL accounts
  let winDefault = "";
  let winRecent = [];
  let side = null;    // the side the Folder box currently belongs to

  const uncRe = (d) => new RegExp("^\\\\\\\\(?:wsl\\.localhost|wsl\\$)\\\\" + d.replace(/[.\-]/g, "\\$&") + "(\\\\.*)?$", "i");
  const toLinux = (d, p) => { const m = String(p || "").trim().match(uncRe(d)); return m ? ((m[1] || "\\").replace(/\\/g, "/").replace(/(.)\/$/, "$1")) : null; };
  const toUnc = (d, p) => "\\\\wsl.localhost\\" + d + String(p).replace(/\//g, "\\");
  const current = () => targets[sel.value] || null;
  const sideOf = (t) => (t ? "wsl:" + t.distro : "win");

  function recentFor(t) {
    const all = (typeof sessions !== "undefined" && sessions) || [];
    if (!t) return winRecent;
    const out = [];
    for (const s of all) {
      const lp = toLinux(t.distro, s.cwd) || (s.wsl === t.distro && String(s.cwd || "").startsWith("/") ? s.cwd : null);
      if (lp && !out.includes(lp)) out.push(lp);
    }
    return out;
  }

  function apply(force) {
    const t = current();
    const s = sideOf(t);
    if (list) list.innerHTML = recentFor(t).map((f) => `<option value="${e(f)}">`).join("");
    if (s === side && !force) return;
    const prevSide = side;
    side = s;
    // keep what the user typed if it already fits this side
    const v = cwd.value.trim();
    if (t) {
      const lp = toLinux(t.distro, v);
      if (lp) { cwd.value = lp; return; }
      if (!force || !v.startsWith("/")) cwd.value = localStorage.getItem(LAST + s) || recentFor(t)[0] || t.home || "~";
    } else if (prevSide !== null && (v.startsWith("/") || v.startsWith("~") || /^\\\\wsl/i.test(v))) {
      cwd.value = localStorage.getItem(LAST + s) || winDefault || winRecent[0] || "";
    }
  }

  const orig = btn.onclick;
  btn.onclick = async (ev) => {
    await orig.call(btn, ev);
    winDefault = cwd.value;
    winRecent = [...(list ? list.options : [])].map((o) => o.value).filter((v) => !/^\\\\wsl/i.test(v));
    targets = {};
    try {
      const s = await (await fetch("/api/settings", { cache: "no-store" })).json();
      for (const p of s.profiles || []) if (p.wsl) targets[p.dir] = { distro: p.wsl.distro, home: p.wsl.home };
    } catch (_) { /* Claude WSL accounts unknown: Windows behaviour */ }
    try {  // (orig above is wsl_copilot's wrapper when that loads first, so its options are there now)
      const st = await (await fetch("/api/state", { cache: "no-store" })).json();
      for (const p of st.copilotProfiles || []) targets[p.key] = { distro: p.distro, home: p.userHome || "~" };
    } catch (_) { /* no Copilot profiles */ }
    side = "win";
    apply(true);
  };

  sel.addEventListener("change", () => apply(false));

  browse.onclick = async (ev) => {
    ev.preventDefault();
    const api = window.pywebview && window.pywebview.api;
    if (!api) return;
    const t = current();
    let start = cwd.value.trim();
    if (t) {
      if (start.startsWith("~")) start = t.home + start.slice(1);
      if (start.startsWith("/")) start = toUnc(t.distro, start);
      else if (!/^[a-z]:\\|^\\\\/i.test(start)) start = toUnc(t.distro, t.home);
    }
    const p = await api.pick_folder(start);
    if (!p) return;
    cwd.value = t ? (toLinux(t.distro, p) || p) : p;
  };

  cwd.addEventListener("change", () => {
    const t = current();
    const lp = t && toLinux(t.distro, cwd.value);
    if (lp) cwd.value = lp;
  });

  // remember the folder per side; convert a pasted \\wsl.localhost path before the app's submit handler runs
  form.addEventListener("submit", () => {
    const t = current();
    const lp = t && toLinux(t.distro, cwd.value);
    if (lp) cwd.value = lp;
    if (cwd.value.trim()) localStorage.setItem(LAST + sideOf(t), cwd.value.trim());
  }, true);
})();
