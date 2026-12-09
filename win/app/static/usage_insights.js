// Usage page: pick 7 / 14 / 30 days, and see per account / model / project what it would cost at API prices.
// Data: state.history (agentscan.scan_history: 30 days from local transcripts; cost = agentscan.PRICES estimate).
(function () {
  if (typeof renderChart !== "function") return;
  const style = document.createElement("style");
  style.textContent = `
.ui-period { display: inline-flex; border: 1px solid var(--border); border-radius: 8px; overflow: hidden; margin-right: 8px; }
.ui-period button { font: inherit; font-size: 12.5px; padding: 5px 11px; border: 0; background: transparent; color: var(--text-secondary); cursor: pointer; }
.ui-period button[aria-pressed="true"] { background: var(--surface-2, var(--surface-1)); color: var(--text-primary); font-weight: 600; }
#ui-insights { display: grid; gap: 14px; margin-top: 18px; }
#ui-insights .ui-cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 12px; }
#ui-insights .ui-card { border: 1px solid var(--border); border-radius: 10px; padding: 12px 14px; background: var(--surface-1); min-width: 0; }
#ui-insights .ui-card .k { font-size: 12px; color: var(--text-secondary); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
#ui-insights .ui-card .v { font-size: 22px; font-weight: 650; margin-top: 2px; font-variant-numeric: tabular-nums; }
#ui-insights .ui-card .s { font-size: 12px; color: var(--text-secondary); margin-top: 2px; }
#ui-insights .ui-two { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 2fr); gap: 14px; align-items: start; }
@media (max-width: 1100px) { #ui-insights .ui-two { grid-template-columns: minmax(0, 1fr); } }
#ui-insights table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
#ui-insights th, #ui-insights td { padding: 6px 8px; border-bottom: 1px solid var(--grid, var(--border)); text-align: left; }
#ui-insights th { color: var(--text-secondary); font-weight: 500; }
#ui-insights td.num, #ui-insights th.num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
#ui-insights td.p { max-width: 0; width: 45%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
#ui-insights .bar { height: 6px; border-radius: 3px; background: var(--accent, #6aa0ff); opacity: .75; min-width: 2px; }
#ui-insights .muted { color: var(--text-secondary); }
`;
  document.head.appendChild(style);

  window.usagePeriod = +localStorage.getItem("usage.period") || 14;
  const money = (v) => (v >= 100 ? "$" + Math.round(v).toLocaleString() : "$" + v.toFixed(2));
  const sum = (arr) => arr.reduce((a, b) => a + b, 0);
  const shortM = (m) => (typeof shortModel === "function" ? shortModel(m) : m);

  function picker() {
    const head = document.querySelector("#view-usage .viz-root .section-head .filters");
    if (!head || head.querySelector(".ui-period")) return;
    const box = document.createElement("div");
    box.className = "ui-period";
    box.setAttribute("role", "group");
    box.setAttribute("aria-label", "Period");
    box.innerHTML = [7, 14, 30].map((n) => `<button type="button" data-days="${n}">${n} days</button>`).join("");
    head.prepend(box);
    box.addEventListener("click", (e) => {
      const b = e.target.closest("[data-days]");
      if (!b) return;
      window.usagePeriod = +b.dataset.days;
      localStorage.setItem("usage.period", String(window.usagePeriod));
      window.renderChart();
    });
  }

  function render() {
    picker();
    const n = window.usagePeriod;
    document.querySelectorAll("#view-usage .ui-period button").forEach((b) => b.setAttribute("aria-pressed", String(+b.dataset.days === n)));
    const hint = document.querySelector("#view-usage .viz-root > .hint");
    if (hint) hint.textContent = `Last ${n} days, from local transcripts. Tokens = input + output + cache writes (cache reads excluded, they're near-free and would dwarf everything).`;

    const h = state.history || {};
    const days = (h.days || []).length;
    if (!days) return;
    const from = Math.max(0, days - n);
    const accs = (h.accounts || []).map((a) => {
      const d = a.days.slice(from);
      return { a, tokens: sum(d.map((x) => x.tokens)), cost: sum(d.map((x) => x.cost || 0)), msgs: sum(d.map((x) => x.messages)),
               today: a.days.at(-1)?.cost || 0 };
    }).filter((x) => x.tokens > 0);
    const models = {};
    for (const a of h.accounts || []) for (const d of a.days.slice(from)) for (const [m, [t, c]] of Object.entries(d.models || {})) {
      const o = (models[m] = models[m] || { t: 0, c: 0 });
      o.t += t; o.c += c;
    }
    const mlist = Object.entries(models).sort((x, y) => y[1].c - x[1].c);
    const projs = (h.projects || []).map((p) => ({ p, t: sum(p.tokens.slice(from)), c: sum(p.cost.slice(from)), m: sum(p.messages.slice(from)) }))
      .filter((x) => x.t > 0).sort((x, y) => y.c - x.c).slice(0, 15);
    const total = sum(accs.map((x) => x.cost));
    const topC = projs.length ? projs[0].c : 1;

    let box = document.getElementById("ui-insights");
    if (!box) {
      box = document.createElement("section");
      box.id = "ui-insights";
      const root = document.querySelector("#view-usage .viz-root");
      if (!root) return;
      root.after(box);
    }
    const html = `
      <div class="section-head"><h2>What it would cost at API prices</h2></div>
      <p class="hint">An estimate from token counts and Claude API list prices. Pro and Max plans are flat-rate and Enterprise is billed by your organization, so this isn't a bill: it shows where the usage goes.</p>
      <div class="ui-cards">
        ${accs.map((x) => `<div class="ui-card"><div class="k">${esc(x.a.label)}: ${esc(x.a.identity)}</div>
          <div class="v">${money(x.cost)}</div>
          <div class="s">${fmtNum(x.tokens)} tokens · ${x.msgs.toLocaleString()} responses · today ${money(x.today)}</div></div>`).join("")}
        ${accs.length > 1 ? `<div class="ui-card"><div class="k">All accounts</div><div class="v">${money(total)}</div>
          <div class="s">${fmtNum(sum(accs.map((x) => x.tokens)))} tokens in ${n} days</div></div>` : ""}
        ${accs.length ? "" : `<div class="empty">No Claude Code usage in the last ${n} days.</div>`}
      </div>
      <div class="ui-two">
        <div class="chart-card"><h3>By model</h3>
          <table><thead><tr><th>Model</th><th class="num">Tokens</th><th class="num">Cost</th></tr></thead><tbody>
          ${mlist.map(([m, o]) => `<tr><td>${esc(shortM(m))}</td><td class="num">${fmtNum(o.t)}</td><td class="num">${money(o.c)}</td></tr>`).join("") || `<tr><td colspan="3" class="muted">None</td></tr>`}
          </tbody></table></div>
        <div class="chart-card"><h3>By project <span class="small muted">(top ${projs.length})</span></h3>
          <table><thead><tr><th>Folder</th><th>Account</th><th class="num">Tokens</th><th class="num">Cost</th><th style="width:18%"></th></tr></thead><tbody>
          ${projs.map((x) => `<tr><td class="p" title="${esc(x.p.path)}">${esc(x.p.name)}</td><td class="muted">${esc(x.p.accounts.join(", "))}</td>
            <td class="num">${fmtNum(x.t)}</td><td class="num">${money(x.c)}</td>
            <td><div class="bar" style="width:${Math.max(2, (x.c / (topC || 1)) * 100)}%"></div></td></tr>`).join("") || `<tr><td colspan="5" class="muted">None</td></tr>`}
          </tbody></table></div>
      </div>`;
    if (box.dataset.html !== html) { box.innerHTML = html; box.dataset.html = html; }
  }

  const orig = renderChart;
  window.renderChart = function () {
    orig.apply(this, arguments);
    try { render(); } catch (e) { console.error(e); }
  };
})();
