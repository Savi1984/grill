"use strict";
// Sidebar "Claude chat": a fixed list of claude.ai accounts (Personal / Enterprise, in Settings: chatAccounts).
// Clicking one shows a menu of the browser profiles on this Mac (Chrome / Edge / Brave with their signed-in
// account, and Safari); claude.ai opens in the one you pick, as an app window. The last choice is listed first.
// (Was the app's embedded chat windows + the chat_edge extension. Server side: chat.py.)

let chatAccounts = [];

(function () {
  const style = document.createElement("style");
  style.textContent = `
#ce-menu { position: fixed; z-index: 50; min-width: 270px; max-width: 360px; background: var(--surface-1); border: 1px solid var(--border);
  border-radius: 10px; box-shadow: 0 8px 28px rgba(0,0,0,.35); padding: 6px; display: grid; gap: 2px; }
#ce-menu .ce-h { font-size: 11.5px; color: var(--text-secondary); padding: 4px 8px 6px; }
#ce-menu button { font: inherit; font-size: 13px; text-align: left; display: block; width: 100%;
  padding: 7px 8px; border: 0; border-radius: 7px; background: transparent; color: var(--text-primary); cursor: pointer; }
#ce-menu button:hover, #ce-menu button:focus-visible { background: var(--surface-2); outline: none; }
#ce-menu .ce-row { display: grid; grid-template-columns: 22px minmax(0, 1fr); gap: 2px 8px; align-items: center; }
#ce-menu .ce-ic { grid-row: span 2; width: 22px; height: 22px; border-radius: 50%; display: grid; place-items: center; font-size: 11px; font-weight: 700; color: #fff; }
#ce-menu .ce-ic.edge { background: #0c7bd6; } #ce-menu .ce-ic.chrome { background: #db4437; }
#ce-menu .ce-ic.brave { background: #fb542b; } #ce-menu .ce-ic.safari { background: #1a8cff; }
#ce-menu .ce-sub { font-size: 11.5px; color: var(--text-secondary); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
#ce-menu .ce-last { color: var(--accent); font-size: 11px; margin-left: 6px; }
`;
  document.head.appendChild(style);
})();

async function loadChat() {
  try {
    chatAccounts = (await (await fetch("/api/chat", { cache: "no-store" })).json()).accounts;
  } catch (e) { return; }
  renderChatList();
  if (currentView === "settings" && $("chatSettings")) renderChatSettings();
}
setInterval(loadChat, 15000);
loadChat();

function renderChatList() {
  const html = chatAccounts.map((a) => `
    <button class="nav-item" data-chat="${esc(a.id)}" title="Open claude.ai as ${esc(a.name)}${a.browser ? " (last: " + esc(a.browser) + ")" : ""}">
      <svg viewBox="0 0 24 24"><path d="M21 12a8 8 0 0 1-11.6 7.1L4 21l1.9-5.4A8 8 0 1 1 21 12z"/></svg>
      <span class="label">${esc(a.name)}</span>
    </button>`).join("");
  if ($("chatList").dataset.html !== html) { $("chatList").innerHTML = html; $("chatList").dataset.html = html; }
}

let chatMenu = null;
const closeChatMenu = () => { if (chatMenu) { chatMenu.remove(); chatMenu = null; } };

