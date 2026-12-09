"""Local RAG vaults on macOS (was the built-in rag.py + the wsl_vault extension).

The pipeline (importers, indexer, watcher, MCP server: Mac/rag in the package) is installed in one Scripts
folder (Settings: ragScripts, default ~/ClaudeVault/Scripts) with its own .venv and embedding model. Vaults
are found from it, nothing else to configure:
  - the main vault:  <ClaudeVault>/Local-RAG-Win, MCP local-rag-win (server.py), log logs/watcher.log
  - extra vaults:    Scripts/vaults/<name>/vault.json (e.g. work-rag -> Work-RAG, MCP local-rag-work)

For each: note count, whether its watcher runs (launchd agent), last import / re-index (from its watcher log),
Update now (runs the importers, and the indexer when the watcher isn't running), and which Claude accounts
search it (their MCP config). Linking an account registers the vault's MCP server for it
(`claude mcp add --scope user`, with CLAUDE_CONFIG_DIR) and routes the account's sessions to that vault's
import (vault.json / sessions.json "sessionDirs").

python rag.py --install-agents   creates / starts the launchd watcher agents for every vault (install.sh).
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime

import agentscan
import macos

TS_RE = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:?\d\d) (.*)$")
IMPORT_INTERVAL = 1200   # run-watcher.sh's default
SESSION_END_DELAY = 660  # the importer skips sessions idle for under 10 minutes
_cache = {}
_lock = threading.Lock()
_jobs = {}       # vault key -> Popen of a running "Update now"
_pending = {}    # vault key -> due time (update after a session ended)
_create = {}     # path -> create-vault job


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
    return agentscan._norm(p)


def _ms(ts):
    """2026-11-26T08:17:11+0800 -> epoch ms (adds the offset colon older fromisoformat needs)."""
    m = re.match(r"(.*[+-]\d\d)(\d\d)$", ts)
    return int(datetime.fromisoformat(f"{m.group(1)}:{m.group(2)}" if m else ts).timestamp() * 1000)


def _kv(line):
    return {k: int(v) for k, v in re.findall(r"(\w+)=(\d+)", line)}


def _slug(name):
    return re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-") or "vault"


def _bracket(s):
    """'watcher.py' -> 'watche[r].py' so a pattern never matches the shell command line that contains it."""
    return s[:-1] + "[" + s[-1] + "]" if s else s


# ------------------------------------------------------------------ discovery
def scripts_dir(settings=None):
    settings = settings or agentscan.load_settings()
    return _norm(settings.get("ragScripts") or agentscan.DEFAULT_SETTINGS["ragScripts"])


def vault_defs(settings=None):
    S = scripts_dir(settings)
    if not os.path.isfile(os.path.join(S, "server.py")):
        return []
    cv = os.path.dirname(S)
    py = os.path.join(S, ".venv", "bin", "python")
    main_sessions = agentscan._read_json(os.path.join(S, "sessions.json"), None)
    out = [{
        "key": "main", "name": "Local-RAG-Win", "path": os.path.join(cv, "Local-RAG-Win"), "scripts": S,
        "mcpName": "local-rag-win", "python": py, "server": os.path.join(S, "server.py"),
        "log": os.path.join(S, "logs", "watcher.log"), "env": {},
        "importers": ["import_sessions.py", "import_chats.py"],
        "watcherPattern": r"bin/pytho[n][0-9.]* (.*/)?watche[r]\.py$",
        "label": "com.agentdashboard.vault-watcher.local-rag-win",
        "program": ["/bin/bash", os.path.join(S, "run-watcher.sh")],
        "sessionsFile": os.path.join(S, "sessions.json"),
        "sessionDirs": (main_sessions or {}).get("sessionDirs") if main_sessions else None,
    }]
    vdir = os.path.join(S, "vaults")
    for n in sorted(os.listdir(vdir)) if os.path.isdir(vdir) else []:
        cfg_path = os.path.join(vdir, n, "vault.json")
        cfg = agentscan._read_json(cfg_path, None)
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", n) or not isinstance(cfg, dict) or not cfg.get("vault"):
            continue
        out.append({
            "key": n, "name": cfg.get("name") or n, "path": _norm(cfg["vault"]), "scripts": S,
            "mcpName": cfg.get("mcpName") or f"local-rag-{n}", "python": py,
            "server": os.path.join(vdir, n, "mcp_server.py"), "log": os.path.join(vdir, n, "logs", "watcher.log"),
            "env": {"RAG_VAULT_CONFIG": cfg_path}, "importers": ["import_sessions.py"],
            "watcherPattern": r"bin/pytho[n][0-9.]* (.*/)?watche[r]\.py " + _bracket(n) + "$",
            "label": f"com.agentdashboard.vault-watcher.{n}",
            "program": ["/bin/bash", os.path.join(S, "run-vault-watcher.sh"), n],
            "sessionsFile": cfg_path, "sessionDirs": cfg.get("sessionDirs"),
        })
    return out


def _declared_mcp_name(rag_dir, folder):
    """The name the vault's mcp_server.py gives itself (MCPServer("...")), else one from the folder name."""
    try:
        with open(os.path.join(rag_dir, "mcp_server.py"), encoding="utf-8") as f:
            m = re.search(r'(?:MCPServer|FastMCP)\(\s*"([^"]+)"', f.read())
            if m:
                return m.group(1)
    except OSError:
        pass
    return "local-rag-" + _slug(folder)


