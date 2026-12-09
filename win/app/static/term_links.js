// term_links: make links and "copy" requests from CLIs work in the app's terminal tabs.
//
// - OSC 8 hyperlinks (Claude Code's sign-in URL, Copilot links): clicking opens the FULL url in the default
//   browser through the app's open_url (xterm.js otherwise falls back to confirm()+window.open, which does
//   nothing in the app window). The visible text may be cut/wrapped; the link carries the whole URL.
// - OSC 52 clipboard writes ("c to copy" in Claude Code's login, /copy, etc.): copied to the macOS clipboard.
(function () {
  const done = new WeakSet();

  function openUrl(uri) {
    if (!/^https?:\/\//i.test(uri)) return;
    const api = window.pywebview && window.pywebview.api;
    if (api && api.open_url) api.open_url(uri);
    else window.open(uri, "_blank");
  }

  function b64utf8(b64) {
    const bin = atob(b64);
    const bytes = Uint8Array.from(bin, (c) => c.charCodeAt(0));
    return new TextDecoder().decode(bytes);
  }

  async function copy(text) {
    try {  // the Windows clipboard through the app (the browser clipboard can fail silently in the app window)
      const r = await post("/api/clipboard/copy", { text });
      if (!r || !r.ok) throw new Error("native copy failed");
    } catch (_) { try {
      await navigator.clipboard.writeText(text);
    } catch (_) { // fallback without the async clipboard API
      const ta = document.createElement("textarea");
      ta.value = text; ta.style.position = "fixed"; ta.style.opacity = "0";
      document.body.appendChild(ta); ta.select();
      try { document.execCommand("copy"); } finally { ta.remove(); }
    } }
    const short = text.length > 60 ? text.slice(0, 57) + "…" : text;
    if (typeof toast === "function") toast("Copied to clipboard: " + short);
  }

  function patch(xt) {
    if (!xt || done.has(xt)) return;
    done.add(xt);
    xt.options.linkHandler = {
      activate: (ev, uri) => openUrl(uri),
      allowNonHttpProtocols: false,
    };
    xt.parser.registerOscHandler(52, (data) => {
      // "<selection>;<base64>" ; "?" is a read request, which we never answer
      const i = data.indexOf(";");
      const b64 = i >= 0 ? data.slice(i + 1) : data;
      if (!b64 || b64 === "?") return true;
      try { copy(b64utf8(b64)); } catch (_) { /* not base64: ignore */ }
      return true;
    });
  }

  function scan() {
    if (typeof terms === "undefined") return;
    for (const t of terms.values()) patch(t && t.xt);
  }
  scan();
  setInterval(scan, 500); // tabs are created by terminal.js at any time
})();
