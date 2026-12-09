"""Local RAG vaults on Windows: the vaults and their pipeline live in WSL (was the built-in rag.py + the
wsl_vault extension of the 1.3.0 app; same features as the Mac rag.py).

A vault is described by Settings > ragVaults entries (WSL fields: distro, user, home, vault, scripts, python,
server, mcpName, log, importers, indexer, watcherPattern, taskName, env, importDirs). With no entries, they are
taken from the old app's wsl_vault config.json, else found from the Claude accounts' MCP servers that run a
pipeline server.py / vaults/<name>/mcp_server.py.

For each vault: note count, whether its watcher runs (pgrep inside WSL), the Task Scheduler task that starts it
at logon, last import / re-index (from its watcher log), Update now (runs the importers in WSL, and the indexer
when the watcher isn't running), and which Claude accounts search it (their MCP config). Linking an account
registers the vault's MCP server for it with `claude mcp add --scope user` (Windows Claude, or Claude inside WSL
with CLAUDE_CONFIG_DIR for accounts with their own config folder).

WSL rule: background work (status, the after-session update) never starts a stopped distro; it shows the last
known status instead. Explicit actions (Update now, link, create, search) may start it.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime

import agentscan
import winos
import wsl

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
DETACHED = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
TS_RE = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:?\d\d) (.*)$")
IMPORT_INTERVAL = 1200   # run-watcher.sh's default
SESSION_END_DELAY = 660  # the importer skips sessions idle for under 10 minutes
MAIN_PATTERN = r"bin/pytho[n][0-9.]* (.*/)?watche[r]\.py$"
DEFAULT_VAULTS = []      # this PC's vaults come from the old wsl_vault config or the accounts' MCP servers
OLD_EXT_CONFIG = os.path.join(winos.LOCALAPPDATA, "AgentDashboard", "extensions", "wsl_vault", "config.json")
_cache = {}
_known = {}      # (vault key, what) -> (t, value): last known, kept while the distro is stopped
_lock = threading.Lock()
_jobs = {}       # vault key -> Popen of a running "Update now"
_pending = {}    # vault key -> due time (update after a session ended)
_create = {}     # path -> create-vault job
_NAME = re.compile(r"[\w.\-]+")
_LINUX = re.compile(r"/[^\x00-\x1f\"'`$\\]*")


def _cached(key, ttl, fn):
    with _lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
    val = fn()
    with _lock:
        _cache[key] = (time.time(), val)
    return val


def _norm(p):
    """Comparable form of a Windows / UNC path (Linux paths and vault keys stay as they are)."""
    p = str(p or "").strip()
    if p.startswith("/") or not p:
        return p.rstrip("/") or p
    return os.path.normcase(os.path.normpath(p)).rstrip("\\")


def _ms(ts):
    """2026-11-26T08:17:11+0800 (date -Is / %z) -> epoch ms (adds the offset colon older fromisoformat needs)."""
    m = re.match(r"(.*[+-]\d\d)(\d\d)$", ts)
    return int(datetime.fromisoformat(f"{m.group(1)}:{m.group(2)}" if m else ts).timestamp() * 1000)


def _kv(line):
    return {k: int(v) for k, v in re.findall(r"(\w+)=(\d+)", line)}


def _slug(name):
    return re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-") or "vault"


def _bracket(s):
    """'watcher.py' -> 'watche[r].py' so a pattern never matches the shell command line that contains it."""
    return s[:-1] + "[" + s[-1] + "]" if s else s


def _abs(base, p):
    p = str(p or "")
    return p if p.startswith("/") else f"{base.rstrip('/')}/{p}"


# ------------------------------------------------------------------ settings
def clean_vaults(value):
    """Validate Settings > ragVaults (for agentscan.save_settings). Linux paths are kept as they are."""
    out, seen = [], set()
    for c in value or []:
        if not isinstance(c, dict):
            continue
        distro, user = str(c.get("distro") or ""), str(c.get("user") or "")
        vault, scripts = str(c.get("vault") or "").rstrip("/"), str(c.get("scripts") or "").rstrip("/")
        if not (_NAME.fullmatch(distro) and _NAME.fullmatch(user) and vault and scripts
                and _LINUX.fullmatch(vault) and _LINUX.fullmatch(scripts)):
            raise ValueError(f"invalid Local RAG vault entry: {c.get('name') or vault or '?'}")
        if (distro, vault) in seen:
            continue
        seen.add((distro, vault))
        home = str(c.get("home") or f"/home/{user}").rstrip("/") or "/"
        e = {"name": (str(c.get("name") or "") or vault.rsplit("/", 1)[-1]).strip()[:40],
             "distro": distro, "user": user, "home": home, "vault": vault, "scripts": scripts}
        for k in ("python", "server", "log", "indexer", "watcherPattern"):
            if c.get(k):
                v = str(c[k]).strip()
                if re.search(r"[\x00-\x1f]", v):
                    raise ValueError(f"invalid {k} in Local RAG vault {e['name']}")
                e[k] = v
        if c.get("mcpName"):
            if not re.fullmatch(r"[A-Za-z0-9_.\-]{1,60}", str(c["mcpName"])):
                raise ValueError("invalid MCP server name")
            e["mcpName"] = str(c["mcpName"])
        if c.get("taskName"):
            if not re.fullmatch(r"[\w .\-]{1,80}", str(c["taskName"])):
                raise ValueError("invalid task name")
            e["taskName"] = str(c["taskName"])
        if c.get("importers"):
            e["importers"] = [str(x) for x in c["importers"] if re.fullmatch(r"[\w.\-]+\.py( [\w.\- ]+)?", str(x))]
        if isinstance(c.get("env"), dict):
            e["env"] = {k: str(v) for k, v in c["env"].items() if re.fullmatch(r"[A-Z_][A-Z0-9_]*", str(k))}
        if c.get("importDirs"):
            e["importDirs"] = [str(x)[:300] for x in c["importDirs"]][:20]
        for k in ("importIntervalSeconds", "sessionEndDelaySeconds"):
            if c.get(k):
                e[k] = max(60, min(86400, int(c[k])))
        out.append(e)
    return out


def _configured(settings):
    vs = [x for x in (settings.get("ragVaults") or []) if isinstance(x, dict) and x.get("distro")]
    if vs:
        return vs
    old = agentscan._read_json(OLD_EXT_CONFIG, None)  # the 1.3.0 app's wsl_vault extension
    if isinstance(old, dict) and old.get("vaults"):
        try:
            return clean_vaults(old["vaults"])
        except ValueError:
            pass
    return _cached("discover", 60, lambda: _discover(settings))


def _discover(settings):
    """Pipeline vaults the accounts already use: MCP servers running <Scripts>/server.py (the main vault) or
    <Scripts>/vaults/<name>/mcp_server.py. Reads only WSL profiles' config while their distro runs."""
    found, up = {}, wsl.running()
    for p in agentscan.claude_profiles(settings):
        w = p.get("wsl")
        if not w or w.get("distro") not in up:
            continue
        for name, srv in ((p.get("cfg") or {}).get("mcpServers") or {}).items():
            cmd = str(srv.get("command") or "")
            for a in srv.get("args") or []:
                a = str(a)
                m = re.match(r"^(/.+)/(server\.py|vaults/([a-z0-9][a-z0-9-]*)/mcp_server\.py)$", a)
                if not m or not cmd.endswith("/python"):
                    continue
                scripts, extra = m.group(1), m.group(3)
                entry = {"distro": w["distro"], "user": w["user"], "home": w["home"], "scripts": scripts,
                         "python": cmd, "server": a, "mcpName": name}
                if extra:
                    vj = agentscan._read_json(wsl.unc(w["distro"], f"{scripts}/vaults/{extra}/vault.json"), {}) or {}
                    if not vj.get("vault"):
                        continue
                    entry.update(name=vj.get("name") or extra, vault=vj["vault"], log=f"vaults/{extra}/logs/watcher.log",
                                 env={"RAG_VAULT_CONFIG": f"{scripts}/vaults/{extra}/vault.json"},
                                 importers=["import_sessions.py"], taskName=f"VaultWatcher-{extra}",
                                 watcherPattern=MAIN_PATTERN[:-1] + " " + _bracket(extra) + "$")
                else:
                    vault = _main_vault_path(w["distro"], scripts)
                    if not vault:
                        continue
                    entry.update(name=vault.rsplit("/", 1)[-1], vault=vault, log="logs/watcher.log",
                                 importers=["import_sessions.py", "import_chats.py"], taskName="VaultWatcher")
                found.setdefault((w["distro"], entry["vault"]), entry)
    try:
        return clean_vaults(list(found.values()))
    except ValueError:
        return []


