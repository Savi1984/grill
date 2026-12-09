"""GitHub Copilot CLI with separate profiles (accounts), like Claude's config folders (was the wsl_copilot
extension on Windows).

Copilot keeps its settings and sign-in in COPILOT_HOME (default ~/.copilot), so each profile in Settings
(copilotProfiles) is one COPILOT_HOME folder with its own GitHub sign-in. On this PC Copilot runs inside WSL,
so a profile is a Linux folder in a distro; a profile can also be a Windows folder for copilot.exe on Windows.

- account: the login in <home>/config.json (from `copilot login` / /login). With none, Copilot falls back to
  gh's sign-in, so that is shown for the default profile (only the `user:` lines of gh's hosts.yml are read,
  never a token). Other profiles without their own login sign in first when a session starts.
- running sessions: WSL ones from `ps` inside the distro (scan_wsl, called by the scanner), matched to their
  profile by the COPILOT_HOME in the process environment; Windows ones from the scanner's process list (annotate).
- New session: the dialog lists every profile ("copilot:<distro>:<profile>" for WSL, "copilot:<profile>" for
  Windows) and starts copilot with that profile's COPILOT_HOME, in an app tab or a Windows Terminal tab / window.
  Note: copilot refuses --name together with --resume.

WSL rule: nothing here starts a stopped distro (logins of a stopped one are the last known ones).
"""
from __future__ import annotations

import json
import os
import posixpath
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime

import agentscan
import winos
import wsl

DEFAULT_HOME = "~/.copilot"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
WSL_PID_BASE = 2_000_000_000
STATE = os.path.join(agentscan.DATA_DIR, "copilot-logins.json")  # last known logins (for stopped distros)
# Profiles as saved in settings. "distro" left out = the distro of the first WSL Claude account (else Windows);
# "windows" = copilot.exe on Windows; a distro name = that distro.
DEFAULT_PROFILES = [{"name": "Default", "home": "~/.copilot"}, {"name": "Personal", "home": "~/.copilot-personal"}]
_lock = threading.Lock()
_known = None   # profile key -> login info (+ "at"); loaded from STATE on first use
_prev = {}      # (distro, pid) -> (time, cpu seconds)
_ps_cache = {}

# bash script: finds copilot (nvm installs aren't on a non-interactive PATH), puts its node on PATH, optionally
# signs in first, then runs it. Arguments: [--login-first] copilot-args... Newlines instead of "; " so Windows
# Terminal (which splits its command line at ';') passes it through unchanged.
FIND_COPILOT = "\n".join([
    'c=$(command -v copilot 2>/dev/null)',
    '[ -z "$c" ] && c=$(ls -d "$HOME"/.nvm/versions/node/*/bin/copilot "$HOME"/.local/bin/copilot 2>/dev/null | sort -V | tail -n1)',
    'if [ -z "$c" ]',
    'then echo "GitHub Copilot CLI was not found in this WSL distro (npm install -g @github/copilot)."',
    'read -r -p "Press Enter to close" _',
    'exit 127',
    'fi',
    'export PATH="$(dirname "$c"):$PATH"',
    'if [ "$1" = "--login-first" ]',
    'then shift',
    'echo "This Copilot profile (${COPILOT_HOME:-~/.copilot}) has no GitHub sign-in yet. Signing in first."',
    'if ! "$c" login',
    'then read -r -p "Sign-in did not finish. Press Enter to close" _',
    'exit 1',
    'fi',
    'fi',
    'exec "$c" "$@"',
])


