# gRill (Windows)

*(formerly Agent Dashboard; internal names such as the data folder `AgentDashboard`, the
`X-Agent-Dashboard` header and the app id `AgentDashboard.Desktop` are unchanged, so existing settings keep working.)*

A local desktop app that shows the AI coding agents running on this PC **and in WSL** (Claude Code sessions,
Claude Desktop, GitHub Copilot CLI, Codex, Gemini CLI, Cursor, VS Code, Ollama, …), the account each one uses,
your Claude Code session history, token usage, plan limits and the Git state of the repos each session works in.
It starts, resumes and stops Claude Code and Copilot sessions in in-app terminal tabs (or in Windows Terminal /
a new console window), opens claude.ai in the Edge / Chrome profile you pick, and manages the Local RAG vaults
Claude can search.

This is the Windows port of the Mac version (`..\mac`): same features, the
macOS parts replaced by `app\winos.py`, and the 1.3.0 extensions built in as normal app code. Everything runs
locally: the server listens on `127.0.0.1` only, and it never reads or stores passwords or tokens.

## Requirements

| You need | Why |
|---|---|
| Windows 10/11 with the Edge WebView2 runtime (built in on Windows 11) | the app window |
| Python 3.10+ from python.org ("Add python.exe to PATH") | the app runs on Python |
| Claude Code, on Windows or inside WSL | the sessions |
| Optional: WSL (e.g. Ubuntu-24.04), Windows Terminal, Git for Windows, GitHub Copilot CLI, Edge / Chrome, Obsidian | WSL accounts and vaults, terminal tabs, Git status of Windows repos, Copilot sessions, Claude chat, opening notes |

## Install

```powershell
powershell -ExecutionPolicy Bypass -File .\Install.ps1               # packages + Start Menu / Desktop shortcuts
powershell -ExecutionPolicy Bypass -File .\Install.ps1 -ReplaceOld   # also retire the 1.3.0 "The gRill" shortcuts
```

Or by hand: `python -m pip install --user -r requirements.txt`, then double-click `AgentDashboard.pyw`.
If group policy blocks `powershell.exe`, the app itself falls back to `pwsh.exe`.

## First-time setup (in the app)

1. **Settings → Claude accounts.** Windows `~\.claude` is *Default*. **Add account** → *WSL* or *Windows*; for WSL
   pick the distro, **Detect** finds its config folders (`~/.claude`, `~/.claude-work`, …), then **Add & sign in**.
   Sign-in is Claude Code's own browser login in a terminal tab.
2. **Settings → GitHub Copilot CLI profiles:** each profile is a `COPILOT_HOME` folder and runs in WSL or on Windows.
3. **Settings → Local RAG:** your vaults (in WSL) and which account uses which vault.
4. **Usage → Plan limits → Show live plan usage:** adds a small status line to each signed-in account
   (`settings.json` backed up first; accounts with their own status line are left alone).
5. **Claude chat** (sidebar): pick the Edge / Chrome profile signed in with that account. The choice is remembered.

## Using it

- **New session:** folder (Windows or WSL path), account, optional **Name**. Opens **inside the app** (default),
  in a **Windows Terminal tab**, or a **new console window** (Settings → Sessions).
- **Scroll bar:** at the right edge of each terminal tab, with ▲ ▼ for the start and the latest. In Claude's
  fullscreen mode the handle is a spring: hold it and pull up or down to scroll, further is faster.
- **Terminal tabs:** Ctrl+C copies selected text (with nothing selected it goes to the program), Ctrl+V pastes, right-click copies or pastes, Shift+Enter is a
  newline in Claude's prompt. Links open in your browser; "c to copy" copies.
- **Colours:** blinking blue = working, pulsing orange = needs your input, green = finished and not seen.
  When the app isn't in front: a Windows notification and a taskbar flash.
- **From last time:** sessions open when the app closed are listed in the sidebar; click to resume
  (or turn on *Reopen sessions*).
- **Subagents** are listed under their session in the left menu: running ones first, earlier ones folded. Click one to
  read its conversation (read-only), right-click it to rename it (only in gRill). To start one, right-click the session →
  **Ask for a subagent**: the request goes into the session's input box and you press Enter. Resuming a session lists
  its old subagents without starting them.
- **Switch account** (session tab, Running or Sessions): continue a session under another signed-in Claude account, e.g. when one is near
  its limit. gRill stops it if running, copies its history to that account and resumes it there; the original stays,
  and Usage keeps earlier messages on the old account. Windows sessions move between Windows accounts, WSL ones
  between accounts in the same (running) distro.
- **Repos** (Dashboard / Running rows): branch, changes, ahead / behind for each repo a session started in,
  edited, or `cd`'d into. Read-only `git status` only, nothing is fetched.
- **System tray:** gRill icon with a count of sessions waiting for you, plan usage, Open / Quit. Windows may hide
  it in the overflow (^) at first; drag it onto the taskbar to keep it visible.
