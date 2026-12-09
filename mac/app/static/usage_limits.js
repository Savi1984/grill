// Plan limits (server side: agentscan._limits, usage.py) per account - current session / week (personal plans), monthly spend (Enterprise).
// Shown on Accounts (the app's meters, plus $ amounts and estimates) and at the top of Usage.
(function () {
  if (typeof renderAccounts !== "function") return;
  const style = document.createElement("style");
  style.textContent = `
#ul-limits { display: grid; gap: 10px; margin-bottom: 18px; }
#ul-limits .ul-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(320px, 1fr)); gap: 12px; }
#ul-limits .acct .meter { grid-template-columns: 112px 1fr 50px; }
.acct .meter { grid-template-columns: 112px 1fr 50px; }
.ul-foot-left { margin-left: 120px !important; }
.ul-note { font-size: 11.5px; color: var(--text-secondary); }
.ul-on { justify-self: start; }
`;
  document.head.appendChild(style);

  const until2 = (ts, est) => {
    if (!ts) return "";
    if (ts < Date.now()) return "reset since last update";
    const d = new Date(ts);
    const when = d.toLocaleString(undefined, { weekday: "short", day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
    return (est ? "resets ~" + d.toLocaleDateString(undefined, { day: "numeric", month: "short" }) + " (start of month, estimated)"
                : `resets in ${fmtDur(ts - Date.now())} · ${when}`);
  };

  function meters(a) {
    return Object.values(a.limits || {}).map((l) => {
      const stale = l.resetsAt && l.resetsAt < Date.now() && !l.resetsEstimated;
      const cls = stale ? "stale" : l.pct >= 90 ? "crit" : l.pct >= 75 ? "warn" : "";
      const foot = [l.detail, stale ? "window has reset since this was recorded" : until2(l.resetsAt, l.resetsEstimated)].filter(Boolean).join(" · ");
      return `<div class="meter ${stale ? "is-stale" : ""}"><span>${esc(l.name)}</span>
        <div class="track" role="meter" aria-valuenow="${l.pct}" aria-valuemin="0" aria-valuemax="100" aria-label="${esc(l.name)} used"><div class="fill ${cls}" style="width:${Math.min(100, l.pct)}%"></div></div>
        <span class="pct">${l.pct}%</span></div>
        <div class="meter-foot ul-foot-left" style="margin-top:-6px">${esc(foot)}</div>`;
    }).join("");
  }

  function source(a) {
    if (!a.limitsFetchedAt) return "";
    return `<div class="meter-foot">${a.limitsSource === "status line" ? "Live from Claude Code" : "As last cached by Claude Code"}, ${esc(ago(a.limitsFetchedAt))}</div>`;
  }

  function enableButton(a) {
    if (a.product !== "Claude Code" || a.usageRecorder !== "off") return "";
    const personal = Object.keys(a.limits || {}).every((k) => k !== "spend");
    return `<div class="ul-note">${personal ? "Session and weekly limits show once Claude Code reports them." : ""}</div>
      <button class="btn sm ul-on" data-ul-install="1" title="Adds a small status line to Claude Code that records its plan usage (only the usage numbers)">Show live plan usage</button>`;
  }

  function claudeAccounts() {
    return ((state && state.accounts) || []).filter((a) => a.product === "Claude Code" && a.signedIn !== false);
  }

  function renderUsageLimits() {
    const view = document.querySelector("#view-usage main");
    if (!view) return;
    let box = document.getElementById("ul-limits");
    if (!box) {
      box = document.createElement("section");
      box.id = "ul-limits";
      view.prepend(box);
    }
    const accs = claudeAccounts();
    const html = `<div class="section-head"><h2>Plan limits</h2></div>
      <p class="hint">Personal plans: the current 5-hour session and the weekly limit, and when each resets. Enterprise: the monthly spend limit.</p>
      <div class="ul-grid">${accs.map((a) => `<div class="acct">
        <div class="acct-head"><div><div class="who">${esc(a.identity)}</div>
          <div class="meta">${esc([a.plan && a.plan + " plan", a.org && !/'s Organization$/.test(a.org) ? a.org : null].filter(Boolean).join(" · "))}</div></div>
          <div class="chips">${typeof labelChip === "function" ? labelChip(a.label) : ""}</div></div>
        ${meters(a) || `<div class="ul-note">No plan usage reported yet.</div>`}
        ${source(a)}${enableButton(a)}</div>`).join("") || `<div class="empty">No Claude accounts.</div>`}</div>`;
    if (box.dataset.html !== html) { box.innerHTML = html; box.dataset.html = html; }
  }

  // Accounts page: the app draws the meters; add $ amounts / estimates / the enable button
  const orig = renderAccounts;
  window.renderAccounts = function () {
    orig.apply(this, arguments);
    try {
      const accs = (state && state.accounts) || [];
      for (const card of document.querySelectorAll("#accounts .acct")) {
        const who = card.querySelector(".who")?.textContent;
        const a = accs.find((x) => x.identity === who && x.product === "Claude Code");
        if (!a) continue;
        card.querySelectorAll(".meter, .meter + .meter-foot").forEach((el) => el.remove());
        const after = card.querySelector(".running-count");
        const foot = [...card.querySelectorAll(":scope > .meter-foot")].pop();
        if (foot) foot.remove();
        if (after) after.insertAdjacentHTML("afterend", meters(a) + source(a) + enableButton(a));
      }
    } catch (e) { /* keep the app's own rendering */ }
    renderUsageLimits();
  };

  document.addEventListener("click", async (e) => {
    const b = e.target.closest("[data-ul-install]");
    if (!b) return;
    b.disabled = true;
    try {
      const r = await post("/api/usage/install", {});
      toast(r.message);
    } catch (err) {
      toast("Couldn't set it up: " + err.message, true);
    } finally { b.disabled = false; }
  });
})();
