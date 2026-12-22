"""Subagents: list the subagents of each open Claude session, show one's conversation, and name them.

Claude Code starts subagents itself, inside a session, and saves each one next to the session's transcript:
<config>/projects/<folder>/<session-id>/subagents/agent-<id>.jsonl, with a small agent-<id>.meta.json
(description, type, model, finished). This only reads those files: nothing here starts, stops or resumes a
subagent. A name given in gRill is kept in gRill's own file; Claude's files are not changed.
"""
from __future__ import annotations

import glob
import json
import os
import re
import threading
import time

import agentscan
from names import clean

PATH = os.path.join(agentscan.DATA_DIR, "subagent-names.json")
QUIET_MS = 15 * 60_000     # unfinished and silent for this long: it was interrupted
TAIL = 256 * 1024
MAX_ITEMS = 400            # newest entries shown in the conversation view
MAX_TEXT, MAX_TOOL = 20_000, 4_000
BUILT_IN = ["general-purpose", "Explore", "Plan"]


def _cut(s, n):
    return s if len(s) <= n else s[:n] + f"\n… ({len(s) - n:,} more characters)"


def _text(content):
    if isinstance(content, str):
        return content
    return "\n".join(b.get("text") or "" for b in content or [] if isinstance(b, dict) and b.get("type") == "text")


def _records(raw):
    for line in raw.splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict):
            yield d


def _blocks(d):
    c = (d.get("message") or {}).get("content")
    return [b for b in c if isinstance(b, dict)] if isinstance(c, list) else []


def _ended(path):
    """Did the conversation reach its final answer? (for Claude versions that don't write "finished")"""
    try:
        with open(path, "rb") as f:
            f.seek(max(0, os.path.getsize(path) - TAIL))
            raw = f.read()
    except OSError:
        return False
    done = False
    for d in _records(raw):
        if d.get("type") == "assistant":
            done = ((d.get("message") or {}).get("stop_reason") == "end_turn"
                    or any(b.get("name") == "SubagentHandback" for b in _blocks(d)))
        elif d.get("type") == "user" and not any(b.get("type") == "tool_result" for b in _blocks(d)):
            done = False  # it was given more to do
    return done


