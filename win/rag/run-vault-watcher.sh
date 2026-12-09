#!/bin/bash
# Watcher for an extra vault:  run-vault-watcher.sh <name>   (settings in vaults/<name>/vault.json)
# Same steps as run-watcher.sh (which stays the Local-RAG-Win one), with that vault's notes, index,
# state and log: 1) import new Claude Code sessions of the vault's accounts, 2) catch up on changed
# notes, 3) re-import every IMPORT_INTERVAL seconds, 4) watch for saves.
# Started at login: on Windows by the "VaultWatcher-<name>" scheduled task, on macOS by the launchd agent
# com.agentdashboard.vault-watcher.<name>.
S="$(cd "$(dirname "$0")" && pwd -P)"
NAME=${1:?usage: run-vault-watcher.sh <vault name>}
D=$S/vaults/$NAME
[ -f "$D/vault.json" ] || { echo "no $D/vault.json" >&2; exit 1; }
mkdir -p "$D/logs"
LOG=$D/logs/watcher.log
PIDF=$D/logs/watcher.pid
ts() { date +%Y-%m-%dT%H:%M:%S%z; }
if [ -f "$PIDF" ] && kill -0 "$(cat "$PIDF" 2>/dev/null)" 2>/dev/null && ps -p "$(cat "$PIDF")" -o args= | grep -q "watcher.py"; then
  echo "$(ts) already running" >> "$LOG"; exit 0
fi
echo $$ > "$PIDF"
cd "$S" || exit 1
export PYTHONUNBUFFERED=1 ANONYMIZED_TELEMETRY=False RAG_VAULT_CONFIG="$D/vault.json"
[ -f "$LOG" ] && [ "$(wc -c < "$LOG")" -gt 5000000 ] && mv -f "$LOG" "$LOG.1"

import_all() {
  nice -n 10 .venv/bin/python import_sessions.py
}

{
  echo "$(ts) catch-up import start"
  import_all
  echo "$(ts) catch-up index start"
  nice -n 10 .venv/bin/python index.py --workers 2
  echo "$(ts) watcher start"
} >> "$LOG" 2>&1

WATCHER_PID=$$
(
  while sleep "${IMPORT_INTERVAL:-1200}"; do
    kill -0 "$WATCHER_PID" 2>/dev/null || exit 0
    import_all
  done
) >> "$LOG" 2>&1 &

# The vault name after watcher.py (ignored by it) lets pgrep tell the watchers apart.
exec nice -n 10 .venv/bin/python watcher.py "$NAME" >> "$LOG" 2>&1
