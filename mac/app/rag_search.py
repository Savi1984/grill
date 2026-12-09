"""Search a Local RAG vault from gRill (Local RAG page). Same index and embedding model as the vault's
search_vault MCP tool, so results match what Claude finds.

One helper process per vault (rag_search_worker.py, run with the vault's Python), started on the first search
and stopped after 10 idle minutes. Results are grouped by note; only files inside the vault are returned.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time

import rag

HERE = os.path.dirname(os.path.abspath(__file__))
WORKER = os.path.join(HERE, "rag_search_worker.py")
IDLE = 600
_procs = {}   # vault key -> {"p": Popen, "lock": Lock, "used": t}
_glock = threading.Lock()


def _scripts(v):
    """The vault folder that has common.py with embed() / get_collection()."""
    for d in (v.get("scripts"), os.path.dirname(v.get("server") or "")):
        if d and os.path.isfile(os.path.join(d, "common.py")):
            return d
    return None


def _start(v):
    sd = _scripts(v)
    py = v.get("python")
    if not sd or not py or not os.path.isfile(py):
        raise ValueError(f"Search isn't available for {v['name']} (its search code wasn't found).")
    env = {**os.environ, **(v.get("env") or {}), "PYTHONUNBUFFERED": "1", "TOKENIZERS_PARALLELISM": "false"}
    p = subprocess.Popen([py, WORKER, sd], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, text=True, cwd=sd, env=env, start_new_session=True)
    first = _readline(p, 120)
    if not first.get("ok"):
        p.kill()
        raise ValueError(f"Couldn't open {v['name']}'s index: {first.get('error', 'no reply')}")
    return p


def _readline(p, timeout):
    box = {}

    def rd():
        box["line"] = p.stdout.readline()
    t = threading.Thread(target=rd, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive() or not box.get("line"):
        p.kill()
        return {"ok": False, "error": "the search helper didn't answer"}
    try:
        return json.loads(box["line"])
    except ValueError:
        return {"ok": False, "error": "bad reply from the search helper"}


def _reaper():
    while True:
        time.sleep(60)
        with _glock:
            for key, w in list(_procs.items()):
                if time.time() - w["used"] > IDLE and not w["lock"].locked():
                    try:
                        w["p"].kill()
                    except Exception:
                        pass
                    _procs.pop(key, None)


threading.Thread(target=_reaper, daemon=True, name="rag-search-reaper").start()


_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-|-[0-9a-f]{8}$", re.I)
KINDS = (("Resources/Wiki/", "Wiki"), ("Imports/ClaudeCodeSessions/", "Claude Code session"), ("Imports/Chats/", "Chat"),
         ("Imports/", "Import"), ("Inbox/", "Inbox"), ("Archive/", "Archive"))


def _kind(rel):
    return next((k for pre, k in KINDS if rel.startswith(pre)), "Note")


def _title(full, heading):
    """File name, or for imported sessions / chats (named by id) the first heading inside the note."""
    name = os.path.splitext(os.path.basename(full))[0]
    parts = [p.strip(" —-") for p in (heading or "").split(" > ")]
    if _ID.search(name) and len(parts) > 1 and parts[1]:
        return parts[1][:120]
    return name


def search(body):
    q = str(body.get("q") or "").strip()
    if not q:
        raise ValueError("Type something to search for.")
    vs = rag.vaults()
    key = str(body.get("vault") or "")
    v = next((x for x in vs if x["key"] == key or rag._norm(x["path"]) == rag._norm(key)), None) if key else None
    v = v or next((x for x in vs if _scripts(x)), None)
    if v is None:
        raise ValueError("No searchable Local RAG vault found.")
    with _glock:
        w = _procs.get(v["key"])
        if w is None or w["p"].poll() is not None:
            w = _procs[v["key"]] = {"p": None, "lock": threading.Lock(), "used": time.time()}
    t0 = time.time()
    with w["lock"]:
        if w["p"] is None or w["p"].poll() is not None:
            try:
                w["p"] = _start(v)
            except Exception:
                with _glock:
                    _procs.pop(v["key"], None)
                raise
        w["used"] = time.time()
        w["p"].stdin.write(json.dumps({"q": q, "k": 30}) + "\n")
        w["p"].stdin.flush()
        res = _readline(w["p"], 60)
    if not res.get("ok"):
        raise ValueError(res.get("error") or "Search failed.")
    root = os.path.realpath(v["path"])
    notes = {}
    for h in res["hits"]:
        full = os.path.realpath(os.path.join(root, h["source"]))
        if not full.startswith(root + os.sep):
            continue
        n = notes.get(full)
        snippet = h["text"].split("\n\n", 1)[-1].strip()
        if n is None:
            rel = os.path.relpath(full, root)
            notes[full] = {"path": full, "rel": rel, "title": _title(full, h["heading"]), "kind": _kind(rel),
                           "score": h["score"], "heading": h["heading"], "snippet": snippet[:600], "more": 0,
                           "exists": os.path.isfile(full)}
        else:
            n["more"] += 1
    hits = sorted(notes.values(), key=lambda n: -n["score"])[:12]
    return {"ok": True, "vault": {"key": v["key"], "name": v["name"], "path": v["path"]},
            "vaults": [{"key": x["key"], "name": x["name"]} for x in vs if _scripts(x)],
            "hits": hits, "ms": int((time.time() - t0) * 1000), "obsidian": obsidian_installed()}


def shutdown():
    with _glock:
        for w in _procs.values():
            try:
                w["p"].kill()
            except Exception:
                pass
        _procs.clear()


def open_note(body):
    """Open a search result: in Obsidian, the default app, or Finder. Only files inside a known vault."""
    import urllib.parse
    import macos
    full = os.path.realpath(str(body.get("path") or ""))
    if not any(full.startswith(os.path.realpath(v["path"]) + os.sep) for v in rag.vaults()) or not os.path.isfile(full):
        raise ValueError("That note isn't in a Local RAG vault.")
    if not full.lower().endswith((".md", ".markdown", ".txt")):  # never "open" scripts or apps
        raise ValueError("Only notes can be opened from search.")
    how = body.get("how")
    if how == "reveal":
        macos.reveal(full)
    elif how == "obsidian" and obsidian_installed():
        subprocess.Popen(["open", "obsidian://open?path=" + urllib.parse.quote(full, safe="")],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        macos.open_path(full)
    return {"ok": True}


def obsidian_installed():
    return os.path.isdir("/Applications/Obsidian.app") or os.path.isdir(os.path.expanduser("~/Applications/Obsidian.app"))
