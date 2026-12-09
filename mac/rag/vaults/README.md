# Extra vaults

Each folder here is one more vault that reuses the pipeline in `..` (same code, `.venv` and embedding
model) with its own notes, index, state and log. `vault.json` sets:

- `vault`: the notes folder; `chroma` / `state`: index and import state (relative to this folder);
- `mcpName`: the MCP server name; `sessionDirs`: the only Claude `projects` folders imported into it
  (gRill updates this when you link an account in Settings → Local RAG).

Scripts pick a vault up from `RAG_VAULT_CONFIG=<folder>/vault.json`; without it they use Local-RAG-Win.

- Watcher: `run-vault-watcher.sh <name>`, started at login by the launchd agent
  `com.agentdashboard.vault-watcher.<name>`; log in `<name>/logs/watcher.log` (and `launchd.log`).
- MCP: `claude mcp add --scope user <mcpName> -- <Scripts>/.venv/bin/python <Scripts>/vaults/<name>/mcp_server.py`
  (with `CLAUDE_CONFIG_DIR=...` for a non-default account).
- One-off: `RAG_VAULT_CONFIG=vaults/<name>/vault.json .venv/bin/python index.py --stats`.
- New vault: gRill → Settings → Local RAG → *Create a new vault* (adds a folder here + its watcher).

| Name | Vault | Account |
|---|---|---|
| work-rag | ~/ClaudeVault/Work-RAG | Work (`~/.claude-work`) |
