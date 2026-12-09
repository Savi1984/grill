#!/usr/bin/env python3
"""Export Claude Code sessions (*.jsonl) into the vault as markdown.

Sources (top-level session files only, sub-agent transcripts are skipped):
  - ~/.claude/projects/<project>/<session>.jsonl (the default Claude account); in WSL also
    /mnt/c/Users/<user>/.claude/projects (the Windows side's default account)
Override with CLAUDE_SESSION_DIRS (colon-separated; set from vault.json / sessions.json "sessionDirs",
e.g. ~/.claude-work/projects for the Work account's vault). An empty value imports nothing.

Output: Imports/ClaudeCodeSessions/<project>/<session>.md, the same layout and
"## User / ## Assistant (timestamp)" shape as the original exports, plus
frontmatter. Secrets are masked (redact.py). Thinking blocks and system
reminders are dropped. Sessions touched in the last --idle minutes are left
for the next run so a live session isn't re-exported on every pass.

Usage:  python import_sessions.py [--idle 10] [--all] [--dry-run] [--only <substr>]
"""
import argparse, glob, json, os, re, sys, time
from pathlib import Path
import import_common as IC
from redact import redact

OUT = IC.IMPORTS / "ClaudeCodeSessions"
try:
    IN_WSL = "microsoft" in Path("/proc/version").read_text().lower()
except OSError:
    IN_WSL = False
STATE = "import_sessions"

REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>\s*", re.S)
CMD_TAGS = re.compile(r"</?(?:command-name|command-message|command-args|local-command-stdout|local-command-stderr|local-command-caveat)>")


def source_dirs():
    env = os.environ.get("CLAUDE_SESSION_DIRS")
    if env is not None:
        dirs = [Path(os.path.expanduser(p)) for p in env.split(":") if p]
    else:
        dirs = [Path.home() / ".claude" / "projects"]
        if IN_WSL:  # also the Windows side's default Claude account (/mnt/c/Users/<you>/.claude)
            for p in sorted(glob.glob("/mnt/c/Users/*/.claude/projects")):
                if not any(x in p for x in ("/Public/", "/Default/", "/All Users/")):
                    dirs.append(Path(p))
    return [d for d in dirs if d.is_dir()]


def clean_user_text(s: str) -> str:
    s = REMINDER.sub("", s)
    s = CMD_TAGS.sub("", s)
    return s.strip()


def result_text(content) -> str:
    if isinstance(content, str):
        return content
    parts = []
    for b in content or []:
        if b.get("type") == "text":
            parts.append(b.get("text", ""))
        elif b.get("type") == "image":
            parts.append("[image]")
        else:
            parts.append(f"[{b.get('type')}]")
    return "\n".join(parts)


def render(jsonl: Path, project: str):
    """Return (markdown, meta) for one session file, or (None, meta) if it has no conversation."""
    sections, seen = [], set()
    meta = {"title": None, "cwd": None, "branch": None, "first": None, "last": None, "first_prompt": None}
    with jsonl.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                o = json.loads(line)
            except ValueError:
                continue
            t = o.get("type")
            if t == "ai-title" and o.get("aiTitle"):
                meta["title"] = o["aiTitle"]
                continue
            if t not in ("user", "assistant") or o.get("isSidechain") or o.get("isMeta"):
                continue
            uid = o.get("uuid")
            if uid in seen:            # resumed / compacted sessions can repeat entries
                continue
            seen.add(uid)
            ts = o.get("timestamp", "")
            meta["cwd"] = meta["cwd"] or o.get("cwd")
            meta["branch"] = o.get("gitBranch") or meta["branch"]
            content = (o.get("message") or {}).get("content")
            blocks = [{"type": "text", "text": content}] if isinstance(content, str) else (content or [])
            for b in blocks:
                bt = b.get("type")
                if t == "user":
                    if bt == "text":
                        txt = clean_user_text(b.get("text", ""))
                        if not txt:
                            continue
                        txt = IC.scrub(txt)
                        meta["first_prompt"] = meta["first_prompt"] or txt
                        body = txt
                    elif bt == "tool_result":
                        body = IC.tool_result(result_text(b.get("content")))
                    elif bt == "image":
                        body = "*[image]*"
                    else:
                        continue
                    sections.append(f"## User ({ts})\n\n{body}")
                else:
                    if bt == "text" and b.get("text", "").strip():
                        body = IC.scrub(b["text"].strip())
                    elif bt == "tool_use":
                        body = IC.tool_call(b.get("name", "?"), b.get("input", {}))
                    else:              # thinking, redacted_thinking, etc.
                        continue
                    sections.append(f"## Assistant ({ts})\n\n{body}")
                meta["first"] = meta["first"] or ts
                meta["last"] = ts or meta["last"]
    if not sections:
        return None, meta
    title = meta["title"] or (meta["first_prompt"] or "").splitlines()[0][:80] or jsonl.stem
    fm = IC.frontmatter({
        "type": "claude-code-session",
        "title": title,
        "session_id": jsonl.stem,
        "project": project,
        "cwd": meta["cwd"],
        "git_branch": meta["branch"],
        "started": meta["first"],
        "updated": meta["last"],
        "source": ("windows" if str(jsonl).startswith("/mnt/") else "wsl") if IN_WSL else
                  ("mac" if sys.platform == "darwin" else "linux"),
        "account": jsonl.parents[2].name,  # the config folder: .claude, .claude-work, ...
    })
    doc = f"{fm}\n# Claude Code session — {title}\n\n" + "\n\n".join(sections) + "\n"
    return doc, meta


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--idle", type=float, default=10, help="skip sessions modified within N minutes")
    ap.add_argument("--all", action="store_true", help="re-render everything, ignoring saved state")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only", help="only sessions whose path contains this text")
    a = ap.parse_args()

    state = {} if a.all else IC.load_state(STATE)
    now = time.time()
    stats = dict(scanned=0, written=0, unchanged=0, active=0, empty=0, redactions=0)
    for d in source_dirs():
        for jsonl in sorted(d.glob("*/*.jsonl")):
            if a.only and a.only not in str(jsonl):
                continue
            stats["scanned"] += 1
            st = jsonl.stat()
            key, sig = str(jsonl), [st.st_mtime_ns, st.st_size]
            if state.get(key) == sig:
                stats["unchanged"] += 1
                continue
            if now - st.st_mtime < a.idle * 60:
                stats["active"] += 1
                continue
            project = jsonl.parent.name
            IC.REDACTIONS = 0
            doc, _ = render(jsonl, project)
            if doc is None:
                stats["empty"] += 1
                state[key] = sig
                continue
            doc, n2 = redact(doc)          # final safety pass (frontmatter/title)
            n = IC.REDACTIONS + n2
            stats["redactions"] += n
            out = OUT / project / f"{jsonl.stem}.md"
            if a.dry_run:
                print(f"  would write {out.relative_to(IC.IMPORTS)}  ({len(doc)//1024} KB, {n} redactions)")
                stats["written"] += 1
                continue
            if IC.write_if_changed(out, doc):
                stats["written"] += 1
                print(f"  wrote {out.relative_to(IC.IMPORTS)}  ({len(doc)//1024} KB, {n} redactions)")
            else:
                stats["unchanged"] += 1
            state[key] = sig
    if not a.dry_run:
        IC.save_state(STATE, state)
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} import_sessions: " +
          " ".join(f"{k}={v}" for k, v in stats.items()))


if __name__ == "__main__":
    sys.exit(main())