# --------------------------------------------------------------------------- profiles
def clean_profiles(value):
    """Validate copilotProfiles from Settings: [{name, home, distro?}]."""
    seen, clean = set(), []
    for x in value or []:
        if not isinstance(x, dict):
            continue
        name, home = str(x.get("name") or "").strip()[:40], str(x.get("home") or "").strip()
        distro = str(x.get("distro") or "").strip()
        if not re.fullmatch(r"[\w .\-]+", name) or name in seen:
            continue
        if distro and not re.fullmatch(r"[\w.\-]+", distro):
            continue
        if distro == "windows":
            ok = bool(re.fullmatch(r"(~[\\/]|[A-Za-z]:\\)[^<>\"|?*]*", home))
        else:
            ok = bool(re.fullmatch(r"~?/[\w./\-]+", home)) and "/../" not in home + "/"
        if not ok:
            continue
        seen.add(name)
        e = {"name": name, "home": home}
        if distro:
            e["distro"] = distro
        clean.append(e)
    return clean


def _wsl_target(distro=None, settings=None):
    """{distro, user, home} of a WSL Claude account (the given distro, else the first one), or None."""
    settings = settings or agentscan.load_settings()
    for p in settings.get("claudeProfiles") or []:
        w = p.get("wsl")
        if isinstance(w, dict) and w.get("distro") and w.get("user") and (not distro or w["distro"] == distro):
            return {"distro": w["distro"], "user": w["user"], "home": (w.get("home") or f"/home/{w['user']}").rstrip("/")}
    return None


def profiles(settings=None):
    settings = settings or agentscan.load_settings()
    out = []
    for p in clean_profiles(settings.get("copilotProfiles") or DEFAULT_PROFILES) or clean_profiles(DEFAULT_PROFILES):
        d = p.get("distro")
        target = None if d == "windows" else _wsl_target(d, settings)
        if d and d != "windows" and not target:
            continue  # that distro has no WSL account in Settings (user / home unknown)
        if target:
            home = p["home"]
            home = (target["home"] + home[1:] if home.startswith("~") else home).rstrip("/")
            out.append({"key": f"copilot:{target['distro']}:{p['name']}", "name": p["name"], "home": home,
                        "w": target, "isDefault": home == target["home"] + "/.copilot"})
        else:
            if not p["home"].startswith(("~", "\\", "/")) and not re.match(r"[A-Za-z]:\\", p["home"]):
                continue
            home = os.path.normpath(os.path.expanduser(p["home"].replace("/", "\\")))
            out.append({"key": f"copilot:{p['name']}", "name": p["name"], "home": home, "w": None,
                        "isDefault": os.path.normcase(home) == os.path.normcase(os.path.join(winos.HOME, ".copilot"))})
    return out


def _find(key):
    ps = profiles()
    p = next((x for x in ps if x["key"] == key), None)
    if p:
        return p
    # "copilot:" / "copilot:<distro>" = that side's default profile
    rest = key.split(":", 1)[1] if ":" in key else ""
    return next((x for x in ps if x["isDefault"] and ((x["w"] and x["w"]["distro"] == rest) or (not rest))), None)


def _file(p, rel):
    """Windows path of a file in the profile's home (UNC for WSL)."""
    return wsl.unc(p["w"]["distro"], p["home"] + "/" + rel) if p["w"] else os.path.join(p["home"], rel)


def _online(p):
    return not p["w"] or p["w"]["distro"] in wsl.running()


def _short_home(p):
    if p["w"]:
        return p["home"].replace(p["w"]["home"], "~", 1)
    return p["home"].replace(winos.HOME, "~", 1)


# --------------------------------------------------------------------------- accounts
def _gh_login(w):
    path = (wsl.unc(w["distro"], w["home"] + "/.config/gh/hosts.yml") if w
            else os.path.join(winos.APPDATA, "GitHub CLI", "hosts.yml"))
    try:
        host, users = None, []
        with open(path, encoding="utf-8") as f:
            for line in f:  # only host lines and "user:" lines are looked at (never a token)
                if re.match(r"^\S[^:]*:\s*$", line):
                    host = line.split(":")[0].strip()
                m = re.match(r"^\s{4}user:\s*(\S+)\s*$", line)
                if m and host == "github.com":
                    users.append(m.group(1))
        return users[0] if users else None
    except OSError:
        return None


