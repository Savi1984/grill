#!/usr/bin/env python3
"""Report which Resources/Wiki pages are stale.

A wiki page lists the notes it was synthesized from in YAML frontmatter:

    ---
    sources:
      - Imports/Chats/some-note.md
      - Projects/Some Project.md
    built: 2026-11-16T10:00:00
    ---

A page is STALE if any source file's mtime is newer than the page's `built`
timestamp (or newer than the page file mtime if `built` is absent), or if a
listed source no longer exists.
"""
import sys, datetime as dt
from pathlib import Path
import yaml
import config as C

WIKI = C.VAULT / "Resources" / "Wiki"


def parse_frontmatter(text):
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end == -1:
        return {}, text
    try:
        fm = yaml.safe_load(text[3:end]) or {}
    except Exception:
        fm = {}
    return fm, text[end + 4:]


def main():
    if not WIKI.exists():
        print(f"no wiki dir yet: {WIKI}"); return
    pages = sorted(WIKI.glob("*.md"))
    pages = [p for p in pages if p.name != "_index.md"]
    if not pages:
        print("no wiki pages yet. Build one with:  /wiki-builder <topic>"); return
    stale, fresh = [], []
    for page in pages:
        fm, _ = parse_frontmatter(page.read_text(encoding="utf-8", errors="replace"))
        sources = fm.get("sources") or []
        built = fm.get("built")
        if isinstance(built, (dt.datetime, dt.date)):
            built_ts = dt.datetime.fromisoformat(str(built)).timestamp() \
                if not isinstance(built, dt.datetime) else built.timestamp()
        else:
            built_ts = page.stat().st_mtime
        reasons = []
        for s in sources:
            sp = (C.VAULT / s)
            if not sp.exists():
                reasons.append(f"missing source: {s}")
            elif sp.stat().st_mtime > built_ts:
                reasons.append(f"changed: {s}")
        (stale if reasons else fresh).append((page.name, reasons))
    print(f"Wiki pages: {len(pages)}  fresh={len(fresh)}  stale={len(stale)}\n")
    for name, reasons in stale:
        print(f"STALE  {name}")
        for r in reasons[:6]:
            print(f"        - {r}")
    if not stale:
        print("All wiki pages are up to date.")


if __name__ == "__main__":
    main()
