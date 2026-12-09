"""Git status for the repos a Claude session works in.

Repos come from: the folder the session started in ("started here"), files Claude (or its subagents) edited
with Edit / Write / NotebookEdit ("edited"), and folders its shell commands clearly work in: `cd <dir>`,
`git -C <dir>`, `pushd <dir>` ("via command", a best guess).

Only read-only git is run (`git status --porcelain=v2 --branch`, with GIT_OPTIONAL_LOCKS=0 so it never takes
the index lock), on a background thread with a timeout. Nothing is fetched: ahead / behind compare with the
remote as of your last fetch.
"""
from __future__ import annotations

import os
import queue
import re
import shlex
import subprocess
import threading
import time

HOME = os.path.expanduser("~")
FRESH = 12.0          # seconds a status reading stays fresh
MAX_REPOS = 8         # per session
_roots = {}           # dir -> (checked_at, repo root or None)
_status = {}          # repo root -> {"at": t, ...}
_pending = set()
_q = queue.Queue()
_lock = threading.Lock()
_worker = None

_CMD_DIR = re.compile(r"""(?:^|[;&|(]\s*|\s)(?:cd|pushd)\s+("[^"]+"|'[^']+'|[^\s;&|)]+)|\bgit\s+-C\s+("[^"]+"|'[^']+'|[^\s;&|)]+)""")


def command_dirs(command, cwd):
    """Folders a shell command clearly works in (absolute paths)."""
    out = []
    for m in _CMD_DIR.finditer(command or ""):
        raw = m.group(1) or m.group(2)
        try:
            raw = shlex.split(raw)[0]
        except (ValueError, IndexError):
            continue
        if not raw or raw.startswith("-") or "$" in raw or "`" in raw:
            continue
        p = os.path.expanduser(raw)
        if not os.path.isabs(p):
            if not cwd:
                continue
            p = os.path.join(cwd, p)
        out.append(os.path.normpath(p))
    return out


def repo_root(path):
    """Nearest folder at or above path holding .git (cached for a minute), else None."""
    if not path:
        return None
    d = path if os.path.isdir(path) else os.path.dirname(path)
    now = time.time()
    hit = _roots.get(d)
    if hit and now - hit[0] < 60:
        return hit[1]
    root, cur = None, d
    while cur and cur != os.path.dirname(cur):
        if cur == HOME:  # a dotfiles repo in ~ would claim every file; ignore it
            break
        if os.path.exists(os.path.join(cur, ".git")):
            root = cur
            break
        cur = os.path.dirname(cur)
    _roots[d] = (now, root)
    if len(_roots) > 4000:
        _roots.clear()
    return root


def _read(root):
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
    try:
        r = subprocess.run(["git", "-C", root, "status", "--porcelain=v2", "--branch"], capture_output=True,
                           text=True, timeout=4, env=env, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return {"error": "git status timed out"}
    except (OSError, ValueError) as e:
        return {"error": str(e)}
    if r.returncode:
        return {"error": (r.stderr.strip().splitlines() or ["git status failed"])[-1][:160]}
    info = {"branch": None, "ahead": None, "behind": None, "upstream": None, "changed": 0, "untracked": 0,
            "conflicts": 0}
    for ln in r.stdout.splitlines():
        if ln.startswith("# branch.head "):
            info["branch"] = ln[14:]
        elif ln.startswith("# branch.oid ") and info["branch"] == "(detached)":
            info["branch"] = "detached @" + ln[13:20]
        elif ln.startswith("# branch.upstream "):
            info["upstream"] = ln[18:]
        elif ln.startswith("# branch.ab "):
            m = re.match(r"# branch\.ab \+(\d+) -(\d+)", ln)
            if m:
                info["ahead"], info["behind"] = int(m.group(1)), int(m.group(2))
        elif ln[:2] in ("1 ", "2 "):
            info["changed"] += 1
        elif ln.startswith("u "):
            info["conflicts"] += 1
        elif ln.startswith("? "):
            info["untracked"] += 1
    if info["branch"] == "(detached)":
        info["branch"] = "detached"
    return info


def _work():
    while True:
        root = _q.get()
        try:
            info = _read(root)
        except Exception as e:  # keep the worker alive
            info = {"error": str(e)}
        with _lock:
            _status[root] = {**info, "at": time.time()}
            _pending.discard(root)


def status(root):
    """Last reading for a repo (None until the first one); refreshes in the background when stale."""
    global _worker
    with _lock:
        cur = _status.get(root)
        if (cur is None or time.time() - cur["at"] > FRESH) and root not in _pending:
            _pending.add(root)
            _q.put(root)
            if _worker is None:
                _worker = threading.Thread(target=_work, daemon=True, name="gitinfo")
                _worker.start()
    return cur


def session_repos(cwd, transcripts):
    """Repos for one session. transcripts: parsed transcript states (main + subagents)."""
    found = {}  # root -> {"sources": set, "weight": n}

    def add(path, source, weight=1):
        root = repo_root(path)
        if not root:
            return
        f = found.setdefault(root, {"sources": set(), "weight": 0})
        f["sources"].add(source)
        f["weight"] += weight

    if cwd:
        add(cwd, "started here", 10 ** 6)
    for st in transcripts:
        for fp, n in (st.get("files") or {}).items():
            add(fp, "edited", n * 10)
        for d, n in (st.get("cmdDirs") or {}).items():
            add(d, "via command", n)
    out = []
    for root, f in sorted(found.items(), key=lambda kv: -kv[1]["weight"])[:MAX_REPOS]:
        s = status(root) or {}
        out.append({
            "root": root, "name": os.path.basename(root) or root,
            "sources": [x for x in ("started here", "edited", "via command") if x in f["sources"]],
            "branch": s.get("branch"), "changed": s.get("changed"), "untracked": s.get("untracked"),
            "conflicts": s.get("conflicts"), "ahead": s.get("ahead"), "behind": s.get("behind"),
            "upstream": s.get("upstream"), "error": s.get("error"), "checkedAt": int(s["at"] * 1000) if s else None,
        })
    names = [r["name"] for r in out]
    for r in out:
        if names.count(r["name"]) > 1:  # same folder name in different places: show its parent too
            r["name"] = os.path.join(os.path.basename(os.path.dirname(r["root"])), r["name"])
    return out
