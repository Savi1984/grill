#!/usr/bin/env python3
"""Import Claude Desktop / claude.ai chats from a data export into the vault.

Claude Desktop chats live on Anthropic's servers, so they can only come out via
claude.ai -> Settings -> Privacy -> Export data (emailed zip). Drop that zip
(or a conversations.json) into ClaudeVault/Downloads/ and run this script; the
watcher loop in run-watcher.sh also runs it.

Output: Imports/Chats/<slug>-<uuid8>.md in the same format as the original
import (frontmatter type "claude-chat-import", "## Human / ## Assistant (ts)").
A conversation already in the vault is matched by source_uuid and rewritten
only if its updated_at changed. Secrets are masked (redact.py).

Usage:  python import_chats.py [--all] [--dry-run] [files...]
"""
import argparse, io, json, re, sys, time, zipfile
from pathlib import Path
import import_common as IC
import config as C
from redact import redact

OUT = IC.IMPORTS / "Chats"
DOWNLOADS = C.CLAUDEVAULT / "Downloads"
STATE = "import_chats"
SRC_UUID = re.compile(r'^source_uuid:\s*"([^"]+)"', re.M)
UPD = re.compile(r'^updated_at:\s*"([^"]+)"', re.M)


def slugify(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")
    return (s[:63].rstrip("-")) or "untitled-chat"


def existing_index():
    idx = {}
    for f in OUT.glob("*.md"):
        head = f.read_text(encoding="utf-8", errors="replace")[:1000]
        m = SRC_UUID.search(head)
        if m:
            u = UPD.search(head)
            idx[m.group(1)] = (f, u.group(1) if u else None)
    return idx


def load_conversations(path: Path):
    """Yield conversation lists from a zip (any member named conversations.json) or a .json file."""
    if path.suffix == ".zip":
        with zipfile.ZipFile(path) as z:
            for n in z.namelist():
                if n.rsplit("/", 1)[-1] == "conversations.json":
                    yield json.load(z.open(n))
    elif path.name.endswith(".json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list) and data and "chat_messages" in data[0]:
            yield data


def render_message(m) -> str:
    parts = []
    for b in m.get("content") or []:
        t = b.get("type")
        if t == "text" and b.get("text", "").strip():
            parts.append(IC.scrub(b["text"].strip()))
        elif t == "tool_use":
            parts.append(IC.tool_call(b.get("name", "?"), b.get("input", {})))
        elif t == "tool_result":
            c = b.get("content")
            txt = c if isinstance(c, str) else "\n".join(
                x.get("text", "") for x in (c or []) if x.get("type") == "text")
            parts.append(IC.tool_result(txt))
        elif t == "image":
            parts.append("*[image]*")
        elif t == "document":
            parts.append(f"*[document: {b.get('name') or b.get('title') or 'attachment'}]*")
        # thinking / injected_prompt_block: skipped
    if not parts and (m.get("text") or "").strip():
        parts.append(IC.scrub(m["text"].strip()))
    names = [f.get("file_name") for f in (m.get("files") or []) + (m.get("attachments") or []) if f.get("file_name")]
    if names:
        parts.append("*Attached: " + ", ".join(names) + "*")
    return "\n\n".join(parts)


def render(conv) -> str:
    fm = IC.frontmatter({
        "type": "claude-chat-import",
        "source_uuid": conv["uuid"],
        "created_at": conv.get("created_at"),
        "updated_at": conv.get("updated_at"),
    })
    out = [f"{fm}\n# {conv.get('name') or 'Untitled chat'}"]
    for m in conv.get("chat_messages") or []:
        who = "Human" if m.get("sender") == "human" else "Assistant"
        body = render_message(m)
        if body:
            out.append(f"## {who} ({m.get('created_at', '')})\n\n{body}")
    return "\n\n".join(out) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="*", type=Path, help="export zips / conversations.json (default: Downloads/)")
    ap.add_argument("--all", action="store_true", help="reprocess inputs already seen")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    inputs = a.files or sorted(list(DOWNLOADS.glob("*.zip")) + list(DOWNLOADS.glob("*.json")))
    state = {} if a.all else IC.load_state(STATE)
    stats = dict(inputs=0, conversations=0, new=0, updated=0, unchanged=0, redactions=0)
    idx = None
    for p in inputs:
        st = p.stat()
        sig = [st.st_mtime_ns, st.st_size]
        if state.get(str(p)) == sig:
            continue
        found = False
        for convs in load_conversations(p):
            found = True
            idx = idx if idx is not None else existing_index()
            for conv in convs:
                stats["conversations"] += 1
                prev = idx.get(conv["uuid"])
                if prev and prev[1] == conv.get("updated_at") and not a.all:
                    stats["unchanged"] += 1
                    continue
                IC.REDACTIONS = 0
                doc = render(conv)
                doc, n2 = redact(doc)
                n = IC.REDACTIONS + n2
                stats["redactions"] += n
                target = prev[0] if prev else OUT / f"{slugify(conv.get('name'))}-{conv['uuid'][:8]}.md"
                if prev:   # keep the "Related notes" block the old auto-linker appended
                    old = prev[0].read_text(encoding="utf-8", errors="replace")
                    k = old.find("\n<!-- auto-links -->")
                    if k != -1:
                        doc = doc.rstrip("\n") + "\n" + old[k:]
                if a.dry_run:
                    print(f"  would {'update' if prev else 'add'} {target.name} ({n} redactions)")
                    stats["updated" if prev else "new"] += 1
                    continue
                if IC.write_if_changed(target, doc):
                    stats["updated" if prev else "new"] += 1
                    print(f"  {'updated' if prev else 'added'} {target.name} ({n} redactions)")
                    idx[conv["uuid"]] = (target, conv.get("updated_at"))
                else:
                    stats["unchanged"] += 1
        if found:
            stats["inputs"] += 1
        if not a.dry_run:
            state[str(p)] = sig     # remember non-export files too, so they aren't re-opened every run
    if not a.dry_run:
        IC.save_state(STATE, state)
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} import_chats: " + " ".join(f"{k}={v}" for k, v in stats.items()))


if __name__ == "__main__":
    sys.exit(main())
