"""Session names: name a session when you start it, and rename it later (was the session_names extension).

- New session has a Name field: Claude Code and Copilot CLI get `--name <name>`, and the tab uses it.
- Rename (tab bar button, double-click a tab, or Rename in Sessions) changes the tab title and, for a
  Claude session, records the name and appends Claude's own
  {"type":"custom-title","customTitle":...,"sessionId":...} line to its transcript, so `claude --resume`
  shows it too. A running Claude keeps its old name in its own prompt until it restarts (or /rename there).
- Names you choose win over Claude's automatic ones. Claude names every session itself ("savi-94" from the
  folder); only names with nameSource "user" (--name, /rename) and renames made here are kept.
"""
from __future__ import annotations

import glob
import json
import os
import re
import threading

import agentscan

PATH = os.path.join(agentscan.DATA_DIR, "session-names.json")
LEGACY = os.path.join(agentscan.DATA_DIR, "extensions", "session_names", "names.json")  # 1.3.0 extension
MAX = 60


def clean(name):
    name = re.sub(r"[\x00-\x1f\x7f]", " ", str(name or "")).strip()
    return re.sub(r"\s+", " ", name)[:MAX]


class Names:
    def __init__(self, scanner, terminals):
        self.scanner = scanner
        self.terminals = terminals
        self.lock = threading.Lock()
        self.seen = {}  # session id -> Claude's user-set name last seen
        data = agentscan._read_json(PATH if os.path.isfile(PATH) else LEGACY, {}) or {}  # first start after 1.3.0
        self.names = {k: v for k, v in data.items() if isinstance(v, str)}

    def _save(self):
        os.makedirs(agentscan.DATA_DIR, exist_ok=True)
        tmp = PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.names, f, indent=1)
        os.replace(tmp, PATH)

    def remember(self, sid, name):
        with self.lock:
            if self.names.get(sid) == name:
                return
            self.names[sid] = name
            self._save()

    def get(self, sid):
        return self.names.get(str(sid or "").lower()) or self.names.get(sid)

    # ------------------------------------------------------------ showing the names
    def apply_agents(self, snap):
        live = {t["id"]: t for t in self.terminals.list()}
        by_pid = self.terminals.by_pid()
        by_tag = {t.get("tag"): t["id"] for t in live.values() if t.get("tag")}
        for a in snap.get("agents", []):
            sid = a.get("sessionId")
            if sid:
                un = clean(a.get("sessionName")) if a.get("sessionNameSource") == "user" and a.get("sessionName") else None
                if un and self.seen.get(sid) != un:
                    first = sid not in self.seen
                    self.seen[sid] = un
                    if not (first and sid in self.names):  # after a restart, don't undo a rename made here
                        self.remember(sid, un)
                if self.names.get(sid):
                    a["title"] = self.names[sid]
            tid = by_pid.get(a["pid"])
            if tid in live and live[tid].get("named") and not self.names.get(sid):  # named here, not linked yet
                a["title"] = live[tid]["title"]
            tag = a.get("dashboardTag")
            if tag and by_tag.get(tag) in live:  # Copilot started here: follow its tab
                a["title"] = live[by_tag[tag]]["title"]
                a.setdefault("terminalId", by_tag[tag])
        return snap

    def apply_sessions(self, res):
        for s in res.get("sessions", []):
            if self.names.get(s.get("sessionId")):
                s["title"] = self.names[s["sessionId"]]
        return res

    # ------------------------------------------------------------ renaming
    def _transcript(self, sid):
        s = self.scanner.sessions.get(sid) or {}
        cfg = s.get("configDir")
        if not cfg:
            return None
        paths = glob.glob(os.path.join(cfg, "projects", "*", sid + ".jsonl"))
        return paths[0] if paths else None

    def _term_for_session(self, sid):
        for t in self.terminals.list():
            if t.get("sessionId") == sid and t.get("alive"):
                return t["id"]
        by_pid = self.terminals.by_pid()
        for a in self.scanner.snapshot().get("agents", []):
            if sid in (a.get("sessionId"), a.get("resumedFrom")) and a["pid"] in by_pid:
                return by_pid[a["pid"]]
        return None

    def _session_for_term(self, tid):
        info = next((t for t in self.terminals.list() if t["id"] == tid), None) or {}
        if info.get("sessionId"):
            return info["sessionId"]
        for a in self.scanner.snapshot().get("agents", []):
            if a.get("sessionId") and a["pid"] == info.get("pid"):
                return a["sessionId"]
        return None

    def rename(self, body):
        name = clean(body.get("name"))
        if not name:
            raise ValueError("give a name")
        tid = body.get("terminalId") or None
        sid = (body.get("sessionId") or "").lower() or None
        if tid and not re.fullmatch(r"t\d+", str(tid)):
            raise ValueError("bad terminal id")
        if sid and not re.fullmatch(r"[0-9a-f-]{36}", sid):
            raise ValueError("bad session id")
        if tid and not sid:
            sid = self._session_for_term(tid)
        if sid and not tid:
            tid = self._term_for_session(sid)
        done = []
        if tid:
            try:
                t = self.terminals.get(tid)
                t.title = name
                t.meta["named"] = True
                done.append("tab")
            except ValueError:
                pass
        if sid:
            self.remember(sid, name)
            p = self._transcript(sid)
            if p:
                with open(p, "ab") as f:  # Claude's own format; the last custom-title wins
                    f.write((json.dumps({"type": "custom-title", "customTitle": name, "sessionId": sid},
                                        ensure_ascii=False) + "\n").encode("utf-8"))
                done.append("Claude session")
        if not done:
            raise ValueError("nothing to rename (the session may have ended)")
        return {"ok": True, "name": name, "message": f"Renamed to '{name}'"
                + (". The running Claude keeps its old name in its own prompt until restarted (or use /rename there)."
                   if sid and tid else "")}