def sync_vault_defs(settings=None):
    """Vaults with their own .rag folder (sync_once.py run every 30 min by a launchd agent): the layout
    Local-RAG-Win uses on Windows. Listed in Settings (ragVaults) or found from the accounts' MCP servers."""
    settings = settings or agentscan.load_settings()
    roots = {}
    for x in settings.get("ragVaults") or []:
        roots[_norm(x["path"])] = x.get("name")
    for p in agentscan.claude_profiles(settings):
        for srv in ((p.get("cfg") or {}).get("mcpServers") or {}).values():
            for a in srv.get("args") or []:
                if isinstance(a, str) and a.endswith("/.rag/mcp_server.py"):
                    roots.setdefault(_norm(os.path.dirname(os.path.dirname(a))), None)
    out = []
    for root, name in roots.items():
        rd = os.path.join(root, ".rag")
        if not os.path.isfile(os.path.join(rd, "sync_once.py")):
            continue
        name = name or os.path.basename(root)
        slug = _slug(os.path.basename(root))
        out.append({
            "key": "rag:" + slug, "name": name, "path": root, "scripts": rd, "kind": "sync",
            "mcpName": _declared_mcp_name(rd, os.path.basename(root)),
            "python": os.path.join(rd, ".venv", "bin", "python"), "server": os.path.join(rd, "mcp_server.py"),
            "log": os.path.join(rd, "sync.log"), "env": {}, "importers": [],
            "label": f"com.agentdashboard.{slug}-sync", "setup": os.path.join(rd, "setup_sync_task.sh"),
            "sessionsFile": None, "sessionDirs": None, "interval": 1800,
        })
    return out


def _uses(profile, v):
    """MCP server names in a profile's config that point at vault v's server script."""
    out = []
    for name, srv in ((profile.get("cfg") or {}).get("mcpServers") or {}).items():
        args = [a.strip() for a in (srv.get("args") or []) if isinstance(a, str)]
        if v["server"] in args or _norm(srv.get("command") or "") == v["server"]:
            out.append(name)
    return out


def vaults(settings=None):
    settings = settings or agentscan.load_settings()
    profiles = agentscan.claude_profiles(settings)
    out = []
    for v in vault_defs(settings) + sync_vault_defs(settings):
        users = [{"dir": p["configDir"], "name": p["account"]["profileName"], "identity": p["account"]["identity"]}
                 for p in profiles if _uses(p, v)]
        out.append({**v, "profiles": users})
    return out


def _find(path):
    for v in vaults():
        if _norm(v["path"]) == _norm(path) or v["key"] == path:
            return v
    raise ValueError("unknown vault")


