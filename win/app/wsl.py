"""WSL helpers. Rule: background work never starts a stopped distro.

Reading \\\\wsl.localhost\\<distro>\\... or running `wsl -d <distro> ...` boots the distro, so the scanner
only does that for distros already listed by `wsl --list --running`. Explicit user actions (Detect,
Sign in, Resume, New session, Link RAG) may start it, as running `wsl` yourself would.
"""
from __future__ import annotations

import json
import os
import posixpath
import queue
import re
import subprocess
import threading
import time

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_cache = {}
_lock = threading.Lock()


def _wsl(args, timeout=20):
    """Run wsl.exe; its own messages are UTF-16, Linux program output is UTF-8."""
    r = subprocess.run(["wsl.exe", *args], capture_output=True, stdin=subprocess.DEVNULL, timeout=timeout,
                       creationflags=NO_WINDOW)
    return r.returncode, r.stdout, r.stderr


def _utf16(b):
    if not b:
        return ""
    # wsl.exe's own messages are UTF-16LE unless WSL_UTF8=1 is set
    text = b.decode("utf-16-le", "replace") if b"\x00" in b[:4] else b.decode("utf-8", "replace")
    return text.replace("\x00", "").replace("﻿", "")


def available():
    return bool(_which_wsl())


def _which_wsl():
    return os.path.isfile(os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "wsl.exe"))


def distros():
    """[{name, state, version, default}] - does not start anything."""
    if not _which_wsl():
        return []
    try:
        code, out, _ = _wsl(["--list", "--verbose"], timeout=15)
    except Exception:
        return []
    if code != 0:
        return []
    res = []
    for line in _utf16(out).splitlines()[1:]:
        m = re.match(r"\s*(\*)?\s*(\S+)\s+(\S+)\s+(\d+)\s*$", line)
        if m:
            res.append({"name": m.group(2), "state": m.group(3), "version": int(m.group(4)), "default": bool(m.group(1))})
    return res


def running():
    """Set of running distro names (cached 10 s) - does not start anything."""
    with _lock:
        hit = _cache.get("running")
        if hit and time.time() - hit[0] < 10:
            return hit[1]
    names = set()
    if _which_wsl():
        try:
            code, out, _ = _wsl(["--list", "--running", "--quiet"], timeout=15)
            if code == 0:
                names = {l.strip() for l in _utf16(out).splitlines() if l.strip()}
        except Exception:
            pass
    with _lock:
        _cache["running"] = (time.time(), names)
    return names


def unc(distro, linux_path):
    return "\\\\wsl.localhost\\" + distro + linux_path.replace("/", "\\")


_UNC = re.compile(r"^\\\\wsl(?:\.localhost|\$)\\([^\\]+)(\\.*)?$", re.I)


def from_unc(path):
    """\\\\wsl.localhost\\<distro>\\home\\x -> (distro, "/home/x"); (None, None) for other paths."""
    m = _UNC.match(path or "")
    if not m:
        return None, None
    return m.group(1), (m.group(2) or "\\").replace("\\", "/")


def to_windows(distro, linux_path):
    """A Linux path as Windows sees it: /mnt/c/x -> C:\\x, anything else -> \\\\wsl.localhost\\<distro>\\..."""
    m = re.match(r"^/mnt/([a-zA-Z])(/.*)?$", linux_path or "")
    if m:
        return m.group(1).upper() + ":" + (m.group(2) or "/").replace("/", "\\")
    return unc(distro, linux_path)


def to_wsl_path(win_path):
    """C:\\a\\b -> /mnt/c/a/b (default automount root)."""
    p = os.path.abspath(win_path)
    if re.match(r"^[A-Za-z]:\\", p):
        return "/mnt/" + p[0].lower() + p[2:].replace("\\", "/")
    raise ValueError(f"can't map {win_path} into WSL")


# Shell snippet that sets $c to a Claude Code binary: PATH, the native installer (~/.local/bin), npm's
# global bin, or the copy bundled with the VS Code / Cursor extension when used over WSL (newest version).
FIND_CLAUDE = (
    'c=$(command -v claude 2>/dev/null); '
    '[ -z "$c" ] && [ -x "$HOME/.local/bin/claude" ] && c="$HOME/.local/bin/claude"; '
    '[ -z "$c" ] && command -v npm >/dev/null 2>&1 && p="$(npm prefix -g 2>/dev/null)/bin/claude" && [ -x "$p" ] && c="$p"; '
    '[ -z "$c" ] && c=$(ls -d "$HOME"/.vscode-server/extensions/anthropic.claude-code-*/resources/native-binary/claude '
    '"$HOME"/.cursor-server/extensions/anthropic.claude-code-*/resources/native-binary/claude 2>/dev/null | sort -V | tail -n1); '
)


def login_shell(claude, args):
    """argv tail that runs claude through a login shell (PATH etc. as in a normal WSL terminal).
    Uses the detected path if it still exists, else looks again (VS Code extension updates move it)."""
    script = ('c="$0"; [ -x "$c" ] || { ' + FIND_CLAUDE + '}; '
              '[ -n "$c" ] || { echo "Claude Code was not found in this WSL distro."; exit 127; }; exec "$c" "$@"')
    return ["bash", "-lc", script, claude or "claude", *args]