def _read_login(p):
    try:
        with open(_file(p, "config.json"), encoding="utf-8") as f:
            cfg = json.loads(re.sub(r"^\s*//.*$", "", f.read(), flags=re.M))
        u = cfg.get("last_logged_in_user") or (cfg.get("logged_in_users") or [None])[0] or {}
        if u.get("login"):
            return {"login": u["login"], "host": u.get("host"), "own": True,
                    "source": ("WSL " if p["w"] else "") + _short_home(p) + "/config.json"}
    except (OSError, ValueError, AttributeError):
        pass
    g = _gh_login(p["w"])
    if g:
        return {"login": g, "host": "github.com", "own": False,
                "source": "WSL gh sign-in (~/.config/gh/hosts.yml)" if p["w"] else "gh sign-in (GitHub CLI\\hosts.yml)"}
    return {"login": None, "own": False, "source": None}


def _load_known():
    global _known
    if _known is None:
        data = agentscan._read_json(STATE, {}) or {}
        _known = {k: v for k, v in data.items() if isinstance(v, dict)}
    return _known


def account(p, fresh=False):
    """Login info: refreshed every 60 s while the distro runs, else the last known one."""
    with _lock:
        known = _load_known()
        hit = known.get(p["key"])
    if hit and not fresh and time.time() - hit.get("at", 0) < 60:
        return hit
    if not _online(p):
        return hit
    info = {**_read_login(p), "at": time.time()}
    with _lock:
        old = known.get(p["key"]) or {}
        known[p["key"]] = info
        if (old.get("login"), old.get("own")) != (info["login"], info["own"]):
            try:
                os.makedirs(agentscan.DATA_DIR, exist_ok=True)
                with open(STATE, "w", encoding="utf-8") as f:
                    json.dump(known, f)
            except OSError:
                pass
    return info


def usable(p, info):
    """The login a session of this profile runs as (non-default profiles don't count gh's)."""
    if not info or not info.get("login"):
        return None
    return info["login"] if (info["own"] or p["isDefault"]) else None


def accounts(settings):
    res = {}
    for p in profiles(settings):
        info = account(p)
        login = usable(p, info)
        if login:
            res[p["key"]] = {
                "id": "gh:" + login, "provider": "GitHub", "product": "GitHub Copilot", "identity": login,
                "org": info.get("host"), "profileName": f"Copilot {p['name']}",
                "label": agentscan.guess_label(login, None, settings), "source": info.get("source"),
                **({"host": f"WSL · {p['w']['distro']}"} if p["w"] else {})}
    return res


def annotate(ag, settings, others):
    """A copilot process on Windows: its profile (COPILOT_HOME in its environment), account, folder, tag."""
    env = winos.process_env(ag["pid"])
    cwd = winos.process_cwd(ag["pid"])
    ag["cwd"] = cwd
    ag["dashboardTag"] = env.get("AGENT_DASHBOARD_TAG")
    chome = env.get("COPILOT_HOME") or os.path.join(winos.HOME, ".copilot")
    h = os.path.normcase(os.path.normpath(os.path.join(cwd or winos.HOME, os.path.expanduser(chome))))
    p = next((x for x in profiles(settings) if not x["w"] and os.path.normcase(x["home"]) == h), None)
    if not p:
        ag["accountNote"] = f"COPILOT_HOME {chome} isn't one of the Copilot profiles in Settings"
        return None
    ag["copilotProfile"] = p["name"]
    ag["profileKey"] = p["key"]
    login = usable(p, account(p))
    if not login:
        ag["accountNote"] = f"Copilot profile '{p['name']}' isn't signed in yet"
        return None
    ag["accountId"] = "gh:" + login
    return others.get(p["key"])


