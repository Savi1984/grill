"""macOS platform layer: everything that was Windows-specific in the original app lives here.

- process list (psutil, falling back to `ps`), killing a process tree
- the login shell's PATH (apps started from the Dock get a minimal PATH)
- opening sessions in Terminal.app / iTerm via a small launcher script
- notifications (osascript), Dock bounce and Dock badge (AppKit via pyobjc, when the window runs)
- launchd agents in ~/Library/LaunchAgents
- opening files / folders / URLs (`open`)

Nothing here reads credentials or tokens.
"""
from __future__ import annotations

import os
import plistlib
import re
import shlex
import shutil
import signal
import subprocess
import threading
import time
import uuid

HOME = os.path.expanduser("~")
DATA_DIR = os.path.join(HOME, "Library", "Application Support", "AgentDashboard")
LAUNCH_DIR = os.path.join(DATA_DIR, "launch")  # launcher scripts for Terminal / iTerm sessions
LAUNCH_AGENTS = os.path.join(HOME, "Library", "LaunchAgents")
LAUNCHER_MARKER = "# agent-dashboard-launcher v2"

try:
    import psutil
except ImportError:  # reported in Settings -> setup checklist
    psutil = None


# --------------------------------------------------------------------------- PATH
_login_path = None


def login_path():
    """PATH of the user's login shell (cached). A Dock-started app only has /usr/bin:/bin:/usr/sbin:/sbin,
    so claude / node / git / copilot wouldn't be found by the app or by the sessions it starts."""
    global _login_path
    if _login_path is not None:
        return _login_path
    extra = [os.path.join(HOME, ".local", "bin"), "/opt/homebrew/bin", "/opt/homebrew/sbin", "/usr/local/bin",
             os.path.join(HOME, ".npm-global", "bin"), os.path.join(HOME, ".bun", "bin")]
    found = ""
    shell = os.environ.get("SHELL") or "/bin/zsh"
    try:
        r = subprocess.run([shell, "-lc", 'printf "%s" "$PATH"'], capture_output=True, timeout=8,
                           stdin=subprocess.DEVNULL)
        found = r.stdout.decode("utf-8", "replace").strip().splitlines()[-1] if r.stdout.strip() else ""
    except Exception:
        pass
    parts = []
    for p in (found.split(":") if found else []) + os.environ.get("PATH", "").split(":") + extra:
        if p and p not in parts:
            parts.append(p)
    _login_path = ":".join(parts)
    return _login_path


def which(cmd):
    return shutil.which(cmd, path=login_path())


# --------------------------------------------------------------------------- processes
def list_processes():
    """{pid: {p, pp, n, x, c, s, m, t}}: pid, parent, name, executable, command line, start (ms),
    memory (RSS bytes), cumulative CPU seconds. Same shape the scanner used on Windows (t is in seconds here)."""
    if psutil is None:
        return _list_processes_ps()
    out = {}
    attrs = ["pid", "ppid", "name", "exe", "cmdline", "create_time", "memory_info", "cpu_times"]
    for p in psutil.process_iter(attrs, ad_value=None):
        i = p.info
        cmd = i.get("cmdline")
        cpu = i.get("cpu_times")
        mem = i.get("memory_info")
        out[i["pid"]] = {
            "p": i["pid"], "pp": i.get("ppid"), "n": i.get("name") or "", "x": i.get("exe"),
            "c": " ".join(cmd) if cmd else None, "argv": cmd or [],
            "s": int((i.get("create_time") or 0) * 1000),
            "m": getattr(mem, "rss", 0) if mem else 0,
            "t": (cpu.user + cpu.system) if cpu else None,
        }
    return out


def _cputime_s(v):
    # ps cputime: [[dd-]hh:]mm:ss.ss
    try:
        days = 0
        if "-" in v:
            d, v = v.split("-", 1)
            days = int(d)
        parts = [float(x) for x in v.split(":")]
        while len(parts) < 3:
            parts.insert(0, 0.0)
        return days * 86400 + parts[0] * 3600 + parts[1] * 60 + parts[2]
    except ValueError:
        return None


def _list_processes_ps():
    r = subprocess.run(["ps", "-axww", "-o", "pid=,ppid=,rss=,etime=,cputime=,args="], capture_output=True,
                       timeout=20, stdin=subprocess.DEVNULL)
    now = time.time()
    out = {}
    for line in r.stdout.decode("utf-8", "replace").splitlines():
        f = line.split(None, 5)
        if len(f) < 6 or not f[0].isdigit():
            continue
        pid, ppid, rss, et, ct, args = f
        el = _cputime_s(et) or 0
        argv = args.split()
        out[int(pid)] = {"p": int(pid), "pp": int(ppid), "n": os.path.basename(argv[0]) if argv else "",
                         "x": argv[0] if argv and argv[0].startswith("/") else None, "c": args, "argv": argv,
                         "s": int((now - el) * 1000), "m": int(rss) * 1024, "t": _cputime_s(ct)}
    return out


