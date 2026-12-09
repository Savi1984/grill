#!/bin/bash
# gRill: installer. Safe to run again (it's also how you update).
#
#   ./install.sh                 the app: .venv + packages, data folder, "gRill.app" in ~/Applications
#   ./install.sh --rag           also the Local RAG pipeline in ~/ClaudeVault (vaults, venv, embedding model,
#                                wiki-builder skill, launchd watchers, MCP servers for the Claude accounts)
#   ./install.sh --uninstall     remove the app bundle, launchd agents and .venv (keeps settings and vaults)
#
# Options:  --vault-root DIR   where the vaults + pipeline go (default ~/ClaudeVault)
#           --yes              don't ask (assume yes)       --no-agents   don't create launchd agents
#           --no-mcp           don't register MCP servers   --no-bundle   don't create the .app
#           --enable-usage-line  turn on the live plan-usage status line for signed-in Claude accounts
#
# It never deletes notes, indexes, sign-ins or settings. Files it replaces are backed up (*.bak-<date>).
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd -P)"
DATA="$HOME/Library/Application Support/AgentDashboard"
BUNDLE="$HOME/Applications/gRill.app"
VAULT_ROOT="$HOME/ClaudeVault"
STAMP=$(date +%Y%m%d-%H%M%S)
RAG=0 YES=0 AGENTS=1 MCP=1 MKBUNDLE=1 UNINSTALL=0 USAGE=0
while [ $# -gt 0 ]; do
  case "$1" in
    --rag) RAG=1;;
    --vault-root) VAULT_ROOT="${2:?--vault-root needs a folder}"; shift;;
    --yes|-y) YES=1;;
    --no-agents) AGENTS=0;;
    --no-mcp) MCP=0;;
    --no-bundle) MKBUNDLE=0;;
    --uninstall) UNINSTALL=1;;
    --enable-usage-line) USAGE=1;;
    -h|--help) sed -n '2,15p' "$0"; exit 0;;
    *) echo "unknown option: $1 (see --help)" >&2; exit 2;;
  esac
  shift
done
VAULT_ROOT="${VAULT_ROOT/#\~/$HOME}"
S="$VAULT_ROOT/Scripts"

