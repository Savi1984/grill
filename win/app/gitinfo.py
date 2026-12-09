"""Git status for the repos a Claude session works in.

Repos come from: the folder the session started in ("started here"), files Claude (or its subagents) edited
with Edit / Write / NotebookEdit ("edited"), and folders its shell commands clearly work in: `cd <dir>`,
`git -C <dir>`, `pushd <dir>` ("via command", a best guess).

Only read-only git is run (`git status --porcelain=v2 --branch`, with GIT_OPTIONAL_LOCKS=0 so it never takes
the index lock), on one background thread with a timeout. Nothing is fetched: ahead / behind compare with the
remote as of your last fetch.

Windows: sessions in WSL work on Linux paths. Their repo roots and git status come from gRill's helper process
inside that distro (wsl_helper.py, see wsl.Helper), so nothing starts wsl.exe per repo, and never for a
stopped distro. Sessions on Windows use git.exe (when installed) directly.
"""
from __future__ import annotations

import ntpath
import os
import posixpath
import queue
import re
import shlex
import shutil
import subprocess
import threading
import time

import wsl

HOME = os.path.expanduser("~")
FRESH = 12.0          # seconds a status reading stays fresh
MAX_REPOS = 8         # per session
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_roots = {}           # (distro or "", dir) -> (checked_at, repo root or None)
_status = {}          # (distro or "", root) -> {"at": t, ...}
_pending = set()
_q = queue.Queue()
_lock = threading.Lock()
_worker = None

_CMD_DIR = re.compile(r"""(?:^|[;&|(]\s*|\s)(?:cd|pushd|Set-Location|sl)\s+("[^"]+"|'[^']+'|[^\s;&|)]+)|\bgit\s+-C\s+("[^"]+"|'[^']+'|[^\s;&|)]+)""")


def _is_linux(p):
    return isinstance(p, str) and (p.startswith("/") or p.startswith("~"))


def command_dirs(command, cwd):
    """Folders a shell command clearly works in (absolute paths; Linux ones for WSL sessions, where "~" is kept
    and expanded inside WSL)."""
    out = []
    linux = _is_linux(cwd) if cwd else None
    for m in _CMD_DIR.finditer(command or ""):
        raw = m.group(1) or m.group(2)
        try:
            raw = shlex.split(raw, posix=True)[0] if (linux or _is_linux(raw.strip("'\""))) else raw.strip("'\"")
        except (ValueError, IndexError):
            continue
        if not raw or raw.startswith("-") or "$" in raw or "`" in raw:
            continue
        if linux or (linux is None and _is_linux(raw)):
            if raw.startswith("~"):
                out.append(raw if raw == "~" else posixpath.normpath(raw))
                continue
            p = raw if raw.startswith("/") else (posixpath.join(cwd, raw) if cwd else None)
            if p:
                out.append(posixpath.normpath(p))
        else:
            p = os.path.expandvars(raw)
            if not re.match(r"^([A-Za-z]:\\|\\\\)", p):
                if not cwd:
                    continue
                p = ntpath.join(cwd, p)
            out.append(ntpath.normpath(p))
    return out


# --------------------------------------------------------------------------- repo roots
def _local_root(path):
    """Nearest Windows folder at or above path holding .git (cached for a minute), else None."""
    if not path or _is_linux(path):
        return None
    d = path if os.path.isdir(path) else os.path.dirname(path)
    now = time.time()
    hit = _roots.get(("", d))
    if hit and now - hit[0] < 60:
        return hit[1]
    root, cur = None, d
    while cur and cur != os.path.dirname(cur):
        if os.path.normcase(cur) == os.path.normcase(HOME):  # a dotfiles repo in ~ would claim every file
            break
        if os.path.exists(os.path.join(cur, ".git")):
            root = cur
            break
        cur = os.path.dirname(cur)
    _roots[("", d)] = (now, root)
    if len(_roots) > 4000:
        _roots.clear()
    return root


def _wsl_roots(ctx, paths):
    """{path: root} for the paths already resolved inside WSL; unknown ones are looked up in the background."""
    distro, now, out, missing = ctx["distro"], time.time(), {}, []
    for p in paths:
        hit = _roots.get((distro, p))
        if hit and now - hit[0] < 60:
            out[p] = hit[1]
        else:
            missing.append(p)
    if missing:
        _enqueue(("roots", distro, ctx["user"], tuple(sorted(set(missing)))))
    return out


# --------------------------------------------------------------------------- status
def _parse(code, stdout, stderr):
    if code:
        return {"error": ((stderr or "").strip().splitlines() or ["git status failed"])[-1][:160]}
    info = {"branch": None, "ahead": None, "behind": None, "upstream": None, "changed": 0, "untracked": 0,
            "conflicts": 0}
    for ln in (stdout or "").splitlines():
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


