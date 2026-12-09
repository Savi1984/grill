"""In-app terminals: run `claude` (or any CLI, including `wsl.exe ... claude`) in a Windows pseudo-console
(ConPTY via pywinpty) and stream it to xterm.js in the app window.

Output goes to the page over Server-Sent Events, keystrokes come back as POSTs. Each terminal keeps a
scrollback buffer, so a tab re-opened after a page reload replays what was on screen.

Same API as the Mac version (Unix pty): create / get / close / list / by_pid / shutdown, and per terminal
write / resize / subscribe / output_since / kill.
"""
from __future__ import annotations

import itertools
import os
import queue
import threading
import time

import winos

try:
    from winpty import PtyProcess
except ImportError:  # reported in Settings -> Requirements
    PtyProcess = None

SCROLLBACK_CHARS = 400_000


class Terminal:
    def __init__(self, tid, argv, cwd, env, title, meta, rows=32, cols=120):
        self.id = tid
        self.title = title
        self.cwd = cwd
        self.meta = meta  # e.g. {"kind": "claude", "sessionId": ..., "profileDir": ..., "accountId": ...}
        self.created = int(time.time() * 1000)
        self.exit_code = None
        self.alive = True
        self._buf = []
        self._buf_len = 0
        self._total = 0          # characters received since start (the buffer drops old ones)
        self.rows, self.cols = rows, cols
        self._subs: list[queue.Queue] = []
        self._lock = threading.Lock()
        self.pty = PtyProcess.spawn(argv, cwd=cwd, env=env, dimensions=(rows, cols))
        self.pid = self.pty.pid
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        while True:
            try:
                data = self.pty.read(65536)
            except EOFError:
                break
            except Exception:
                break
            if not data:
                if not self.pty.isalive():
                    break
                time.sleep(0.01)
                continue
            with self._lock:
                self._buf.append(data)
                self._buf_len += len(data)
                self._total += len(data)
                while self._buf_len > SCROLLBACK_CHARS and len(self._buf) > 1:
                    self._buf_len -= len(self._buf.pop(0))
                subs = list(self._subs)
            for q in subs:
                q.put(("data", data))
        self.alive = False
        try:
            self.pty.wait()
        except Exception:
            pass
        self.exit_code = self.pty.exitstatus
        with self._lock:
            subs = list(self._subs)
        for q in subs:
            q.put(("exit", self.exit_code))

    def subscribe(self):
        q = queue.Queue()
        with self._lock:
            replay = "".join(self._buf)
            self._subs.append(q)
        return q, replay

    def unsubscribe(self, q):
        with self._lock:
            if q in self._subs:
                self._subs.remove(q)

    def write(self, data):
        if self.alive:
            try:
                self.pty.write(data)
            except Exception:
                pass

    def output_since(self, total):
        """(new output since `total`, current total, whole) - whole=True when that point was already dropped
        from the scrollback (or total is 0) and the returned text is the whole buffer instead."""
        with self._lock:
            missing = self._total - total
            if total and 0 <= missing <= self._buf_len:
                joined = "".join(self._buf)
                return joined[len(joined) - missing:] if missing else "", self._total, False
            return "".join(self._buf), self._total, True

    def resize(self, rows, cols):
        if self.alive:
            try:
                self.rows, self.cols = max(5, min(500, rows)), max(20, min(1000, cols))
                self.pty.setwinsize(self.rows, self.cols)
            except Exception:
                pass

    def kill(self):
        if self.alive:
            # the whole tree (claude spawns shells / MCP servers; wsl.exe ends its Linux side with it)
            winos.kill_tree(self.pid)
            try:
                self.pty.terminate(force=True)
            except Exception:
                pass

    def info(self):
        return {"id": self.id, "title": self.title, "cwd": self.cwd, "pid": self.pid, "alive": self.alive,
                "exitCode": self.exit_code, "created": self.created, **self.meta}


class TerminalManager:
    def __init__(self):
        self._terms: dict[str, Terminal] = {}
        self._ids = itertools.count(1)
        self._lock = threading.Lock()
        self.before_shutdown = []  # callbacks run before the terminals are stopped (restore.py saves tabs)

    @property
    def available(self):
        return PtyProcess is not None

    def create(self, argv, cwd, env, title, meta=None, rows=32, cols=120):
        if PtyProcess is None:
            raise ValueError("In-app terminals need pywinpty:  python -m pip install --user pywinpty")
        if not os.path.isdir(cwd or ""):
            raise ValueError(f"folder not found: {cwd}")
        tid = f"t{next(self._ids)}"
        term = Terminal(tid, argv, cwd, env, title, meta or {}, rows, cols)
        with self._lock:
            self._terms[tid] = term
        return term

    def get(self, tid) -> Terminal:
        t = self._terms.get(tid)
        if not t:
            raise ValueError("unknown terminal")
        return t

    def close(self, tid):
        t = self.get(tid)
        t.kill()
        with self._lock:
            self._terms.pop(tid, None)

    def list(self):
        with self._lock:
            return [t.info() for t in self._terms.values()]

    def by_pid(self):
        with self._lock:
            return {t.pid: t.id for t in self._terms.values() if t.alive}

    def shutdown(self):
        for fn in self.before_shutdown:
            try:
                fn()
            except Exception:
                pass
        # stop them all at once (taskkill can take a moment each), not one after another
        stoppers = [threading.Thread(target=t.kill, daemon=True) for t in list(self._terms.values())]
        for th in stoppers:
            th.start()
        for th in stoppers:
            th.join(timeout=3)
