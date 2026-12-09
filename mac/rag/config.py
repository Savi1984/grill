"""Shared config + markdown chunking for the Local-RAG-Win vault.

The RAG machinery lives in ClaudeVault/Scripts/ (this folder). The vault of
notes it indexes is the sibling folder ClaudeVault/Local-RAG-Win/.
"""
from pathlib import Path
import os, re, hashlib

SCRIPTS_DIR = Path(__file__).resolve().parent
CLAUDEVAULT = SCRIPTS_DIR.parent
VAULT = CLAUDEVAULT / "Local-RAG-Win"
CHROMA_DIR = SCRIPTS_DIR / "chroma_db"
COLLECTION = "vault"

# Embeddings run locally via fastembed (ONNX, CPU). No server, no API keys.
EMBED_MODEL = os.environ.get("RAG_EMBED_MODEL", "BAAI/bge-small-en-v1.5")

# Stay fully offline: use the cached model instead of checking huggingface.co on every
# load, and keep Chroma telemetry off. Set before fastembed / chromadb are imported.
# To download a NEW embedding model once, run with HF_HUB_OFFLINE=0.
os.environ.setdefault("HF_HUB_OFFLINE", "1")
# Keep the downloaded model in Scripts/models. fastembed's default is /tmp/fastembed_cache,
# which gets wiped, and with HF_HUB_OFFLINE=1 it can't download it again (broke indexing 2026-11-19).
MODEL_CACHE = SCRIPTS_DIR / "models"
os.environ.setdefault("FASTEMBED_CACHE_PATH", str(MODEL_CACHE))
os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")

STATE_DIR = SCRIPTS_DIR / "state"
MCP_NAME = "local-rag-win"

# Extra vaults (e.g. Work-RAG) reuse this code, venv and model with their own notes, index, state and
# MCP name: RAG_VAULT_CONFIG=<Scripts>/vaults/<name>/vault.json (see vaults/README.md). Unset = Local-RAG-Win.
_VC = os.environ.get("RAG_VAULT_CONFIG")
if _VC:
    import json as _json
    _VP = Path(_VC).resolve()
    _CFG = _json.loads(_VP.read_text())
    VAULT = Path(_CFG["vault"])
    CHROMA_DIR = (_VP.parent / _CFG.get("chroma", "chroma_db")).resolve()
    STATE_DIR = (_VP.parent / _CFG.get("state", "state")).resolve()
    COLLECTION = _CFG.get("collection", "vault")
    MCP_NAME = _CFG.get("mcpName", MCP_NAME)
    if "sessionDirs" in _CFG:  # only these accounts' sessions go into this vault (empty list: none)
        os.environ["CLAUDE_SESSION_DIRS"] = ":".join(_CFG["sessionDirs"])
else:
    # The main vault imports ~/.claude/projects unless gRill routed other accounts here
    # (Settings > Local RAG writes Scripts/sessions.json: {"sessionDirs": [...]}).
    _SF = SCRIPTS_DIR / "sessions.json"
    if _SF.is_file():
        import json as _json
        try:
            _S = _json.loads(_SF.read_text())
            if isinstance(_S.get("sessionDirs"), list):
                os.environ.setdefault("CLAUDE_SESSION_DIRS", ":".join(_S["sessionDirs"]))
        except ValueError:
            pass

# Dirs (anywhere in the path) we never index.
EXCLUDE_DIRS = {".git", ".obsidian", "chroma_db", ".venv", "Scripts", "node_modules"}
MIN_CHUNK_CHARS = 40

def iter_markdown():
    """Yield every indexable *.md file under the vault."""
    for p in VAULT.rglob("*.md"):
        if set(p.relative_to(VAULT).parts) & EXCLUDE_DIRS:
            continue
        yield p

_heading_re = re.compile(r"^(#{1,6})\s+(.*)$")

# Target chunk size (characters). Small heading-sections are packed together up
# to TARGET; oversized sections are split into windows of ~TARGET. This keeps
# chunks dense (good retrieval) and the total chunk count manageable (fast
# indexing) instead of exploding chat exports into thousands of tiny fragments.
TARGET_CHARS = 1200
MAX_CHARS = 1800


def _split_sections(text: str):
    """First pass: raw (heading_path, body) sections split on markdown headings."""
    sections, stack, cur_head, buf = [], [], "", []

    def flush():
        body = "\n".join(buf).strip()
        if body:
            sections.append((cur_head, body))

    for ln in text.splitlines():
        m = _heading_re.match(ln)
        if m:
            flush(); buf = []
            level, title = len(m.group(1)), m.group(2).strip()
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title))
            cur_head = " > ".join(t for _, t in stack)
        else:
            buf.append(ln)
    flush()
    return sections


def _split_big(body: str, limit: int):
    """Split an oversized section body into <=limit-char windows on paragraph
    (then line) boundaries, so no single chunk is pathologically large."""
    if len(body) <= limit:
        return [body]
    out, cur = [], ""
    for para in re.split(r"\n\s*\n", body):
        if len(para) > limit:                      # very long paragraph -> by lines
            for ln in para.splitlines():
                if len(cur) + len(ln) + 1 > limit and cur:
                    out.append(cur.strip()); cur = ""
                cur += ln + "\n"
            continue
        if len(cur) + len(para) + 2 > limit and cur:
            out.append(cur.strip()); cur = ""
        cur += para + "\n\n"
    if cur.strip():
        out.append(cur.strip())
    return out


def chunk_by_heading(text: str):
    """Chunk a markdown doc into dense (heading_path, body) chunks.

    Heading sections are the unit, but consecutive small sections are packed
    together up to TARGET_CHARS and sections larger than MAX_CHARS are windowed.
    heading_path is the breadcrumb of enclosing headings (first section in a
    packed group), e.g. 'Topic > Subtopic'.
    """
    sections = _split_sections(text)
    chunks = []
    pack_head, pack_body = None, ""

    def flush_pack():
        nonlocal pack_head, pack_body
        b = pack_body.strip()
        if b and (len(b) >= MIN_CHUNK_CHARS or pack_head):
            chunks.append((pack_head or "", b))
        pack_head, pack_body = None, ""

    for head, body in sections:
        if len(body) > MAX_CHARS:
            flush_pack()
            for piece in _split_big(body, TARGET_CHARS):
                chunks.append((head, piece))
            continue
        if pack_body and len(pack_body) + len(body) + 2 > TARGET_CHARS:
            flush_pack()
        if pack_head is None:
            pack_head = head
        pack_body += (("\n\n" + body) if pack_body else body)
    flush_pack()
    return [(h, b) for h, b in chunks if b.strip()]

def chunk_id(path_rel: str, idx: int) -> str:
    return hashlib.sha1(f"{path_rel}::{idx}".encode()).hexdigest()