- **Usage page:** cost at API prices per day, model and folder (7 / 14 / 30 days).
- **Local RAG page:** search your vault by meaning (Ctrl+F).
- **Phone alerts** (Settings → Phone alerts): the free **ntfy** app, no account. gRill posts to your topic when a
  session needs input or finishes, or a plan limit is close. Keep the topic long and random (it works like a password).

- **Phone access** (Settings → Phone access): your sessions on the phone from anywhere: the list, the live screen,
  and (for accounts set to *View and reply*, sessions in gRill tabs, with *Allow replies* on) 1/2/3, Enter, Esc or a
  line of text, plus notifications. Uses **Tailscale inside WSL** (one distro; nothing on Windows) and the Tailscale
  app on the phone. One-time setup in a WSL terminal: `curl -fsSL https://tailscale.com/install.sh | sh`,
  `sudo tailscale up`, `sudo tailscale set --operator=$USER`. Windows Firewall blocks WSL → Windows, so gRill
  connects out to a small relay in WSL (`app/phone_relay.py`) and answers over those connections: no Windows port
  is opened. For notifications turn on **HTTPS Certificates** in the Tailscale admin console (DNS page).

WSL notes: files inside WSL are read through `\\wsl.localhost\<distro>\…` only while the distro is running;
gRill never starts WSL from background work, and shows the last known state of stopped distros (marked offline).
Git status for WSL repos comes from one small helper process inside the distro (`app\wsl_helper.py`).

## Where things live

| What | Where |
|---|---|
| App code | this folder |
| Settings, names, saved choices, open tabs, logs | `%LOCALAPPDATA%\AgentDashboard\` (the same folder 1.3.0 used; `GRILL_DATA_DIR` overrides it for a test copy) |
| Usage recorder | Windows accounts: `statusline.py` in the data folder; WSL accounts: `~/.local/share/agent-dashboard/statusline.py`; both write `<config folder>/agent-dashboard-usage.json` |
| Claude accounts | `~\.claude`, and in WSL `~/.claude`, `~/.claude-work`, … (each with its own `.claude.json`) |
| Start with Windows | `shell:startup\gRill.lnk` |

## Updating / packaging

- **Settings → This app → Update from package…** and pick a newer `gRill-win` zip (code only; settings stay).
- **Settings → This app → Copy app to another PC…** makes that zip. It never contains notes, indexes, models,
  venvs, logs, tokens, `settings.json` or `accounts.json`.

## Security

- The server binds to `127.0.0.1` only and checks the `Host` header.
- Every POST needs `X-Agent-Dashboard: 1`, a JSON body, and a same-origin `Origin` (if sent).
- Never read: passwords, tokens, cookies, `.credentials.json`, Credential Manager, Codex's `auth.json` (Codex is
  shown only as "signed in"). Account identity comes only from `.claude.json` `oauthAccount`.
- Nothing deletes user data: browser profiles, Claude folders, vaults and indexes are never deleted or changed;
  changes to Claude's `settings.json` are backed up first. Git is read-only.

## Code layout

```
AgentDashboard.pyw  the window (pywebview, Edge WebView2), single instance, taskbar icon
Install.ps1  Create-Shortcuts.ps1   install, Start Menu / Desktop / Startup shortcuts
requirements.txt    pywebview, pywinpty, psutil, pyte, qrcode, pywebpush
app/
  server.py         local HTTP API + static UI (127.0.0.1)
  agentscan.py      scanner: processes (Windows + WSL), accounts, plan limits, transcripts, sessions, launching
  winos.py          platform layer: processes, Windows Terminal / console launcher, notifications, taskbar, shortcuts
  wsl.py            WSL distros, paths (UNC <-> Linux), the helper process; wsl_helper.py runs inside WSL
  terminals.py      in-app terminals on ConPTY (pywinpty)
  menubar.py        the system tray icon       gitinfo.py   Git per session
  names.py  restore.py  usage.py  chat.py  copilot.py  rag.py  rag_search.py  package.py  limitwatch.py
  subagents.py      each open session's subagents: list, conversation, names (read-only on Claude's files)
  phone.py          ntfy alerts                phone_server.py  phone access (static/phone/ is its page)
  phone_relay.py    runs in WSL: Tailscale side of phone access (relay + tailscale serve)
  statusline.py     Claude Code status line that records plan usage
  static/           the UI
rag/                the Local RAG pipeline       skills/wiki-builder   the /wiki-builder Claude skill
```

## Troubleshooting

| Problem | Fix |
|---|---|
| The app doesn't open | See `desktop.log` in the data folder, or run `python AgentDashboard.pyw` in a console to see errors. |
| "Claude Code wasn't found" | Install it, or set its location in Settings → Claude Code program. |
| A WSL account shows *offline* | Its distro isn't running; open a WSL terminal (or start a session) and it updates. |
| No tray icon | Look in the overflow (^) next to the clock. |
| In-app terminals don't work | `python -m pip install --user pywinpty` (Settings → Requirements shows what's missing). |
