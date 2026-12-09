# ClaudeVault / Scripts — Local RAG pipeline

Fully-local retrieval-augmented-search over the **Local-RAG-Win** vault
(Obsidian/PARA notes + imported Claude chat & Claude Code session exports).
No cloud APIs, no API keys. Embeddings run on CPU via **fastembed** (ONNX);
the vector store is a local **Chroma** database in `chroma_db/`.

macOS build: installed to `~/ClaudeVault/Scripts` by gRill's `./install.sh --rag`, which
also creates the venv, downloads the embedding model and sets up the launchd watchers.

## Layout

```
ClaudeVault/
├─ Local-RAG-Win/        # the vault of notes (indexed)
├─ Downloads/            # raw Claude export zips (not indexed)
└─ Scripts/              # THIS folder — the pipeline
   ├─ config.py          # paths + markdown chunking (chunk by heading)
   ├─ index.py           # build/update index, ad-hoc query  (core module)
   ├─ watcher.py         # auto re-embed notes on save
   ├─ wiki_status.py     # report stale Resources/Wiki pages
   ├─ server.py          # local-rag-win MCP server (search_vault tool)
   ├─ import_sessions.py # Claude Code sessions (~/.claude, or sessionDirs) -> Imports/ClaudeCodeSessions/
   ├─ import_chats.py    # Claude export zips in ../Downloads -> Imports/Chats/
   ├─ import_common.py   # shared helpers for the importers
   ├─ redact.py          # masks secrets before anything is written to the vault
   ├─ run-watcher.sh     # login entry point (launchd agent): import, catch-up index, watch
   ├─ run-vault-watcher.sh # the same for an extra vault (vaults/<name>)
   ├─ sessions.json      # optional: which accounts' sessions the main vault imports (set by gRill)
   ├─ state/             # importer bookkeeping (which inputs were already processed)
   ├─ requirements.txt
   ├─ .venv/             # isolated Python env (no sudo, no system changes)
   └─ chroma_db/         # local vector store
```

## Setup (already done, for reference)

```bash
cd ~/ClaudeVault/Scripts
python3.12 -m venv .venv            # any Python 3.10+
.venv/bin/python -m pip install -r requirements.txt
HF_HUB_OFFLINE=0 .venv/bin/python -c "import index; index.embed(['hello'])"   # the model, once
```

## Everyday commands  (run from this folder)

```bash
VPY=.venv/bin/python

$VPY index.py                 # incremental (re)index of the whole vault
$VPY index.py --rebuild       # wipe + reindex from scratch
$VPY index.py --query "..."   # ad-hoc semantic search from the terminal
$VPY index.py --stats         # how many chunks are indexed
$VPY watcher.py               # foreground auto-reindex (keep running while you edit)
$VPY wiki_status.py           # which Resources/Wiki pages are stale
$VPY import_sessions.py       # import new/changed Claude Code sessions (--dry-run, --all, --idle N)
$VPY import_chats.py          # import Claude chat export zips from ../Downloads (--dry-run, --all)
$VPY redact.py                # redaction self-test
```

## Getting new work into the vault

The watcher only indexes `.md` files inside `Local-RAG-Win/`. New Claude work gets
there through the importers, which `run-watcher.sh` runs at login and then every
20 minutes (`IMPORT_INTERVAL` seconds):

- **Claude Code sessions** are automatic. `import_sessions.py` reads
  `~/.claude/projects/*/*.jsonl` (or the `sessionDirs` of `sessions.json` / a vault's `vault.json`)
  and writes `Imports/ClaudeCodeSessions/<project>/<session>.md`. Thinking
  blocks and system reminders are dropped; tool calls/results are truncated (500 /
  4000 chars). Sessions modified in the last 10 minutes wait for the next run.
- **Claude Desktop / claude.ai chats** are stored on Anthropic's servers, so they
  need a manual export: claude.ai → Settings → Privacy → **Export data**, then save the
  emailed zip into `ClaudeVault/Downloads/`. The next run adds new conversations and
  rewrites changed ones in place (matched by `source_uuid`, keeping any
  `<!-- auto-links -->` block).
- **Secrets** (API keys, JWTs, Azure DevOps PATs, AWS keys, bearer tokens, credentials
  in URLs, `password=`/`token:` values, long random tokens) are replaced with
  `[REDACTED]` before writing. The notes imported from the old machine on 2026-11-16
  were not redacted.

Importer output is in `logs/watcher.log` (`import_sessions:` / `import_chats:` lines).

## Claude Code integration

- **MCP search** — the `local-rag-win` server exposes `search_vault` so Claude
  Code can recall your notes. Registered with:
  ```bash
  claude mcp add --scope user local-rag-win -- \
      ~/ClaudeVault/Scripts/.venv/bin/python \
      ~/ClaudeVault/Scripts/server.py
  ```
  (gRill does this for you: Settings → Local RAG. For a second account add
  `CLAUDE_CONFIG_DIR=~/.claude-work` in front.)
- **Wiki builder** — `/wiki-builder <topic>` (skill at `~/.claude/skills/wiki-builder/`)
  synthesizes a canonical page into `Local-RAG-Win/Resources/Wiki/` from the raw notes.

## Switching the embedding model

Default is `BAAI/bge-small-en-v1.5` (fast, ~130 MB, 384-dim). To use a different
fastembed model (e.g. `nomic-ai/nomic-embed-text-v1.5`), set an env var and rebuild:

```bash
RAG_EMBED_MODEL="nomic-ai/nomic-embed-text-v1.5" .venv/bin/python index.py --rebuild
```
(Changing models requires `--rebuild` since vector dimensions differ.)
