"""In-app terminals: run `claude` (or any CLI) in a Unix pseudo-terminal and stream it to xterm.js in the
app window.

Output goes to the page over Server-Sent Events, keystrokes come back as POSTs. Each terminal keeps a
scrollback buffer, so a tab re-opened after a page reload replays what was on screen.

Same API as the Windows version (pywinpty / ConPTY): create / get / close / list / by_pid / shutdown, and
per terminal write / resize / subscribe / kill. Uses only the standard library (pty.fork, which makes the
child a session leader with the pty as its controlling terminal, like a real terminal does).
"""
from __future__ import annotations

import codecs
import errno
import fcntl
import itertools
import os
import pty
import queue
import resource
import select
import signal
import struct
import termios
import threading
import time
import warnings

import macos

SCROLLBACK_CHARS = 400_000


def _set_size(fd, rows, cols):
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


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
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        max_fd = min(resource.getrlimit(resource.RLIMIT_NOFILE)[0], 4096)
        with warnings.catch_warnings():  # fork() in a threaded process: the child only execs
            warnings.simplefilter("ignore", DeprecationWarning)
            pid, fd = pty.fork()
        if pid == 0:  # child
            try:
                _set_size(0, rows, cols)
                os.closerange(3, max_fd)
                os.chdir(cwd)
                os.execve(argv[0], argv, env)
            except BaseException as e:  # noqa: BLE001 - report in the tab, never return into the parent's code
                os.write(2, f"\r\nCouldn't start {argv[0]}: {e}\r\n".encode())
            finally:
                os._exit(127)
        self.pid = pid
        self.fd = fd
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        while True:
            try:
                r, _, _ = select.select([self.fd], [], [], 1.0)
                if not r:
                    if self._exited():
                        break
                    continue
                raw = os.read(self.fd, 65536)
            except OSError as e:  # EIO: the child closed the pty (exited)
                if e.errno not in (errno.EIO, errno.EBADF, errno.EINTR):
                    pass
                if e.errno == errno.EINTR:
                    continue
                break
            if not raw:
                break
            data = self._decoder.decode(raw)
            if not data:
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
        self._wait()
        try:
            os.close(self.fd)
        except OSError:
            pass
        with self._lock:
            subs = list(self._subs)
        for q in subs:
            q.put(("exit", self.exit_code))

    def _exited(self):
        try:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
        except ChildProcessError:
            return True
        if pid:
            self.exit_code = os.waitstatus_to_exitcode(status) if hasattr(os, "waitstatus_to_exitcode") else status >> 8
            return True
        return False

    def _wait(self):
        if self.exit_code is not None:
            return
        for _ in range(50):
            if self._exited():
                return
            time.sleep(0.1)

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
            b = data.encode("utf-8")
            while b:
                try:
                    n = os.write(self.fd, b)
                except BlockingIOError:
                    time.sleep(0.01)
                    continue
                except OSError:
                    return
                b = b[n:]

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
                _set_size(self.fd, self.rows, self.cols)
                os.killpg(os.getpgid(self.pid), signal.SIGWINCH)
            except OSError:
                pass

    def kill(self):
        if self.alive:
            # the whole tree (claude spawns shells / MCP servers), then hang up the pty
            macos.kill_tree(self.pid, signal.SIGTERM, grace=1.5)
            try:
                os.killpg(self.pid, signal.SIGHUP)
            except OSError:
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
        return True

    def create(self, argv, cwd, env, title, meta=None, rows=32, cols=120):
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
        # stop them all at once (each may wait up to 1.5 s for its processes to exit), not one after another
        stoppers = [threading.Thread(target=t.kill, daemon=True) for t in list(self._terms.values())]
        for th in stoppers:
            th.start()
        for th in stoppers:
            th.join(timeout=3)
