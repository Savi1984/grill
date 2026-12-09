"""gRill phone relay - runs INSIDE WSL (python3, standard library only), started by gRill on Windows.

Why: Tailscale runs in WSL, gRill runs on Windows, and Windows Firewall blocks connections from WSL into
Windows. Connections from Windows into WSL (localhost forwarding) do work. So gRill connects OUT to this relay
and keeps a few idle "spare" connections here; when a phone connects, the relay pairs it with a spare and
passes bytes both ways. gRill answers the HTTP on its side (phone_server.py); nothing listens on Windows.

  phone --Tailscale--> [WSL] relay public listener --spare conn (opened by gRill)--> gRill phone server

Listeners (all in WSL):
  - control: 127.0.0.1:<random>. Spares must send "GRILL <secret>\\n" first (the secret comes from gRill on
    stdin), so no other WSL program can pose as gRill and receive phone traffic.
  - loopback public: 127.0.0.1:<random>, the target of `tailscale serve --https=443` (secure address).
  - Tailscale public: <this machine's 100.x address>:<port> (plain http). Only 100.64.0.0/10 peers.

`tailscale serve` runs as this process's child in the foreground (no --bg), so its config goes away when it
stops. It isn't restarted in a loop: a failure is reported and waits for {"op":"retry"}.

stdin: line 1 = the secret, then JSON commands ({"op":"retry"}). EOF (gRill quit) -> stop everything.
stdout: JSON status lines whenever something changes (and every 30 s).
"""
import hmac
import ipaddress
import json
import os
import queue
import signal
import socket
import subprocess
import sys
import threading
import time

TS_NET = ipaddress.ip_network("100.64.0.0/10")
args = dict(a.split("=", 1) for a in sys.argv[1:] if "=" in a)
WANT_PORT = int(args.get("--port", "10784"))
WANT_HTTPS = args.get("--https", "1") == "1"
TS_BIN = args.get("--ts", "tailscale")  # tests point this at a stand-in
SECRET = sys.stdin.readline().strip()
if len(SECRET) < 20:
    sys.exit("no secret")

spares = queue.Queue()
lock = threading.Lock()
st = {"ctl": None, "loop": None, "ip": None, "port": None, "dns": None, "certs": [], "backend": None,
      "tsError": None, "serve": False, "serveError": None, "httpError": None}
serve = {"proc": None, "target": None, "failed": None, "out": []}
listeners = {"ts": None}
_last = [None, 0.0]


def emit(force=False):
    line = json.dumps(st, sort_keys=True)
    if force or line != _last[0] or time.time() - _last[1] > 30:
        _last[0], _last[1] = line, time.time()
        try:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()
        except (OSError, ValueError):
            os._exit(0)


# ------------------------------------------------------------------ spares from gRill
def ctl_loop(srv):
    while True:
        try:
            c, _ = srv.accept()
        except OSError:
            return
        threading.Thread(target=hello, args=(c,), daemon=True).start()


def hello(c):
    try:
        c.settimeout(5)
        buf = b""
        while not buf.endswith(b"\n") and len(buf) < 200:
            b = c.recv(1)
            if not b:
                raise OSError
            buf += b
        if not hmac.compare_digest(buf.strip(), ("GRILL " + SECRET).encode()):
            raise OSError
        c.settimeout(None)
        spares.put(c)
    except OSError:
        c.close()


def take_spare():
    """A live spare connection (waits up to 5 s for gRill to open one)."""
    end = time.time() + 5
    while time.time() < end:
        try:
            c = spares.get(timeout=max(0.1, end - time.time()))
        except queue.Empty:
            return None
        try:
            c.sendall(b"G")
            return c
        except OSError:
            c.close()
    return None


# ------------------------------------------------------------------ phone connections
def pipe(a, b):
    try:
        while True:
            d = a.recv(65536)
            if not d:
                break
            b.sendall(d)
    except OSError:
        pass
    for s, how in ((b, socket.SHUT_WR), (a, socket.SHUT_RD)):
        try:
            s.shutdown(how)
        except OSError:
            pass


def handle(c, peer, loopback):
    try:
        ip = ipaddress.ip_address(peer[0])
        if not (ip.is_loopback if loopback else ip in TS_NET):
            c.close()
            return
    except ValueError:
        c.close()
        return
    g = take_spare()
    if g is None:
        try:
            c.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Type: text/plain\r\nContent-Length: 27\r\n"
                      b"Connection: close\r\n\r\ngRill isn't answering yet.\n")
        except OSError:
            pass
        c.close()
        return
    t = threading.Thread(target=pipe, args=(g, c), daemon=True)
    t.start()
    pipe(c, g)
    t.join(600)
    c.close()
    g.close()


def accept_loop(srv, loopback):
    while True:
        try:
            c, peer = srv.accept()
        except OSError:
            return
        threading.Thread(target=handle, args=(c, peer, loopback), daemon=True).start()


