"""GitHub Copilot CLI with separate profiles (accounts), like Claude's config folders.

Copilot keeps its settings and sign-in in COPILOT_HOME (default ~/.copilot), so each profile in
Settings (copilotProfiles) is one COPILOT_HOME folder with its own GitHub sign-in:

- account: the login in <home>/config.json (from `copilot login` / /login). With none, Copilot falls back to
  gh's sign-in, so that is shown for the default profile (only the `user:` lines of gh's hosts.yml are read,
  never a token). Other profiles without their own login sign in first when a session starts.
- running sessions: matched to their profile by the COPILOT_HOME in the process environment.
- New session: the dialog lists every profile ("copilot:<profile>") and starts copilot with that profile's
  COPILOT_HOME, in an app tab or in Terminal / iTerm. Note: copilot refuses --name together with --resume.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import datetime

import agentscan
import macos

DEFAULT_HOME = "~/.copilot"
_lock = threading.Lock()
_known = {}   # profile key -> login info (+ "at")

# bash -c script: $1 = copilot executable, then [--login-first] copilot args
RUN = ('c="$1"; shift; '
       'if [ "$1" = "--login-first" ]; then shift; '
       'echo "This Copilot profile (${COPILOT_HOME:-~/.copilot}) has no GitHub sign-in yet. Signing in first."; '
       'if ! "$c" login; then read -r -p "Sign-in did not finish. Press Enter to close" _; exit 1; fi; fi; '
       'exec "$c" "$@"')


def _abs(home):
    return os.path.normpath(os.path.expanduser(home))


def profiles(settings=None):
    settings = settings or agentscan.load_settings()
    out = []
    for p in settings.get("copilotProfiles") or [{"name": "Default", "home": DEFAULT_HOME}]:
        home = _abs(p["home"])
        out.append({"key": f"copilot:{p['name']}", "name": p["name"], "home": home,
                    "isDefault": home == _abs(DEFAULT_HOME)})
    return out


def _gh_login():
    try:
        host, users = None, []
        with open(os.path.join(macos.HOME, ".config", "gh", "hosts.yml"), encoding="utf-8") as f:
            for line in f:  # only host lines and "user:" lines are looked at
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
        with open(os.path.join(p["home"], "config.json"), encoding="utf-8") as f:
            cfg = json.loads(re.sub(r"^\s*//.*$", "", f.read(), flags=re.M))
        u = cfg.get("last_logged_in_user") or (cfg.get("logged_in_users") or [None])[0] or {}
        if u.get("login"):
            return {"login": u["login"], "host": u.get("host"), "own": True,
                    "source": p["home"].replace(macos.HOME, "~", 1) + "/config.json"}
    except (OSError, ValueError, AttributeError):
        pass
    g = _gh_login()
    if g:
        return {"login": g, "host": "github.com", "own": False, "source": "gh sign-in (~/.config/gh/hosts.yml)"}
    return {"login": None, "own": False, "source": None}


def account(p, fresh=False):
    with _lock:
        hit = _known.get(p["key"])
    if hit and not fresh and time.time() - hit.get("at", 0) < 60:
        return hit
    info = {**_read_login(p), "at": time.time()}
    with _lock:
        _known[p["key"]] = info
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
                "label": agentscan.guess_label(login, None, settings), "source": info.get("source")}
    return res


def annotate(ag, settings, others):
    """Running copilot process: its profile (COPILOT_HOME in its environment), account, folder, tag."""
    env = macos.process_env(ag["pid"])
    cwd = macos.process_cwd(ag["pid"])
    ag["cwd"] = cwd
    ag["dashboardTag"] = env.get("AGENT_DASHBOARD_TAG")
    chome = env.get("COPILOT_HOME") or DEFAULT_HOME
    relative = not chome.startswith(("/", "~")) and cwd
    h = os.path.normpath(os.path.join(cwd, chome)) if relative else _abs(chome)
    p = next((x for x in profiles(settings) if x["home"] == h), None)
    if not p:
        ag["accountNote"] = f"COPILOT_HOME {chome} isn't one of the Copilot profiles in Settings"
        return None
    ag["copilotProfile"] = p["name"]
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
            info = _known.get(p["key"]) or {}
        login = usable(p, info)
        out.append({"key": p["key"], "name": p["name"], "home": p["home"].replace(macos.HOME, "~", 1),
                    "login": login, "viaGh": bool(login and not info.get("own")), "online": True})
    return out


def copilot_exe():
    found = macos.which("copilot")
    if found:
        return found
    import glob
    cands = sorted(glob.glob(os.path.join(macos.HOME, ".nvm", "versions", "node", "*", "bin", "copilot")))
    for c in [os.path.join(macos.HOME, ".local", "bin", "copilot"), "/opt/homebrew/bin/copilot",
              "/usr/local/bin/copilot", *reversed(cands)]:
        if os.path.isfile(c):
            return c
    return None


def new_session(cwd, key, terminals=None, name=None, tag=None, extra_args=None):
    p = next((x for x in profiles() if x["key"] == key), None) or (
        next((x for x in profiles() if x["isDefault"]), None) if key == "copilot:" else None)
    if not p:
        raise ValueError("unknown Copilot profile")
    exe = copilot_exe()
    if not exe:
        raise ValueError("GitHub Copilot CLI (copilot) was not found. Install it: npm install -g @github/copilot")
    cwd = os.path.abspath(os.path.expanduser((cwd or "").strip() or macos.HOME))
    if not os.path.isdir(cwd):
        raise ValueError(f"folder not found: {cwd}")
    login = usable(p, account(p, fresh=True))
    first = [] if login or p["isDefault"] else ["--login-first"]
    extra = list(extra_args or [])
    args = []
    if name and "--resume" not in extra:  # copilot refuses --name with --resume (a resumed session keeps its name)
        args += ["--name", name]
    args += extra
    set_env = {} if p["isDefault"] else {"COPILOT_HOME": p["home"]}
    if tag:
        set_env["AGENT_DASHBOARD_TAG"] = tag
    title = (name or f"Copilot {p['name']}: " + (os.path.basename(cwd.rstrip("/")) or cwd))[:60]
    with _lock:  # re-read the login soon (after a first sign-in)
        if p["key"] in _known:
            _known[p["key"]]["at"] = 0
    mode = agentscan.load_settings()["openSessionsIn"]
    meta = {"kind": "copilot", "copilotProfile": p["name"], "profileKey": p["key"], "launchCwd": cwd,
            "accountId": ("gh:" + login) if login else None, "identity": login, "named": bool(name), "tag": tag}
    if mode == "app" and terminals is not None and terminals.available:
        env = agentscan.clean_child_env()
        env["COLORTERM"] = "truecolor"
        env.update(set_env)
        term = terminals.create(["/bin/bash", "-c", RUN, "copilot", exe, *first, *args], cwd, env, title, meta=meta)
        res, where = {"ok": True, "terminalId": term.id}, "an app tab"
    else:
        login_first = None
        if first:
            q = __import__("shlex").quote
            login_first = (f'echo "This Copilot profile has no GitHub sign-in yet. Signing in first."; '
                           f'{q(exe)} login || {{ read -r -p "Sign-in did not finish. Press Enter to close" _; exit 1; }}')
        script = macos.launcher_script([exe, *args], cwd, title, set_env=set_env, login_first=login_first)
        res, where = {"ok": True}, macos.open_in_terminal(script, mode)
    res["where"] = where
    res["message"] = (f"New Copilot session ({p['name']}) in {cwd}"
                      + (f" as {login}" if login else ": sign in to GitHub in the tab first") + f" ({where})")
    return res


def session_id(key, started_ms):
    """Copilot's own session id for a process started at started_ms (opened within ~60 s after it)."""
    p = next((x for x in profiles() if x["key"] == key), None)
    if not p or not started_ms:
        return None
    state = agentscan._read_json(os.path.join(p["home"], "open-sessions-state.json"), None)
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