class Subagents:
    def __init__(self, scanner, terminals):
        self.scanner = scanner
        self.terminals = terminals
        self.lock = threading.Lock()
        self._end = {}   # path -> (size, reached its final answer)
        data = agentscan._read_json(PATH, {}) or {}
        self.names = {k: v for k, v in data.items() if isinstance(v, str)}

    # ------------------------------------------------------------ files
    def _folder(self, cfg, sid):
        found = glob.glob(os.path.join(glob.escape(cfg), "projects", "*", sid, "subagents")) if cfg and sid else []
        return max(found, key=os.path.getmtime) if found else None

    def _one(self, path, sid, live_since):
        aid = os.path.basename(path)[len("agent-"):-len(".jsonl")]
        meta = agentscan._read_json(path[:-len(".jsonl")] + ".meta.json", {}) or {}
        st = self.scanner.transcripts.get(path)
        if not st:
            return None
        last = st["last"] or int(os.path.getmtime(path) * 1000)
        if meta.get("finished"):
            status = "done"
        else:
            size = os.path.getsize(path)
            with self.lock:
                known = self._end.get(path)
            if not known or known[0] != size:
                known = (size, _ended(path))
                with self.lock:
                    self._end[path] = known
            if known[1]:
                status = "done"
            elif live_since is not None and last >= live_since and time.time() * 1000 - last < QUIET_MS:
                status = "working"
            else:
                status = "stopped"  # its session ended or was interrupted before it finished
        default = clean(meta.get("description")) or clean(meta.get("agentType")) or "Subagent"
        tot = self.scanner.transcripts.totals(st)
        return {"id": aid, "sessionId": sid, "name": self.names.get(f"{sid}/{aid}") or default, "defaultName": default,
                "type": meta.get("agentType"), "model": meta.get("model") or next(iter(st["models"]), None),
                "status": status, "start": st["first"], "end": last, "toolCalls": st["tools"],
                "tokens": tot["input"] + tot["output"] + tot["cacheWrite"]}

    def _list(self, cfg, sid, live_since):
        folder = self._folder(cfg, sid)
        out = []
        for p in glob.glob(os.path.join(glob.escape(folder), "agent-*.jsonl")) if folder else []:
            try:
                a = self._one(p, sid, live_since)
            except OSError:
                a = None
            if a:
                out.append(a)
        return sorted(out, key=lambda a: -(a["start"] or 0))

    def _open_sessions(self):
        """(terminal info, session id, config folder, process start or None) for each Claude tab."""
        agents = self.scanner.snapshot().get("agents", [])
        for t in self.terminals.list():
            if t.get("kind") != "claude":
                continue
            a = next((x for x in agents if x["pid"] == t["pid"]), None) if t["alive"] else None
            sid = str((a or {}).get("sessionId") or t.get("sessionId") or "").lower()
            if re.fullmatch(r"[0-9a-f-]{36}", sid):
                yield t, sid, (a or {}).get("configDir") or t.get("profileDir"), t["created"] if t["alive"] else None

    # ------------------------------------------------------------ API
    def listing(self):
        return {"terminals": {t["id"]: self._list(cfg, sid, since) for t, sid, cfg, since in self._open_sessions()}}

    def types(self, tid):
        """Agent types to offer: Claude's own, plus the ones defined in the account and the project folder."""
        t = self.terminals.get(tid).info()
        found = []
        for base in (t.get("profileDir"), os.path.join(t.get("launchCwd") or t.get("cwd") or "", ".claude")):
            for p in sorted(glob.glob(os.path.join(glob.escape(base), "agents", "**", "*.md"), recursive=True)) if base else []:
                try:
                    with open(p, encoding="utf-8", errors="replace") as f:
                        m = re.search(r"^name:\s*[\"']?([\w:.-]+)", f.read(4000), re.M)
                except OSError:
                    continue
                if m and m.group(1) not in found + BUILT_IN:
                    found.append(m.group(1))
        return {"types": BUILT_IN + found}

    def _find(self, sid, aid):
        sid, aid = str(sid or "").lower(), str(aid or "")
        if not re.fullmatch(r"[0-9a-f-]{36}", sid) or not re.fullmatch(r"[\w-]{1,100}", aid):
            raise ValueError("bad subagent id")
        for _t, s, cfg, since in self._open_sessions():
            folder = self._folder(cfg, sid) if s == sid else None
            path = os.path.join(folder, f"agent-{aid}.jsonl") if folder else ""
            if os.path.isfile(path):
                return path, sid, aid, since
        raise ValueError("unknown subagent (is its session still open?)")

    def conversation(self, sid, aid):
        path, sid, aid, since = self._find(sid, aid)
        with open(path, "rb") as f:
            raw = f.read()
        items, tools = [], {}
        for d in _records(raw):
            if d.get("isMeta") or d.get("type") not in ("user", "assistant"):
                continue
            ts, content = agentscan._iso_to_ms(d.get("timestamp")), (d.get("message") or {}).get("content")
            if d["type"] == "user":
                for b in _blocks(d):
                    if b.get("type") == "tool_result" and b.get("tool_use_id") in tools:
                        it = tools[b["tool_use_id"]]
                        it["result"] = _cut(_text(b.get("content")), MAX_TOOL)
                        it["error"] = bool(b.get("is_error"))
                text = _text(content).strip()
                if text:
                    items.append({"kind": "task", "text": _cut(text, MAX_TEXT), "ts": ts})
                continue
            if isinstance(content, str) and content.strip():
                items.append({"kind": "text", "text": _cut(content.strip(), MAX_TEXT), "ts": ts})
            for b in _blocks(d):
                if b.get("type") == "text" and (b.get("text") or "").strip():
                    items.append({"kind": "text", "text": _cut(b["text"].strip(), MAX_TEXT), "ts": ts})
                elif b.get("type") == "tool_use":
                    inp = b.get("input") if isinstance(b.get("input"), dict) else {}
                    if b.get("name") == "SubagentHandback":  # how newer versions return the final answer
                        items.append({"kind": "result", "text": _cut(str(inp.get("message") or ""), MAX_TEXT), "ts": ts})
                        continue
                    brief = next((str(inp[k]) for k in ("description", "command", "file_path", "pattern", "query", "url",
                                                        "prompt") if inp.get(k)), "")
                    it = {"kind": "tool", "tool": b.get("name") or "?", "brief": " ".join(brief.split())[:160],
                          "input": _cut(json.dumps(inp, indent=1, ensure_ascii=False), MAX_TOOL), "result": None, "ts": ts}
                    tools[b.get("id")] = it
                    items.append(it)
        return {"agent": self._one(path, sid, since), "items": items[-MAX_ITEMS:],
                "hidden": max(0, len(items) - MAX_ITEMS)}

    def rename(self, body):
        """An empty name goes back to Claude's description."""
        _path, sid, aid, _since = self._find(body.get("sessionId"), body.get("agentId"))
        name = clean(body.get("name"))
        with self.lock:
            if name:
                self.names[f"{sid}/{aid}"] = name
            else:
                self.names.pop(f"{sid}/{aid}", None)
            os.makedirs(agentscan.DATA_DIR, exist_ok=True)
            tmp = PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.names, f, indent=1)
            os.replace(tmp, PATH)
        return {"ok": True, "message": f"Renamed to '{name}'" if name else "Using Claude's own name again"}
