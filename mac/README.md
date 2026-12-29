# gRill

*(formerly Agent Dashboard; internal names such as the data folder `AgentDashboard` and the
`com.agentdashboard.*` launchd labels are unchanged, so existing settings keep working.)*

A local desktop app that shows the AI coding agents running on your Mac (Claude Code sessions, Claude
Desktop, GitHub Copilot CLI, Codex, Gemini CLI, Cursor, VS Code, Ollama, …), the account each one uses,
your Claude Code session history, token usage and plan limits. It starts, resumes and stops Claude Code
and Copilot sessions in in-app terminal tabs (or in iTerm / Terminal), opens claude.ai in the browser
profile you pick, and manages the Local RAG vaults Claude can search.

It's the macOS port of gRill 1.3.0 for Windows **plus its 15 extensions**, which are now
normal app code (see *Windows → macOS* below). Everything runs locally: the app's server listens on
`127.0.0.1` only, and it never reads or stores passwords or tokens.

## Requirements

| You need | Why |
|---|---|
| macOS 11 or newer | |
| Python 3.9+ (3.10+ for Local RAG) | The app runs on Python. The Xcode command-line tools' `python3` works for the app; Local RAG needs 3.10+ (install 3.12 from [python.org](https://www.python.org/downloads/macos/) or `brew install python`). |
| Claude Code | `curl -fsSL https://claude.ai/install.sh \| bash` |
| Optional: GitHub Copilot CLI, iTerm, Chrome / Edge | Copilot sessions; opening sessions in iTerm tabs; Claude chat in your browser profiles |

## Install

```bash
cd "<this folder>"
./install.sh            # the app: .venv, packages, ~/Applications/gRill.app
./install.sh --rag      # also the Local RAG pipeline in ~/ClaudeVault (asks before launchd / MCP changes)
```

Then open **gRill** from `~/Applications` (Spotlight finds it; drag it to the Dock), or run
`./run.sh`. `./run.sh --browser` runs it in your browser on port 8770 instead (handy for debugging; folder
pickers and the Dock need the app window).

`install.sh` options: `--vault-root DIR` (default `~/ClaudeVault`), `--yes`, `--no-agents`, `--no-mcp`,
`--no-bundle`, `--enable-usage-line`, `--uninstall`. It's safe to run again: it keeps settings, backs up
files it replaces (`*.bak-<date>`), and never deletes notes, indexes or sign-ins.

## First-time setup (in the app)

1. **Settings → Claude accounts.** `~/.claude` is *Default*. Add a work account with its own config folder
   (e.g. `~/.claude-work`, i.e. `CLAUDE_CONFIG_DIR`) → **Add & sign in**. Sign-in is Claude Code's own
   browser login in a terminal tab; clicking the link opens your browser, `c` copies it.
2. **Settings → Local RAG.** Link each account to its vault (Personal → Local-RAG-Win, Work → Work-RAG).
   This registers `local-rag-win` / `local-rag-work` with `claude mcp add --scope user` and routes that
   account's sessions into the vault's import.
3. **Usage → Plan limits → Show live plan usage** (or `./install.sh --enable-usage-line`): adds a small
   status line to each signed-in account (`settings.json` backed up as `settings.json.bak-agentdash`;
   accounts with their own status line are left alone).
4. **Claude chat** (sidebar): click **Personal** or **Enterprise**, pick the Chrome / Edge / Brave profile
   (or Safari) that's signed in with that account. The choice is remembered.
5. **Moving your notes:** copy them into `~/ClaudeVault/Local-RAG-Win` and `~/ClaudeVault/Work-RAG`. The
   watchers index them by themselves; a first full index of a big vault takes a while.

### macOS permissions you may be asked for