# ------------------------------------------------------------------ status
def _note_count(root):
    n = 0
    for dirpath, dirnames, files in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in (".rag", ".obsidian", ".git", ".trash", "chroma_db")]
        n += sum(1 for f in files if f.endswith(".md"))
    return n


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
    for i in range(imp, -1, -1):  # the importer's own line has a timestamp without the colon
        m = TS_RE.match(lines[i])
        if m:
            try:
                start = _ms(m.group(1))
            except ValueError:
                start = None
            break
    m = re.search(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d{4}) import_sessions:", lines[imp])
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
    if v["sessionDirs"] is not None:
        return list(v["sessionDirs"])
    return [os.path.join(macos.HOME, ".claude", "projects")]


def parse_sync_log(v):
    """.rag/sync.log: '=== <date> sync start' ... '=== sync done in Ns'."""
    try:
        size = os.path.getsize(v["log"])
        with open(v["log"], "rb") as f:
            f.seek(max(0, size - 20000))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    runs, cur = [], None
    for ln in lines:
        m = re.match(r"=== (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) sync start", ln)
        if m:
            cur = {"start": int(datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").timestamp() * 1000),
                   "lines": [], "done": None}
            runs.append(cur)
            continue
        m = re.match(r"=== sync done in (\d+)s", ln)
        if m and cur:
            cur["done"] = int(m.group(1))
            continue
        if cur is not None and ln.strip() and not re.search(r"\d+%\|", ln):  # skip download progress bars
            cur["lines"].append(ln.strip())
    if not runs:
        return None
    last = runs[-1]
    errors = [l for l in last["lines"] if l.startswith("[error]")]
    summary = [l for l in last["lines"] if not l.startswith("[error]")]
    running = last["done"] is None and time.time() * 1000 - last["start"] < 50 * 60_000
    return {"start": last["start"], "seconds": last["done"], "running": running,
            "summary": summary[-4:], "errors": errors[-3:]}


def build_sync_status(v):
    exists = os.path.isdir(v["path"])
    loaded = _cached("agent:" + v["key"], 30, lambda: macos.agent_loaded(v["label"]))
    log = _cached("log:" + v["key"], 5, lambda: parse_sync_log(v))
    job = _jobs.get(v["key"])
    updating = bool(job and job.poll() is None)
    if log and updating:
        log = {**log, "running": True}
    schedule = None
    if loaded and log and log.get("start"):
        nxt, now = log["start"] + v["interval"] * 1000, time.time() * 1000
        while nxt < now:
            nxt += v["interval"] * 1000
        schedule = {"name": v["label"], "state": "Ready", "next": int(nxt), "last": log["start"]}
    return {
        "path": v["path"], "name": v["name"], "mcpName": v["mcpName"], "profiles": v["profiles"], "key": v["key"],
        "exists": exists, "syncable": os.path.isfile(v["python"]), "lastSync": log, "schedule": schedule,
        "notes": _cached("notes:" + v["key"], 120, lambda: _note_count(v["path"])) if exists else 0,
        "importDirs": [os.path.join(macos.HOME, ".claude", "projects"),
                       os.path.join(os.path.dirname(v["path"]), "SessionDrop") + " (other machines' zips)"],
        "separateImport": False, "updating": updating, "queued": v["key"] in _pending,
        "watcherRunning": None, "syncVault": True,
        "launchAgent": {"label": v["label"], "loaded": loaded, "installed": os.path.isfile(macos.agent_path(v["label"]))},
        "logPath": v["log"], "pipeline": False,
    }


def build_status(v):
    if v.get("kind") == "sync":
        return build_sync_status(v)
    exists = os.path.isdir(v["path"])
    watcher = _cached("watch:" + v["key"], 10, lambda: macos.pgrep(v["watcherPattern"]))
    loaded = _cached("agent:" + v["key"], 30, lambda: macos.agent_loaded(v["label"]))
    log = _cached("log:" + v["key"], 5, lambda: parse_log(v))
    job = _jobs.get(v["key"])
    updating = bool(job and job.poll() is None)
    if log and updating:
        log = {**log, "running": True}
    schedule = None
    if watcher and log and log.get("start"):
        nxt, now = log["start"] + IMPORT_INTERVAL * 1000, time.time() * 1000
        while nxt < now:
            nxt += IMPORT_INTERVAL * 1000
        schedule = {"name": v["label"], "state": "Running", "next": int(nxt), "last": log["start"]}
    return {
        "path": v["path"], "name": v["name"], "mcpName": v["mcpName"], "profiles": v["profiles"], "key": v["key"],
        "exists": exists, "syncable": os.path.isfile(v["python"]), "lastSync": log, "schedule": schedule,
        "notes": _cached("notes:" + v["key"], 120, lambda: _note_count(v["path"])) if exists else 0,
        "importDirs": _import_dirs(v), "separateImport": v["sessionDirs"] is not None,
        "updating": updating, "queued": v["key"] in _pending, "watcherRunning": watcher,
        "launchAgent": {"label": v["label"], "loaded": loaded, "installed": os.path.isfile(macos.agent_path(v["label"]))},
        "logPath": v["log"], "pipeline": True,
    }


def status():
    settings = agentscan.load_settings()
    S = scripts_dir(settings)
    return {"vaults": [build_status(v) for v in vaults(settings)], "jobs": jobs(),
            "scripts": S, "pipelineInstalled": os.path.isfile(os.path.join(S, "server.py")),
            "venvReady": os.path.isfile(os.path.join(S, ".venv", "bin", "python")),
            "updateOnSessionEnd": settings.get("ragUpdateOnSessionEnd", True),
            "profiles": [{"dir": p["configDir"], "name": p["account"]["profileName"], "identity": p["account"]["identity"]}
                         for p in agentscan.claude_profiles(settings)]}


# ------------------------------------------------------------------ actions
def update_now(path):
    v = _find(path)
    if v.get("kind") == "sync":
        return _sync_now(v)
    if not os.path.isfile(v["python"]):
        raise ValueError(f"the Local RAG pipeline has no Python environment yet ({v['python']}). Run install.sh --rag.")
    job = _jobs.get(v["key"])
    if job and job.poll() is None:
        raise ValueError("an update is already running for this vault")
    q = shlex.quote
    py = q(v["python"])
    steps = "\n".join(f"  nice -n 10 {py} {c}" for c in v["importers"])
    env = "".join(f" {k}={q(val)}" for k, val in v["env"].items())
    os.makedirs(os.path.dirname(v["log"]), exist_ok=True)
    script = (f"cd {q(v['scripts'])} || exit 1\n"
              f"export PYTHONUNBUFFERED=1 ANONYMIZED_TELEMETRY=False{env}\n"
              "ts() { date +%Y-%m-%dT%H:%M:%S%z; }\n"
              "{\n"
              '  echo "$(ts) dashboard update start"\n'
              f"{steps}\n"
              f"  if ! pgrep -u \"$(id -u)\" -f {q(v['watcherPattern'])} >/dev/null; then\n"
              '    echo "$(ts) watcher not running: indexing"\n'
              f"    nice -n 10 {py} index.py --workers 2\n"
              "  fi\n"
              '  echo "$(ts) dashboard update done in ${SECONDS}s"\n'
              f"}} >> {q(v['log'])} 2>&1\n")
    envp = agentscan.clean_child_env()
    _jobs[v["key"]] = subprocess.Popen(["/bin/bash", "-c", script], stdin=subprocess.DEVNULL,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
                                       start_new_session=True, env=envp)
    with _lock:
        _cache.pop("log:" + v["key"], None)
    return {"ok": True, "message": f"Updating '{v['name']}': importing new sessions"
                                   + ". The vault watcher re-indexes changed notes (or the update does, if it isn't running)."}


def _sync_now(v):
    """One sync_once.py pass (imports sessions, re-indexes changed notes, wiki update if due)."""
    if not os.path.isfile(v["python"]):
        raise ValueError(f"this vault has no .rag/.venv yet ({v['python']})")
    job = _jobs.get(v["key"])
    if (job and job.poll() is None) or (parse_sync_log(v) or {}).get("running"):
        raise ValueError("an update is already running for this vault")
    _jobs[v["key"]] = subprocess.Popen([v["python"], "sync_once.py"], cwd=v["scripts"], env=agentscan.clean_child_env(),
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       close_fds=True, start_new_session=True)
    with _lock:
        _cache.pop("log:" + v["key"], None)
    return {"ok": True, "message": f"Updating '{v['name']}': importing sessions and re-indexing changed notes "
                                   "(the wiki update starts too, if one is due)."}


def _claude_mcp(prof, args):
    exe = agentscan.claude_exe()
    if not exe:
        raise ValueError("Claude Code not found")
    env = agentscan.clean_child_env()
    if not agentscan.Scanner._is_default(prof["configDir"]):
        env["CLAUDE_CONFIG_DIR"] = prof["configDir"]
    r = subprocess.run([exe, "mcp", *args], capture_output=True, stdin=subprocess.DEVNULL, timeout=120, env=env,
                       cwd=macos.HOME)
    return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace").strip()


def link_profile(profile_dir, path):
    """Point a Claude profile at a vault (path) or at none (path falsy). Returns a message."""
    settings = agentscan.load_settings()
    prof = next((p for p in agentscan.claude_profiles(settings) if _norm(p["configDir"]) == _norm(profile_dir)), None)
    if not prof:
        raise ValueError("unknown Claude profile")
    all_v = vaults(settings)
    for v in all_v:  # one Local RAG per account
        for name in _uses(prof, v):
            _claude_mcp(prof, ["remove", "--scope", "user", name])
    if not path:
        _route_sessions(prof["configDir"], None)
        return {"ok": True, "message": f"{prof['account']['profileName']}: Local RAG turned off."}
    v = _find(path)
    if not os.path.isfile(v["python"]) or not os.path.isfile(v["server"]):
        raise ValueError("the Local RAG pipeline isn't set up (no .venv or MCP server). Run install.sh --rag.")
    code, out = _claude_mcp(prof, ["add", "--scope", "user", v["mcpName"], "--", v["python"], v["server"]])
    if code != 0:
        raise ValueError("claude mcp add failed: " + out[-300:])
    _route_sessions(prof["configDir"], v["key"])
    shared = len({_norm(p["dir"]) for p in v["profiles"]} | {_norm(prof["configDir"])}) > 1
    return {"ok": True, "message": f"{prof['account']['profileName']} now uses '{v['name']}'"
                                   + (" (shared with other accounts)" if shared else "")
                                   + ". Restart its Claude sessions to pick up the search tool."}


def _route_sessions(profile_dir, target_key):
    """Make the profile's sessions go to target_key's import only (None = no vault)."""
    projects = os.path.join(profile_dir, "projects")
    for v in vault_defs():  # .rag sync vaults import ~/.claude/projects (+ SessionDrop) on their own
        dirs = _import_dirs(v)
        new = [d for d in dirs if _norm(d) != _norm(projects)]
        if v["key"] == target_key:
            new.append(projects)
        if [_norm(d) for d in new] == [_norm(d) for d in dirs]:
            continue
        data = agentscan._read_json(v["sessionsFile"], {}) or {}
        if os.path.isfile(v["sessionsFile"]):
            shutil.copy(v["sessionsFile"], v["sessionsFile"] + ".bak-agentdash")
        data["sessionDirs"] = new
        tmp = v["sessionsFile"] + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, v["sessionsFile"])


