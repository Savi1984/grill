"use strict";
// Settings > "Phone access": phone page over Tailscale in WSL (app/phone_server.py + phone_relay.py). Added after the Phone alerts card.
(() => {
  let pairTimer = null;
  const ago = (ms) => {
    if (!ms) return "never";
    const s = (Date.now() - ms) / 1000;
    if (s < 90) return "just now";
    if (s < 3600) return Math.round(s / 60) + " min ago";
    if (s < 86400) return Math.round(s / 3600) + " h ago";
    return Math.round(s / 86400) + " days ago";
  };
  const MODES = [["reply", "View and reply"], ["view", "View only"], ["hidden", "Hidden"]];

  function card() {
    const s = draft;
    return `<div class="card" id="phoneAccessCard">
      <h3>Phone access (Tailscale)</h3>
      <p class="hint">See your Claude sessions on your phone from anywhere: a list of sessions and the live screen of each one. Uses <b>Tailscale inside WSL</b> (nothing is installed on Windows) and the free Tailscale app on the phone, signed in to the same account. Only devices in your Tailscale network can reach it, and only phones you pair here. Sessions from every distro (and Windows) show up.</p>
      <label class="check"><input type="checkbox" id="paOn" ${s.phoneAccess ? "checked" : ""}> Allow phone access while gRill is open</label>
      <label class="field inline">Port <input type="number" id="paPort" min="1024" max="65530" value="${esc(s.phonePort || 10784)}"></label>
      <label class="field inline">Tailscale runs in WSL distro <select id="paDistro"><option value="">${esc(s.phoneWslDistro || "automatic")}</option></select></label>
      <div id="paStatus" class="small">Checking…</div>
      <div id="paHttps" class="small"></div>
      <div id="paSetup" class="small"></div>
      <div id="paPair"></div>
      <label class="check"><input type="checkbox" id="paReplies" ${s.phoneAllowReplies ? "checked" : ""}> Allow replies from the phone</label>
      <p class="small">Only for accounts set to <b>View and reply</b> below, and only sessions running in a gRill tab (not Windows Terminal or VS Code). The phone can press 1–4, Enter, Esc, ↑ ↓ and send a line of text; nothing else (no Ctrl+C). Every reply is listed below.</p>
      <label class="check"><input type="checkbox" id="paPush" ${s.phonePush !== false ? "checked" : ""}> Send notifications to paired phones</label>
      <p class="small">Uses the same “Send when” and “Only when” choices as Phone alerts above, and taps open the session. Each phone turns them on from the gRill home-screen icon (secure address). <button class="btn" id="paPushTest" type="button">Send test notification</button></p>
      <label class="check"><input type="checkbox" id="paAwake" ${s.phoneKeepAwake ? "checked" : ""}> Keep this PC awake while phone access is on and Claude sessions are running</label>
      <p class="small">Stops idle sleep only. Closing the lid or choosing Sleep still puts the PC to sleep. <span id="paAwakeNow"></span></p>
      <h4>Paired phones</h4>
      <div id="paDevices" class="small">–</div>
      <h4>What each account shows on the phone</h4>
      <div id="paAccounts" class="small">–</div>
      <p class="small">Work sessions default to <b>View only</b>; <b>Hidden</b> sessions never reach the phone (no screen, no notifications).</p>
      <h4>Recent replies from the phone</h4>
      <div id="paReplyLog" class="small">–</div>
    </div>`;
  }

  async function refresh() {
    const box = $("phoneAccessCard");
    if (!box) return;
    let st;
    try { st = await post("/api/phone/access", {}); } catch (e) { $("paStatus").textContent = e.message; return; }
    const stEl = $("paStatus");
    if (!st.enabled) stEl.innerHTML = "Off.";
    else if (st.running) stEl.innerHTML = `<b style="color:var(--ok, #4cc38a)">On</b> at <code>${esc(st.url)}</code>` +
      (st.port !== st.wantPort ? ` <span class="small">(port ${st.wantPort} was busy, so ${st.port} is used)</span>` : "");
    else stEl.innerHTML = `<b style="color:#e5484d">Not running:</b> ${esc(st.error || "starting…")}`;
    const h = st.https || {};
    $("paHttps").innerHTML = !st.running ? "" : h.on
      ? `Secure address: <code>${esc(h.url)}</code> (use this one on the phone for notifications)`
      : h.error === "operator"
        ? `Secure address: Tailscale in WSL needs permission for gRill. In a WSL terminal run once: <code>sudo tailscale set --operator=$USER</code>, then <button class="btn" id="paHttpsRetry" type="button">Try again</button>`
      : h.error === "certs"
        ? `Secure address: off. Turn on <b>HTTPS Certificates</b> in the Tailscale admin console (DNS page), then <button class="btn" id="paHttpsRetry" type="button">Check again</button>`
        : h.error ? `Secure address failed: ${esc(h.error)} <button class="btn" id="paHttpsRetry" type="button">Try again</button>` : "Secure address: starting…";
    const hr = $("paHttpsRetry");
    if (hr) hr.onclick = async () => { hr.disabled = true; try { await post("/api/phone/https-retry", {}); } catch (e) { toast(e.message, true); } refresh(); };
    const w = st.wsl || {};
    const ds = $("paDistro");
    if (ds && (w.distros || []).length && ds.options.length < 2) {
      ds.innerHTML = `<option value="">automatic${w.distro && !cfg.settings.phoneWslDistro ? " (" + esc(w.distro) + ")" : ""}</option>` +
        w.distros.map((d) => `<option value="${esc(d)}" ${cfg.settings.phoneWslDistro === d ? "selected" : ""}>${esc(d)}</option>`).join("");
    }
    $("paSetup").innerHTML = st.enabled && !st.running && w.distro && !w.installed && /installed/.test(st.error || "")
      ? `<p><b>Set up Tailscale in WSL (${esc(w.distro)})</b>, once. In a WSL terminal:</p>
         <pre>curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up
sudo tailscale set --operator=$USER</pre>
         <p>The second line shows a link: open it and sign in. The last line lets gRill turn on the secure address. On the phone, install Tailscale and sign in to the same account. Install it in <b>one</b> distro only.</p>`
      : "";
    $("paAwakeNow").textContent = st.awake ? "Keeping awake now." : "";
    $("paReplyLog").innerHTML = (st.replies || []).length
      ? `<table class="stable"><thead><tr><th>When</th><th>Phone</th><th>Session</th><th>Sent</th></tr></thead><tbody>` +
        st.replies.map((r) => `<tr><td>${esc(ago(r.t))}</td><td>${esc(r.device)}</td><td>${esc((r.account ? r.account + ": " : "") + (r.session || ""))}</td><td>${esc(r.what)}</td></tr>`).join("") + `</tbody></table>`
      : "None yet.";
    if (!st.pairing && !$("paPair").dataset.code) $("paPair").innerHTML = st.running
      ? `<button class="btn" id="paPairBtn" type="button">Pair a phone</button>` : "";
    const pb = $("paPairBtn");
    if (pb) pb.onclick = startPair;

    $("paDevices").innerHTML = st.devices.length
      ? `<table class="stable"><thead><tr><th>Name</th><th>Paired</th><th>Last seen</th><th>Notifications</th><th></th></tr></thead><tbody>` +
        st.devices.map((d) => `<tr><td>${esc(d.name)}</td><td>${esc(new Date(d.created).toLocaleDateString())}</td><td>${esc(ago(d.lastSeen))}</td><td>${d.push ? "On" : "Off"}</td>` +
          `<td><button class="btn" data-pa-remove="${esc(d.id)}" type="button">Remove</button></td></tr>`).join("") + `</tbody></table>`
      : "No phones paired yet.";
    document.querySelectorAll("[data-pa-remove]").forEach((b) => (b.onclick = async () => {
      if (!confirm("Remove this phone? It won't be able to connect until you pair it again.")) return;
      try { toast((await post("/api/phone/remove", { id: b.dataset.paRemove })).message); } catch (e) { toast(e.message, true); }
      refresh();
    }));

    $("paAccounts").innerHTML = st.accounts.length
      ? `<table class="stable"><thead><tr><th>Account</th><th>Signed in as</th><th>On the phone</th></tr></thead><tbody>` +
        st.accounts.map((a) => `<tr><td>${esc(a.label || "")}</td><td>${esc(a.identity || "")}</td><td><select data-pa-acc="${esc(a.id)}">` +
          MODES.map(([v, t]) => `<option value="${v}" ${a.mode === v ? "selected" : ""}>${t}</option>`).join("") + `</select></td></tr>`).join("") +
        `</tbody></table>`
      : "No signed-in Claude accounts found.";
    document.querySelectorAll("[data-pa-acc]").forEach((sel) => (sel.onchange = async () => {
      const modes = { ...(cfg.settings.phoneAccountModes || {}) };
      document.querySelectorAll("[data-pa-acc]").forEach((x) => (modes[x.dataset.paAcc] = x.value));
      try {
        await post("/api/settings", { settings: { phoneAccountModes: modes } });
        draft.phoneAccountModes = cfg.settings.phoneAccountModes = modes;
        toast("Saved. The phone shows the change within a few seconds.");
      } catch (e) { toast(e.message, true); }
    }));
  }

  async function startPair() {
    let r;
    try { r = await post("/api/phone/pair", {}); } catch (e) { toast(e.message, true); return; }
    const box = $("paPair");
    box.dataset.code = r.code;
    box.innerHTML = `<div class="pa-pair">
        ${r.qr ? `<div class="pa-qr">${r.qr}</div>` : ""}
        <div><p>On the phone, open the camera and scan the code, or open <code>${esc(r.url)}</code> in Safari/Chrome and enter:</p>
          <p class="pa-code">${esc(r.code.slice(0, 3))} ${esc(r.code.slice(3))}</p>
          <p class="small" id="paLeft"></p>
          <p class="small">Tip: in Safari, Share → <b>Add to Home Screen</b> makes it open like an app.</p>
          <button class="btn" id="paCancel" type="button">Done</button></div></div>`;
    const end = () => { clearInterval(pairTimer); delete box.dataset.code; post("/api/phone/pair-cancel", {}).catch(() => {}); box.innerHTML = ""; refresh(); };
    $("paCancel").onclick = end;
    const before = (await post("/api/phone/access", {})).devices.length;
    clearInterval(pairTimer);
    pairTimer = setInterval(async () => {
      if (!$("paLeft")) return clearInterval(pairTimer);
      const left = Math.round((r.expiresAt - Date.now()) / 1000);
      $("paLeft").textContent = left > 0 ? `Code works for ${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}` : "Code expired.";
      if (left <= 0) return end();
      if (left % 3 === 0) {
        const st = await post("/api/phone/access", {}).catch(() => null);
        if (st && st.devices.length > before) { toast("Phone paired"); end(); }
      }
    }, 1000);
  }

  function wire() {
    const card0 = [...document.querySelectorAll("#view-settings .card, .card")].find((c) => /Phone alerts \(ntfy\)/.test(c.querySelector("h3")?.textContent || ""));
    if (!card0 || $("phoneAccessCard")) return;
    card0.insertAdjacentHTML("afterend", card());
    $("paOn").onchange = async (e) => {
      try {
        await post("/api/settings", { settings: { phoneAccess: e.target.checked } });
        draft.phoneAccess = cfg.settings.phoneAccess = e.target.checked;
        toast(e.target.checked ? "Phone access on" : "Phone access off");
      } catch (err) { toast(err.message, true); }
      setTimeout(refresh, 600);
    };
    const flag = (id, key, on, off) => ($(id).onchange = async (e) => {
      try {
        await post("/api/settings", { settings: { [key]: e.target.checked } });
        draft[key] = cfg.settings[key] = e.target.checked;
        toast(e.target.checked ? on : off);
      } catch (err) { toast(err.message, true); }
      setTimeout(refresh, 600);
    });
    flag("paReplies", "phoneAllowReplies", "Replies from the phone on", "Replies from the phone off");
    flag("paPush", "phonePush", "Phone notifications on", "Phone notifications off");
    flag("paAwake", "phoneKeepAwake", "Keeps the PC awake while sessions run", "PC sleeps as usual");
    $("paPushTest").onclick = async (e) => {
      e.target.disabled = true;
      try { toast((await post("/api/phone/push-test", {})).message); } catch (err) { toast(err.message, true); }
      e.target.disabled = false;
    };
    $("paDistro").onchange = async (e) => {
      try {
        await post("/api/settings", { settings: { phoneWslDistro: e.target.value } });
        draft.phoneWslDistro = cfg.settings.phoneWslDistro = e.target.value;
        toast("Saved");
      } catch (err) { toast(err.message, true); }
      setTimeout(refresh, 800);
    };
    $("paPort").onchange = async (e) => {
      try {
        await post("/api/settings", { settings: { phonePort: +e.target.value } });
        draft.phonePort = cfg.settings.phonePort = +e.target.value;
        toast("Port saved");
      } catch (err) { toast(err.message, true); e.target.value = cfg.settings.phonePort; }
      setTimeout(refresh, 600);
    };
    refresh();
  }

  const orig = window.renderSettings;
  window.renderSettings = function (...a) {
    const r = orig.apply(this, a);
    try { wire(); } catch (e) { console.error(e); }
    return r;
  };
  setInterval(() => { if ($("phoneAccessCard") && $("phoneAccessCard").offsetParent && !$("paPair").dataset.code) refresh(); }, 10000);
})();
