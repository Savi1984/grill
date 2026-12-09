"""Shared helpers for the vault importers (import_sessions.py, import_chats.py)."""
import json, os, re
from pathlib import Path
import config as C
from redact import redact

REDACTIONS = 0      # running count, reset by callers per document


def scrub(text: str) -> str:
    """Redact BEFORE any truncation, so a secret is never cut into an unrecognisable fragment."""
    global REDACTIONS
    out, n = redact(text)
    REDACTIONS += n
    return out

IMPORTS = C.VAULT / "Imports"
STATE_DIR = C.STATE_DIR

CALL_MAX = 500      # chars of tool-call input kept (matches the original exports)
RESULT_MAX = 4000   # chars of tool-result output kept


def truncate(s: str, limit: int) -> str:
    if len(s) <= limit:
        return s
    return s[:limit] + f"\n...[truncated, {len(s) - limit} more characters]"


def fenced(body: str) -> str:
    """Code-fence body with a fence longer than any backtick run inside it."""
    longest = max((len(m) for m in re.findall(r"`+", body)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}\n{body}\n{fence}"


def tool_call(name: str, args) -> str:
    raw = json.dumps(args, ensure_ascii=False) if not isinstance(args, str) else args
    raw = truncate(scrub(raw), CALL_MAX).replace("\n...[truncated", " ...[truncated")
    longest = max((len(m) for m in re.findall(r"`+", raw)), default=0)
    tick = "`" * (longest + 1)
    pad = " " if raw.startswith("`") or raw.endswith("`") else ""
    return f"**[tool call: {name}]** {tick}{pad}{raw}{pad}{tick}"


def tool_result(text: str) -> str:
    return "**[tool result]**\n" + fenced(truncate(scrub(text.rstrip()), RESULT_MAX))


def q(v) -> str:
    """YAML-safe scalar (JSON string quoting is valid YAML)."""
    return json.dumps("" if v is None else str(v), ensure_ascii=False)


def frontmatter(fields: dict) -> str:
    lines = ["---"]
    for k, v in fields.items():
        if v is None or v == "":
            continue
        lines.append(f"{k}: {v if isinstance(v, (int, float)) else q(v)}")
    lines.append("---")
    return "\n".join(lines)


def write_if_changed(path: Path, text: str) -> bool:
    """Atomically write text; skip (return False) when the file already has it."""
    if path.exists() and path.read_text(encoding="utf-8", errors="replace") == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")   # .tmp is not *.md, so the watcher ignores it
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return True


def load_state(name: str) -> dict:
    p = STATE_DIR / f"{name}.json"
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return {}


def save_state(name: str, state: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    p = STATE_DIR / f"{name}.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True))
    os.replace(tmp, p)