def profiles_snapshot(settings):
    out = []
    for p in profiles(settings):
        with _lock:
            info = _load_known().get(p["key"]) or {}
        login = usable(p, info)
        out.append({"key": p["key"], "name": p["name"], "home": _short_home(p),
                    "distro": p["w"]["distro"] if p["w"] else None, "userHome": p["w"]["home"] if p["w"] else winos.HOME,
                    "login": login, "viaGh": bool(login and not info.get("own")), "online": _online(p)})
    return out


# --------------------------------------------------------------------------- running sessions in WSL
def _copilot_root(args):
    """True for a Copilot CLI process (node launcher or the native binary), not the language server."""
    if not args or "language-server" in args:
        return False
    return any(posixpath.basename(t) == "copilot" for t in args.split()[:2])


def _ps(w):
    """{pid: {pp, etimes, cpu_s, rss, cwd, chome, tag, args}} of the user's copilot processes (cached 3 s).
    chome = COPILOT_HOME and tag = AGENT_DASHBOARD_TAG from the process environment."""
    hit = _ps_cache.get(w["distro"])
    if hit and time.time() - hit[0] < 3:
        return hit[1]
    script = ('ps -u "$(id -u)" -o pid=,ppid=,etimes=,times=,rss=,args= | '
              'while read -r pid ppid et t rss args; do case "$args" in *copilot*) '
              'e=$(tr "\\0" "\\n" < /proc/$pid/environ 2>/dev/null); '
              'h=$(printf "%s\\n" "$e" | sed -n "s/^COPILOT_HOME=//p" | head -n1); '
              'g=$(printf "%s\\n" "$e" | sed -n "s/^AGENT_DASHBOARD_TAG=//p" | head -n1); '
              'printf "%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\n" "$pid" "$ppid" "$et" "$t" "$rss" '
              '"$(readlink /proc/$pid/cwd 2>/dev/null)" "$h" "$g" "$args";; esac; done')
    res = {}
    try:
        r = subprocess.run(["wsl.exe", "-d", w["distro"], "-u", w["user"], "--exec", "bash", "-c", script],
                           capture_output=True, stdin=subprocess.DEVNULL, timeout=15, creationflags=NO_WINDOW)
        for line in r.stdout.decode("utf-8", "replace").splitlines():
            f = line.split("\t", 8)
            if len(f) == 9 and f[0].isdigit():
                res[int(f[0])] = {"pp": int(f[1]), "etimes": int(f[2] or 0), "cpu_s": int(f[3] or 0),
                                  "rss": int(f[4] or 0), "cwd": f[5] or None, "chome": f[6] or None,
                                  "tag": f[7] or None, "args": f[8]}
    except Exception:
        pass
    _ps_cache[w["distro"]] = (time.time(), res)
    return res