def detect(distro):
    """Start the distro if needed and find its user, home and claude. Explicit user action only."""
    if not re.fullmatch(r"[\w.\-]+", distro or ""):
        raise ValueError("invalid distro name")
    # Tagged lines, so anything a login profile prints doesn't confuse the parsing. Always exit 0.
    script = ('printf "@@USER=%s\\n" "$(id -un)"; printf "@@HOME=%s\\n" "$HOME"; ' + FIND_CLAUDE +
              'printf "@@CLAUDE=%s\\n" "$c"; '
              'if [ -n "$c" ]; then printf "@@VERSION=%s\\n" "$("$c" --version 2>/dev/null | head -n1)"; fi; exit 0')
    # --exec passes argv as-is; with "--" wsl.exe re-parses the command in a shell and mangles the quoting
    code, out, err = _wsl(["-d", distro, "--exec", "bash", "-lc", script], timeout=90)
    tags = {}
    for line in out.decode("utf-8", "replace").splitlines():
        if line.startswith("@@") and "=" in line:
            k, v = line[2:].split("=", 1)
            tags[k] = v.strip()
    if code != 0 or "USER" not in tags:
        raise ValueError("couldn't start or reach that distro: " + (_utf16(err) or err.decode("utf-8", "replace")).strip()[:200])
    with _lock:
        _cache.pop("running", None)
    c = tags.get("CLAUDE") or None
    source = None
    if c:
        source = ("VS Code extension" if "/.vscode-server/" in c else "Cursor extension" if "/.cursor-server/" in c
                  else "installed")
    return {"distro": distro, "user": tags["USER"], "home": tags.get("HOME", ""),
            "claude": c, "version": tags.get("VERSION") or None, "source": source}


def processes(distro, user):
    """{pid: {etimes, pcpu, rss, args}} inside a RUNNING distro (cached 3 s); {} if not running."""
    if distro not in running():
        return {}
    key = ("ps", distro)
    with _lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < 3:
            return hit[1]
    res = {}
    try:
        code, out, _ = _wsl(["-d", distro, "-u", user, "-e", "ps", "-eo", "pid=,etimes=,pcpu=,rss=,args="], timeout=15)
        if code == 0:
            for line in out.decode("utf-8", "replace").splitlines():
                parts = line.split(None, 4)
                if len(parts) >= 5 and parts[0].isdigit():
                    res[int(parts[0])] = {"etimes": int(parts[1]) if parts[1].isdigit() else 0,
                                          "pcpu": float(parts[2] or 0), "rss": int(parts[3] or 0), "args": parts[4]}
    except Exception:
        pass
    with _lock:
        _cache[key] = (time.time(), res)
    return res


def pgrep(distro, user, pattern):
    """True when a process in a RUNNING distro matches the extended regex (pgrep -f); False if not running."""
    if distro not in running():
        return False
    try:
        code, _, _ = _wsl(["-d", distro, "-u", user, "-e", "pgrep", "-u", user, "-f", pattern], timeout=15)
        return code == 0
    except Exception:
        return False


def kill(distro, user, pid):
    """Stop a Linux process and its children (SIGTERM, like closing the terminal)."""
    code, out, err = _wsl(["-d", distro, "-u", user, "--exec", "sh", "-c",
                           f"pkill -TERM -P {int(pid)} 2>/dev/null; kill -TERM {int(pid)}"], timeout=20)
    return code == 0


# last-known account info for WSL profiles, so a stopped distro still shows its account
def cache_file(data_dir):
    return os.path.join(data_dir, "wsl-cache.json")


def load_cache(data_dir):
    try:
        with open(cache_file(data_dir), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_cache(data_dir, data):
    os.makedirs(data_dir, exist_ok=True)
    tmp = cache_file(data_dir) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, cache_file(data_dir))


# --------------------------------------------------------------------------- helper process inside WSL
# One long-running python3 per distro (app/wsl_helper.py, run from its /mnt/c path) answers JSON lines: the
# git repo root of paths and `git status` of repos (gitinfo.py). Starting wsl.exe for each of those every
# few seconds would be slow. Only started while the distro is already running; stopped when the app quits.
HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "wsl_helper.py")


class Helper:
    def __init__(self, distro, user):
        self.distro, self.user = distro, user
        self.proc = None
        self.lock = threading.Lock()
        self.started = 0.0
        self.q = queue.Queue()

    def _start(self):
        argv = ["wsl.exe", "-d", self.distro, "-u", self.user, "--cd", "~", "--exec", "python3", "-u",
                to_wsl_path(HELPER)]
        self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     creationflags=NO_WINDOW)
        self.q = queue.Queue()
        threading.Thread(target=self._read, args=(self.proc, self.q), daemon=True).start()
        self.started = time.time()

    @staticmethod
    def _read(proc, q):
        for line in proc.stdout:
            q.put(line)
        q.put(None)

    def call(self, req, timeout=10):
        """Send one request, wait for its answer (None on timeout / failure). One at a time."""
        if self.distro not in running():
            return None
        with self.lock:
            if self.proc is None or self.proc.poll() is not None:
                if time.time() - self.started < 10:  # failed recently: don't respawn in a tight loop
                    return None
                try:
                    self._start()
                except OSError:
                    return None
            try:
                self.proc.stdin.write((json.dumps(req) + "\n").encode())
                self.proc.stdin.flush()
                line = self.q.get(timeout=timeout)
            except (OSError, queue.Empty, ValueError):
                self._stop()
                return None
            if line is None:
                self._stop()
                return None
            try:
                return json.loads(line)
            except ValueError:
                return None

    def _stop(self):
        p, self.proc = self.proc, None
        if p and p.poll() is None:
            try:
                p.kill()
            except OSError:
                pass

    def stop(self):
        with self.lock:
            self._stop()


_helpers = {}


def helper(distro, user):
    key = (distro, user)
    with _lock:
        h = _helpers.get(key)
        if h is None:
            h = _helpers[key] = Helper(distro, user)
    return h


def stop_helpers():
    for h in list(_helpers.values()):
        h.stop()


def norm_linux(p):
    return posixpath.normpath(p) if p else p