def listen(host, port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind((host, port))
    s.listen(64)
    return s


# ------------------------------------------------------------------ Tailscale
def ts(*a, timeout=8):
    return subprocess.run([TS_BIN, *a], capture_output=True, text=True, timeout=timeout,
                          stdin=subprocess.DEVNULL)


def ts_status():
    try:
        r = ts("status", "--json", "--peers=false")
    except FileNotFoundError:
        st.update(tsError="notInstalled", ip=None, dns=None, certs=[], backend=None)
        return
    except (OSError, subprocess.SubprocessError) as e:
        st.update(tsError=str(e)[:200], ip=None)
        return
    try:
        d = json.loads(r.stdout or "{}")
    except ValueError:
        st.update(tsError=(r.stderr or r.stdout or "tailscale status failed").strip()[:200], ip=None)
        return
    me = d.get("Self") or {}
    ips = [x for x in (me.get("TailscaleIPs") or d.get("TailscaleIPs") or []) if "." in x]
    st["backend"] = d.get("BackendState")
    st["dns"] = (me.get("DNSName") or "").rstrip(".") or None
    st["certs"] = [c for c in (d.get("CertDomains") or []) if isinstance(c, str)]
    st["ip"] = ips[0] if ips and d.get("BackendState") == "Running" else None
    st["tsError"] = None if st["ip"] else ("needsLogin" if d.get("BackendState") in ("NeedsLogin", "NeedsMachineAuth")
                                           else "notConnected")


def ensure_http():
    """Plain-http listener on the Tailscale address (moves back to the chosen port once it's free)."""
    cur = listeners["ts"]
    ip = st["ip"]
    if cur and (not ip or cur[1] != ip or (cur[2] != WANT_PORT and port_free(ip, WANT_PORT))):
        try:
            cur[0].close()
        except OSError:
            pass
        listeners["ts"], cur = None, None
        st["port"] = None
    if cur or not ip:
        return
    for p in range(WANT_PORT, WANT_PORT + 5):
        try:
            s = listen(ip, p)
        except OSError:
            continue
        listeners["ts"] = (s, ip, p)
        st.update(port=p, httpError=None)
        threading.Thread(target=accept_loop, args=(s, False), daemon=True).start()
        return
    st["httpError"] = f"Ports {WANT_PORT}-{WANT_PORT + 4} are all in use in WSL."


def port_free(ip, port):
    s = socket.socket()
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((ip, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def stop_serve():
    p, serve["proc"] = serve["proc"], None
    if p and p.poll() is None:
        p.terminate()
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            p.kill()
    st["serve"] = False


def _read_serve(p):
    for line in p.stdout:
        serve["out"] = (serve["out"] + [line.rstrip()])[-20:]


def ensure_serve():
    target = f"http://127.0.0.1:{st['loop']}"
    if not (WANT_HTTPS and st["ip"]):
        stop_serve()
        st["serveError"] = None
        return
    if not st["certs"]:
        stop_serve()
        st["serveError"] = "certs"
        return
    p = serve["proc"]
    if p and p.poll() is None:
        st["serve"] = True
        return
    if p is not None:  # it stopped: report, don't restart in a loop
        out = "\n".join(serve["out"][-6:]).strip() or "tailscale serve stopped."
        if "access denied" in out.lower() or "operator" in out.lower():
            out = "operator"
        st.update(serve=False, serveError=out[-300:])
        serve.update(proc=None, failed=target)
        return
    if serve["failed"] == target:
        return
    serve["out"] = []
    try:
        p = subprocess.Popen([TS_BIN, "serve", "--https=443", target], stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
    except OSError as e:
        st["serveError"] = str(e)[:200]
        return
    serve.update(proc=p, target=target)
    threading.Thread(target=_read_serve, args=(p,), daemon=True).start()
    st.update(serve=True, serveError=None)


def stdin_loop():
    for line in sys.stdin:
        try:
            cmd = json.loads(line)
        except ValueError:
            continue
        if cmd.get("op") == "retry":
            serve["failed"] = None
            st["serveError"] = None
            wake.set()
    cleanup()


def cleanup(*_):
    stop_serve()
    os._exit(0)


wake = threading.Event()


def main():
    signal.signal(signal.SIGTERM, cleanup)
    ctl = listen("127.0.0.1", 0)
    loop = listen("127.0.0.1", 0)
    st["ctl"], st["loop"] = ctl.getsockname()[1], loop.getsockname()[1]
    threading.Thread(target=ctl_loop, args=(ctl,), daemon=True).start()
    threading.Thread(target=accept_loop, args=(loop, True), daemon=True).start()
    threading.Thread(target=stdin_loop, daemon=True).start()
    while True:
        try:
            ts_status()
            ensure_http()
            ensure_serve()
        except Exception as e:  # keep running; report
            st["tsError"] = f"{type(e).__name__}: {e}"[:200]
        emit()
        wake.wait(10)
        wake.clear()


if __name__ == "__main__":
    main()
