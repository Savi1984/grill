"""Phone access: a small second server so a paired phone can see gRill's Claude sessions and answer them.

- Listens ONLY on this Mac's Tailscale address (100.64.0.0/10), port 10784 by default (Settings > Phone access),
  and only while gRill is open, phone access is on and Tailscale is connected. The main server is untouched
  (127.0.0.1, random port). If the port is busy, the next 4 are tried; the address in use is shown in Settings.
- Every request must come from a Tailscale address. Everything except the page itself and /pair needs a paired
  phone's token (Authorization: Bearer ...). Only a SHA-256 hash of each token is stored (phone_devices.json).
- Pairing is started on the Mac (Settings > Pair a phone): a 6-digit code, valid 5 minutes, 5 tries.
- Per account (phoneAccountModes): "reply" | "view" | "hidden". Hidden sessions never reach the phone.
- Replies (phoneAllowReplies, off by default): only "reply" accounts, only sessions running in a gRill tab, only a
  fixed set of keys (1-4, Enter, Esc, arrows, Tab) or a line of text (control characters removed, then Enter).
  30 per minute per phone. Each one is logged (phone_replies.jsonl).
- HTTPS (phoneHttps): when HTTPS certificates are on for the tailnet, `tailscale serve` runs as a child process
  (foreground, so its config disappears when it stops) and proxies https://<mac>.<tailnet>.ts.net to this server.
- Notifications (phonePush): Web Push to phones that turned them on from the HTTPS home-screen page (VAPID keys
  in phone_vapid.pem, subscriptions in the device record).
- Keep awake (phoneKeepAwake): `caffeinate -i -w <gRill pid>` while phone access runs and Claude sessions exist.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import mimetypes
import os
import re
import secrets
import signal
import subprocess
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

import agentscan
import macos

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "static", "phone")
ICON = os.path.join(HERE, "static", "icon.png")
DEVICES = os.path.join(agentscan.DATA_DIR, "phone_devices.json")
TS_NET = ipaddress.ip_network("100.64.0.0/10")
PAIR_SECONDS, PAIR_TRIES = 300, 5
MODES = ("reply", "view", "hidden")
REPLIES = os.path.join(agentscan.DATA_DIR, "phone_replies.jsonl")
VAPID = os.path.join(agentscan.DATA_DIR, "phone_vapid.pem")
SERVE_LOG = os.path.join(agentscan.DATA_DIR, "tailscale-serve.log")
KEYS = {"1": "1", "2": "2", "3": "3", "4": "4", "enter": "\r", "esc": "\x1b", "up": "\x1b[A", "down": "\x1b[B",
        "tab": "\t"}
TS_EXES = ("/Applications/Tailscale.app/Contents/MacOS/Tailscale", "/usr/local/bin/tailscale",
           "/opt/homebrew/bin/tailscale", "tailscale")

ctx = {}  # scanner, terminals, names, attention (set by server.py)
state = {"server": None, "ip": None, "port": None, "error": None, "pair": None, "dns": None, "dnsAt": 0,
         "fails": [], "certs": None, "certsAt": 0, "serve": None, "serveTarget": None, "httpsError": None,
         "caffeinate": None, "rate": {}, "serveFailed": None}
_lock = threading.RLock()
_kick = threading.Event()


# ------------------------------------------------------------------ Tailscale
def tailscale_ip():
    """This Mac's Tailscale IPv4 address, or None when Tailscale isn't connected."""
    ps = getattr(macos, "psutil", None)
    try:
        addrs = ps.net_if_addrs() if ps else {}
    except Exception:
        addrs = {}
    for items in addrs.values():
        for a in items:
            try:
                if a.family.name == "AF_INET" and ipaddress.ip_address(a.address) in TS_NET:
                    return a.address
            except (ValueError, AttributeError):
                continue
    return None


def ts_exe():
    for exe in TS_EXES:
        if os.sep not in exe or os.access(exe, os.X_OK):
            return exe
    return None


def _ts_status(force=False):
    """Refresh the Mac's Tailscale name and HTTPS-certificate domains (cached 60 s)."""
    if not force and time.time() - state["dnsAt"] < 60:
        return
    state["dnsAt"] = time.time()
    for exe in TS_EXES:
        try:
            r = subprocess.run([exe, "status", "--json", "--peers=false"], capture_output=True, text=True,
                               timeout=5, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            continue
        if r.returncode == 0:
            try:
                d = json.loads(r.stdout)
            except ValueError:
                break
            state["dns"] = ((d.get("Self") or {}).get("DNSName") or "").rstrip(".") or None
            state["certs"] = [c for c in (d.get("CertDomains") or []) if isinstance(c, str)]
            return
    state["dns"], state["certs"] = None, None


def magic_dns():
    """The Mac's Tailscale name (e.g. my-mac.tail1234.ts.net), or None."""
    _ts_status()
    return state["dns"]


# ------------------------------------------------------------------ paired phones
def _load_devices():
    try:
        with open(DEVICES, encoding="utf-8") as f:
            return [d for d in json.load(f) if isinstance(d, dict) and d.get("hash")]
    except (OSError, ValueError):
        return []


def _save_devices(devs):
    os.makedirs(agentscan.DATA_DIR, exist_ok=True)
    tmp = DEVICES + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(devs, f, indent=1)
    os.replace(tmp, DEVICES)


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def device_for(token):
    if not token or len(token) > 200:
        return None
    h = _hash(token)
    with _lock:
        devs = _load_devices()
        for d in devs:
            if hmac.compare_digest(d["hash"], h):
                if time.time() - (d.get("lastSeen") or 0) / 1000 > 60:
                    d["lastSeen"] = int(time.time() * 1000)
                    _save_devices(devs)
                return d
    return None


def update_device(did, **changes):
    with _lock:
        devs = _load_devices()
        for d in devs:
            if d.get("id") == did:
                for k, v in changes.items():
                    if v is None:
                        d.pop(k, None)
                    else:
                        d[k] = v
                _save_devices(devs)
                return d
    return None


def remove_device(body):
    did = str(body.get("id") or "")
    with _lock:
        devs = _load_devices()
        keep = [d for d in devs if d.get("id") != did]
        if len(keep) == len(devs):
            raise ValueError("No such phone.")
        _save_devices(keep)
    return {"ok": True, "message": "Phone removed. It can't connect any more."}


# ------------------------------------------------------------------ pairing
def _qr_svg(text):
    try:
        import qrcode
        import qrcode.image.svg
        img = qrcode.make(text, image_factory=qrcode.image.svg.SvgPathImage, box_size=8, border=2)
        svg = img.to_string()
        return svg.decode() if isinstance(svg, bytes) else svg
    except Exception:
        return None


def https_url():
    return f"https://{state['dns']}" if serve_running() and state["dns"] else None


def http_url():
    port = state["port"] or agentscan.load_settings().get("phonePort") or 10784
    host = magic_dns() or state["ip"] or tailscale_ip()
    return f"http://{host}:{port}" if host else None


def base_url():
    return https_url() or http_url()


def session_url(sid, account_id=None):
    """Link that opens one session on the phone page (for alerts), or None (phone access off / hidden)."""
    if not state["server"] or not sid:
        return None
    if account_mode(account_id) == "hidden":
        return None
    url = base_url()
    return f"{url}/#s={quote(str(sid), safe='')}" if url else None


def pair_start(_body=None):
    if not state["server"]:
        raise ValueError(state["error"] or "Phone access isn't running. Switch it on first.")
    code = f"{secrets.randbelow(10 ** 6):06d}"
    url = base_url()
    with _lock:
        state["pair"] = {"code": code, "expires": time.time() + PAIR_SECONDS, "tries": 0}
    return {"ok": True, "code": code, "expiresAt": int((time.time() + PAIR_SECONDS) * 1000), "url": url,
            "qr": _qr_svg(f"{url}/#pair={code}") if url else None}


def pair_cancel(_body=None):
    with _lock:
        state["pair"] = None
    return {"ok": True}


def pair_finish(body):
    now = time.time()
    with _lock:
        state["fails"] = [t for t in state["fails"] if now - t < 600]
        if len(state["fails"]) >= 20:
            raise PermissionError("Too many wrong codes. Start pairing again on the Mac in a few minutes.")
        p = state["pair"]
        if not p or now > p["expires"]:
            state["pair"] = None
            raise PermissionError("No pairing is open. On the Mac: gRill > Settings > Phone access > Pair a phone.")
        p["tries"] += 1
        if not hmac.compare_digest(str(body.get("code") or "").strip(), p["code"]):
            state["fails"].append(now)
            if p["tries"] >= PAIR_TRIES:
                state["pair"] = None
                raise PermissionError("Wrong code too many times. Start pairing again on the Mac.")
            raise PermissionError("Wrong code.")
        state["pair"] = None
        token = secrets.token_urlsafe(32)
        name = re.sub(r"[^\w .'\-]", "", str(body.get("name") or ""))[:40].strip() or "Phone"
        dev = {"id": secrets.token_hex(6), "name": name, "hash": _hash(token),
               "created": int(now * 1000), "lastSeen": int(now * 1000)}
        devs = _load_devices()
        devs.append(dev)
        _save_devices(devs)
    return {"ok": True, "token": token, "name": name}


# ------------------------------------------------------------------ what the phone sees
def account_mode(account_id):
    return next((a["mode"] for a in account_modes() if a["id"] == account_id), "view") if account_id else "view"


def default_mode(acc):
    label = (acc.get("label") or "").lower()
    plan = (acc.get("plan") or "").lower()
    return "view" if label in ("work", "school") or plan in ("enterprise", "team") else "reply"


def account_modes(settings=None):
    settings = settings or agentscan.load_settings()
    saved = settings.get("phoneAccountModes") or {}
    out = []
    for a in (ctx["scanner"].snapshot().get("accounts") or []):
        if a.get("product") != "Claude Code" or not a.get("signedIn"):
            continue
        mode = saved.get(a["id"]) if saved.get(a["id"]) in MODES else default_mode(a)
        out.append({"id": a["id"], "label": a.get("label"), "identity": a.get("identity"), "plan": a.get("plan"),
                    "mode": mode})
    return out


def _sessions():
    settings = agentscan.load_settings()
    allow = bool(settings.get("phoneAllowReplies"))
    modes = {a["id"]: a for a in account_modes(settings)}
    snap = ctx["scanner"].snapshot()
    terms = ctx["terminals"]
    by_pid = terms.by_pid()
    by_sid = {t["sessionId"]: t["id"] for t in terms.list() if t.get("alive") and t.get("sessionId")}
    names = ctx.get("names")
    if names:
        snap = names.apply_agents(snap)
    marks = {i.get("terminalId"): i.get("kind") for i in (ctx.get("attention") or {}).get("items", []) if i.get("terminalId")}
    out = []
    for a in snap.get("agents") or []:
        if a.get("kind") != "claude-code" or not a.get("sessionId"):
            continue
        acc = modes.get(a.get("accountId"))
        mode = acc["mode"] if acc else "view"
        if mode == "hidden":
            continue
        tid = by_pid.get(a["pid"]) or by_sid.get(a.get("sessionId")) or by_sid.get(a.get("resumedFrom"))
        att = "input" if a.get("status") == "waiting" else marks.get(tid)
        if mode != "reply":
            note = "This account is view only on the phone (gRill > Settings > Phone access)."
        elif not tid:
            note = "Runs outside gRill (Terminal / VS Code), so it can't be answered from the phone."
        elif not allow:
            note = "Replies are off. Turn them on in gRill > Settings > Phone access."
        else:
            note = None
        out.append({
            "id": a["sessionId"], "title": a.get("title") or os.path.basename(a.get("cwd") or "") or "Claude session",
            "account": (acc or {}).get("label") or "", "mode": mode, "status": a.get("status"),
            "statusDetail": a.get("statusDetail"), "since": a.get("statusSince"), "attention": att,
            "terminalId": tid, "inApp": bool(tid), "model": a.get("model"),
            "folder": os.path.basename(a.get("cwd") or ""), "canReply": note is None, "replyNote": note,
        })
    order = {"input": 0, "done": 1, None: 2}
    out.sort(key=lambda s: (order.get(s["attention"], 2), s["status"] != "busy", -(s["since"] or 0)))
    return out


_screens = {}  # terminal id -> {"screen", "stream", "total", "size"}


def _render(term):
    import pyte
    size = (term.cols, term.rows)
    with _lock:
        e = _screens.get(term.id)
        if e is None or e["size"] != size:
            screen = pyte.Screen(*size)
            e = _screens[term.id] = {"screen": screen, "stream": pyte.Stream(screen), "total": 0, "size": size}
        data, total, whole = term.output_since(e["total"])
        if whole and e["total"]:
            e["screen"].reset()
        if data:
            e["stream"].feed(data)
        e["total"] = total
        lines = [ln.rstrip() for ln in e["screen"].display]
    while lines and not lines[-1]:
        lines.pop()
    return lines


def screen(sid):
    s = next((x for x in _sessions() if x["id"] == sid), None)
    if s is None:
        raise LookupError("That session isn't running, or it's hidden on the phone.")
    if s["terminalId"]:
        try:
            term = ctx["terminals"].get(s["terminalId"])
            return {**s, "lines": _render(term), "source": "screen"}
        except ValueError:
            pass
    # Not in gRill's own terminals (Terminal / VS Code): Claude's last message from the transcript
    snap = ctx["scanner"].snapshot()
    a = next((x for x in snap.get("agents") or [] if x.get("sessionId") == sid), {})
    return {**s, "lines": (a.get("lastText") or "No message from Claude yet.").splitlines(), "source": "transcript"}


# ------------------------------------------------------------------ replies
def _log_reply(dev, sess, what):
    entry = {"t": int(time.time() * 1000), "device": dev.get("name"), "session": sess.get("title"),
             "account": sess.get("account"), "what": what}
    try:
        os.makedirs(agentscan.DATA_DIR, exist_ok=True)
        lines = []
        if os.path.isfile(REPLIES):
            with open(REPLIES, encoding="utf-8") as f:
                lines = f.readlines()[-199:]
        lines.append(json.dumps(entry) + "\n")
        fd = os.open(REPLIES + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.writelines(lines)
        os.replace(REPLIES + ".tmp", REPLIES)
    except OSError:
        pass


def reply_log(n=10):
    try:
        with open(REPLIES, encoding="utf-8") as f:
            out = [json.loads(x) for x in f.readlines()[-n:] if x.strip()]
        return out[::-1]
    except (OSError, ValueError):
        return []


def clean_text(text):
    text = re.sub(r"[\r\n]+", " ", str(text or ""))
    return re.sub(r"[\x00-\x1f\x7f\x80-\x9f]", "", text).strip()[:4000]


def reply(dev, body):
    if not agentscan.load_settings().get("phoneAllowReplies"):
        raise PermissionError("Replies are off. Turn them on in gRill > Settings > Phone access.")
    sid = str(body.get("id") or "")
    sess = next((x for x in _sessions() if x["id"] == sid), None)
    if sess is None:
        raise LookupError("That session isn't running, or it's hidden on the phone.")
    if not sess["canReply"]:
        raise PermissionError(sess["replyNote"] or "This session can't be answered from the phone.")
    now = time.time()
    with _lock:
        hits = [t for t in state["rate"].get(dev["id"], []) if now - t < 60]
        if len(hits) >= 30:
            raise PermissionError("Too many replies in a minute. Wait a moment.")
        state["rate"][dev["id"]] = hits + [now]
    term = ctx["terminals"].get(sess["terminalId"])
    key, text = body.get("key"), body.get("text")
    if key is not None:
        if key not in KEYS:
            raise ValueError("Unknown key.")
        term.write(KEYS[key])
        what = "key " + key
    else:
        text = clean_text(text)
        if not text:
            raise ValueError("Type something first.")
        term.write(text)
        time.sleep(0.25)  # let Claude's input box take the text before Enter
        term.write("\r")
        what = "text: " + (text[:80] + ("…" if len(text) > 80 else ""))
    _log_reply(dev, sess, what)
    return {"ok": True}


# ------------------------------------------------------------------ notifications (Web Push)
def _vapid():
    from py_vapid import Vapid01
    if not os.path.isfile(VAPID):
        v = Vapid01()
        v.generate_keys()
        os.makedirs(agentscan.DATA_DIR, exist_ok=True)
        v.save_key(VAPID)
        os.chmod(VAPID, 0o600)
    return Vapid01.from_file(VAPID)


def push_key():
    import base64
    from cryptography.hazmat.primitives import serialization
    raw = _vapid().public_key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def subscribe(dev, body):
    sub = body.get("subscription")
    if not (isinstance(sub, dict) and str(sub.get("endpoint", "")).startswith("https://")
            and isinstance(sub.get("keys"), dict) and sub["keys"].get("p256dh") and sub["keys"].get("auth")):
        raise ValueError("Bad subscription.")
    update_device(dev["id"], push={"endpoint": sub["endpoint"][:1000],
                                   "keys": {"p256dh": str(sub["keys"]["p256dh"])[:200],
                                            "auth": str(sub["keys"]["auth"])[:100]}})
    return {"ok": True}


def unsubscribe(dev, _body):
    update_device(dev["id"], push=None)
    return {"ok": True}


def push(title, body, url=None, tag=None, wait=False):
    """Send a notification to every paired phone that turned them on. Returns the number queued."""
    if not agentscan.load_settings().get("phonePush", True):
        return 0
    devs = [d for d in _load_devices() if d.get("push")]
    if not devs:
        return 0
    payload = json.dumps({"title": str(title)[:80], "body": str(body)[:300], "url": url, "tag": tag})

    def go():
        try:
            from pywebpush import WebPushException, webpush
        except ImportError:
            return
        for d in devs:
            try:
                webpush(d["push"], payload, vapid_private_key=VAPID, ttl=3600, timeout=10,
                        vapid_claims={"sub": "mailto:grill@example.com"})
            except WebPushException as e:
                code = getattr(getattr(e, "response", None), "status_code", None)
                if code in (404, 410):  # the phone dropped this subscription
                    update_device(d["id"], push=None)
            except Exception:
                traceback.print_exc()
    _vapid()
    if wait:
        go()
    else:
        threading.Thread(target=go, daemon=True, name="webpush").start()
    return len(devs)


def push_test(_body=None):
    n = push("gRill test", "Notifications from gRill work on this phone.", url="/", tag="test", wait=True)
    if not n:
        raise ValueError("No paired phone has notifications on yet. On the phone, open gRill from the home screen "
                         "(secure address) and tap “Turn on notifications”.")
    return {"ok": True, "message": f"Sent to {n} phone(s)."}


# ------------------------------------------------------------------ HTTP
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "gRill"
    sys_version = ""

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; style-src 'self'; "
                                                    "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj).encode(), "application/json")

    def _client_ok(self):
        try:
            ip = ipaddress.ip_address(self.client_address[0])
        except ValueError:
            return False
        return ip in TS_NET or (self.server.allow_loopback and ip.is_loopback)

    def _device(self):
        auth = self.headers.get("Authorization") or ""
        return device_for(auth[7:].strip()) if auth.startswith("Bearer ") else None

    def do_GET(self):
        if not self._client_ok():
            return self._send(403, b"forbidden", "text/plain")
        u = urlparse(self.path)
        path = u.path
        if path.startswith("/papi/"):
            dev = self._device()
            if dev is None:
                return self._json(401, {"error": "This phone isn't paired (or was removed)."})
            try:
                if path == "/papi/sessions":
                    return self._json(200, {"sessions": _sessions(), "device": dev["name"],
                                            "host": macos.computer_name(), "httpsUrl": https_url(),
                                            "push": bool(dev.get("push"))})
                if path == "/papi/push-key":
                    return self._json(200, {"key": push_key()})
                if path == "/papi/screen":
                    sid = (parse_qs(u.query).get("id") or [""])[0]
                    return self._json(200, screen(sid))
            except LookupError as e:
                return self._json(404, {"error": str(e)})
            except Exception as e:
                traceback.print_exc()
                return self._json(500, {"error": f"{type(e).__name__}: {e}"})
            return self._json(404, {"error": "not found"})
        if path in ("/", "/index.html"):
            path = "/index.html"
        if path == "/icon.png":
            full = ICON
        else:
            full = os.path.normpath(os.path.join(STATIC, path.lstrip("/")))
            if not full.startswith(STATIC + os.sep):
                return self._send(404, b"not found", "text/plain")
        if not os.path.isfile(full):
            return self._send(404, b"not found", "text/plain")
        ctype = "application/manifest+json" if full.endswith(".webmanifest") else (
            mimetypes.guess_type(full)[0] or "application/octet-stream")
        if ctype.startswith("text/") or ctype.endswith(("javascript", "json")):
            ctype += "; charset=utf-8"
        with open(full, "rb") as f:
            self._send(200, f.read(), ctype)

    def do_POST(self):
        if not self._client_ok():
            return self._send(403, b"forbidden", "text/plain")
        n = int(self.headers.get("Content-Length") or 0)
        if n > 10000 or "application/json" not in (self.headers.get("Content-Type") or ""):
            return self._json(400, {"error": "bad request"})
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(body, dict):
                body = {}
        except ValueError:
            return self._json(400, {"error": "bad request"})
        path = urlparse(self.path).path
        if path == "/pair":
            try:
                return self._json(200, pair_finish(body))
            except PermissionError as e:
                return self._json(403, {"error": str(e)})
        fn = {"/papi/reply": reply, "/papi/subscribe": subscribe, "/papi/unsubscribe": unsubscribe}.get(path)
        if fn is None:
            return self._json(404, {"error": "not found"})
        dev = self._device()
        if dev is None:
            return self._json(401, {"error": "This phone isn't paired (or was removed)."})
        try:
            return self._json(200, fn(dev, body))
        except PermissionError as e:
            return self._json(403, {"error": str(e)})
        except LookupError as e:
            return self._json(404, {"error": str(e)})
        except ValueError as e:
            return self._json(400, {"error": str(e)})
        except Exception as e:
            traceback.print_exc()
            return self._json(500, {"error": f"{type(e).__name__}: {e}"})


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True  # rebind right after a restart (old connections in TIME_WAIT); macOS still
                                # refuses a second active listener on the same port
    allow_loopback = False


# ------------------------------------------------------------------ start / stop with the settings
def serve_running():
    p = state["serve"]
    return bool(p and p.poll() is None)


def _stop_serve():
    p, state["serve"], state["serveTarget"] = state["serve"], None, None
    if p and p.poll() is None:
        p.terminate()
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            p.kill()


def _kill_stale_serves(exe):
    """Stop `tailscale serve --https=443 http://127.0.0.1:...` processes left by an earlier gRill run (killed or
    crashed before it could stop its child). They hold port 443 and point at a dead port, so the phone gets a blank
    502 page and our own serve fails with "listener already exists for port 443"."""
    mine = state["serve"].pid if serve_running() else None
    try:
        out = subprocess.run(["/bin/ps", "-x", "-o", "pid=,command="], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return
    for line in out.splitlines():
        pid, _, cmd = line.strip().partition(" ")
        if not pid.isdigit() or int(pid) == mine:
            continue
        if cmd.startswith(exe + " serve --https=443 http://127.0.0.1:"):
            try:
                os.kill(int(pid), signal.SIGTERM)
            except OSError:
                pass
    time.sleep(0.5)


def _https(settings):
    """Run `tailscale serve` (HTTPS on 443 -> this server) while wanted and possible."""
    if not (settings.get("phoneHttps", True) and state["server"]):
        _stop_serve()
        state["httpsError"] = None
        return
    _ts_status()
    if not state["certs"]:
        _stop_serve()
        state["httpsError"] = "certs"
        return
    loc = state.get("local")
    if not loc:
        state["httpsError"] = "Couldn't open the local entrance for HTTPS."
        return
    target = f"http://127.0.0.1:{loc.server_address[1]}"
    if serve_running() and state["serveTarget"] == target:
        return
    if state["serveFailed"] == target:
        return  # don't restart in a loop; Settings > "Try again" clears it
    p = state["serve"]
    if p is not None and p.poll() is not None and state["serveTarget"] == target:
        try:
            with open(SERVE_LOG, encoding="utf-8", errors="replace") as f:
                state["httpsError"] = f.read()[-300:].strip() or "tailscale serve stopped."
        except OSError:
            state["httpsError"] = "tailscale serve stopped."
        state["serve"], state["serveFailed"] = None, target
        return
    _stop_serve()
    exe = ts_exe()
    if not exe:
        state["httpsError"] = "Tailscale's command-line tool wasn't found."
        return
    _kill_stale_serves(exe)
    try:
        log = open(SERVE_LOG, "w", encoding="utf-8")
        state["serve"] = subprocess.Popen([exe, "serve", "--https=443", target], stdin=subprocess.DEVNULL,
                                          stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        state["serveTarget"], state["httpsError"] = target, None
    except OSError as e:
        state["httpsError"] = str(e)


def https_retry(_body=None):
    state["dnsAt"], state["serveFailed"], state["httpsError"] = 0, None, None
    kick()
    time.sleep(2.5)
    return status()


def _awake(settings):
    want = bool(settings.get("phoneKeepAwake") and state["server"] and any(
        a.get("kind") == "claude-code" for a in (ctx["scanner"].snapshot().get("agents") or [])))
    p = state["caffeinate"]
    running = bool(p and p.poll() is None)
    if want and not running:
        try:
            state["caffeinate"] = subprocess.Popen(["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())],
                                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                                   stderr=subprocess.DEVNULL)
        except OSError:
            state["caffeinate"] = None
    elif not want and running:
        p.terminate()
        state["caffeinate"] = None


def _stop():
    _stop_serve()
    for key in ("server", "local"):
        srv, state[key] = state.get(key), None
        if srv:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass


def _start(ip, port, allow_loopback=False):
    last = None
    for p in range(port, port + 5):
        try:
            srv = _Server((ip, p), Handler)
        except OSError as e:
            last = e
            continue
        srv.allow_loopback = allow_loopback
        threading.Thread(target=srv.serve_forever, daemon=True, name="phone-server").start()
        state.update(server=srv, ip=ip, port=p, error=None)
        # Second, local-only entrance for `tailscale serve` (HTTPS): the Mac App Store Tailscale can only
        # forward to 127.0.0.1, not to the Tailscale address. Same handler: token checks are unchanged.
        try:
            loc = _Server(("127.0.0.1", 0), Handler)
            loc.allow_loopback = True
            threading.Thread(target=loc.serve_forever, daemon=True, name="phone-server-local").start()
            state["local"] = loc
        except OSError:
            state["local"] = None
        return
    state["error"] = (f"Ports {port}-{port + 4} are all in use by other apps. Pick another port." if last else
                      "Couldn't start phone access.")


def reconcile():
    s = agentscan.load_settings()
    try:
        _reconcile_server(s)
    finally:
        try:
            _https(s)
            _awake(s)
        except Exception:
            traceback.print_exc()


def shutdown():
    with _lock:
        _stop()
        p = state["caffeinate"]
        if p and p.poll() is None:
            p.terminate()


def _port_free(ip, port):
    import socket
    sock = socket.socket()
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((ip, port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def _reconcile_server(s):
    want, port = bool(s.get("phoneAccess")), int(s.get("phonePort") or 10784)
    ip = tailscale_ip() if want else None
    with _lock:
        srv = state["server"]
        if not want:
            _stop()
            state.update(error=None, pair=None)
            return
        if not ip:
            _stop()
            state["error"] = "Tailscale isn't connected on this Mac. Open Tailscale and log in."
            return
        if srv and state["ip"] == ip and state["port"] == port:
            return
        if srv and state["ip"] == ip and port < state["port"] < port + 5 and not _port_free(ip, port):
            return  # still on a fallback port; move back once the chosen one is free
        _stop()
        _start(ip, port)


def kick():
    _kick.set()


def start(scanner, terminals, names=None, attention=None):
    import atexit
    ctx.update(scanner=scanner, terminals=terminals, names=names, attention=attention)
    atexit.register(shutdown)

    def loop():
        while True:
            try:
                reconcile()
            except Exception:
                traceback.print_exc()
            _kick.wait(10)
            _kick.clear()
    threading.Thread(target=loop, daemon=True, name="phone-access").start()


def status(_body=None):
    s = agentscan.load_settings()
    with _lock:
        pair = state["pair"]
        pair_left = int(pair["expires"] - time.time()) if pair else 0
    return {
        "enabled": bool(s.get("phoneAccess")), "running": bool(state["server"]),
        "ip": state["ip"] if state["server"] else tailscale_ip(), "port": state["port"],
        "wantPort": int(s.get("phonePort") or 10784), "url": base_url() if state["server"] else None,
        "error": state["error"], "pairing": pair_left > 0,
        "devices": [{**{k: d.get(k) for k in ("id", "name", "created", "lastSeen")}, "push": bool(d.get("push"))}
                    for d in _load_devices()],
        "accounts": account_modes(s),
        "https": {"on": serve_running(), "url": https_url(), "error": state["httpsError"],
                  "dns": state["dns"]},
        "awake": bool(state["caffeinate"] and state["caffeinate"].poll() is None),
        "replies": reply_log(10),
    }