def _read_local(root):
    git = shutil.which("git")
    if not git:
        return {"error": "Git for Windows isn't installed"}
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
    try:
        r = subprocess.run([git, "-C", root, "status", "--porcelain=v2", "--branch"], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=6, env=env,
                           stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        return {"error": "git status timed out"}
    except (OSError, ValueError) as e:
        return {"error": str(e)}
    return _parse(r.returncode, r.stdout, r.stderr)


def _read_wsl(distro, user, root):
    # repos on Windows drives (/mnt/c/...) are slow through WSL: give them longer
    t = 12 if root.startswith("/mnt/") else 4
    res = wsl.helper(distro, user).call({"op": "status", "root": root, "timeout": t}, timeout=t + 6)
    if res is None:
        return {"error": "WSL isn't answering"}
    return _parse(res.get("code"), res.get("out"), res.get("err"))


def _enqueue(job):
    global _worker
    with _lock:
        if job in _pending:
            return
        _pending.add(job)
        _q.put(job)
        if _worker is None:
            _worker = threading.Thread(target=_work, daemon=True, name="gitinfo")
            _worker.start()


def _work():
    while True:
        job = _q.get()
        try:
            if job[0] == "roots":
                _, distro, user, paths = job
                res = wsl.helper(distro, user).call({"op": "roots", "paths": list(paths)}, timeout=15)
                if res and res.get("ok"):
                    now = time.time()
                    for p, r in (res.get("roots") or {}).items():
                        _roots[(distro, p)] = (now, r)
            else:
                _, distro, user, root = job
                info = _read_wsl(distro, user, root) if distro else _read_local(root)
                with _lock:
                    _status[(distro, root)] = {**info, "at": time.time()}
        except Exception as e:  # keep the worker alive
            if job[0] == "status":
                with _lock:
                    _status[(job[1], job[3])] = {"error": str(e)[:160], "at": time.time()}
        finally:
            with _lock:
                _pending.discard(job)


def status(root, ctx=None):
    """Last reading for a repo (None until the first one); refreshes in the background when stale."""
    distro = ctx["distro"] if ctx else ""
    with _lock:
        cur = _status.get((distro, root))
    if cur is None or time.time() - cur["at"] > FRESH:
        _enqueue(("status", distro, ctx["user"] if ctx else "", root))
    return cur


def session_repos(cwd, transcripts, ctx=None):
    """Repos for one session. transcripts: parsed transcript states (main + subagents). ctx: the profile's WSL
    info ({distro, user, ...}) for a session running in WSL, else None."""
    wanted = []  # (path, source, weight)
    if cwd:
        wanted.append((cwd, "started here", 10 ** 6))
    for st in transcripts:
        for fp, n in (st.get("files") or {}).items():
            wanted.append((fp, "edited", n * 10))
        for d, n in (st.get("cmdDirs") or {}).items():
            wanted.append((d, "via command", n))
    if ctx:
        roots = _wsl_roots(ctx, [p for p, _, _ in wanted if _is_linux(p)])
        root_of = lambda p: roots.get(p) if _is_linux(p) else None  # noqa: E731
    else:
        root_of = _local_root
    found = {}  # root -> {"sources": set, "weight": n}
    for path, source, weight in wanted:
        root = root_of(path)
        if not root:
            continue
        f = found.setdefault(root, {"sources": set(), "weight": 0})
        f["sources"].add(source)
        f["weight"] += weight
    pmod = posixpath if ctx else ntpath
    out = []
    for root, f in sorted(found.items(), key=lambda kv: -kv[1]["weight"])[:MAX_REPOS]:
        s = status(root, ctx) or {}
        out.append({
            "root": root, "name": pmod.basename(root) or root,
            "openPath": wsl.to_windows(ctx["distro"], root) if ctx else root,
            "wsl": ctx["distro"] if ctx else None,
            "sources": [x for x in ("started here", "edited", "via command") if x in f["sources"]],
            "branch": s.get("branch"), "changed": s.get("changed"), "untracked": s.get("untracked"),
            "conflicts": s.get("conflicts"), "ahead": s.get("ahead"), "behind": s.get("behind"),
            "upstream": s.get("upstream"), "error": s.get("error"), "checkedAt": int(s["at"] * 1000) if s else None,
        })
    names = [r["name"] for r in out]
    for r in out:
        if names.count(r["name"]) > 1:  # same folder name in different places: show its parent too
            r["name"] = pmod.basename(pmod.dirname(r["root"])) + "/" + r["name"]
    return out
