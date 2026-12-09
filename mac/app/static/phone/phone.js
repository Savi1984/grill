// gRill phone page: paired-phone token in localStorage; sessions list; tap -> live screen; replies (keys / text)
// when the Mac allows them; notifications through a service worker when opened on the secure (HTTPS) address.
(() => {
  const $ = (id) => document.getElementById(id);
  const KEY = "grillPhoneToken";
  let token = localStorage.getItem(KEY) || "";
  let current = null;   // session id being viewed
  let timer = null;

  function esc(s) {
    return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }
  function ago(ms) {
    if (!ms) return "";
    const s = Math.max(0, (Date.now() - ms) / 1000);
    if (s < 60) return "just now";
    if (s < 3600) return Math.floor(s / 60) + " min ago";
    if (s < 86400) return Math.floor(s / 3600) + " h ago";
    return Math.floor(s / 86400) + " d ago";
  }
  function show(which) {
    for (const id of ["pair", "list", "view"]) $(id).classList.toggle("hidden", id !== which);
    if (which !== "view") $("replyBar").classList.add("hidden");
    $("back").classList.toggle("hidden", which !== "view");
  }
  function live(ok) {
    $("live").className = "dot " + (ok ? "on" : "off");
  }
  function error(msg) {
    $("err").textContent = msg || "";
    $("err").classList.toggle("hidden", !msg);
  }

  async function api(path, body) {
    const opts = { headers: { Authorization: "Bearer " + token }, cache: "no-store" };
    if (body !== undefined) {
      opts.method = "POST";
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const r = await fetch(path, opts);
    if (r.status === 401) {
      localStorage.removeItem(KEY);
      token = "";
      startPair("This phone isn't paired any more. Pair it again.");
      throw new Error("unpaired");
    }
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || "HTTP " + r.status);
    return j;
  }

  // ---------------------------------------------------------------- pairing
  function startPair(msg) {
    clearTimeout(timer);
    $("title").textContent = "gRill";
    $("pairMsg").textContent = msg || "";
    const m = location.hash.match(/pair=(\d{6})/);
    if (m) $("code").value = m[1];
    show("pair");
  }
  $("pairBtn").addEventListener("click", async () => {
    $("pairMsg").textContent = "";
    const code = $("code").value.trim();
    if (!/^\d{6}$/.test(code)) { $("pairMsg").textContent = "Enter the 6-digit code from the Mac."; return; }
    try {
      const r = await fetch("/pair", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ code, name: $("devname").value.trim() }),
      });
      const j = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(j.error || "Pairing failed.");
      token = j.token;
      localStorage.setItem(KEY, token);
      history.replaceState(null, "", "/");
      openList();
    } catch (e) {
      $("pairMsg").textContent = e.message;
    }
  });

  // ---------------------------------------------------------------- sessions list
  function label(s) {
    if (s.attention === "input") return ["input", "Needs input"];
    if (s.attention === "done") return ["done", "Finished"];
    if (s.status === "busy") return ["busy", "Working"];
    if (s.status === "waiting") return ["input", "Waiting"];
    return ["", s.status === "idle" ? "Idle" : (s.status || "")];
  }
  async function loadList() {
    try {
      const j = await api("/papi/sessions");
      live(true); error("");
      const ul = $("sessions");
      ul.innerHTML = j.sessions.map((s) => {
        const [cls, txt] = label(s);
        const sub = [s.account, s.folder, ago(s.since)].filter(Boolean).join(" · ");
        return `<li class="${cls}" data-id="${esc(s.id)}"><div class="top"><span class="name">${esc(s.title)}</span>` +
          `<span class="tag ${cls}">${esc(txt)}</span></div><div class="sub">${esc(sub)}</div></li>`;
      }).join("");
      $("empty").classList.toggle("hidden", j.sessions.length > 0);
      $("foot").textContent = `${j.host || "Mac"} · this phone: ${j.device}`;
      notifyUi(j);
    } catch (e) {
      if (e.message !== "unpaired") { live(false); error("Can't reach gRill: " + e.message); }
    }
  }
  function openList() {
    current = null;
    clearTimeout(timer);
    $("title").textContent = "Sessions";
    show("list");
    const tick = async () => { await loadList(); if (!current && token) timer = setTimeout(tick, 4000); };
    tick();
  }
  $("sessions").addEventListener("click", (e) => {
    const li = e.target.closest("li[data-id]");
    if (li) openSession(li.dataset.id);
  });

  // ---------------------------------------------------------------- notifications
  const secure = location.protocol === "https:";
  const standalone = matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
  let swReg = null;
  if (secure && "serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").then((r) => (swReg = r)).catch(() => {});
    navigator.serviceWorker.addEventListener("message", (e) => {
      const m = String((e.data && e.data.open) || "").match(/#s=([^&]+)/);
      if (m && token) openSession(decodeURIComponent(m[1]));
    });
  }
  function notifyUi(j) {
    const sec = $("secure"), btn = $("notifyBtn");
    sec.classList.toggle("hidden", secure || !j.httpsUrl);
    if (!secure && j.httpsUrl) sec.href = j.httpsUrl + "/";
    let label = null;
    if (secure) {
      const canPush = "PushManager" in window && "Notification" in window;
      if (!canPush) label = standalone ? null : "For notifications: Share → Add to Home Screen, then open gRill from there";
      else if (!j.push || Notification.permission !== "granted") label = "Turn on notifications";
    }
    btn.textContent = label || "";
    btn.disabled = !!label && !("PushManager" in window);
    btn.classList.toggle("hidden", !label);
  }
  function b64ToBytes(s) {
    const pad = "=".repeat((4 - (s.length % 4)) % 4);
    const raw = atob((s + pad).replace(/-/g, "+").replace(/_/g, "/"));
    return Uint8Array.from(raw, (c) => c.charCodeAt(0));
  }
  $("notifyBtn").addEventListener("click", async () => {
    try {
      if (!("PushManager" in window)) return;
      const perm = await Notification.requestPermission();
      if (perm !== "granted") { error("Notifications were not allowed. Change it in the phone's Settings → Notifications → gRill."); return; }
      const reg = swReg || (await navigator.serviceWorker.ready);
      const { key } = await api("/papi/push-key");
      let sub = await reg.pushManager.getSubscription();
      if (!sub) sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64ToBytes(key) });
      await api("/papi/subscribe", { subscription: sub.toJSON() });
      $("notifyBtn").classList.add("hidden");
      error("");
    } catch (e) {
      if (e.message !== "unpaired") error("Couldn't turn on notifications: " + e.message);
    }
  });

  // ---------------------------------------------------------------- replies
  async function send(body, btn) {
    if (!current) return false;
    $("replyMsg").textContent = "";
    if (btn) btn.disabled = true;
    try {
      await api("/papi/reply", { id: current, ...body });
      setTimeout(() => current && loadScreen(false), 500);
      setTimeout(() => current && loadScreen(false), 1500);
      return true;
    } catch (e) {
      if (e.message !== "unpaired") $("replyMsg").textContent = e.message;
      return false;
    } finally {
      if (btn) btn.disabled = false;
    }
  }
  document.querySelectorAll("#replyBar [data-key]").forEach((b) =>
    b.addEventListener("click", () => send({ key: b.dataset.key }, b)));
  const text = $("text");
  const grow = () => { text.style.height = "auto"; text.style.height = Math.min(140, text.scrollHeight) + "px"; };
  text.addEventListener("input", grow);
  text.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); $("sendForm").requestSubmit(); }
  });
  $("sendForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const v = text.value.trim();
    if (!v) return;
    if (await send({ text: v }, $("sendBtn"))) { text.value = ""; grow(); }
  });

  // ---------------------------------------------------------------- one session
  async function loadScreen(first) {
    try {
      const s = await api("/papi/screen?id=" + encodeURIComponent(current));
      live(true); error("");
      $("title").textContent = s.title;
      const [, txt] = label(s);
      $("meta").textContent = [txt, s.account, s.folder, s.model].filter(Boolean).join(" · ");
      const pre = $("screen");
      const atBottom = first || pre.getBoundingClientRect().bottom <= innerHeight + 40;
      pre.textContent = s.lines.slice(-80).join("\n");
      $("note").textContent = s.canReply
        ? "Live screen of the gRill tab. The buttons and text go straight to Claude."
        : (s.source === "screen" ? "Live screen of the gRill tab. " : "Runs outside gRill: showing Claude's last message. ") +
          (s.replyNote || "");
      $("replyBar").classList.toggle("hidden", !s.canReply);
      if (atBottom) scrollTo(0, document.body.scrollHeight);
    } catch (e) {
      if (e.message !== "unpaired") { live(false); error(e.message); }
    }
  }
  function openSession(id) {
    current = id;
    clearTimeout(timer);
    $("screen").textContent = "";
    $("replyMsg").textContent = "";
    $("replyBar").classList.add("hidden");
    show("view");
    history.pushState({ s: id }, "", "#s=" + encodeURIComponent(id));
    let first = true;
    const tick = async () => {
      if (current !== id) return;
      await loadScreen(first); first = false;
      if (current === id) timer = setTimeout(tick, 2000);
    };
    tick();
  }
  $("back").addEventListener("click", () => history.back());
  addEventListener("popstate", () => { if (token) openList(); });
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && token) (current ? openSession(current) : openList());
  });

  // ---------------------------------------------------------------- start
  if (!token) startPair();
  else {
    const m = location.hash.match(/s=([^&]+)/);
    if (m) { openList(); openSession(decodeURIComponent(m[1])); } else openList();
  }
})();
