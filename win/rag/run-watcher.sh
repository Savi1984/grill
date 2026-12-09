#!/bin/bash
# Started at login: on Windows by the "VaultWatcher" scheduled task (wsl.exe keeps WSL running while it lives),
# on macOS by the launchd agent com.agentdashboard.vault-watcher.local-rag-win (install.sh / gRill).
# 1) import new Claude Code sessions + any Claude export zips in ../Downloads into the vault,
# 2) catch up on notes changed while it wasn't running (unchanged files are skipped by hash),
# 3) re-run the importers every IMPORT_INTERVAL seconds in the background, 4) watch for saves.
S="$(cd "$(dirname "$0")" && pwd -P)"
mkdir -p "$S/logs"
LOG=$S/logs/watcher.log
PIDF=$S/logs/watcher.pid
ts() { date +%Y-%m-%dT%H:%M:%S%z; }
# one watcher per vault (macOS has no flock; the same works in WSL): the pid file holds the watcher's pid (this script execs into it)
if [ -f "$PIDF" ] && kill -0 "$(cat "$PIDF" 2>/dev/null)" 2>/dev/null && ps -p "$(cat "$PIDF")" -o args= | grep -q "watcher.py"; then
  echo "$(ts) already running" >> "$LOG"; exit 0
fi
echo $$ > "$PIDF"
cd "$S" || exit 1
export PYTHONUNBUFFERED=1 ANONYMIZED_TELEMETRY=False
[ -f "$LOG" ] && [ "$(wc -c < "$LOG")" -gt 5000000 ] && mv -f "$LOG" "$LOG.1"

import_all() {
  nice -n 10 .venv/bin/python import_sessions.py
  nice -n 10 .venv/bin/python import_chats.py
}

{
  echo "$(ts) catch-up import start"
  import_all
  echo "$(ts) catch-up index start"
  nice -n 10 .venv/bin/python index.py --workers 2
  echo "$(ts) watcher start"
} >> "$LOG" 2>&1

# Periodic importer. It exits once the watcher (this PID after exec) is gone, so a crashed watcher never
# leaves an orphan loop.
WATCHER_PID=$$
(
  while sleep "${IMPORT_INTERVAL:-1200}"; do
    kill -0 "$WATCHER_PID" 2>/dev/null || exit 0
    import_all
  done
) >> "$LOG" 2>&1 &

exec nice -n 10 .venv/bin/python watcher.py >> "$LOG" 2>&1
