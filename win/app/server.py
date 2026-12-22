"""gRill (Windows) - local HTTP API + UI server used by AgentDashboard.pyw.

Binds to 127.0.0.1 only; data never leaves this machine. Can also be run standalone for debugging
(opens in your browser; folder pickers and notifications need the app window):
    python app/server.py --port 8770
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import agentscan
import chat
import limitwatch
import winos
import menubar
import package
import phone
import phone_server
import rag
import rag_search
import switch_account
import usage
import wsl
from agentscan import Scanner
from names import Names, clean as clean_name
from restore import Restore
from subagents import Subagents
from terminals import TerminalManager

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "static")
LAUNCHER = os.path.normpath(os.path.join(HERE, "..", "AgentDashboard.pyw"))
STARTUP_LNK = os.path.join(winos.STARTUP_DIR, "gRill.lnk")
ALLOWED_HOSTS = {"127.0.0.1", "localhost"}
scanner = Scanner(interval=4.0)
scanner.on_session_end = rag.session_ended  # update the linked Local RAG when a session stops/closes
terminals = TerminalManager()
names = Names(scanner, terminals)
restore = Restore(scanner, terminals, names)
subagents = Subagents(scanner, terminals)
limits = limitwatch.Watcher(scanner)
window_hooks = {}  # set by AgentDashboard.pyw: {"show": fn, "js": fn(code), "quit": fn, "log": fn}


def start_background():
    scanner.start()
    limits.start()
    phone_server.start(scanner, terminals, names, menubar.attention)
mimetypes.add_type("text/javascript", ".js")


# ------------------------------------------------------------------ start with Windows (Startup folder shortcut)
def startup_enabled():
    return os.path.isfile(STARTUP_LNK)


def set_startup(enabled):
    if not enabled:
        if os.path.isfile(STARTUP_LNK):
            os.remove(STARTUP_LNK)
        return False
    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    winos.shortcut(STARTUP_LNK, pyw if os.path.isfile(pyw) else sys.executable, f'"{LAUNCHER}"',
                   os.path.dirname(LAUNCHER), os.path.join(os.path.dirname(LAUNCHER), "icon.ico"))
    return startup_enabled()


def settings_payload(include_tools=False):
    s = agentscan.load_settings()
    saved = {agentscan._key(x["dir"]) for x in s["claudeProfiles"]}
    profiles = [{"name": p["account"]["profileName"], "dir": p["configDir"], "identity": p["account"]["identity"],
                 "signedIn": p["account"]["signedIn"], "plan": p["account"].get("plan"),
                 "org": p["account"].get("org"), "label": p["account"]["label"],
                 "isDefault": p["account"]["profileName"] == "Default" and not p.get("wsl"),
                 "wsl": p.get("wsl"), "offline": p.get("offline", False),
                 "usageRecorder": p["account"].get("usageRecorder"),
                 "accountId": p["account"]["id"], "limits": limitwatch.live_limits(p["account"]),
                 "saved": agentscan._key(p["configDir"]) in saved}
                for p in agentscan.claude_profiles(s)]
    out = {
        "settings": {k: s[k] for k in agentscan.DEFAULT_SETTINGS},
        "firstRun": s["firstRun"],
        "profiles": profiles,
        "accounts": scanner.snapshot().get("accounts", []),
        "startAtLogin": startup_enabled(),
        "startWithWindows": startup_enabled(),
        "paths": {"settings": agentscan.SETTINGS_PATH, "data": agentscan.DATA_DIR, "app": os.path.dirname(HERE),
                  "home": agentscan.HOME, "ragScripts": rag.scripts_dir(s)},
        "requirements": {"terminals": terminals.available, "pywinpty": terminals.available,
                         "psutil": winos.psutil is not None, "wsl": wsl.available()},
        "app": package.info(),
        "detectedClaude": agentscan.claude_exe(s),
        "platform": "windows",
    }
    if include_tools:
        out["tools"] = agentscan.detect_tools(s)
    return out


def attention_notify(body):
    s = agentscan.load_settings()
    kind = "input" if body.get("kind") == "input" else "done"
    clean = lambda v, n: re.sub(r"[\x00-\x1f\x7f]", " ", str(v or "")).strip()[:n]  # noqa: E731
    name = clean(body.get("name"), 60) or "A session"
    detail = clean(body.get("detail"), 120)
    res = {"ok": True, "shown": False, "bounced": False}
    away = body.get("away", True) is not False
    res["phone"] = phone.session_alert(kind, clean(body.get("account"), 30), name, away,
                                       clean(body.get("sessionId"), 80) or None, clean(body.get("accountId"), 300) or None)
    if not away:  # the page already showed a toast
        return res
    if s.get("notifications", True):
        res["shown"] = winos.notify(("Needs your input: " if kind == "input" else "Finished: ") + name[:40],
                                    detail or ("Claude is waiting for you." if kind == "input" else "The session is done."),
                                    "gRill")
    if s.get("dockBounce", True):
        res["bounced"] = winos.bounce_dock(critical=kind == "input")
    return res


def attention_summary(body):
    n_in, n_done = int(body.get("input") or 0), int(body.get("done") or 0)
    items = [{"kind": "input" if i.get("kind") == "input" else "done",
              "name": re.sub(r"[\x00-\x1f\x7f]", " ", str(i.get("name") or ""))[:60],
              "terminalId": i.get("terminalId") if re.fullmatch(r"t\d+", str(i.get("terminalId") or "")) else None}
             for i in (body.get("items") or [])[:10] if isinstance(i, dict)]
    menubar.attention.update(input=n_in, done=n_done, items=items)
    return {"ok": True}


def show_window(_body):
    fn = window_hooks.get("show")
    if fn:
        fn()
    return {"ok": True}


# POST actions: path -> fn(body) -> dict. All of them get the same checks (see do_POST).
POSTS = {
    "/api/resume": lambda b: scanner.resume_session(str(b.get("sessionId", "")), terminals,
                                                    title=names.get(str(b.get("sessionId", "")))),
    "/api/session/new": lambda b: _new_session(b),
    "/api/session/rename": names.rename,
    "/api/subagent/rename": subagents.rename,
    "/api/session/switch": lambda b: switch_account.switch(scanner, terminals, names, b),
    "/api/profile/login": lambda b: scanner.login_profile(b.get("profileDir"), terminals),
    "/api/rag/search": rag_search.search,
    "/api/rag/open": rag_search.open_note,
    "/api/rag/update": lambda b: rag.update_now(str(b.get("path", ""))),
    "/api/rag/link": lambda b: rag.link_profile(str(b.get("profileDir", "")), b.get("path") or None),
    "/api/rag/create": lambda b: rag.create_vault(b.get("name"), b.get("path"), b.get("profileDir") or None),
    "/api/rag/agent": lambda b: rag.agent_action(str(b.get("path", ""))),
    "/api/chat/browsers": chat.browsers,
    "/api/chat/open": lambda b: (chat.launch(str(b.get("id", "")), b.get("browser"), b.get("profile"))
                                 if b.get("browser") else chat.open_window(str(b.get("id", "")))),
    "/api/package/export": lambda b: package.export_package(str(b.get("dest", ""))),
    "/api/package/update": lambda b: package.apply_update(str(b.get("zip", ""))),
    "/api/usage/install": usage.install,
    "/api/attention/notify": attention_notify,
    "/api/phone/test": phone.test,
    "/api/phone/access": lambda b: phone_server.status(),
    "/api/phone/pair": phone_server.pair_start,
    "/api/phone/pair-cancel": phone_server.pair_cancel,
    "/api/phone/remove": phone_server.remove_device,
    "/api/phone/push-test": phone_server.push_test,
    "/api/phone/https-retry": phone_server.https_retry,
    "/api/attention/summary": attention_summary,
    "/api/restore/list": restore.listing,
    "/api/restore/resume": restore.resume,
    "/api/restore/dismiss": restore.dismiss,
    "/api/app/show": show_window,
    "/api/wsl/detect": lambda b: wsl.detect(str(b.get("distro", ""))),  # explicit user action: may start the distro
    "/api/open": lambda b: _open(b),
    "/api/clipboard/copy": lambda b: {"ok": winos.set_clipboard(str(b.get("text", ""))[:2_000_000])},
    "/api/clipboard/paste": lambda b: {"text": winos.get_clipboard()},
}


def _open(b):
    """Open a folder in Explorer (repos' Open folder). Folders only: opening a file could run it."""
    p = str(b.get("path") or "")
    if not p or not os.path.isdir(p):
        raise ValueError("folder not found")
    winos.open_path(p)
    return {"ok": True}


def _new_session(b):
    import uuid
    name = clean_name(b.get("name")) or None
    tag = uuid.uuid4().hex[:12] if name else None
    res = scanner.new_session(b.get("cwd"), b.get("profileDir"), terminals, name=name, tag=tag)
    if name and res.get("terminalId"):
        try:
            t = terminals.get(res["terminalId"])
            t.title = name
            t.meta["named"] = True
        except ValueError:
            pass
    return res


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _host_ok(self):
        # Block DNS-rebinding: only answer requests addressed to localhost.
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
        return host in ALLOWED_HOSTS

    def _json(self, code, obj):
        self._send(code, json.dumps(obj).encode(), "application/json")

    # ---------------------------------------------------------------- POST (actions)
    def do_POST(self):
        # Actions start/stop processes and type into terminals, so other web pages must not be able to
        # trigger them: require localhost Host, a same-origin Origin (if sent), a JSON body and a custom
        # header (custom headers force a CORS preflight, which this server never approves).
        origin = self.headers.get("Origin")
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(min(n, 2_000_000))
        if (not self._host_ok() or self.headers.get("X-Agent-Dashboard") != "1"
                or "application/json" not in (self.headers.get("Content-Type") or "")
                or (origin and origin.split("://", 1)[-1].rsplit(":", 1)[0] not in ALLOWED_HOSTS)):
            return self._json(403, {"error": "forbidden"})
        try:
            body = json.loads(raw or b"{}")
            if not isinstance(body, dict):
                body = {}
            path = self.path.split("?", 1)[0]
            m = re.fullmatch(r"/api/term/(t\d+)/(input|resize|close|watch)", path)
            if m:
                tid, op = m.groups()
                if op == "input":
                    terminals.get(tid).write(str(body.get("data", "")))
                elif op == "resize":
                    terminals.get(tid).resize(int(body["rows"]), int(body["cols"]))
                elif op == "watch":
                    terminals.watch(tid, str(body.get("stream", "")))
                else:
                    terminals.close(tid)
                return self._json(200, {"ok": True})
            if path == "/api/stop":
                pid = int(body.get("pid"))
                tid = terminals.by_pid().get(pid)
                if tid:  # in-app session: stopping the terminal kills its process tree
                    terminals.get(tid).kill()
                    return self._json(200, {"ok": True, "message": f"Stopped PID {pid}. Its session can be resumed later."})
                return self._json(200, scanner.stop_agent(pid, body.get("startedAt")))
            if path == "/api/settings":
                for k in ("startAtLogin", "startWithWindows"):
                    if k in body:
                        set_startup(bool(body.pop(k)))
                agentscan.save_settings(body.get("settings") or {})
                phone_server.kick()
                return self._json(200, settings_payload())
            fn = POSTS.get(path)
            if fn is None:
                return self._json(404, {"error": "not found"})
            return self._json(200, fn(body))
        except (ValueError, TypeError, KeyError) as e:
            return self._json(400, {"error": str(e)})
        except Exception as e:  # never kill the server thread silently
            import traceback
            traceback.print_exc()
            return self._json(500, {"error": f"{type(e).__name__}: {e}"})

    # ---------------------------------------------------------------- GET
    def do_GET(self):
        if not self._host_ok():
            return self._send(403, b"forbidden", "text/plain")
        path = self.path.split("?", 1)[0]
        if path == "/api/state":
            snap = scanner.snapshot()
            by_pid = terminals.by_pid()
            by_sid = {t["sessionId"]: t["id"] for t in terminals.list() if t.get("alive") and t.get("sessionId")}
            for a in snap["agents"]:
                if a["pid"] in by_pid:
                    a["terminalId"] = by_pid[a["pid"]]
                elif a.get("sessionId") in by_sid or a.get("resumedFrom") in by_sid:
                    a["terminalId"] = by_sid.get(a.get("sessionId")) or by_sid.get(a.get("resumedFrom"))
            return self._json(200, names.apply_agents(snap))
        if path == "/api/sessions":
            snap = scanner.sessions_snapshot()
            by_pid = terminals.by_pid()
            for s in snap["sessions"]:
                if s.get("runningPid") in by_pid:
                    s["terminalId"] = by_pid[s["runningPid"]]
            return self._json(200, names.apply_sessions(snap))
        if path == "/api/rag":
            return self._json(200, rag.status())
        if path == "/api/chat":
            return self._json(200, {"accounts": chat.accounts()})
        if path == "/api/wsl":
            return self._json(200, {"available": wsl.available(), "distros": wsl.distros()})
        if path == "/api/terms":
            return self._json(200, {"terminals": terminals.list(), "available": terminals.available})
        if path == "/api/settings":
            return self._json(200, settings_payload(include_tools="tools=1" in self.path))
        if path == "/api/subagents":
            return self._json(200, subagents.listing())
        if path in ("/api/subagents/types", "/api/subagent"):
            q = {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}
            try:
                return self._json(200, subagents.types(q.get("term")) if path.endswith("types")
                                  else subagents.conversation(q.get("session"), q.get("id")))
            except (ValueError, OSError) as e:
                return self._json(404, {"error": str(e)})
        if path == "/api/terms/stream":
            return self._stream()
        if path == "/":
            path = "/index.html"
        full = os.path.normpath(os.path.join(STATIC, path.lstrip("/")))
        if not full.startswith(STATIC + os.sep) or not os.path.isfile(full):
            return self._send(404, b"not found", "text/plain")
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype.endswith("javascript"):
            ctype += "; charset=utf-8"
        with open(full, "rb") as f:
            self._send(200, f.read(), ctype)

    def _stream(self):
        """Server-Sent Events for all tabs of one page. First its stream id; the page then asks for each tab with
        POST /api/term/<id>/watch and gets that tab's scrollback, live output and exit event here."""
        stream = terminals.open_stream()

        def send(event, payload):
            self.wfile.write(f"event: {event}\ndata: {json.dumps(payload)}\n\n".encode())

        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            send("hello", {"stream": stream.id})
            self.wfile.flush()
            while True:
                items = stream.read(timeout=15)
                if not items:
                    self.wfile.write(b": keepalive\n\n")
                for tid, kind, data in items:
                    send(kind, {"id": tid, "data": data})
                    if kind == "exit":
                        stream.forget(tid)
                self.wfile.flush()
        except OSError:  # the page went away
            pass
        finally:
            terminals.close_stream(stream)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False


def make_server(port=0):
    return Server(("127.0.0.1", port), Handler)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8770)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()
    try:
        srv = make_server(args.port)
    except OSError:
        raise SystemExit(f"Port {args.port} is already in use.")
    start_background()
    url = f"http://127.0.0.1:{args.port}"
    print(f"gRill (browser mode) at {url}  (Ctrl+C to stop)")
    if not args.no_browser:
        winos.open_url(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        terminals.shutdown()


if __name__ == "__main__":
    main()
