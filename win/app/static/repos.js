// Git repos a Claude session works in (server side: gitinfo.py): on the Dashboard cards and in Running details.
// One row per repo: name · branch · changes · ahead/behind. "via command" repos are a best guess (from cd / git -C).
(function () {
  const style = document.createElement("style");
  style.textContent = `
.repos { display: grid; gap: 3px; margin: 6px 0 2px; font-size: 12px; min-width: 0; }
.repo { display: flex; align-items: center; gap: 6px; min-width: 0; color: var(--text-secondary); white-space: nowrap; }
.repo svg { width: 12px; height: 12px; flex: none; stroke: currentColor; fill: none; stroke-width: 2; }
.repo .rn { color: var(--text-primary); font-weight: 600; overflow: hidden; text-overflow: ellipsis; min-width: 0; flex: 0 1 auto; }
.repo .rb { overflow: hidden; text-overflow: ellipsis; min-width: 0; flex: 0 1 auto; font-family: ui-monospace, monospace; font-size: 11.5px; }
.repo .rs { flex: none; }
.repo .dirty { color: var(--warning, #e5a50a); }
.repo .clean { color: var(--good); }
.repo .conf { color: var(--serious); font-weight: 600; }
.repo .guess { font-style: italic; opacity: .8; }
.repo.more { font-style: italic; }
.kv .repos-kv { grid-column: 1 / -1; }
.repos-kv .repo { font-size: 12.5px; }
.repos-kv .src { flex: none; font-size: 11px; border: 1px solid var(--border); border-radius: 999px; padding: 0 6px; }
.repos-kv .open { margin-left: auto; flex: none; font-size: 11.5px; color: var(--accent, #6aa0ff); cursor: pointer; background: none; border: 0; padding: 0 2px; }
`;
  document.head.appendChild(style);

  const ICON = '<svg viewBox="0 0 24 24"><circle cx="6" cy="6" r="2.5"/><circle cx="6" cy="18" r="2.5"/><circle cx="18" cy="8" r="2.5"/><path d="M6 8.5v7M18 10.5c0 4-6 3-11 5.5"/></svg>';

  function state1(r) {
    if (r.error) return `<span class="rs conf" title="${esc(r.error)}">git error</span>`;
    if (r.branch == null) return `<span class="rs">checking…</span>`;
    const bits = [];
    if (r.conflicts) bits.push(`<span class="conf">${r.conflicts} conflict${r.conflicts > 1 ? "s" : ""}</span>`);
    const n = (r.changed || 0) + (r.untracked || 0);
    bits.push(n ? `<span class="dirty">${n} changed</span>` : `<span class="clean">clean</span>`);
    if (r.ahead) bits.push(`↑${r.ahead}`);
    if (r.behind) bits.push(`↓${r.behind}`);
    if (!r.upstream) bits.push(`<span title="This branch has no remote branch yet">not pushed</span>`);
    return `<span class="rs">${bits.join(" · ")}</span>`;
  }

  function title(r) {
    const n = (r.changed || 0) + (r.untracked || 0);
    return [r.root + (r.wsl ? " (WSL " + r.wsl + ")" : ""), r.branch && "branch " + r.branch, r.upstream && "tracking " + r.upstream,
      n && `${r.changed || 0} modified, ${r.untracked || 0} new`, r.ahead && `${r.ahead} commit(s) not pushed`,
      r.behind && `${r.behind} behind (as of your last fetch)`, "found: " + r.sources.join(", ")].filter(Boolean).join("\n");
  }

  const guess = (r) => r.sources.length === 1 && r.sources[0] === "via command";

  window.repoRows = function (a, max) {
    const rs = a.repos || [];
    if (!rs.length) return "";
    const shown = max ? rs.slice(0, max) : rs;
    return `<div class="repos">${shown.map((r) => `<div class="repo" title="${esc(title(r))}">${ICON}
        <span class="rn ${guess(r) ? "guess" : ""}">${esc(r.name)}</span>${r.branch ? `<span class="rb">${esc(r.branch)}</span>` : ""}${state1(r)}</div>`).join("")}
      ${rs.length > shown.length ? `<div class="repo more">+${rs.length - shown.length} more repo${rs.length - shown.length > 1 ? "s" : ""}</div>` : ""}</div>`;
  };

  function detailRepos(a) {
    const rs = a.repos || [];
    if (!rs.length) return "";
    return `<div class="repos-kv"><span>Git repos</span><div class="repos">${rs.map((r) => `<div class="repo" title="${esc(title(r))}">${ICON}
        <span class="rn ${guess(r) ? "guess" : ""}">${esc(r.name)}</span>${r.branch ? `<span class="rb">${esc(r.branch)}</span>` : ""}${state1(r)}
        ${r.sources.map((s) => `<span class="src">${esc(s)}</span>`).join("")}
        <button class="open" data-open-repo="${esc(r.openPath || r.root)}" title="Open in Explorer">Open folder</button></div>`).join("")}</div></div>`;
  }

  // Dashboard cards: add the rows above the footer
  if (typeof renderLiveCards === "function") {
    const orig = renderLiveCards;
    window.renderLiveCards = function () {
      orig.apply(this, arguments);
      const byPid = Object.fromEntries(((state && state.agents) || []).map((a) => [String(a.pid), a]));
      document.querySelectorAll("#liveCards .lcard[data-pid]").forEach((c) => {
        const a = byPid[c.dataset.pid];
        const html = a ? repoRows(a, 3) : "";
        if (html) c.querySelector(".lcard-foot")?.insertAdjacentHTML("beforebegin", html);
      });
    };
  }

  // Running: expanded details
  if (typeof detailRow === "function") {
    const orig = detailRow;
    window.detailRow = function (a) {
      const html = orig.apply(this, arguments);
      const extra = detailRepos(a);
      return extra ? html.replace(/<\/div><\/td><\/tr>$/, extra + "</div></td></tr>") : html;
    };
  }

  document.addEventListener("click", (e) => {
    const b = e.target.closest("[data-open-repo]");
    if (!b) return;
    e.stopPropagation();
    const api = typeof native === "function" ? native() : null;
    if (api) api.open_path(b.dataset.openRepo);
    else toast(b.dataset.openRepo);
  }, true);
})();
