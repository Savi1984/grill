#!/usr/bin/env python3
"""gRill's helper inside WSL (started by wsl.py with the distro's python3, standard library only).

Reads one JSON request per line on stdin and answers one JSON line on stdout:
  {"op": "ping"}                                   -> {"ok": true}
  {"op": "roots", "paths": [...]}                  -> {"ok": true, "roots": {path: repo root or null}}
  {"op": "status", "root": "/x", "timeout": 4}     -> {"ok": true, "code": n, "out": "...", "err": "..."}
  {"op": "exists", "paths": [...]}                 -> {"ok": true, "dirs": {path: bool}}

Read-only: `git status --porcelain=v2 --branch` with GIT_OPTIONAL_LOCKS=0 (never takes the index lock), no
fetch, no network. The repo root walk stops at the home folder, so a dotfiles repo in ~ doesn't claim every file.
"""
import json
import os
import subprocess
import sys

HOME = os.path.expanduser("~")


def root_of(path):
    p = os.path.expanduser(path or "")
    if not p.startswith("/"):
        return None
    d = p if os.path.isdir(p) else os.path.dirname(p)
    cur = os.path.normpath(d)
    while cur and cur != os.path.dirname(cur):
        if cur == HOME:
            return None
        if os.path.exists(os.path.join(cur, ".git")):
            return cur
        cur = os.path.dirname(cur)
    return None


def status(root, timeout):
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
    try:
        r = subprocess.run(["git", "-C", root, "status", "--porcelain=v2", "--branch"], capture_output=True,
                           text=True, timeout=timeout, env=env, stdin=subprocess.DEVNULL)
        return {"ok": True, "code": r.returncode, "out": r.stdout[:400000], "err": r.stderr[-2000:]}
    except subprocess.TimeoutExpired:
        return {"ok": True, "code": -1, "out": "", "err": "git status timed out"}
    except OSError as e:
        return {"ok": True, "code": -1, "out": "", "err": str(e)}


def handle(req):
    op = req.get("op")
    if op == "ping":
        return {"ok": True, "home": HOME}
    if op == "roots":
        return {"ok": True, "roots": {p: root_of(p) for p in (req.get("paths") or [])[:2000]}}
    if op == "exists":
        return {"ok": True, "dirs": {p: os.path.isdir(os.path.expanduser(p)) for p in (req.get("paths") or [])[:2000]}}
    if op == "status":
        root = str(req.get("root") or "")
        if not root.startswith("/") or not os.path.isdir(root):
            return {"ok": True, "code": -1, "out": "", "err": "folder not found"}
        return status(root, max(1, min(30, float(req.get("timeout") or 4))))
    return {"ok": False, "error": "unknown op"}


def main():
    for line in sys.stdin:
        try:
            res = handle(json.loads(line))
        except Exception as e:  # keep answering
            res = {"ok": False, "error": str(e)[:300]}
        sys.stdout.write(json.dumps(res) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
