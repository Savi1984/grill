"""In-app terminals: run `claude` (or any CLI, including `wsl.exe ... claude`) in a Windows pseudo-console
(ConPTY via pywinpty) and stream it to xterm.js in the app window.

Output goes to the page over Server-Sent Events (one stream for all tabs), keystrokes come back as POSTs. Each terminal keeps a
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
import uuid

import winos

try:
    from winpty import PtyProcess
except ImportError:  # reported in Settings -> Requirements
    PtyProcess = None

SCROLLBACK_CHARS = 400_000


class Stream:
    """One page's output stream, shared by all its tabs. Browsers allow only 6 connections per server, so one
    stream per tab froze the whole page (typing included) once 6 sessions were open."""

    def __init__(self, sid):
        self.id = sid
        self._q = queue.Queue()
        self._channels: dict[str, _Channel] = {}
        self._lock = threading.Lock()
        self._closed = False

    def watch(self, term):
        """Send the terminal's scrollback, then its live output (and its exit). Watching again starts over."""
        with self._lock:
            if self._closed:
                raise ValueError("unknown stream")
            old = self._channels.pop(term.id, None)
            if old:
                old.term.unsubscribe(old)
            ch = self._channels[term.id] = _Channel(self._q, term)
            term.subscribe(ch)

    def read(self, timeout):
        """Everything queued, as [tid, kind, data] in order per terminal, with each terminal's consecutive
        output merged. Empty list after `timeout` seconds without output."""
        try:
            items = [self._q.get(timeout=timeout)]
        except queue.Empty:
            return []
        for _ in range(self._q.qsize()):
            try:
                items.append(self._q.get_nowait())
            except queue.Empty:
                break
        out, last = [], {}
        for tid, kind, data in items:
            prev = last.get(tid)
            if kind == "data" and prev and prev[1] == "data":
                prev[2].append(data)
            else:
                last[tid] = [tid, kind, [data] if kind == "data" else data]
                out.append(last[tid])
        return [(tid, kind, "".join(data) if kind == "data" else data) for tid, kind, data in out]

    def close(self):
        with self._lock:
            self._closed = True
            channels = list(self._channels.values())
            self._channels.clear()
        for ch in channels:
            ch.term.unsubscribe(ch)

    def forget(self, tid):
        """The terminal ended: don't keep it (and its scrollback) in memory."""
        with self._lock:
            ch = self._channels.pop(tid, None)
        if ch:
            ch.term.unsubscribe(ch)


class _Channel:
    def __init__(self, q, term):
        self._q, self.term = q, term

    def put(self, kind, data):
        self._q.put((self.term.id, kind, data))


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
        self._subs: list[_Channel] = []
        self._ended = False      # the exit event went out (set under _lock)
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
                for ch in self._subs:  # under the lock, so a new subscriber's replay and live output can't mix
                    ch.put("data", data)
        self.alive = False
        try:
            self.pty.wait()
        except Exception:
            pass
        self.exit_code = self.pty.exitstatus
        with self._lock:
            self._ended = True
            subs = list(self._subs)
        for ch in subs:
            ch.put("exit", self.exit_code)

    def subscribe(self, ch):
        with self._lock:
            ch.put("replay", "".join(self._buf))
            if self._ended:
                ch.put("exit", self.exit_code)
            else:
                self._subs.append(ch)

    def unsubscribe(self, ch):
        with self._lock:
            if ch in self._subs:
                self._subs.remove(ch)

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
        self._streams: dict[str, Stream] = {}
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

    def open_stream(self) -> Stream:
        s = Stream(uuid.uuid4().hex)
        with self._lock:
            self._streams[s.id] = s
        return s

    def close_stream(self, s):
        with self._lock:
            self._streams.pop(s.id, None)
        s.close()

    def watch(self, tid, stream_id):
        s = self._streams.get(stream_id)
        if not s:
            raise ValueError("unknown stream")
        s.watch(self.get(tid))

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