def scan_wsl(settings):
    """Agent records for Copilot CLI sessions in running WSL distros (never starts a distro). Their pid is
    2e9 + index of the distro in sorted(wsl.running()) * 1e7 + Linux pid (the same mapping as the scanner's
    Claude WSL scan); "wsl": {distro, user, pid} lets Stop kill it inside WSL."""
    out = []
    up = sorted(wsl.running())
    if not up:
        return out
    now = time.time()
    profs = profiles(settings)
    targets = {}
    for p in profs:
        if p["w"] and p["w"]["distro"] in up:
            targets.setdefault(p["w"]["distro"], p["w"])
    for distro, w in targets.items():
        procs = _ps(w)
        roots = [pid for pid, x in procs.items() if _copilot_root(x["args"])
                 and not (x["pp"] in procs and _copilot_root(procs[x["pp"]]["args"]))]
        idx = up.index(distro)
        for lp in roots:
            tree, stack = [], [lp]
            while stack:
                q = stack.pop()
                tree.append(q)
                stack.extend(c for c, x in procs.items() if x["pp"] == q)
            cpu_s = sum(procs[q]["cpu_s"] for q in tree)
            with _lock:
                last = _prev.get((distro, lp))
                _prev[(distro, lp)] = (now, cpu_s)
            pct = 0.0
            if last and now > last[0]:
                pct = max(0.0, (cpu_s - last[1]) / (now - last[0]) / agentscan.CPU_COUNT * 100)
            x = procs[lp]
            h = (x["chome"] or DEFAULT_HOME).rstrip("/")
            if h.startswith("~"):
                h = w["home"] + h[1:]
            elif not h.startswith("/") and x["cwd"]:
                h = posixpath.normpath(x["cwd"] + "/" + h)
            p = next((y for y in profs if y["w"] and y["w"]["distro"] == distro and y["home"] == h), None)
            login = usable(p, account(p)) if p else None
            ag = {
                "pid": WSL_PID_BASE + idx * 10_000_000 + lp, "kind": "gh-copilot-cli", "name": "GitHub Copilot CLI",
                "vendor": "GitHub", "category": "CLI agent", "startedAt": int((now - x["etimes"]) * 1000),
                "cpu": round(pct, 1), "memory": sum(procs[q]["rss"] for q in tree) * 1024, "processes": len(tree),
                "host": f"WSL · {distro}", "exe": x["args"].split()[0], "cwd": x.get("cwd"),
                "status": "active" if pct >= 2 else "idle", "accountId": ("gh:" + login) if login else None,
                "copilotProfile": p["name"] if p else None, "profileKey": p["key"] if p else None,
                "dashboardTag": x.get("tag"), "wsl": {"distro": distro, "user": w["user"], "pid": lp},
            }
            if not p:
                ag["accountNote"] = f"COPILOT_HOME {x['chome']} isn't one of the Copilot profiles in Settings"
            elif not login:
                ag["accountNote"] = f"Copilot profile '{p['name']}' isn't signed in yet"
            out.append(ag)
    with _lock:
        for k in [k for k in _prev if now - _prev[k][0] > 120]:
            del _prev[k]
    return out


# --------------------------------------------------------------------------- New session
def copilot_exe():
    for c in ("copilot", "copilot.cmd", "copilot.exe"):
        found = shutil.which(c)
        if found:
            return found
    for c in (os.path.join(winos.APPDATA, "npm", "copilot.cmd"), os.path.join(winos.HOME, ".local", "bin", "copilot.exe")):
        if os.path.isfile(c):
            return c
    return None


def _q(v):
    return "'" + str(v).replace("'", "''") + "'"


