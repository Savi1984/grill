"""Phone access: a paired phone can see gRill's Claude sessions and answer them, over Tailscale.

Windows version. Tailscale runs inside WSL (one distro, Settings > Phone access), not on Windows, and Windows
Firewall blocks connections from WSL into Windows. So gRill starts a small relay in that distro
(phone_relay.py) and connects OUT to it (Windows -> WSL works): it keeps a few idle connections there, and
when a phone connects the relay pairs it with one of them. This module answers the phone's HTTP on those
connections. Nothing listens on a Windows port.

- The relay accepts phones only from Tailscale addresses (100.64.0.0/10) on <port> (10784 by default; the next
  4 if busy), and from `tailscale serve` (HTTPS) on WSL's loopback. Only gRill (with a per-start secret) can
  hand it connections. It runs only while gRill is open and "Allow phone access" is on.
- Everything except the page itself and /pair needs a paired phone's token (Authorization: Bearer ...). Only
  a SHA-256 hash of each token is stored (phone_devices.json, in the user's AppData).
- Pairing is started on the PC (Settings > Pair a phone): a 6-digit code, valid 5 minutes, 5 tries.
- Per account (phoneAccountModes): "reply" | "view" | "hidden". Hidden sessions never reach the phone.
- Replies (phoneAllowReplies, off by default): only "reply" accounts, only sessions running in a gRill tab, only a
  fixed set of keys (1-4, Enter, Esc, arrows, Tab) or a line of text (control characters removed, then Enter).
  30 per minute per phone. Each one is logged (phone_replies.jsonl).
- HTTPS (phoneHttps): when HTTPS certificates are on for the tailnet, the relay runs `tailscale serve` as its
  child (foreground, so its config disappears when it stops) for https://<pc>.<tailnet>.ts.net.
- Notifications (phonePush): Web Push to phones that turned them on from the HTTPS home-screen page (VAPID keys
  in phone_vapid.pem, subscriptions in the device record).
- Keep awake (phoneKeepAwake): SetThreadExecutionState while phone access runs and Claude sessions exist.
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
import socket
import subprocess
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, quote, urlparse

import agentscan
import winos
import wsl

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "static", "phone")
ICON = os.path.join(HERE, "static", "icon.png")
RELAY = os.path.join(HERE, "phone_relay.py")
DEVICES = os.path.join(agentscan.DATA_DIR, "phone_devices.json")
TS_NET = ipaddress.ip_network("100.64.0.0/10")
PAIR_SECONDS, PAIR_TRIES = 300, 5
MODES = ("reply", "view", "hidden")
REPLIES = os.path.join(agentscan.DATA_DIR, "phone_replies.jsonl")
VAPID = os.path.join(agentscan.DATA_DIR, "phone_vapid.pem")
KEYS = {"1": "1", "2": "2", "3": "3", "4": "4", "enter": "\r", "esc": "\x1b", "up": "\x1b[A", "down": "\x1b[B",
        "tab": "\t"}
SPARES = 4
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
RELAY_EXTRA_ARGS = []  # tests only (e.g. --ts=<stand-in tailscale>)

ctx = {}  # scanner, terminals, names, attention (set by server.py)
# "server" is truthy while phones can reach gRill (relay up, Tailscale connected): phone.py checks it.
state = {"server": None, "ip": None, "port": None, "error": None, "pair": None, "dns": None, "fails": [],
         "certs": None, "httpsError": None, "rate": {}, "awake": False, "distro": None, "user": None}
relay = {"proc": None, "secret": None, "info": {}, "key": None, "started": 0.0, "gen": 0, "err": ""}
_lock = threading.RLock()
_kick = threading.Event()


class _Conn:
    """What BaseHTTPRequestHandler needs from a 'server' for connections handed over by the relay."""
    via_relay = True


# ------------------------------------------------------------------ the WSL side (Tailscale + relay)
def _wsl_target(settings):
    """(distro, user) to run Tailscale / the relay in: Settings > phoneWslDistro, else the distro of the first
    WSL Claude account, else the default distro. (None, None) when WSL isn't there."""
    want = (settings.get("phoneWslDistro") or "").strip()
    profs = [p for p in settings.get("claudeProfiles") or [] if isinstance(p.get("wsl"), dict)]
    if not want and profs:
        want = profs[0]["wsl"].get("distro") or ""
    if not want:
        want = next((d["name"] for d in wsl.distros() if d.get("default")), "")
    if not want:
        return None, None
    user = next((p["wsl"].get("user") for p in profs if p["wsl"].get("distro") == want and p["wsl"].get("user")), None)
    return want, user