# ------------------------------------------------------------------ launchd watchers
def install_agent(v, start=True):
    if v.get("kind") == "sync":
        r = subprocess.run(["/bin/bash", v["setup"]], capture_output=True, timeout=60)
        with _lock:
            _cache.pop("agent:" + v["key"], None)
        if r.returncode != 0:
            raise ValueError((r.stdout + r.stderr).decode("utf-8", "replace")[-300:])
        return True
    log = os.path.join(os.path.dirname(v["log"]), "launchd.log")
    macos.write_agent(v["label"], v["program"], log_path=log, keep_alive=True,
                      env={"PATH": macos.login_path(), "IMPORT_INTERVAL": str(IMPORT_INTERVAL)}, cwd=v["scripts"])
    ok = macos.load_agent(v["label"]) if start else True
    with _lock:
        _cache.pop("agent:" + v["key"], None)
    return ok


def install_agents(start=True):
    out = []
    for v in vault_defs():
        out.append((v["name"], v["label"], install_agent(v, start)))
    return out


# ------------------------------------------------------------------ create a new vault (pipeline layout)
CREATE_STEPS = ["Create folders", "Add vault settings", "Start its watcher", "Link account", "First update"]


def create_vault(name, path, profile_dir=None):
    name = (name or "").strip()[:40]
    if not name:
        raise ValueError("give the vault a name")
    S = scripts_dir()
    if not os.path.isfile(os.path.join(S, ".venv", "bin", "python")):
        raise ValueError(f"set up the Local RAG pipeline first (install.sh --rag); it goes in {S}")
    slug = _slug(name)
    if slug == "main":
        slug = "main-vault"
    path = _norm((path or "").strip() or os.path.join(os.path.dirname(S), re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-")))
    if any(v["key"] == slug for v in vault_defs()):
        raise ValueError(f"a vault named '{slug}' already exists")
    if os.path.isdir(path) and [f for f in os.listdir(path) if not f.startswith(".")]:
        raise ValueError("that folder isn't empty - choose a new or empty folder")
    for v in vault_defs():
        if _norm(path) == _norm(v["path"]) or _norm(path).startswith(_norm(v["path"]) + os.sep):
            raise ValueError(f"that folder is inside the vault '{v['name']}'")
    if path in _create and not _create[path]["done"]:
        raise ValueError("this vault is already being created")
    job = {"name": name, "path": path, "step": 0, "steps": CREATE_STEPS, "error": None, "done": False,
           "started": int(time.time() * 1000), "profileDir": profile_dir}
    _create[path] = job
    threading.Thread(target=_create_job, args=(job, slug), daemon=True).start()
    return {"ok": True, "message": f"Creating '{name}'. Progress shows under Local RAG."}


def _create_job(job, slug):
    try:
        path, name, S = job["path"], job["name"], scripts_dir()
        for d in ("Inbox", "Projects", "Areas", "Resources", "Archive", "Imports"):
            os.makedirs(os.path.join(path, d), exist_ok=True)
        readme = os.path.join(path, "README.md")
        if not os.path.isfile(readme):
            with open(readme, "w", encoding="utf-8") as f:
                f.write(f"# {name}\n\nLocal RAG vault (gRill). Notes here are indexed locally and searchable "
                        f"from Claude Code (MCP server `local-rag-{slug}`). Settings: {S}/vaults/{slug}/vault.json\n")
        job["step"] = 1
        d = os.path.join(S, "vaults", slug)
        os.makedirs(os.path.join(d, "logs"), exist_ok=True)
        with open(os.path.join(d, "vault.json"), "w", encoding="utf-8") as f:
            json.dump({"name": name, "vault": path, "chroma": "chroma_db", "state": "state", "collection": "vault",
                       "mcpName": f"local-rag-{slug}", "sessionDirs": []}, f, indent=2)
        tmpl = os.path.join(S, "vaults", "work-rag", "mcp_server.py")
        src = tmpl if os.path.isfile(tmpl) else None
        with open(os.path.join(d, "mcp_server.py"), "w", encoding="utf-8") as f:
            if src:
                with open(src, encoding="utf-8") as s:
                    f.write(s.read().replace("local-rag-work", f"local-rag-{slug}").replace("Work-RAG", name))
            else:
                f.write(MCP_STUB.format(slug=slug))
        job["step"] = 2
        v = next(x for x in vault_defs() if x["key"] == slug)
        install_agent(v, start=True)
        job["step"] = 3
        if job.get("profileDir"):
            link_profile(job["profileDir"], path)
        job["step"] = 4
        update_now(path)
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
            _pending[v["key"]] = time.time() + SESSION_END_DELAY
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
                v = next((x for x in vault_defs() + sync_vault_defs() if x["key"] == key), None)
                if not v:
                    _pending.pop(key, None)
                    continue
                p = _jobs.get(key)
                log = (parse_sync_log(v) if v.get("kind") == "sync" else parse_log(v)) or {}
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
        for name, label, ok in install_agents(start="--no-start" not in sys.argv):
            print(f"  {name}: launchd agent {label} {'started' if ok else 'written (start failed)'}")
    elif "--status" in sys.argv:
        print(json.dumps(status(), indent=1, default=str))