def process_env(pid):
    """Environment of one of the user's own processes (used only to read COPILOT_HOME / AGENT_DASHBOARD_TAG)."""
    if psutil is None:
        return {}
    try:
        return psutil.Process(pid).environ()
    except Exception:
        return {}


def process_cwd(pid):
    if psutil is None:
        return None
    try:
        return psutil.Process(pid).cwd()
    except Exception:
        return None


def kill_tree(pid, sig=signal.SIGTERM, grace=2.0):
    """Stop a process and everything it started (claude spawns shells and MCP servers)."""
    procs = []
    if psutil is not None:
        try:
            root = psutil.Process(pid)
            procs = root.children(recursive=True) + [root]
        except psutil.NoSuchProcess:
            return True
        except Exception:
            procs = []
    if not procs:
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            return True
        except PermissionError:
            return False
        return True
    for p in procs:
        try:
            p.send_signal(sig)
        except Exception:
            pass
    if grace and psutil is not None:
        _, alive = psutil.wait_procs(procs, timeout=grace)
        for p in alive:
            try:
                p.kill()
            except Exception:
                pass
    return True


def pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def pgrep(pattern):
    """True when one of the user's processes matches the extended regex `pattern` (pgrep -f)."""
    try:
        return subprocess.run(["pgrep", "-u", str(os.getuid()), "-f", pattern], capture_output=True,
                              timeout=10).returncode == 0
    except Exception:
        return False