def _tailscale_installed(distro):
    return any(os.path.exists(wsl.unc(distro, p)) for p in ("/usr/bin/tailscale", "/usr/sbin/tailscale",
                                                            "/usr/local/bin/tailscale"))


def tailscale_ip():
    return state["ip"]


def magic_dns():
    return state["dns"]


def _relay_alive():
    p = relay["proc"]
    return bool(p and p.poll() is None)


def _read_relay(p, gen):
    for line in p.stdout:
        try:
            info = json.loads(line)
        except ValueError:
            continue
        if relay["gen"] == gen:
            relay["info"] = info
            _apply_info()
    if relay["gen"] == gen:
        relay["info"] = {}
        _apply_info()


def _read_relay_err(p):
    for line in p.stderr:
        relay["err"] = (relay["err"] + line.decode("utf-8", "replace"))[-600:]


def _apply_info():
    i = relay["info"]
    ok = bool(_relay_alive() and i.get("ip") and i.get("port") and i.get("ctl"))
    state.update(ip=i.get("ip"), port=i.get("port"), dns=i.get("dns"), certs=i.get("certs") or None,
                 server=True if ok else None)
    se = i.get("serveError")
    state["httpsError"] = se if se else None
    if ok:
        state["error"] = None
    elif _relay_alive() and i:
        e = i.get("tsError")
        d = state["distro"]
        state["error"] = (
            f"Tailscale isn't installed in WSL ({d}). See the steps below." if e == "notInstalled" else
            f"Tailscale in WSL ({d}) isn't signed in. In a WSL terminal run:  sudo tailscale up" if e == "needsLogin" else
            f"Tailscale in WSL ({d}) isn't connected. In a WSL terminal run:  sudo tailscale up" if e == "notConnected" else
            i.get("httpError") or (f"Tailscale: {e}" if e else "starting…"))


def _start_relay(distro, user, port, https):
    _stop_relay()
    secret = secrets.token_urlsafe(32)
    argv = ["wsl.exe", "-d", distro] + (["-u", user] if user else []) + [
        "--cd", "~", "--exec", "python3", "-u", wsl.to_wsl_path(RELAY), f"--port={port}", f"--https={1 if https else 0}", *RELAY_EXTRA_ARGS]
    p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         creationflags=NO_WINDOW, text=False)
    p.stdin.write((secret + "\n").encode())
    p.stdin.flush()
    relay["gen"] += 1
    gen = relay["gen"]
    relay.update(proc=p, secret=secret, info={}, key=(distro, user, port, https), started=time.time(), err="")
    p.stdout = _TextLines(p.stdout)
    threading.Thread(target=_read_relay, args=(p, gen), daemon=True, name="phone-relay-out").start()
    threading.Thread(target=_read_relay_err, args=(p,), daemon=True, name="phone-relay-err").start()
    for _ in range(SPARES):
        threading.Thread(target=_spare_loop, args=(gen,), daemon=True, name="phone-spare").start()


class _TextLines:
    """Decode the relay's stdout lines as UTF-8."""
    def __init__(self, raw):
        self.raw = raw

    def __iter__(self):
        for b in self.raw:
            yield b.decode("utf-8", "replace")


def _stop_relay():
    p = relay["proc"]
    relay.update(proc=None, info={}, key=None)
    relay["gen"] += 1  # old spare loops end
    if p and p.poll() is None:
        try:
            p.stdin.close()  # the relay stops `tailscale serve` and exits on EOF
        except OSError:
            pass
        try:
            p.wait(4)
        except subprocess.TimeoutExpired:
            p.kill()
    _apply_info()


def relay_retry():
    p = relay["proc"]
    if p and p.poll() is None:
        try:
            p.stdin.write(b'{"op": "retry"}\n')
            p.stdin.flush()
        except OSError:
            pass


def _spare_loop(gen):
    """Keep one idle connection open to the relay; when a phone takes it, answer its HTTP, open another."""
    while relay["gen"] == gen:
        ctl = (relay["info"] or {}).get("ctl")
        if not ctl or not _relay_alive():
            time.sleep(0.5)
            continue
        try:
            s = socket.create_connection(("127.0.0.1", ctl), timeout=5)
            s.sendall(("GRILL " + relay["secret"] + "\n").encode())
            s.settimeout(None)
            go = s.recv(1)
        except OSError:
            time.sleep(1)
            continue
        if go != b"G" or relay["gen"] != gen:
            s.close()
            continue
        threading.Thread(target=_serve_conn, args=(s,), daemon=True, name="phone-conn").start()