say()  { printf '  \033[1m%s\033[0m %s\n' "$1" "${*:2}"; }
ok()   { printf '  \033[32m✓\033[0m %s\n' "$*"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$*"; }
ask()  { [ "$YES" = 1 ] && return 0; read -r -p "  $1 [Y/n] " a; [ -z "$a" ] || [[ "$a" =~ ^[Yy] ]]; }

[ "$(uname)" = "Darwin" ] || { echo "This installer is for macOS." >&2; exit 1; }
# the login shell's PATH (claude in ~/.local/bin, Homebrew, ...)
LPATH="$("${SHELL:-/bin/zsh}" -lc 'printf "%s" "$PATH"' 2>/dev/null | tail -n1)"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:${LPATH:+$LPATH:}$PATH"

# ------------------------------------------------------------------ uninstall
if [ "$UNINSTALL" = 1 ]; then
  echo "gRill: uninstall"
  ask "Remove the app bundle, its launchd agents (login start, vault watchers) and $HERE/.venv?" || exit 0
  for p in "$HOME/Library/LaunchAgents"/com.agentdashboard.*.plist; do
    [ -f "$p" ] || continue
    label=$(basename "$p" .plist)
    launchctl bootout "gui/$(id -u)/$label" 2>/dev/null
    mv -f "$p" "$p.removed-$STAMP" && ok "removed launchd agent $label (kept as $(basename "$p").removed-$STAMP)"
  done
  [ -d "$BUNDLE" ] && rm -rf "$BUNDLE" && ok "removed $BUNDLE"
  [ -d "$HERE/.venv" ] && rm -rf "$HERE/.venv" && ok "removed $HERE/.venv"
  echo
  echo "  Kept: your settings ($DATA), the vaults and pipeline ($VAULT_ROOT),"
  echo "        Claude's own folders, and the statusLine / MCP entries in your Claude accounts."
  echo "  To remove the MCP search tools:  claude mcp remove --scope user local-rag-win   (and local-rag-work,"
  echo "  with CLAUDE_CONFIG_DIR=~/.claude-work for the work account). Delete the folders above by hand if you want."
  exit 0
fi

echo "gRill $(cat "$HERE/VERSION" 2>/dev/null): install"

# ------------------------------------------------------------------ Python
pyver() { "$1" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null; }
pick_python() {  # $1 = minimum minor version (3.x)
  local best="" bestv=0 c v minor
  for c in python3.14 python3.13 python3.12 python3.11 python3.10 \
           /Library/Frameworks/Python.framework/Versions/Current/bin/python3 \
           /opt/homebrew/bin/python3 /usr/local/bin/python3 python3 /usr/bin/python3; do
    command -v "$c" >/dev/null 2>&1 || [ -x "$c" ] || continue
    v=$(pyver "$c") || continue
    [ -n "$v" ] || continue
    minor=${v#3.}
    if [ "${v%%.*}" = 3 ] && [ "$minor" -ge "$1" ] && [ "$minor" -gt "$bestv" ]; then best=$(command -v "$c" || echo "$c"); bestv=$minor; fi
  done
  echo "$best"
}
PY=$(pick_python 9)
[ -n "$PY" ] || { echo "  Python 3 wasn't found. Install it from https://www.python.org/downloads/macos/ (or: brew install python), then run ./install.sh again." >&2; exit 1; }
ok "Python $(pyver "$PY") ($PY)"

if command -v claude >/dev/null 2>&1; then
  ok "Claude Code $(claude --version 2>/dev/null | head -n1) ($(command -v claude))"
else
  warn "Claude Code wasn't found. Install it:  curl -fsSL https://claude.ai/install.sh | bash   (then sign in from the app)"
fi
command -v copilot >/dev/null 2>&1 && ok "GitHub Copilot CLI ($(command -v copilot))"

# ------------------------------------------------------------------ the app's environment
if [ ! -x "$HERE/.venv/bin/python" ]; then
  say "Creating" "$HERE/.venv"
  "$PY" -m venv "$HERE/.venv" || { echo "  couldn't create the venv" >&2; exit 1; }
fi
"$HERE/.venv/bin/python" -m pip install -q --disable-pip-version-check --upgrade pip >/dev/null 2>&1
if ! "$HERE/.venv/bin/python" -c "import webview, psutil" 2>/dev/null || [ "$HERE/requirements.txt" -nt "$HERE/.venv/.installed" ]; then
  say "Installing" "packages (pywebview, psutil)..."
  "$HERE/.venv/bin/python" -m pip install -q --disable-pip-version-check -r "$HERE/requirements.txt" \
    || { echo "  pip install failed (internet / proxy?). Run ./install.sh again." >&2; exit 1; }
  touch "$HERE/.venv/.installed"
fi
ok "app packages ready ($("$HERE/.venv/bin/python" -c 'import webview, psutil; print("pywebview", getattr(webview, "__version__", "?"), "· psutil", psutil.__version__)'))"
chmod +x "$HERE/run.sh" "$HERE/install.sh" "$HERE/make-package.sh" "$HERE"/rag/*.sh 2>/dev/null
mkdir -p "$DATA"
ok "data folder: $DATA"

# ------------------------------------------------------------------ the .app launcher
if [ "$MKBUNDLE" = 1 ]; then
  # The Mac's disk ignores upper/lower case, so an existing "Grill.app" would keep its old spelling: rename it.
  for b in "$HOME/Applications/"*.app; do
    n="$(basename "$b")"
    if [ "$n" != "$(basename "$BUNDLE")" ] && [ "$(printf %s "$n" | tr '[:upper:]' '[:lower:]')" = "$(basename "$BUNDLE" | tr '[:upper:]' '[:lower:]')" ]; then
      mv "$b" "$b.renaming" && mv "$b.renaming" "$BUNDLE" && ok "renamed $n to $(basename "$BUNDLE")"
    fi
  done
  mkdir -p "$BUNDLE/Contents/MacOS" "$BUNDLE/Contents/Resources"
  cat > "$BUNDLE/Contents/MacOS/AgentDashboard" <<EOF
#!/bin/bash
# gRill launcher (created by install.sh). The app itself is in:
APP="$HERE"
exec "\$APP/.venv/bin/python" "\$APP/AgentDashboard.py" "\$@"
EOF
  chmod +x "$BUNDLE/Contents/MacOS/AgentDashboard"
  cat > "$BUNDLE/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>gRill</string>
  <key>CFBundleDisplayName</key><string>gRill</string>
  <key>CFBundleIdentifier</key><string>com.agentdashboard.app</string>
  <key>CFBundleExecutable</key><string>AgentDashboard</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>$(cat "$HERE/VERSION" 2>/dev/null || echo 1.0)</string>
  <key>LSMinimumSystemVersion</key><string>11.0</string>
  <key>LSApplicationCategoryType</key><string>public.app-category.developer-tools</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSAppleEventsUsageDescription</key><string>gRill opens Claude Code sessions in iTerm or Terminal.</string>
</dict></plist>
EOF
  if [ ! -f "$BUNDLE/Contents/Resources/AppIcon.icns" ] || [ "$HERE/icon.png" -nt "$BUNDLE/Contents/Resources/AppIcon.icns" ]; then
    T=$(mktemp -d); IS="$T/AppIcon.iconset"; mkdir -p "$IS"
    for sz in 16 32 128 256 512; do
      sips -z $sz $sz "$HERE/icon.png" --out "$IS/icon_${sz}x${sz}.png" >/dev/null 2>&1
      sips -z $((sz*2)) $((sz*2)) "$HERE/icon.png" --out "$IS/icon_${sz}x${sz}@2x.png" >/dev/null 2>&1
    done
    iconutil -c icns "$IS" -o "$BUNDLE/Contents/Resources/AppIcon.icns" 2>/dev/null || cp "$HERE/icon.png" "$BUNDLE/Contents/Resources/AppIcon.png"
    rm -rf "$T"
  fi
  touch "$BUNDLE"
  /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$BUNDLE" >/dev/null 2>&1
  OLD="$HOME/Applications/Agent Dashboard.app"  # the app's former name
  [ -d "$OLD" ] && rm -rf "$OLD" && ok "removed the old $OLD (renamed to gRill)"
  ok "app: $BUNDLE (find it with Spotlight, or drag it to the Dock)"
fi

# ------------------------------------------------------------------ Local RAG
if [ "$RAG" = 1 ]; then
  echo
  echo "Local RAG pipeline -> $S"
  RPY=$(pick_python 10)
  if [ -z "$RPY" ]; then
    warn "Local RAG needs Python 3.10 or newer (its MCP package does). Only Python $(pyver "$PY") was found."
    warn "Install Python 3.12 from https://www.python.org/downloads/macos/ (or: brew install python), then run ./install.sh --rag again."
  else
    # 1. pipeline code (files that differ are backed up), with this Mac's paths in .json / .sh
    mkdir -p "$S"
    changed=0
    while IFS= read -r -d '' f; do
      rel=${f#"$HERE/rag/"}
      case "$rel" in *.DS_Store|*__pycache__*) continue;; esac
      dst="$S/$rel"; tmp=$(mktemp)
      cp "$f" "$tmp"
      case "$rel" in *.json|*.sh) sed -i '' -e "s#{{CLAUDEVAULT}}#$VAULT_ROOT#g" -e "s#{{HOME}}#$HOME#g" "$tmp";; esac
      mkdir -p "$(dirname "$dst")"
      if [ -f "$dst" ] && ! cmp -s "$tmp" "$dst"; then
        case "$rel" in vaults/*/vault.json) rm -f "$tmp"; continue;; esac  # keep this Mac's vault settings
        cp -p "$dst" "$dst.bak-$STAMP"; changed=$((changed + 1))
      fi
      [ -f "$dst" ] && cmp -s "$tmp" "$dst" || install -m 644 "$tmp" "$dst"
      case "$rel" in *.sh) chmod 755 "$dst";; esac
      rm -f "$tmp"
    done < <(find "$HERE/rag" -type f -print0)
    ok "pipeline code in $S ($changed changed file(s) backed up as *.bak-$STAMP)"

    # 2. vault folders (PARA layout)
    for v in Local-RAG-Win Work-RAG; do mkdir -p "$VAULT_ROOT/$v"/{Inbox,Projects,Areas,Resources,Archive,Imports}; done
    mkdir -p "$VAULT_ROOT/Downloads" "$S/logs"
    [ -f "$VAULT_ROOT/Work-RAG/README.md" ] || printf '# Work-RAG\n\nLocal RAG vault for the Work Claude account(s). See ../Scripts/vaults/README.md.\n' > "$VAULT_ROOT/Work-RAG/README.md"
    ok "vaults: $VAULT_ROOT/Local-RAG-Win, $VAULT_ROOT/Work-RAG (copy your notes in; the watcher indexes them)"

    # 3. Python environment + embedding model
    ov=$([ -x "$S/.venv/bin/python" ] && pyver "$S/.venv/bin/python")
    if [ -n "$ov" ] && [ "${ov#3.}" -lt 10 ]; then
      mv "$S/.venv" "$S/.venv.old-$STAMP"; warn "old Python < 3.10 venv moved to .venv.old-$STAMP"
    fi
    [ -x "$S/.venv/bin/python" ] || { say "Creating" "$S/.venv (Python $(pyver "$RPY"))"; "$RPY" -m venv "$S/.venv" || exit 1; }
    if ! "$S/.venv/bin/python" -c "import chromadb, fastembed, watchdog, mcp, yaml" 2>/dev/null; then
      say "Installing" "Local RAG packages (chromadb, fastembed, mcp, watchdog: a few hundred MB)..."
      "$S/.venv/bin/python" -m pip install -q --disable-pip-version-check --upgrade pip >/dev/null 2>&1
      "$S/.venv/bin/python" -m pip install -q --disable-pip-version-check -r "$S/requirements.txt" \
        || { warn "pip install failed (proxy? set HTTPS_PROXY / PIP_INDEX_URL) - run ./install.sh --rag again"; exit 1; }
    fi
    ok "Local RAG packages ready"
    if [ -z "$(ls -A "$S/models" 2>/dev/null)" ]; then
      say "Downloading" "the embedding model once (~65 MB)..."
      (cd "$S" && HF_HUB_OFFLINE=0 .venv/bin/python -c "import index; index.embed(['hello'])" >/dev/null 2>&1) \
        && ok "embedding model in $S/models" \
        || warn "model download failed; later run: cd \"$S\" && HF_HUB_OFFLINE=0 .venv/bin/python -c \"import index; index.embed(['x'])\""
    else
      ok "embedding model present"
    fi

    # 4. wiki-builder skill
    if [ ! -d "$HOME/.claude/skills/wiki-builder" ]; then
      mkdir -p "$HOME/.claude/skills" && cp -R "$HERE/skills/wiki-builder" "$HOME/.claude/skills/" && ok "wiki-builder skill added to ~/.claude/skills"
    fi

    # 5. launchd watchers (one per vault, start at login, log in each vault's logs folder)
    if [ "$AGENTS" = 1 ] && ask "Start the vault watchers now and at every login (launchd agents)?"; then
      (cd "$HERE/app" && "$HERE/.venv/bin/python" - "$S" <<'EOF'
import sys
import agentscan, rag
s = agentscan.load_settings()
if rag.scripts_dir(s) != agentscan._norm(sys.argv[1]):
    agentscan.save_settings({"ragScripts": sys.argv[1]})
for name, label, ok in rag.install_agents():
    print(f"  {'✓' if ok else '!'} {name}: launchd agent {label} {'started' if ok else 'written; start failed (see launchctl print gui/$UID/' + label + ')'}")
EOF
      )
    fi

    # 6. MCP search tools for the Claude accounts
    if [ "$MCP" = 1 ] && command -v claude >/dev/null 2>&1; then
      reg() {  # $1 config dir ("" = default), $2 name, $3 server
        local cfgjson="$HOME/.claude.json"; [ -n "$1" ] && cfgjson="$1/.claude.json"
        if [ -f "$cfgjson" ] && grep -q "\"$2\"" "$cfgjson"; then ok "$2 already registered for ${1:-~/.claude}"; return; fi
        if ask "Register the $2 search tool for the Claude account in ${1:-~/.claude}?"; then
          if [ -n "$1" ]; then CLAUDE_CONFIG_DIR="$1" claude mcp add --scope user "$2" -- "$S/.venv/bin/python" "$3" >/dev/null 2>&1
          else env -u CLAUDE_CONFIG_DIR claude mcp add --scope user "$2" -- "$S/.venv/bin/python" "$3" >/dev/null 2>&1; fi \
            && ok "$2 registered for ${1:-~/.claude}" || warn "claude mcp add $2 failed (link it later in Settings > Local RAG)"
        fi
      }
      [ -d "$HOME/.claude" ] && reg "" local-rag-win "$S/server.py"
      [ -d "$HOME/.claude-work" ] && reg "$HOME/.claude-work" local-rag-work "$S/vaults/work-rag/mcp_server.py"
    fi
  fi
fi

# ------------------------------------------------------------------ live plan usage
if [ "$USAGE" = 1 ]; then
  (cd "$HERE/app" && "$HERE/.venv/bin/python" -c "import usage; print('  ' + usage.install({})['message'])")
fi

echo
echo "Done. Open \"gRill\" from ~/Applications (or run $HERE/run.sh)."
[ "$RAG" = 1 ] || echo "For the Local RAG pipeline run:  ./install.sh --rag"