def _main_vault_path(distro, scripts):
    """VAULT in the pipeline's config.py (the default for the main vault)."""
    try:
        with open(wsl.unc(distro, scripts + "/config.py"), encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return None
    m = re.search(r"""(?m)^VAULT\s*=.*?["'](/[^"']+)["']""", text)
    if m:
        return m.group(1)
    return scripts.rsplit("/", 1)[0] + "/Local-RAG-Win"


# ------------------------------------------------------------------ discovery
def scripts_dir(settings=None):
    settings = settings or agentscan.load_settings()
    vs = vault_defs(settings)
    if vs:
        return vs[0]["scripts"]
    return settings.get("ragScripts") or "~/ClaudeVault/Scripts"


def vault_defs(settings=None):
    settings = settings or agentscan.load_settings()
    out = []
    for c in _configured(settings):
        S = c["scripts"]
        extra = None
        cfgp = (c.get("env") or {}).get("RAG_VAULT_CONFIG") or ""
        m = re.search(r"/vaults/([a-z0-9][a-z0-9-]*)/vault\.json$", cfgp)
        if m:
            extra = m.group(1)
        v = {
            "name": c.get("name") or c["vault"].rsplit("/", 1)[-1],
            "distro": c["distro"], "user": c["user"], "home": c.get("home") or f"/home/{c['user']}",
            "vault": c["vault"], "scripts": S,
            "mcpName": c.get("mcpName") or ("local-rag-" + extra if extra else "local-rag-win"),
            "python": _abs(S, c.get("python") or ".venv/bin/python"),
            "server": _abs(S, c.get("server") or (f"vaults/{extra}/mcp_server.py" if extra else "server.py")),
            "logLinux": _abs(S, c.get("log") or (f"vaults/{extra}/logs/watcher.log" if extra else "logs/watcher.log")),
            "importers": c.get("importers") or (["import_sessions.py"] if extra else ["import_sessions.py", "import_chats.py"]),
            "indexer": c.get("indexer") or "index.py --workers 2",
            "interval": int(c.get("importIntervalSeconds") or IMPORT_INTERVAL),
            "sessionEndDelay": int(c.get("sessionEndDelaySeconds") or SESSION_END_DELAY),
            "env": dict(c.get("env") or {}),
            "watcherPattern": c.get("watcherPattern") or (MAIN_PATTERN[:-1] + " " + _bracket(extra) + "$" if extra else MAIN_PATTERN),
            "taskName": c.get("taskName") or (f"VaultWatcher-{extra}" if extra else "VaultWatcher"),
            "importDirs": c.get("importDirs"),
            "extra": extra,
            "sessionsFile": cfgp or None,
        }
        v["path"] = wsl.to_windows(v["distro"], v["vault"])   # how Windows sees the vault (Explorer, UI id)
        v["key"] = _norm(v["path"])
        v["log"] = wsl.to_windows(v["distro"], v["logLinux"])
        v["program"] = ["/bin/bash", f"{S}/run-vault-watcher.sh", extra] if extra else ["/bin/bash", f"{S}/run-watcher.sh"]
        out.append(v)
    return out


def _uses(profile, v):
    """MCP server names in a profile's config that run vault v's server script."""
    out = []
    for name, srv in ((profile.get("cfg") or {}).get("mcpServers") or {}).items():
        args = [a.strip() for a in (srv.get("args") or []) if isinstance(a, str)]
        if v["server"] in args or (srv.get("command") or "") == v["server"]:
            out.append(name)
    return out


def vaults(settings=None):
    settings = settings or agentscan.load_settings()
    profiles = agentscan.claude_profiles(settings)
    out = []
    for v in vault_defs(settings):
        users = [{"dir": p["configDir"], "name": p["account"]["profileName"], "identity": p["account"]["identity"]}
                 for p in profiles if _uses(p, v)]
        out.append({**v, "profiles": users})
    return out


def _find(path):
    want = _norm(path)
    for v in vaults():
        if want in (v["key"], _norm(v["vault"])) or v["path"] == path:
            return v
    raise ValueError("unknown vault")


# ------------------------------------------------------------------ WSL access (status never starts WSL)
def _up(v):
    return v["distro"] in wsl.running()


def _known_value(v, what, ttl, fn):
    """fn() while the distro runs (cached ttl s); the last known value while it's stopped."""
    k = (v["key"], what)
    with _lock:
        hit = _known.get(k)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
    if not _up(v):
        return hit[1] if hit else None
    val = fn()
    with _lock:
        _known[k] = (time.time(), val)
    return val


def _bash(v, script, timeout=60):
    r = subprocess.run(["wsl.exe", "-d", v["distro"], "-u", v["user"], "--exec", "bash", "-c", script],
                       capture_output=True, stdin=subprocess.DEVNULL, timeout=timeout, creationflags=NO_WINDOW)
    return r.returncode, r.stdout.decode("utf-8", "replace")


def _probe(v):
    q = shlex.quote
    script = (f'V={q(v["vault"])}; [ -d "$V" ] && echo "@@EXISTS=1" || echo "@@EXISTS=0"; '
              'echo "@@NOTES=$(find "$V" \\( -name .obsidian -o -name .git -o -name .trash -o -name .rag '
              '-o -name chroma_db \\) -prune -o -type f -name "*.md" -print 2>/dev/null | wc -l)"; '
              f"[ -x {q(v['python'])} ] && echo @@PY=1 || echo @@PY=0; "
              f"[ -f {q(v['server'])} ] && echo @@SERVER=1 || echo @@SERVER=0; "
              f"pgrep -u \"$(id -u)\" -f {q(v['watcherPattern'])} >/dev/null && echo @@WATCHER=1 || echo @@WATCHER=0")
    try:
        _, out = _bash(v, script, timeout=60)
    except Exception:
        return None
    tags = dict(l[2:].split("=", 1) for l in out.splitlines() if l.startswith("@@") and "=" in l)
    if "EXISTS" not in tags:
        return None
    return {"exists": tags.get("EXISTS") == "1", "notes": int(tags.get("NOTES") or 0),
            "python": tags.get("PY") == "1", "server": tags.get("SERVER") == "1", "watcher": tags.get("WATCHER") == "1"}


# ------------------------------------------------------------------ status
def _read_log(v):
    try:
        size = os.path.getsize(v["log"])
        with open(v["log"], "rb") as f:
            f.seek(max(0, size - 60000))
            return f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None


def parse_log(v):
    lines = _read_log(v)
    if not lines:
        return None
    last = lambda pred: max((i for i, l in enumerate(lines) if pred(l)), default=-1)  # noqa: E731
    imp = last(lambda l: " import_sessions: " in l)
    dstart = last(lambda l: "dashboard update start" in l)
    ddone = last(lambda l: "dashboard update done" in l)
    catch = last(lambda l: "catch-up import start" in l)
    wstart = last(lambda l: " watcher start" in l)
    running = (dstart > ddone) or (catch > wstart)
    if imp < 0:
        return {"start": None, "seconds": None, "running": running, "summary": [], "errors": []}
    start = None
    for i in range(imp, -1, -1):
        m = TS_RE.match(lines[i])
        if m:
            try:
                start = _ms(m.group(1))
            except ValueError:
                start = None
            break
    m = re.search(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:?\d\d) import_sessions:", lines[imp])
    if m:
        start = _ms(m.group(1))
    prev_chats = max((i for i, l in enumerate(lines[:imp]) if " import_chats: " in l), default=-1)
    chats = next((i for i in range(imp + 1, len(lines)) if " import_chats: " in lines[i]), None)
    s, c = _kv(lines[imp]), (_kv(lines[chats]) if chats is not None else {})
    block = lines[prev_chats + 1:]
    reindexed = sum(1 for l in lines[imp:] if l.strip().startswith("~ reindexed"))
    summary = [
        f"Claude Code sessions: {s.get('scanned', 0)} scanned, {s.get('written', 0)} imported"
        + (f", {s['active']} still active (imported once idle)" if s.get("active") else "")
        + (f", {s['redactions']} secrets masked" if s.get("redactions") else ""),
        f"Claude chat exports: {c.get('new', 0)} new, {c.get('updated', 0)} updated",
        f"Notes re-indexed since: {reindexed}",
    ]
    if not any("import_chats" in i for i in v["importers"]):
        del summary[1]
    errors = [l.strip() for l in block if re.search(r"Traceback|Error|\[error\]", l)
              and "Failed to send telemetry" not in l][-3:]
    seconds = None
    if ddone > dstart >= 0 and ddone > imp:
        mm = re.search(r"done in (\d+)s", lines[ddone])
        seconds = int(mm.group(1)) if mm else None
    return {"start": start, "seconds": seconds, "running": running, "summary": summary, "errors": errors}


def _import_dirs(v):
    """Where the vault's importer takes Claude Code sessions from (for display)."""
    if v.get("importDirs"):
        return list(v["importDirs"])
    if v.get("sessionsFile"):
        cfg = _known_value(v, "vaultjson", 60,
                           lambda: agentscan._read_json(wsl.unc(v["distro"], v["sessionsFile"]), {}) or {}) or {}
        if cfg.get("sessionDirs"):
            return list(cfg["sessionDirs"])
    return [f"{v['home']}/.claude/projects (WSL)", r"C:\Users\<you>\.claude\projects (Windows, through /mnt/c)"]


def _task_state(name):
    """Task Scheduler state of a task ('Running', 'Ready', 'Disabled', ...) or None when it doesn't exist."""
    try:
        r = subprocess.run(["schtasks.exe", "/query", "/tn", name, "/fo", "csv", "/nh"], capture_output=True,
                           stdin=subprocess.DEVNULL, timeout=20, creationflags=NO_WINDOW)
    except Exception:
        return None
    if r.returncode != 0:
        return None
    line = r.stdout.decode("utf-8", "replace").strip().splitlines()
    parts = [p.strip('"') for p in line[-1].split('","')] if line else []
    return parts[-1] if parts else "Ready"


def build_status(v):
    up = _up(v)
    info = _known_value(v, "probe", 30, lambda: _probe(v)) or {}
    log = _known_value(v, "log", 5, lambda: parse_log(v))
    task = _cached("task:" + v["taskName"], 30, lambda: _task_state(v["taskName"]))
    job = _jobs.get(v["key"])
    updating = bool(job and job.poll() is None)
    if log and updating:
        log = {**log, "running": True}
    watcher = info.get("watcher") if info else None
    schedule = None
    if watcher and log and log.get("start"):
        nxt, now = log["start"] + v["interval"] * 1000, time.time() * 1000
        while nxt < now:
            nxt += v["interval"] * 1000
        schedule = {"name": v["taskName"], "state": "Running", "next": int(nxt), "last": log["start"]}
    return {
        "path": v["path"], "linuxPath": v["vault"], "name": v["name"], "mcpName": v["mcpName"],
        "profiles": v["profiles"], "key": v["key"],
        "exists": info.get("exists", True), "syncable": info.get("python", True), "lastSync": log, "schedule": schedule,
        "notes": info.get("notes", 0), "importDirs": _import_dirs(v),
        "separateImport": bool(v.get("extra")),
        "updating": updating, "queued": v["key"] in _pending, "watcherRunning": watcher,
        "launchAgent": {"label": v["taskName"], "loaded": task is not None, "installed": task is not None,
                        "state": task, "kind": "task"},
        "wsl": {"distro": v["distro"], "running": up}, "wslVault": True,
        "logPath": v["log"], "pipeline": True,
    }


def status():
    settings = agentscan.load_settings()
    vs = vaults(settings)
    pipeline = vs[0] if vs else None
    venv = None
    if pipeline:
        venv = (_known_value(pipeline, "probe", 30, lambda: _probe(pipeline)) or {}).get("python")
    return {"vaults": [build_status(v) for v in vs], "jobs": jobs(),
            "scripts": scripts_dir(settings), "pipelineInstalled": bool(vs),
            "venvReady": bool(venv) if venv is not None else bool(vs),
            "distro": pipeline["distro"] if pipeline else None,
            "updateOnSessionEnd": settings.get("ragUpdateOnSessionEnd", True),
            "platform": "windows",
            "profiles": [{"dir": p["configDir"], "name": p["account"]["profileName"], "identity": p["account"]["identity"],
                          "wsl": (p.get("wsl") or {}).get("distro")}
                         for p in agentscan.claude_profiles(settings)]}


# ------------------------------------------------------------------ actions
def _update_script(v):
    q = shlex.quote
    py = q(v["python"])
    steps = "\n".join(f"  nice -n 10 {py} {c}" for c in v["importers"])
    env = "".join(f" {k}={q(val)}" for k, val in v["env"].items())
    return (f"cd {q(v['scripts'])} || exit 1\n"
            f"export PYTHONUNBUFFERED=1 ANONYMIZED_TELEMETRY=False{env}\n"
            "ts() { date +%Y-%m-%dT%H:%M:%S%z; }\n"
            f"mkdir -p {q(v['logLinux'].rsplit('/', 1)[0])}\n"
            "{\n"
            '  echo "$(ts) dashboard update start"\n'
            f"{steps}\n"
            f"  if ! pgrep -u \"$(id -u)\" -f {q(v['watcherPattern'])} >/dev/null; then\n"
            '    echo "$(ts) watcher not running: indexing"\n'
            f"    nice -n 10 {py} {v['indexer']}\n"
            "  fi\n"
            '  echo "$(ts) dashboard update done in ${SECONDS}s"\n'
            f"}} >> {q(v['logLinux'])} 2>&1\n")


def update_now(path):
    v = _find(path)
    job = _jobs.get(v["key"])
    if job and job.poll() is None:
        raise ValueError("an update is already running for this vault")
    _jobs[v["key"]] = subprocess.Popen(
        ["wsl.exe", "-d", v["distro"], "-u", v["user"], "--exec", "bash", "-c", _update_script(v)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
        creationflags=DETACHED | NO_WINDOW)
    with _lock:
        _known.pop((v["key"], "log"), None)
    return {"ok": True, "message": f"Updating '{v['name']}' in WSL: importing new sessions"
                                   + ("" if v["importers"] else " (no importers configured)")
                                   + ". The vault watcher re-indexes changed notes (or the update does, if it isn't running)."}


def _custom_config_dir(w):
    """Absolute Linux config folder of a WSL profile with its own folder (wsl.configDir), else None."""
    if not isinstance(w, dict) or not w.get("configDir"):
        return None
    home = str(w.get("home") or "").rstrip("/")
    cd = str(w["configDir"]).strip()
    if cd.startswith("~"):
        cd = home + cd[1:]
    cd = cd.rstrip("/")
    if not re.fullmatch(r"/[\w./\-]+", cd) or "/../" in cd + "/" or cd == home + "/.claude":
        return None
    return cd


def _is_default_dir(config_dir):
    return _norm(config_dir) == _norm(os.path.join(winos.HOME, ".claude"))


def _mcp_argv(prof, args):
    """argv (and env) for `claude mcp <args>` in a profile: Windows claude, or claude inside WSL."""
    w = prof.get("wsl")
    if w:
        if not w.get("claude"):
            raise ValueError(f"Claude Code isn't installed in WSL '{w['distro']}'")
        tail = wsl.login_shell(w["claude"], ["mcp", *args])
        cd = _custom_config_dir(w)
        if cd:
            tail = ["env", f"CLAUDE_CONFIG_DIR={cd}", "sh", "-c", 'mkdir -p "$CLAUDE_CONFIG_DIR" && exec "$@"', "sh", *tail]
        return ["wsl.exe", "-d", w["distro"], "-u", w["user"], "--cd", "~", "--exec", *tail], None
    exe = agentscan.claude_exe()
    if not exe:
        raise ValueError("Claude Code not found")
    env = agentscan.clean_child_env()
    if not _is_default_dir(prof["configDir"]):
        env["CLAUDE_CONFIG_DIR"] = prof["configDir"]
    return [exe, "mcp", *args], env


def _claude_mcp(prof, args):
    argv, env = _mcp_argv(prof, args)
    r = subprocess.run(argv, capture_output=True, stdin=subprocess.DEVNULL, timeout=120,
                       env=env or agentscan.clean_child_env(), cwd=winos.HOME, creationflags=NO_WINDOW)
    return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace").strip()


def server_command(prof, v):
    """The MCP server command for profile prof to run vault v's server (it always runs inside v's distro)."""
    w = prof.get("wsl")
    if w and w["distro"] == v["distro"]:
        return [v["python"], v["server"]]
    if w:  # Claude in another distro reaches this one through Windows' wsl.exe
        return ["/mnt/c/Windows/System32/wsl.exe", "-d", v["distro"], "-u", v["user"], "--exec", v["python"], v["server"]]
    return ["wsl.exe", "-d", v["distro"], "-u", v["user"], "--exec", v["python"], v["server"]]


def link_profile(profile_dir, path):
    """Point a Claude profile at a vault (path) or at none (path falsy). Returns a message."""
    settings = agentscan.load_settings()
    prof = next((p for p in agentscan.claude_profiles(settings) if _norm(p["configDir"]) == _norm(profile_dir)), None)
    if not prof:
        raise ValueError("unknown Claude profile")
    for v in vaults(settings):  # one Local RAG per account
        for name in _uses(prof, v):
            _claude_mcp(prof, ["remove", "--scope", "user", name])
    if not path:
        return {"ok": True, "message": f"{prof['account']['profileName']}: Local RAG turned off."}
    v = _find(path)
    code, out = _claude_mcp(prof, ["add", "--scope", "user", v["mcpName"], "--", *server_command(prof, v)])
    if code != 0:
        raise ValueError("claude mcp add failed: " + out[-300:])
    shared = len({_norm(p["dir"]) for p in v["profiles"]} | {_norm(prof["configDir"])}) > 1
    return {"ok": True, "message": f"{prof['account']['profileName']} now uses '{v['name']}'"
                                   + (" (shared with other accounts)" if shared else "")
                                   + ". Restart its Claude sessions to pick up the search tool."}


# ------------------------------------------------------------------ Task Scheduler watchers
def task_xml(v):
    """A logon task like the existing VaultWatcher ones: conhost --headless wsl.exe ... run-watcher.sh."""
    from xml.sax.saxutils import escape
    args = "--headless wsl.exe -d {} -u {} --exec {}".format(v["distro"], v["user"], " ".join(v["program"]))
    user = os.environ.get("USERDOMAIN", "") + "\\" + os.environ.get("USERNAME", "")
    conhost = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "conhost.exe")
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>gRill: Local RAG vault watcher for {escape(v['name'])}</Description></RegistrationInfo>
  <Triggers><LogonTrigger><Enabled>true</Enabled><UserId>{escape(user)}</UserId></LogonTrigger></Triggers>
  <Principals><Principal id="Author"><UserId>{escape(user)}</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <RestartOnFailure><Interval>PT1M</Interval><Count>3</Count></RestartOnFailure>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author"><Exec><Command>{escape(conhost)}</Command><Arguments>{escape(args)}</Arguments></Exec></Actions>
</Task>
"""


def install_agent(v, start=True):
    """Create the vault's logon task if missing and start it now. Explicit user action (may start WSL)."""
    state = _task_state(v["taskName"])
    if state is None:
        fd, tmp = tempfile.mkstemp(suffix=".xml")
        try:
            with os.fdopen(fd, "w", encoding="utf-16") as f:
                f.write(task_xml(v))
            r = subprocess.run(["schtasks.exe", "/create", "/tn", v["taskName"], "/xml", tmp, "/f"], capture_output=True,
                               stdin=subprocess.DEVNULL, timeout=30, creationflags=NO_WINDOW)
        finally:
            os.remove(tmp)
        if r.returncode != 0:
            raise ValueError("couldn't create the scheduled task: " + (r.stdout + r.stderr).decode("utf-8", "replace")[-300:])
    ok = True
    if start and state != "Running":
        r = subprocess.run(["schtasks.exe", "/run", "/tn", v["taskName"]], capture_output=True,
                           stdin=subprocess.DEVNULL, timeout=30, creationflags=NO_WINDOW)
        ok = r.returncode == 0
    with _lock:
        _cache.pop("task:" + v["taskName"], None)
        _known.pop((v["key"], "probe"), None)
    return ok


def install_agents(start=True):
    return [(v["name"], v["taskName"], install_agent(v, start)) for v in vault_defs()]


def agent_action(path):
    """POST /api/rag/agent: set up / start the vault's watcher task."""
    v = _find(path)
    ok = install_agent(v)
    return {"ok": ok, "message": (f"Watcher started (scheduled task {v['taskName']}: it also starts at logon)." if ok
                                  else f"Scheduled task {v['taskName']} is set up; it starts at the next logon.")}


# ------------------------------------------------------------------ create a new vault (pipeline layout)
CREATE_STEPS = ["Create folders", "Add vault settings", "Start its watcher", "Link account", "First update"]


def _to_linux(path, distro):
    p = (path or "").strip()
    if not p:
        return ""
    d, lp = wsl.from_unc(p)
    if d:
        if d.lower() != distro.lower():
            raise ValueError(f"the vault must be inside WSL '{distro}' (where the pipeline is)")
        return lp.rstrip("/")
    if re.match(r"^[A-Za-z]:\\", p):
        return wsl.to_wsl_path(p)
    if p.startswith("/"):
        return p.rstrip("/")
    raise ValueError("give a Linux folder (/home/...) or a \\\\wsl.localhost\\... folder")


def create_vault(name, path, profile_dir=None):
    name = (name or "").strip()[:40]
    if not name:
        raise ValueError("give the vault a name")
    defs = vault_defs()
    if not defs:
        raise ValueError("set up the Local RAG pipeline in WSL first (install-wsl.sh); no vault was found")
    base = defs[0]
    S, distro = base["scripts"], base["distro"]
    slug = _slug(name)
    if slug == "main":
        slug = "main-vault"
    if any(v.get("extra") == slug for v in defs):
        raise ValueError(f"a vault named '{slug}' already exists")
    parent = S.rsplit("/", 1)[0]
    lp = _to_linux(path, distro) or f"{parent}/{re.sub(r'[^A-Za-z0-9]+', '-', name).strip('-')}"
    if not re.fullmatch(r"/[\w./\- ]+", lp) or "/../" in lp + "/":
        raise ValueError("that folder name isn't supported")
    for v in defs:
        if lp == v["vault"] or lp.startswith(v["vault"] + "/"):
            raise ValueError(f"that folder is inside the vault '{v['name']}'")
    key = wsl.unc(distro, lp)
    if key in _create and not _create[key]["done"]:
        raise ValueError("this vault is already being created")
    job = {"name": name, "path": key, "step": 0, "steps": CREATE_STEPS, "error": None, "done": False,
           "started": int(time.time() * 1000), "profileDir": profile_dir}
    _create[key] = job
    threading.Thread(target=_create_job, args=(job, slug, base, lp), daemon=True).start()
    return {"ok": True, "message": f"Creating '{name}' in WSL. Progress shows under Local RAG."}


def _create_job(job, slug, base, lp):
    try:
        name, S, distro = job["name"], base["scripts"], base["distro"]
        root = wsl.unc(distro, lp)
        if os.path.isdir(root) and [f for f in os.listdir(root) if not f.startswith(".")]:
            raise ValueError("that folder isn't empty - choose a new or empty folder")
        for d in ("Inbox", "Projects", "Areas", "Resources", "Archive", "Imports"):
            os.makedirs(os.path.join(root, d), exist_ok=True)
        readme = os.path.join(root, "README.md")
        if not os.path.isfile(readme):
            with open(readme, "w", encoding="utf-8", newline="\n") as f:
                f.write(f"# {name}\n\nLocal RAG vault (gRill). Notes here are indexed locally and searchable "
                        f"from Claude Code (MCP server `local-rag-{slug}`). Settings: {S}/vaults/{slug}/vault.json\n")
        job["step"] = 1
        d = wsl.unc(distro, f"{S}/vaults/{slug}")
        os.makedirs(os.path.join(d, "logs"), exist_ok=True)
        with open(os.path.join(d, "vault.json"), "w", encoding="utf-8", newline="\n") as f:
            json.dump({"name": name, "vault": lp, "chroma": "chroma_db", "state": "state", "collection": "vault",
                       "mcpName": f"local-rag-{slug}", "sessionDirs": []}, f, indent=2)
        tmpl = wsl.unc(distro, f"{S}/vaults/work-rag/mcp_server.py")
        with open(os.path.join(d, "mcp_server.py"), "w", encoding="utf-8", newline="\n") as f:
            if os.path.isfile(tmpl):
                with open(tmpl, encoding="utf-8") as s:
                    f.write(s.read().replace("local-rag-work", f"local-rag-{slug}").replace("Work-RAG", name))
            else:
                f.write(MCP_STUB.format(slug=slug))
        # remember it in Settings (the vault list is explicit on Windows)
        settings = agentscan.load_settings()
        cur = [x for x in (settings.get("ragVaults") or []) if isinstance(x, dict) and x.get("distro")]
        if not cur:
            cur = [dict(x) for x in _configured(settings)]
        cur.append({"name": name, "distro": distro, "user": base["user"], "home": base["home"], "vault": lp,
                    "scripts": S, "mcpName": f"local-rag-{slug}", "env": {"RAG_VAULT_CONFIG": f"{S}/vaults/{slug}/vault.json"},
                    "taskName": f"VaultWatcher-{slug}"})
        agentscan.save_settings({"ragVaults": cur})
        job["step"] = 2
        v = next(x for x in vault_defs() if x.get("extra") == slug)
        install_agent(v, start=True)
        job["step"] = 3
        if job.get("profileDir"):
            link_profile(job["profileDir"], v["path"])
        job["step"] = 4
        update_now(v["path"])
        job["step"] = len(CREATE_STEPS)
    except Exception as e:
        job["error"] = str(e)
    finally:
        job["done"] = True


MCP_STUB = '''#!/usr/bin/env python3
"""local-rag-{slug} MCP server: ../../server.py with this folder's vault.json."""
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.environ["RAG_VAULT_CONFIG"] = str(HERE / "vault.json")
sys.path.insert(0, str(HERE.parents[1]))
import server  # noqa: E402

server.mcp.run()
'''


def jobs():
    return [dict(j) for j in _create.values() if not j["done"] or time.time() * 1000 - j["started"] < 15 * 60_000]


# ------------------------------------------------------------------ update when a session ends
_sched_started = False


def session_ended(profile_dir):
    """Called by the scanner when a Claude Code session of profile_dir stops/closes."""
    if not agentscan.load_settings().get("ragUpdateOnSessionEnd", True):
        return
    for v in vaults():
        if any(_norm(p["dir"]) == _norm(profile_dir) for p in v["profiles"]):
            _pending[v["key"]] = time.time() + v["sessionEndDelay"]
    _ensure_scheduler()


def _ensure_scheduler():
    global _sched_started
    if _sched_started:
        return
    _sched_started = True

    def loop():
        while True:
            time.sleep(5)
            for key, due in list(_pending.items()):
                if time.time() < due:
                    continue
                v = next((x for x in vault_defs() if x["key"] == key), None)
                if not v:
                    _pending.pop(key, None)
                    continue
                if not _up(v):  # background work never starts WSL: try again later
                    _pending[key] = time.time() + 300
                    continue
                p = _jobs.get(key)
                log = _known_value(v, "log", 5, lambda: parse_log(v)) or {}
                if (p and p.poll() is None) or log.get("running"):
                    _pending[key] = time.time() + 30  # an update is running; run again after it
                    continue
                _pending.pop(key, None)
                try:
                    update_now(v["path"])
                except Exception:
                    pass
    threading.Thread(target=loop, daemon=True).start()


if __name__ == "__main__":
    if "--install-agents" in sys.argv:
        for name, task, ok in install_agents(start="--no-start" not in sys.argv):
            print(f"  {name}: scheduled task {task} {'started' if ok else 'created (start failed)'}")
    elif "--status" in sys.argv:
        print(json.dumps(status(), indent=1, default=str))