def new_session(cwd, key, terminals=None, name=None, tag=None, extra_args=None):
    p = _find(key or "")
    if not p:
        raise ValueError("unknown Copilot profile")
    login = usable(p, account(p, fresh=True))  # re-read now (WSL: only if the distro runs; else last known)
    first = [] if login or p["isDefault"] else ["--login-first"]
    extra = list(extra_args or [])
    args = []
    if name and "--resume" not in extra:  # copilot refuses --name with --resume (a resumed session keeps its name)
        args += ["--name", name]
    args += extra
    env_vars = {} if p["isDefault"] else {"COPILOT_HOME": p["home"]}
    if tag:
        env_vars["AGENT_DASHBOARD_TAG"] = tag
    settings = agentscan.load_settings()
    mode = settings["openSessionsIn"]
    in_app = mode == "app" and terminals is not None and terminals.available
    env = agentscan.clean_child_env()
    with _lock:  # re-read the login soon (after a first sign-in)
        if p["key"] in _load_known():
            _known[p["key"]]["at"] = 0

    if p["w"]:
        w = p["w"]
        cwd = (cwd or "").strip() or "~"
        if not cwd.startswith(("/", "~")):
            d, lp = wsl.from_unc(cwd)
            if d == w["distro"]:
                cwd = lp
            else:  # a Windows folder: wsl --cd maps C:\x to /mnt/c/x
                cwd = os.path.abspath(os.path.expandvars(os.path.expanduser(cwd)))
                if not os.path.isdir(cwd):
                    raise ValueError(f"folder not found: {cwd}")
        env_part = ["env", *[f"{k}={v}" for k, v in env_vars.items()]] if env_vars else []
        argv = ["wsl.exe", "-d", w["distro"], "-u", w["user"], "--cd", cwd, "--exec", *env_part,
                "bash", "-lc", FIND_COPILOT, "copilot", *first, *args]
        base = cwd.rstrip("/\\").replace("\\", "/").rsplit("/", 1)[-1] or cwd
        title = (name or f"Copilot {p['name']}: {base}")[:60]
        meta = {"kind": "copilot", "wsl": w["distro"], "copilotProfile": p["name"], "profileKey": p["key"],
                "launchCwd": cwd, "accountId": ("gh:" + login) if login else None, "identity": login,
                "named": bool(name), "tag": tag}
        if in_app:
            env["COLORTERM"] = "truecolor"
            term = terminals.create(argv, winos.HOME, env, title, meta=meta)
            res, where = {"ok": True, "terminalId": term.id}, "an app tab"
        else:
            res, where = {"ok": True}, winos.open_in_terminal(argv, winos.HOME, title, mode, env=env)
        where += f" (WSL {w['distro']})"
    else:
        exe = copilot_exe()
        if not exe:
            raise ValueError("GitHub Copilot CLI (copilot) was not found on Windows. Install it: npm install -g @github/copilot")
        cwd = os.path.abspath(os.path.expandvars(os.path.expanduser((cwd or "").strip() or winos.HOME)))
        if not os.path.isdir(cwd):
            raise ValueError(f"folder not found: {cwd}")
        if first:  # sign in, then start: one PowerShell command
            script = (f"Write-Host 'This Copilot profile has no GitHub sign-in yet. Signing in first.'; & {_q(exe)} login; "
                      f"if ($LASTEXITCODE -ne 0) {{ Read-Host 'Sign-in did not finish. Press Enter to close'; exit 1 }}; "
                      f"& {_q(exe)} " + " ".join(_q(a) for a in args))
            run = [winos.powershell(), "-NoProfile", "-Command", script]
        else:
            run = [exe, *args]
        title = (name or f"Copilot {p['name']}: " + (os.path.basename(cwd.rstrip("\\")) or cwd))[:60]
        meta = {"kind": "copilot", "copilotProfile": p["name"], "profileKey": p["key"], "launchCwd": cwd,
                "accountId": ("gh:" + login) if login else None, "identity": login, "named": bool(name), "tag": tag}
        if in_app:
            env["COLORTERM"] = "truecolor"
            env.update(env_vars)
            term = terminals.create(run, cwd, env, title, meta=meta)
            res, where = {"ok": True, "terminalId": term.id}, "an app tab"
        else:
            res, where = {"ok": True}, winos.open_in_terminal(winos.launcher_command(run, cwd, title, set_env=env_vars),
                                                             cwd, title, mode, env=env)
    res["where"] = where
    res["message"] = (f"New Copilot session ({p['name']}) in {cwd}"
                      + (f" as {login}" if login else ": sign in to GitHub in the tab first") + f" ({where})")
    return res


def session_id(key, started_ms):
    """Copilot's own session id for a process started at started_ms (opened within ~60 s after it)."""
    p = _find(key or "") if key else None
    if not p or not started_ms or not _online(p):
        return None
    state = agentscan._read_json(_file(p, "open-sessions-state.json"), None)
    if not isinstance(state, dict):
        return None
    best = None
    for sid, v in state.items():
        try:
            t = int(datetime.fromisoformat(str((v or {}).get("openedAt")).replace("Z", "+00:00")).timestamp() * 1000)
        except (ValueError, TypeError):
            continue
        if -5000 <= t - started_ms <= 60000 and (best is None or t < best[0]):
            best = (t, sid)
    return best[1] if best else None