| When | Permission | Where to allow it |
|---|---|---|
| First session opened in iTerm | Automation (control iTerm) | System Settings → Privacy & Security → Automation |
| Notifications | shown as from **Script Editor** (that's how `osascript` notifications appear) | System Settings → Notifications → Script Editor |
| Vaults in Documents / Desktop / iCloud | Files and Folders | Privacy & Security → Files and Folders (the default `~/ClaudeVault` needs nothing) |

## Using it

- **New session** (top left): folder, account (Claude accounts and Copilot profiles), optional **Name**
  (`--name`). Sessions open **inside the app** (default), in an **iTerm tab**, or a **Terminal window**
  (Settings → Sessions).
- **Scroll bar:** at the right edge of each terminal tab, with ▲ ▼ for the start and the latest. In Claude's
  fullscreen mode the handle is a spring: hold it and pull up or down to scroll, further is faster.
- **Terminal tabs:** ⌘C copies the selection (Ctrl+C goes to the program), ⌘V pastes, ⌘A selects all,
  ⌘K clears, Shift+Enter is a newline in Claude's prompt. Links open in your browser; "c to copy" copies.
- **Rename** a session: the tab's Rename button, double-click the tab, or Rename in Sessions.
- **Switch account** (session tab, Running or Sessions): continue a session under another signed-in Claude account (e.g. when one
  is near its limit). gRill stops it if it's running, copies its history to that account and resumes it there;
  the original stays in the old account, and Usage keeps counting earlier messages for the old account.
- **Subagents** are listed under their session in the left menu: running ones first, earlier ones folded. Click one to
  read its conversation (read-only), right-click it to rename it (only in gRill). To start one, right-click the session →
  **Ask for a subagent**: the request goes into the session's input box and you press Enter. Resuming a session lists
  its old subagents without starting them.
- **Colours:** blinking blue = working, pulsing orange = needs your input, green = finished and not seen.
  When the app isn't in front: a notification, a Dock bounce, and a count on the Dock icon.
- **From last time:** sessions that were open when the app closed are listed in the sidebar; click to
  resume (or turn on *Reopen sessions* in Settings).
- Sidebar headings (Work, Claude chat, Open sessions) fold; the state is remembered.
- **Menu bar:** a flame icon with sessions waiting for you and plan usage (Settings → Plan limits and menu bar).
- **Usage page:** cost at API prices per day, model and folder. **Local RAG page:** search box for the vault (⌘F).
- **Phone alerts** (Settings → Phone alerts): free **ntfy** app, no account. gRill posts to your topic when a
  session needs input or finishes, or a plan limit is close. Keep the topic long and random (it works like a password).
- **Phone access** (Settings → Phone access): the free **Tailscale** app on the Mac and the phone (same account).
  Pair the phone with the QR code, then see your sessions and their live screen, reply with 1/2/3, Enter, Esc or a
  line of text (only accounts set to *View and reply*, only sessions in gRill tabs, and only with *Allow replies*
  on), and get notifications. For notifications turn on **HTTPS Certificates** in the Tailscale admin console
  (DNS page), open the `https://…ts.net` address on the phone, pair there, Add to Home Screen, and tap
  *Turn on notifications*.

## Where things live

| What | Where |
|---|---|
| App code | this folder (the `.app` in `~/Applications` just starts `AgentDashboard.py` from here) |
| Settings, session names, saved choices, open tabs, logs | `~/Library/Application Support/AgentDashboard/` (`settings.json`, `session-names.json`, `chat-choices.json`, `open-tabs.json`, `desktop.log`) |
| Usage recorder | `~/Library/Application Support/AgentDashboard/statusline.py`, writing `<config folder>/agent-dashboard-usage.json` |
| Claude accounts | `~/.claude` + `~/.claude.json`, `~/.claude-work/` (each account's own `.claude.json`) |
| Copilot profiles | `~/.copilot`, `~/.copilot-personal` (Settings → GitHub Copilot CLI profiles) |
| Local RAG | `~/ClaudeVault/Scripts` (pipeline, `.venv`, `models`, `chroma_db`, `logs/watcher.log`), `~/ClaudeVault/Local-RAG-Win`, `~/ClaudeVault/Work-RAG`, `Scripts/vaults/work-rag/` |
| Phone access | same folder: `phone_devices.json` (paired phones, token hashes only), `phone_replies.jsonl` (reply log), `phone_vapid.pem` (notification key), `tailscale-serve.log` |
| launchd agents | `~/Library/LaunchAgents/com.agentdashboard.vault-watcher.*.plist`, `com.agentdashboard.app.plist` (Start at login) |

Change the chat accounts list (`chatAccounts`) or the pipeline folder (`ragScripts`) in `settings.json`
(quit the app first).

## Updating

- In the app: **Settings → This app → Update from package…** and pick a newer zip (code only; settings stay).
- Or unzip it over this folder and run `./install.sh` again (also updates the RAG pipeline code with `--rag`).
- To make a package for another Mac: **Settings → This app → Copy app to another Mac…**, or
  `./make-package.sh [folder]`. It contains code only (never vault notes, indexes, models, venvs, logs,
  tokens or settings).

## Uninstall

`./install.sh --uninstall` removes the `.app`, the launchd agents (kept as `*.removed-<date>`) and
`.venv`. Your settings folder, vaults, Claude folders and MCP / status-line entries are kept; it prints how
to remove those if you want.

## Windows → macOS

The 15 extensions from `EXTENSIONS-CATALOGUE.md` and what they became:

| # | Extension | macOS | How to check |
|---|---|---|---|
| 1 | `pwsh_fallback` | **Dropped** (Windows group-policy workaround) | – |
| 2 | `native_scan` | **Replaced** by `psutil` in `macos.list_processes` (falls back to `ps`) | Running shows your agents with CPU / memory |
| 3 | `wsl_profiles` | **Idea kept:** every account is a `CLAUDE_CONFIG_DIR` folder; Add account has a *Config folder* field | Add `~/.claude-work`, sign in, start a session as it |
| 4 | `wsl_vault` | **Ported** natively (`rag.py`): status from the watcher log, Update now, linking, plus *Create a new vault* and *Set up watcher* | Local RAG page; Update now; Settings → Local RAG link |
| 5 | `wsl_copilot` | **Ported** natively (`copilot.py`): `COPILOT_HOME` profiles, accounts, running sessions, New session, sign-in first, `--name` / `--resume` | New session → a Copilot profile |
| 6 | `wsl_folders` | **Dropped** (every path is local); Browse uses the Finder picker | – |
| 7 | `ui_fixes` | **Reused**: CSS in `layout.css` | Narrow the window: no sideways scrolling |
| 8 | `term_links` | **Reused** (`term_links.js`) | Sign in: click the URL; press `c` → "Copied" toast |
| 9 | `session_names` | **Ported** (`names.py` + `session_names.js`) | Name field; Rename; `claude --resume` shows the name |
| 10 | `attention` | **Ported**: page script reused; notification via `osascript`, Dock bounce + badge via AppKit | Start a session, switch apps, let it finish / ask |
| 11 | `restore_tabs` | **Ported** (`restore.py` + `restore_tabs.js`); `autoResume` is a Settings checkbox | Quit with a tab open, reopen: *From last time* |
| 12 | `usage_limits` | **Ported**: reading in `agentscan._limits`, install in `usage.py`, `statusline.py` reused as-is | Usage → Plan limits; Show live plan usage |
| 13 | `chat_edge` | **Ported** (`chat.py`): Chrome / Edge / Brave profiles from `Local State` + Safari; `open -na … --profile-directory … --app` | Click Personal → pick a profile |
| 14 | `sidebar_sections` | **Reused** | Click a sidebar heading |
| 15 | `rag_adapter` | **Dropped** (it was a disabled alternative to #4) | – |

Also from the original: the embedded claude.ai windows (`ClaudeChat.pyw`) are replaced by #13; the
`.rag`-template vaults and Task Scheduler sync are replaced by the shared pipeline + launchd; "Add an
existing vault" is gone (vaults are found from the pipeline folder); `WSL` detection is gone.

**Things that differ on purpose:** Codex's account is shown only as "signed in" (its `auth.json` holds
tokens, so it isn't opened, where the Windows version decoded the email from the token); notifications show
as from Script Editor; the Dock may label the app "Python" while it runs (the menu bar shows "Agent
Dashboard").

## Security

- The server binds to `127.0.0.1` only and checks the `Host` header (DNS rebinding).
- Phone access (off by default) is a separate server on the Mac's **Tailscale address only** (plus a 127.0.0.1
  entrance for `tailscale serve`, which runs only while gRill does). Only paired phones (6-digit code, 5 min, once)
  get in; the Mac stores only a hash of each phone's token. Replies are off by default, limited to a fixed set of
  keys and plain text (no Ctrl+C), 30 a minute, and logged.
- Every POST action needs `X-Agent-Dashboard: 1`, a JSON body, and a same-origin `Origin` (if sent).
- Never read: passwords, tokens, cookies, chats. Read for display only: emails / plans from `.claude.json`,
  the `user:` lines of `gh`'s `hosts.yml`, Copilot's login name, browser profile names from `Local State`.
- Nothing deletes user data: browser profiles are never touched; Claude folders, vaults and indexes are
  never deleted; `--uninstall` keeps them. Settings changes to Claude's `settings.json` are backed up first.

## Code layout

```
AgentDashboard.py   the window (pywebview, Cocoa/WKWebView), single instance, Dock icon
run.sh              start from this folder          install.sh   install / update / uninstall
make-package.sh     zip for another Mac              requirements.txt  pywebview, psutil, pyte, qrcode, pywebpush
app/
  server.py         local HTTP API + static UI (127.0.0.1)
  agentscan.py      scanner: processes, accounts, plan limits, transcripts, sessions, launching
  macos.py          the platform layer: processes, Terminal/iTerm, notifications, Dock, launchd, PATH
  terminals.py      in-app terminals on a Unix pty (stdlib pty.fork)
  names.py  restore.py  usage.py  chat.py  copilot.py  rag.py  package.py
  limitwatch.py  menubar.py  gitinfo.py  rag_search.py  plan-limit warnings, menu bar, Git per session, vault search
  subagents.py      each open session's subagents: list, conversation, names (read-only on Claude's files)
  phone.py          ntfy alerts            phone_server.py  phone access over Tailscale (static/phone/ is its page)
  statusline.py     Claude Code status line that records plan usage
  static/           the UI (index.html, app.js, … plus the page scripts that were extensions)
rag/                the Local RAG pipeline (installed to ~/ClaudeVault/Scripts by install.sh --rag)
skills/wiki-builder the /wiki-builder Claude skill
```

## Troubleshooting

| Problem | Fix |
|---|---|
| The app doesn't open | See `~/Library/Application Support/AgentDashboard/desktop.log`, or run `./run.sh` in Terminal to see errors. Re-run `./install.sh`. |
| "Claude Code wasn't found" | Install it, or set its location in Settings → Claude Code program. |
| Sessions in iTerm don't open | Allow Automation for iTerm (see permissions above); otherwise they open in a Terminal window. |
| No notifications | Allow notifications for Script Editor; check Focus. |
| Local RAG says the pipeline isn't set up | `./install.sh --rag` (needs Python 3.10+). |
| A vault's watcher isn't running | Local RAG → *Start watcher*, or `launchctl print gui/$(id -u)/com.agentdashboard.vault-watcher.local-rag-win`; its log: `~/ClaudeVault/Scripts/logs/launchd.log` and `watcher.log`. |
