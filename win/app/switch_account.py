"""Switch account: continue a Claude Code session under another signed-in account.

Claude Code keeps a session's history in the config folder of the account that ran it
(<config>/projects/<folder-slug>/<session-id>.jsonl, plus <session-id>/ for subagents and tool output).
Switching:
  1. stops the session if it's running (it can't change account while running),
  2. copies its history into the chosen account's config folder (the original stays where it was),
  3. resumes it there with `claude --resume <id>`.

gRill never touches credentials: the chosen account must already be signed in (Settings > Claude accounts).
A session moves only between Windows accounts, or between accounts in the same WSL distro (its folder path has
to work in both), and only while that distro is running (gRill doesn't start a stopped one).

Each move is recorded in session-moves.json so that the copied history isn't shown twice in Sessions or
counted twice in Usage: a message belongs to the account that owned the session when it was sent.
"""
from __future__ import annotations

import glob
import json
import os
import re
import shutil
import tempfile
import threading
import time

import agentscan
import winos

PATH = os.path.join(agentscan.DATA_DIR, "session-moves.json")
_lock = threading.Lock()
_cache = {"mtime": None, "data": {}}


# ------------------------------------------------------------------ move records
def moves():
    """{session id: [{"from": dir, "to": dir, "at": ms}, ...]} (oldest first)."""
    try:
        m = os.path.getmtime(PATH)
    except OSError:
        return {}
    if _cache["mtime"] != m:
        data = agentscan._read_json(PATH, {}) or {}
        _cache["data"] = {k: v for k, v in data.items() if isinstance(v, list)}
        _cache["mtime"] = m
    return _cache["data"]


def _record(sid, src_dir, dst_dir):
    with _lock:
        data = dict(moves())
        data.setdefault(sid, []).append({"from": src_dir, "to": dst_dir, "at": int(time.time() * 1000)})
        os.makedirs(os.path.dirname(PATH), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(PATH), suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
        os.replace(tmp, PATH)


def current_owner(sid):
    """Config folder the session lives in now, or None if it was never moved."""
    m = moves().get(sid)
    return m[-1]["to"] if m else None


def owner_at(sid, ts):
    """Config folder that owned the session at time ts (ms), or None if it was never moved."""
    m = moves().get(sid)
    if not m:
        return None
    owner = m[0]["from"]
    for rec in m:
        if ts >= rec["at"]:
            owner = rec["to"]
    return owner


def session_id_of(path):
    """Session id for a transcript path: <sid>.jsonl or <sid>/subagents/<x>.jsonl."""
    parent = os.path.dirname(path)
    if os.path.basename(parent) == "subagents":
        return os.path.basename(os.path.dirname(parent)).lower()
    return os.path.splitext(os.path.basename(path))[0].lower()


def counts_for(config_dir, path, ts):
    """Should a message at ts in this transcript count for this config folder's account?"""
    sid = session_id_of(path)
    owner = owner_at(sid, ts or 0)
    return owner is None or agentscan.same_dir(owner, config_dir)


# ------------------------------------------------------------------ the switch
def _pid_alive(pid):
    # not os.kill(pid, 0): on Windows that terminates the process
    if winos.psutil is None:
        return False
    try:
        return winos.psutil.pid_exists(pid)
    except Exception:
        return False


def _copy_history(src_file, dst_dir, sid):
    """Copy <sid>.jsonl (and the <sid>/ folder next to it) into dst_dir. Returns the new file's path."""
    os.makedirs(dst_dir, exist_ok=True)
    dst_file = os.path.join(dst_dir, sid + ".jsonl")
    if os.path.exists(dst_file):
        # Moved there before and moved back: that copy must be an older part of the same history.
        if os.path.getsize(dst_file) > os.path.getsize(src_file) or os.path.getmtime(dst_file) > os.path.getmtime(src_file):
            raise ValueError("the other account already has a newer copy of this session; resume it there instead")
    fd, tmp = tempfile.mkstemp(dir=dst_dir, prefix="." + sid, suffix=".tmp")
    os.close(fd)
    try:
        shutil.copyfile(src_file, tmp)
        os.replace(tmp, dst_file)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    src_sub = os.path.join(os.path.dirname(src_file), sid)
    if os.path.isdir(src_sub):
        shutil.copytree(src_sub, os.path.join(dst_dir, sid), dirs_exist_ok=True, symlinks=True)
    return dst_file


def switch(scanner, terminals, names, body):
    sid = str(body.get("sessionId") or "").lower()
    if not re.fullmatch(r"[0-9a-f-]{36}", sid):
        raise ValueError("invalid session id")
    s = scanner.sessions.get(sid)
    if not s:
        raise ValueError("unknown session")
    target = scanner._profile(str(body.get("profileDir") or "") or None)
    acc = target["account"]
    if not acc["signedIn"]:
        raise ValueError(f"{acc['profileName']} isn't signed in. Sign in under Settings > Claude accounts first.")
    if agentscan.same_dir(target["configDir"], s["configDir"]):
        raise ValueError(f"this session already uses {acc['identity']}")
    to_distro = (target.get("wsl") or {}).get("distro")
    if (s.get("wsl") or None) != (to_distro or None):
        where = lambda d: f"WSL {d}" if d else "Windows"
        raise ValueError(f"this session runs in {where(s.get('wsl'))}; it can only move to another account in "
                         f"{where(s.get('wsl'))}, not {where(to_distro)}")
    if target.get("offline"):
        raise ValueError(f"WSL {to_distro} isn't running; start it, then switch again")
    src_prof = next((p for p in agentscan.claude_profiles(agentscan.load_settings())
                     if agentscan.same_dir(p["configDir"], s["configDir"])), None)
    if src_prof and src_prof.get("offline"):
        raise ValueError(f"WSL {s.get('wsl')} isn't running; start it, then switch again")
    if not s["cwdExists"]:
        raise ValueError(f"the session's folder no longer exists: {s['cwd']}")
    if sid in scanner.launching:
        raise ValueError("this session is starting; try again in a moment")
    src = sorted(glob.glob(os.path.join(s["configDir"], "projects", "*", sid + ".jsonl")))
    if not src:
        raise ValueError("couldn't find this session's history file")
    src = src[0]

    # 1. stop it if it's running
    agent = next((a for a in scanner.state["agents"] if sid in (a.get("sessionId"), a.get("resumedFrom"))), None)
    if agent:
        scanner.stop_agent(agent["pid"], None)  # handles WSL sessions and gRill's launcher
        if not agent.get("wsl"):
            for _ in range(40):
                if not _pid_alive(agent["pid"]):
                    break
                time.sleep(0.2)
            else:
                raise ValueError("the running session didn't stop; stop it yourself, then switch again")
        time.sleep(1.0 if agent.get("wsl") else 0.3)  # let the last lines reach the file

    # 2. copy the history into the other account's folder
    dst_dir = os.path.join(target["configDir"], "projects", os.path.basename(os.path.dirname(src)))
    _copy_history(src, dst_dir, sid)
    _record(sid, s["configDir"], target["configDir"])
    with scanner.lock:
        scanner.sessions[sid] = {**s, "configDir": target["configDir"], "accountId": acc["id"],
                                 "identity": acc["identity"], "label": acc["label"]}

    # 3. resume it there
    res = scanner.resume_session(sid, terminals, title=names.get(sid))
    res["message"] = (("Stopped it, moved" if agent else "Moved") +
                      f" the session to {acc['identity']} and resumed it in {res['where']}")
    return res
