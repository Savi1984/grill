"""Search a Local RAG vault from gRill (Local RAG page). Same index and embedding model as the vault's
search_vault MCP tool, so results match what Claude finds.

The vaults live in WSL: one helper process per vault (rag_search_worker.py, run inside the distro with the
vault's own Python through wsl.exe, talking JSON lines over stdin/stdout), started on the first search and
stopped after 10 idle minutes or when the app closes. Results are grouped by note; only files inside the vault
are returned, as Windows paths (\\\\wsl.localhost\\<distro>\\...) for Open / Explorer / Obsidian.
"""
from __future__ import annotations

import json
import os
import posixpath
import re
import subprocess
import threading
import time

import rag
import wsl

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
HERE = os.path.dirname(os.path.abspath(__file__))
WORKER = os.path.join(HERE, "rag_search_worker.py")
IDLE = 600
_procs = {}   # vault key -> {"p": Popen, "lock": Lock, "used": t}
_glock = threading.Lock()


def _scripts(v):
    """The vault's pipeline folder in WSL (its index.py / common.py has embed() and get_collection())."""
    return v.get("scripts") if v.get("distro") and v.get("python") else None


def _start(v):
    sd = _scripts(v)
    if not sd:
        raise ValueError(f"Search isn't available for {v['name']} (its search code wasn't found).")
    env = {**(v.get("env") or {}), "PYTHONUNBUFFERED": "1", "TOKENIZERS_PARALLELISM": "false",
           "ANONYMIZED_TELEMETRY": "False"}
    argv = ["wsl.exe", "-d", v["distro"], "-u", v["user"], "--cd", sd, "--exec", "env",
            *[f"{k}={val}" for k, val in env.items()], v["python"], wsl.to_wsl_path(WORKER), sd]
    p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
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


def _reaper():  # noqa: C901
    while True:
        time.sleep(60)
        with _glock:
            for key, w in list(_procs.items()):
                if time.time() - w["used"] > IDLE and not w["lock"].locked():
                    _stop(w["p"])
                    _procs.pop(key, None)


threading.Thread(target=_reaper, daemon=True, name="rag-search-reaper").start()


_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-|-[0-9a-f]{8}$", re.I)
KINDS = (("Resources/Wiki/", "Wiki"), ("Imports/ClaudeCodeSessions/", "Claude Code session"), ("Imports/Chats/", "Chat"),
         ("Imports/", "Import"), ("Inbox/", "Inbox"), ("Archive/", "Archive"))


def _kind(rel):
    return next((k for pre, k in KINDS if rel.startswith(pre)), "Note")


def _title(rel, heading):
    """File name, or for imported sessions / chats (named by id) the first heading inside the note."""
    name = os.path.splitext(rel.rsplit("/", 1)[-1])[0]
    parts = [p.strip(" —-") for p in (heading or "").split(" > ") if p.strip(" —-")]
    if parts and parts[0] == name:  # some layouts start the heading path with the file name
        parts = parts[1:]
    if _ID.search(name) and parts:
        return parts[0][:120]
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
    root = v["vault"].rstrip("/")  # Linux path of the vault
    notes = {}
    for h in res["hits"]:
        rel = posixpath.normpath(str(h.get("source") or "").replace("\\", "/").lstrip("/"))
        if not rel or rel == "." or rel.startswith("../") or rel == "..":
            continue
        n = notes.get(rel)
        snippet = (h.get("text") or "").split("\n\n", 1)[-1].strip()
        if n is None:
            notes[rel] = {"path": wsl.to_windows(v["distro"], root + "/" + rel), "linuxPath": root + "/" + rel,
                          "rel": rel, "title": _title(rel, h.get("heading")), "kind": _kind(rel),
                          "score": h["score"], "heading": h.get("heading") or "", "snippet": snippet[:600], "more": 0,
                          "exists": True}
        else:
            n["more"] += 1
            n["score"] = max(n["score"], h["score"])
    hits = sorted(notes.values(), key=lambda n: -n["score"])[:12]
    return {"ok": True, "vault": {"key": v["key"], "name": v["name"], "path": v["path"]},
            "vaults": [{"key": x["key"], "name": x["name"]} for x in vs if _scripts(x)],
            "hits": hits, "ms": int((time.time() - t0) * 1000), "obsidian": obsidian_installed()}


def _stop(p):
    """Close the worker's stdin (it exits by itself inside WSL), then end wsl.exe."""
    if p is None:
        return
    try:
        p.stdin.close()
    except Exception:
        pass
    try:
        p.wait(timeout=2)
    except Exception:
        try:
            p.kill()
        except Exception:
            pass


def shutdown():
    with _glock:
        procs = [w["p"] for w in _procs.values()]
        _procs.clear()
    for p in procs:
        _stop(p)


def _inside(full, root):
    full, root = rag._norm(full), rag._norm(root)
    return full.startswith(root + "\\")


def open_note(body):
    """Open a search result: in Obsidian, the default app, or Explorer. Only notes inside a known vault."""
    import urllib.parse
    import winos
    raw = str(body.get("path") or "")
    if ".." in raw.replace("\\", "/").split("/"):
        raise ValueError("That note isn't in a Local RAG vault.")
    full = os.path.normpath(raw)
    if not any(_inside(full, v["path"]) for v in rag.vaults()):
        raise ValueError("That note isn't in a Local RAG vault.")
    if not full.lower().endswith((".md", ".markdown", ".txt")):  # never "open" scripts or apps: they'd run
        raise ValueError("Only notes can be opened from search.")
    if not os.path.isfile(full):
        raise ValueError("That note no longer exists.")
    how = body.get("how")
    if how == "reveal":
        winos.reveal(full)
    elif how == "obsidian" and obsidian_installed():
        winos.open_url("obsidian://open?path=" + urllib.parse.quote(full, safe=""))
    else:
        os.startfile(full)  # the default app for .md / .txt
    return {"ok": True}


def obsidian_installed():
    import winos
    return bool(winos.app_installed("Obsidian"))
