"""Restore tabs: sessions open in the app when it closed are listed next time, ready to resume
(was the restore_tabs extension).

Every few seconds (and once more just before the app stops its terminals) the open session tabs are saved to
open-tabs.json: for Claude the session id, account (config folder), folder and name; for Copilot the
profile, folder, name and its own session id (from <COPILOT_HOME>/open-sessions-state.json, matched by start
time; through \\\\wsl.localhost for WSL profiles). A tab you close or a session you stop is not listed. On the next start the page shows them under
"From last time"; one click resumes:
  - Claude:  claude --resume <id> in the same account / folder (a tab that was never used: a new session there)
  - Copilot: copilot --resume <id> with the same profile / folder (else a new session there)
Settings: autoResume (reopen them all at start).
"""
from __future__ import annotations

import glob
import json
import os
import threading
import time

import agentscan
import copilot

PATH = os.path.join(agentscan.DATA_DIR, "open-tabs.json")
LEGACY = os.path.join(agentscan.DATA_DIR, "extensions", "restore_tabs", "open-tabs.json")  # 1.3.0 extension
SAVE_EVERY = 5


class Restore:
    def __init__(self, scanner, terminals, names):
        self.scanner = scanner
        self.terminals = terminals
        self.names = names
        self.lock = threading.Lock()
        self.closing = False
        saved = agentscan._read_json(PATH if os.path.isfile(PATH) else LEGACY, {}) or {}  # first start after 1.3.0
        self.restorable = [t for t in saved.get("tabs", []) if isinstance(t, dict) and t.get("key")]
        terminals.before_shutdown.append(self.final_save)
        threading.Thread(target=self._saver, daemon=True, name="restore-tabs").start()

    # ------------------------------------------------------------ what's open now
    def current_tabs(self):
        snap = self.scanner.snapshot()
        agents = snap.get("agents", [])
        idents = {x.get("id"): x.get("identity") for x in snap.get("accounts", []) if x.get("id")}
        by_pid = self.terminals.by_pid()
        out = []
        for t in self.terminals.list():
            kind = t.get("kind")
            if not t.get("alive") or kind not in ("claude", "copilot"):
                continue
            a = next((x for x in agents if by_pid.get(x["pid"]) == t["id"]), None)
            if not a and t.get("sessionId"):
                a = next((x for x in agents if t["sessionId"] in (x.get("sessionId"), x.get("resumedFrom"))), None)
            if not a:  # WSL sessions run behind wsl.exe (the tab's pid): same kind, started together with the tab
                want = "claude-code" if kind == "claude" else "gh-copilot-cli"
                cands = [x for x in agents if x["kind"] == want and x.get("wsl") and x.get("startedAt")
                         and abs(x["startedAt"] - (t.get("created") or 0)) < 30000
                         and (not t.get("accountId") or x.get("accountId") in (None, t["accountId"]))
                         and (kind != "copilot" or not t.get("profileKey") or x.get("profileKey") in (None, t["profileKey"]))]
                a = min(cands, key=lambda x: abs(x["startedAt"] - t["created"]), default=None)
            wsl_distro = ((a or {}).get("wsl") or {}).get("distro") if isinstance((a or {}).get("wsl"), dict) else t.get("wsl")
            e = {"title": t.get("title"), "kind": kind, "created": t.get("created")}
            if kind == "claude":
                sid = (a or {}).get("sessionId") or t.get("sessionId")
                cfg = (a or {}).get("configDir") or t.get("profileDir")
                if not cfg:
                    continue
                if sid and not t.get("sessionId"):
                    try:
                        self.terminals.get(t["id"]).meta["sessionId"] = sid
                    except ValueError:
                        pass
                used = bool(sid) and bool(glob.glob(os.path.join(cfg, "projects", "*", sid + ".jsonl")))
                e.update({"key": sid or f"new:{t['created']}", "sessionId": sid if used else None, "configDir": cfg,
                          "cwd": (a or {}).get("cwd") or t.get("launchCwd") or t.get("cwd"),
                          "identity": idents.get((a or {}).get("accountId")) or t.get("identity"),
                          "wsl": wsl_distro})
            else:
                prof = t.get("profileKey") or (a or {}).get("profileKey")
                if not prof:
                    continue
                csid = copilot.session_id(prof, (a or {}).get("startedAt") or t.get("created"))
                e.update({"key": csid or f"copilot:{t['created']}", "copilotSession": csid, "profile": prof,
                          "cwd": (a or {}).get("cwd") or t.get("launchCwd") or t.get("cwd"),
                          "identity": idents.get((a or {}).get("accountId")) or t.get("identity"),
                          "wsl": wsl_distro})
            out.append(e)
        return out

    def _merged(self, tabs):
        # not yet resumed from last time: keep them for the next start too
        keys = {x["key"] for x in tabs}
        return tabs + [r for r in self.restorable if r["key"] not in keys]

    def _save(self, tabs):
        os.makedirs(agentscan.DATA_DIR, exist_ok=True)
        tmp = PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"savedAt": int(time.time() * 1000), "tabs": tabs}, f, indent=1)
        os.replace(tmp, PATH)

    def _saver(self):
        last = None
        while not self.closing:
            time.sleep(SAVE_EVERY)
            if self.closing:
                break
            try:
                keep = self._merged(self.current_tabs())
                if keep != last:
                    with self.lock:
                        self._save(keep)
                    last = keep
            except Exception:
                pass

    def final_save(self):
        """App closing: save the open tabs before they're stopped."""
        if self.closing:
            return
        self.closing = True
        try:
            keep = self._merged(self.current_tabs())
            with self.lock:
                self._save(keep)
        except Exception:
            pass

    # ------------------------------------------------------------ the page's actions
    def _running_ids(self):
        ids = set()
        for a in self.scanner.snapshot().get("agents", []):
            ids.update(x for x in (a.get("sessionId"), a.get("resumedFrom")) if x)
        for t in self.terminals.list():
            if t.get("alive") and t.get("sessionId"):
                ids.add(t["sessionId"])
        return ids

    def listing(self, _body=None):
        run = self._running_ids()
        with self.lock:
            items = [r for r in self.restorable if not r.get("sessionId") or r["sessionId"] not in run]
        return {"tabs": items, "autoResume": bool(agentscan.load_settings().get("autoResume"))}

    def _drop(self, key):
        with self.lock:
            self.restorable[:] = [r for r in self.restorable if r["key"] != key]

    def resume(self, body):
        key = body.get("key")
        r = next((x for x in self.restorable if x["key"] == key), None)
        if not r:
            raise ValueError("that session is no longer in the list")
        if r["kind"] == "claude":
            if r.get("sessionId"):
                meta = {"kind": "claude", "sessionId": r["sessionId"], "identity": r.get("identity"),
                        "profileDir": r["configDir"]}
                res = self.scanner.launch_claude(r["cwd"], r["configDir"], ["--resume", r["sessionId"]],
                                                 r.get("title") or r["sessionId"], self.terminals, meta=meta)
                res["message"] = f"Resumed '{r.get('title')}' ({res['where']})"
            else:
                res = self.scanner.new_session(r["cwd"], r["configDir"], self.terminals, name=r.get("title"))
        else:
            extra = ["--resume", r["copilotSession"]] if r.get("copilotSession") else []
            res = self.scanner.new_session(r.get("cwd") or "~", r["profile"], self.terminals,
                                           name=r.get("title"), extra_args=extra)
            if res.get("terminalId") and r.get("title"):
                try:
                    self.terminals.get(res["terminalId"]).title = r["title"]
                except ValueError:
                    pass
            if r.get("copilotSession"):
                res["message"] = f"Resumed Copilot session '{r.get('title')}' ({res.get('where')})"
        self._drop(key)
        return res

    def dismiss(self, body):
        if body.get("all"):
            with self.lock:
                self.restorable.clear()
        else:
            self._drop(body.get("key"))
        return {"ok": True}