def _serve_conn(sock):
    try:
        Handler(sock, ("tailnet", 0), _Conn())
    except Exception:
        pass
    finally:
        try:
            sock.close()
        except OSError:
            pass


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
            raise PermissionError("Too many wrong codes. Start pairing again on the PC in a few minutes.")
        p = state["pair"]
        if not p or now > p["expires"]:
            state["pair"] = None
            raise PermissionError("No pairing is open. On the PC: gRill > Settings > Phone access > Pair a phone.")
        p["tries"] += 1
        if not hmac.compare_digest(str(body.get("code") or "").strip(), p["code"]):
            state["fails"].append(now)
            if p["tries"] >= PAIR_TRIES:
                state["pair"] = None
                raise PermissionError("Wrong code too many times. Start pairing again on the PC.")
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
            note = "Runs outside gRill (Windows Terminal / VS Code), so it can't be answered from the phone."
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
    timeout = 120  # idle keep-alive connections end after 2 minutes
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
        # Requests only arrive through the WSL relay, which accepts phones only from Tailscale addresses
        # (100.64.0.0/10) or from `tailscale serve` on WSL's loopback. Nothing listens on Windows.
        return getattr(self.server, "via_relay", False)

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
                                            "host": winos.computer_name(), "httpsUrl": https_url(),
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


# ------------------------------------------------------------------ start / stop with the settings
def https_url():
    return f"https://{state['dns']}" if state["server"] and state["dns"] and (relay["info"] or {}).get("serve") else None


def http_url():
    port = state["port"] or agentscan.load_settings().get("phonePort") or 10784
    host = state["dns"] or state["ip"]
    return f"http://{host}:{port}" if host else None


def base_url():
    return https_url() or http_url()


def serve_running():
    return bool(https_url())


def https_retry(_body=None):
    state["httpsError"] = None
    relay_retry()
    kick()
    time.sleep(2.5)
    return status()


def _awake(settings):
    want = bool(settings.get("phoneKeepAwake") and state["server"] and any(
        a.get("kind") == "claude-code" for a in (ctx["scanner"].snapshot().get("agents") or [])))
    if want != state["awake"]:
        winos.keep_awake(want)  # always from the phone-access thread (the flag is per thread)
        state["awake"] = want


def reconcile():
    s = agentscan.load_settings()
    want = bool(s.get("phoneAccess"))
    port, https = int(s.get("phonePort") or 10784), bool(s.get("phoneHttps", True))
    with _lock:
        if not want:
            if relay["proc"]:
                _stop_relay()
            state.update(error=None, pair=None, distro=None)
            _awake(s)
            return
        distro, user = _wsl_target(s)
        state.update(distro=distro, user=user)
        if not distro:
            _stop_relay()
            state["error"] = "WSL isn't set up on this PC (phone access uses Tailscale inside WSL)."
        elif distro not in wsl.running():
            # never start WSL from background work: wait until it runs (the vault watcher starts it at logon)
            _stop_relay()
            state["error"] = f"WSL ({distro}) isn't running. Open a WSL terminal (or start a WSL session) and it connects."
        elif not _tailscale_installed(distro):
            _stop_relay()
            state["error"] = f"Tailscale isn't installed in WSL ({distro}). See the steps below."
        elif relay["key"] != (distro, user, port, https) or not _relay_alive():
            if relay["proc"] and not _relay_alive():
                err = relay["err"].strip().splitlines()
                state["error"] = "The WSL relay stopped" + (": " + err[-1][:200] if err else ".")
                if time.time() - relay["started"] < 30:
                    _awake(s)
                    return  # don't restart in a tight loop
            try:
                _start_relay(distro, user, port, https)
            except (OSError, ValueError) as e:
                state["error"] = f"Couldn't start the WSL relay: {e}"
        _apply_info()
        _awake(s)


def shutdown():
    with _lock:
        _stop_relay()
        if state["awake"]:
            winos.keep_awake(False)
            state["awake"] = False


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
    distro = state["distro"] or _wsl_target(s)[0]
    return {
        "enabled": bool(s.get("phoneAccess")), "running": bool(state["server"]),
        "ip": state["ip"], "port": state["port"],
        "wantPort": int(s.get("phonePort") or 10784), "url": base_url() if state["server"] else None,
        "error": state["error"], "pairing": pair_left > 0,
        "devices": [{**{k: d.get(k) for k in ("id", "name", "created", "lastSeen")}, "push": bool(d.get("push"))}
                    for d in _load_devices()],
        "accounts": account_modes(s),
        "https": {"on": serve_running(), "url": https_url(), "error": state["httpsError"], "dns": state["dns"]},
        "awake": state["awake"],
        "replies": reply_log(10),
        "wsl": {"distro": distro, "user": state["user"],
                "distros": [d["name"] for d in wsl.distros()] if s.get("phoneAccess") else [],
                "installed": bool(distro and distro in wsl.running() and _tailscale_installed(distro))},
    }