async function openChat(id, anchor) {
  closeChatMenu();
  let r;
  try { r = await post("/api/chat/browsers", { id }); } catch (e) { return toast("Couldn't list browsers: " + e.message, true); }
  if (!r.options.length) return toast("No browser found (Chrome, Edge, Brave or Safari)", true);
  chatMenu = document.createElement("div");
  chatMenu.id = "ce-menu";
  chatMenu.setAttribute("role", "menu");
  const last = r.last || {};
  const letter = { chrome: "C", edge: "E", brave: "B", safari: "S" };
  chatMenu.innerHTML = `<div class="ce-h">Open Claude · ${esc(r.account)} in</div>` + r.options.map((o) => {
    const isLast = o.browser === last.browser && o.profile === last.profile;
    return `<button role="menuitem" data-b="${esc(o.browser)}" data-p="${esc(o.profile)}"><div class="ce-row">
      <span class="ce-ic ${esc(o.browser)}">${letter[o.browser] || "?"}</span>
      <span>${o.browser === "safari" ? "Safari" : `${esc(o.label)} · ${esc(o.name)}`}${isLast ? '<span class="ce-last">last used</span>' : ""}</span>
      <span class="ce-sub">${esc(o.account || "no browser account signed in")}</span></div></button>`;
  }).join("");
  document.body.appendChild(chatMenu);
  const rect = anchor.getBoundingClientRect();
  const top = Math.min(rect.top, window.innerHeight - chatMenu.offsetHeight - 8);
  chatMenu.style.left = Math.min(rect.right + 6, window.innerWidth - chatMenu.offsetWidth - 8) + "px";
  chatMenu.style.top = Math.max(8, top) + "px";
  chatMenu.querySelector("button")?.focus();
  chatMenu.addEventListener("click", async (e) => {
    const b = e.target.closest("button[data-b]");
    if (!b) return;
    closeChatMenu();
    try { toast((await post("/api/chat/open", { id, browser: b.dataset.b, profile: b.dataset.p })).message); loadChat(); }
    catch (err) { toast("Couldn't open: " + err.message, true); }
  });
  chatMenu.addEventListener("keydown", (e) => {
    const items = [...chatMenu.querySelectorAll("button")];
    const i = items.indexOf(document.activeElement);
    if (e.key === "Escape") { closeChatMenu(); anchor.focus(); }
    else if (e.key === "ArrowDown") { e.preventDefault(); items[(i + 1) % items.length].focus(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); items[(i - 1 + items.length) % items.length].focus(); }
  });
}

document.addEventListener("click", (e) => {
  const b = e.target.closest("#chatList [data-chat], [data-chat-open]");
  if (b) {
    e.preventDefault(); e.stopPropagation();
    return openChat(b.dataset.chat || b.dataset.chatOpen, b);
  }
  if (chatMenu && !e.target.closest("#ce-menu")) closeChatMenu();
}, true);
window.addEventListener("blur", closeChatMenu);

// ---------------- Settings card
function chatSettingsHtml() {
  return `<div class="card" id="chatSettings"></div>`;
}

function renderChatSettings() {
  const el = $("chatSettings");
  if (!el) return;
  el.innerHTML = `
    <h3>Claude chat</h3>
    <p class="hint">Opening a chat account lets you pick the browser and profile (Chrome, Edge, Brave or Safari), so the account that's
      already signed in there is used, including a work sign-in (SSO). claude.ai opens as an app window; the last choice is listed first.
      gRill never sees your password, doesn't read your chats, and never changes or deletes a browser profile.</p>
    <table class="stable"><thead><tr><th>Account</th><th>Last opened in</th><th></th></tr></thead><tbody>
      ${chatAccounts.map((a) => `<tr>
        <td><b>${esc(a.name)}</b></td>
        <td class="small">${esc(a.browser ? `${a.browser}${a.last && a.last.browser !== "safari" ? " · " + a.last.profile : ""}` : "Not opened yet")}</td>
        <td class="row-actions"><button class="btn sm" data-chat-open="${esc(a.id)}">Open…</button></td></tr>`).join("")}
    </tbody></table>
    <label class="check"><input type="checkbox" id="chatAppWin" ${cfg && cfg.settings.chatAppWindow ? "checked" : ""}>
      Open as an app window (no tabs or address bar) in Chrome / Edge / Brave</label>
    <p class="small">The list is fixed (<code>chatAccounts</code> in <code>${esc(cfg ? cfg.paths.settings : "settings.json")}</code>).</p>`;
  $("chatAppWin").onchange = async (e) => {
    try { await post("/api/settings", { settings: { chatAppWindow: e.target.checked } }); toast("Saved"); if (cfg) cfg.settings.chatAppWindow = e.target.checked; }
    catch (err) { toast(err.message, true); }
  };
}
