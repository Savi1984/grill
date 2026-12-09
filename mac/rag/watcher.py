#!/usr/bin/env python3
"""Watch the vault and re-embed notes automatically when they change.

Run in the foreground:   python watcher.py
Debounces rapid saves; handles create/modify/move/delete of *.md files.
"""
import time, threading
from pathlib import Path
from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler
import index as IDX
import config as C

DEBOUNCE = 1.5  # seconds


class Handler(FileSystemEventHandler):
    def __init__(self):
        self.coll = IDX.get_collection()
        self._pending = {}
        self._lock = threading.Lock()

    def _indexable(self, path):
        p = Path(path)
        if p.suffix.lower() != ".md":
            return False
        try:
            rel = p.resolve().relative_to(C.VAULT)
        except ValueError:
            return False
        return not (set(rel.parts) & C.EXCLUDE_DIRS)

    def _schedule(self, path):
        with self._lock:
            self._pending[str(path)] = time.time() + DEBOUNCE

    def on_created(self, e):
        if not e.is_directory and self._indexable(e.src_path): self._schedule(e.src_path)
    def on_modified(self, e):
        if not e.is_directory and self._indexable(e.src_path): self._schedule(e.src_path)
    def on_moved(self, e):
        if not e.is_directory:
            try: IDX.remove_file(self.coll, Path(e.src_path))
            except Exception: pass
            if self._indexable(e.dest_path): self._schedule(e.dest_path)
    def on_deleted(self, e):
        if not e.is_directory and Path(e.src_path).suffix.lower() == ".md":
            try:
                IDX.remove_file(self.coll, Path(e.src_path))
                print(f"  - removed {e.src_path}")
            except Exception: pass

    def flush_loop(self):
        while True:
            time.sleep(0.5)
            now = time.time(); due = []
            with self._lock:
                for p, t in list(self._pending.items()):
                    if now >= t:
                        due.append(p); del self._pending[p]
            for p in due:
                fp = Path(p)
                if not fp.exists():
                    continue
                try:
                    n = IDX.index_file(self.coll, fp.resolve(), force=True)
                    if n >= 0:
                        print(f"  ~ reindexed {fp.relative_to(C.VAULT)} ({n} chunks)")
                except Exception as ex:
                    print(f"  !! {p}: {ex}")


def main():
    print(f"watching {C.VAULT}  (Ctrl-C to stop)")
    h = Handler()
    threading.Thread(target=h.flush_loop, daemon=True).start()
    obs = Observer()
    obs.schedule(h, str(C.VAULT), recursive=True)
    obs.start()
    try:
        while True: time.sleep(1)
    except KeyboardInterrupt:
        obs.stop()
    obs.join()


if __name__ == "__main__":
    main()