# --------------------------------------------------------------------------- open things
def open_path(path):
    if path and os.path.exists(path):
        subprocess.Popen(["open", path], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
        return True
    return False


def reveal(path):
    if path and os.path.exists(path):
        subprocess.Popen(["open", "-R", path], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)


def open_url(url):
    if isinstance(url, str) and re.match(r"https?://", url):
        subprocess.Popen(["open", url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
        return True
    return False


def app_installed(name):
    """Path of /Applications/<name>.app or ~/Applications/<name>.app, else None."""
    for base in ("/Applications", os.path.join(HOME, "Applications")):
        p = os.path.join(base, name + ".app")
        if os.path.isdir(p):
            return p
    return None


# --------------------------------------------------------------------------- Terminal / iTerm
RESET_TERMINAL = r"\033[?1000l\033[?1002l\033[?1003l\033[?1006l\033[?1015l\033[?1004l\033[?2004l\033[<u\033[?1049l\033[?25h\033[0m"


def launcher_script(argv, cwd, title, set_env=None, unset_env=(), login_first=None):
    """A bash script that runs argv in cwd like the Windows launcher did: it drops inherited Claude session
    markers, sets the account's environment, runs the program, resets the terminal modes it enabled
    (mouse tracking etc.), and keeps the window open briefly if it failed straight away."""
    q = shlex.quote
    lines = [
        "#!/bin/bash",
        LAUNCHER_MARKER,
        'rm -f -- "$0"',  # one-shot script
        "for v in $(compgen -e); do case \"$v\" in CLAUDECODE|CLAUDE_PID|CLAUDE_CODE_*|CLAUDE_CONFIG_DIR|COPILOT_HOME) unset \"$v\";; esac; done",
        f"export PATH={q(login_path())}",
    ]
    for k in unset_env:
        lines.append(f"unset {k}")
    for k, v in (set_env or {}).items():
        lines.append(f"export {k}={q(v)}")
    lines += [
        f"printf '\\033]0;%s\\007' {q(title)}",
        f"cd -- {q(cwd)} || {{ echo \"Folder not found: \"{q(cwd)}; read -r -p 'Press Enter to close' _; exit 1; }}",
        "t0=$SECONDS",
    ]
    if login_first:
        lines.append(login_first)
    lines += [
        " ".join(q(a) for a in argv),
        "code=$?",
        f"printf '{RESET_TERMINAL}'",
        "if [ $code -ne 0 ] && [ $((SECONDS - t0)) -lt 5 ]; then echo \"exited with code $code\"; read -r -p 'Press Enter to close' _; fi",
        "exit 0",
    ]
    os.makedirs(LAUNCH_DIR, exist_ok=True)
    path = os.path.join(LAUNCH_DIR, f"session-{uuid.uuid4().hex[:12]}.command")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(path, 0o700)
    return path


def iterm_available():
    return bool(app_installed("iTerm"))


def open_in_terminal(script, mode):
    """mode 'tab': a new iTerm tab when iTerm is installed (else a Terminal window); 'window': a Terminal.app
    window. Returns a description of where it opened."""
    if mode == "tab" and iterm_available():
        osa = ('tell application "iTerm"\n activate\n'
               ' if (count of windows) = 0 then\n  create window with default profile command "/bin/bash " & quoted form of (item 1 of argv)\n'
               ' else\n  tell current window to create tab with default profile command "/bin/bash " & quoted form of (item 1 of argv)\n'
               ' end if\nend tell')
        r = subprocess.run(["osascript", "-e", "on run argv", "-e", osa, "-e", "end run", script],
                           capture_output=True, timeout=20)
        if r.returncode == 0:
            return "an iTerm tab"
    # `open -a Terminal x.command` needs no Automation permission
    subprocess.run(["open", "-a", "Terminal", script], capture_output=True, timeout=20)
    return "a Terminal window"


def is_launcher(cmdline):
    """A bash process running one of our launcher scripts (survives app restarts: recognised by its path)."""
    return bool(cmdline) and (LAUNCH_DIR + "/session-") in cmdline


# --------------------------------------------------------------------------- notifications / Dock
_app_hooks = {"window": False}


def window_running(flag=True):
    _app_hooks["window"] = flag


def _on_main(fn):
    try:
        from PyObjCTools import AppHelper
        AppHelper.callAfter(fn)
        return True
    except Exception:
        return False


def notify(title, message, subtitle=""):
    """A macOS notification. osascript needs no app bundle or signing (shown as from Script Editor)."""
    def esc(s):
        return str(s or "").replace("\\", "\\\\").replace('"', '\\"')[:240]
    script = f'display notification "{esc(message)}" with title "{esc(title)}"'
    if subtitle:
        script += f' subtitle "{esc(subtitle)}"'
    try:
        subprocess.Popen(["osascript", "-e", script], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
        return True
    except Exception:
        return False


def bounce_dock(critical=True):
    """Bounce the Dock icon until the app is activated (critical) or once."""
    if not _app_hooks["window"]:
        return False

    def go():
        from AppKit import NSApplication, NSCriticalRequest, NSInformationalRequest
        app = NSApplication.sharedApplication()
        if not app.isActive():
            app.requestUserAttention_(NSCriticalRequest if critical else NSInformationalRequest)
    return _on_main(go)


def dock_badge(text):
    if not _app_hooks["window"]:
        return False

    def go():
        from AppKit import NSApplication
        NSApplication.sharedApplication().dockTile().setBadgeLabel_(text or None)
    return _on_main(go)


def app_active():
    if not _app_hooks["window"]:
        return None
    try:
        from AppKit import NSApplication
        return bool(NSApplication.sharedApplication().isActive())
    except Exception:
        return None


# --------------------------------------------------------------------------- launchd
def agent_path(label):
    return os.path.join(LAUNCH_AGENTS, label + ".plist")


def write_agent(label, program_args, log_path=None, keep_alive=False, env=None, cwd=None):
    os.makedirs(LAUNCH_AGENTS, exist_ok=True)
    plist = {"Label": label, "ProgramArguments": list(program_args), "RunAtLoad": True,
             "ProcessType": "Background"}
    if keep_alive:
        plist["KeepAlive"] = {"SuccessfulExit": False}
        plist["ThrottleInterval"] = 60
    if log_path:
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        plist["StandardOutPath"] = log_path
        plist["StandardErrorPath"] = log_path
    if env:
        plist["EnvironmentVariables"] = dict(env)
    if cwd:
        plist["WorkingDirectory"] = cwd
    p = agent_path(label)
    if os.path.isfile(p):
        shutil.copy(p, p + ".bak-agentdash")
    with open(p, "wb") as f:
        plistlib.dump(plist, f)
    return p


def agent_loaded(label):
    try:
        return subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{label}"], capture_output=True,
                              timeout=10).returncode == 0
    except Exception:
        return False


def load_agent(label):
    p = agent_path(label)
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{label}"], capture_output=True, timeout=20)
    r = subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", p], capture_output=True, timeout=20)
    return r.returncode == 0


def remove_agent(label):
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{label}"], capture_output=True, timeout=20)
    p = agent_path(label)
    if os.path.isfile(p):
        os.remove(p)


def computer_name():
    try:
        r = subprocess.run(["scutil", "--get", "ComputerName"], capture_output=True, timeout=5)
        name = r.stdout.decode("utf-8", "replace").strip()
        if name:
            return name
    except Exception:
        pass
    import platform
    return platform.node().split(".")[0] or "This Mac"


# run the PATH lookup early, in the background (it starts a login shell)
threading.Thread(target=login_path, daemon=True).start()
