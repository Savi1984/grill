# gRill

A local desktop dashboard for **Claude Code** and other AI coding agents, for macOS and Windows.

- **Every agent in one place:** Claude Code sessions, Claude Desktop, GitHub Copilot CLI, Codex, Gemini CLI,
  Cursor, VS Code, Ollama, … with the account each one uses.
- **Several Claude accounts** side by side (e.g. personal and work), each with its own config folder.
- **Sessions in tabs:** start, resume and stop Claude Code and Copilot sessions in built-in terminal tabs.
- **Subagents:** each session lists the subagents Claude started: read their conversation, name them, or right-click
  the session to ask for a new one.
- **Switch account:** continue a session under another signed-in Claude account, e.g. when one is near its limit.
- **Usage and plan limits:** token usage, cost estimates and live 5-hour / weekly limit readings, with alerts.
- **Local RAG:** a notes vault (session history, chat exports, notes) indexed on your machine and searchable by
  Claude through an MCP server, with secrets redacted before indexing.
- **Phone access (optional):** see your sessions, get notifications and answer Claude from your phone over
  [Tailscale](https://tailscale.com), with paired devices only.

![Dashboard: live sessions, today's tokens and recent activity across a personal and a work account](docs/screenshots/dashboard.png)

| Usage and plan limits | Past sessions |
|---|---|
| ![Usage: plan limits per account and tokens per day](docs/screenshots/usage.png) | ![Sessions: searchable history with what was asked and what changed](docs/screenshots/sessions.png) |

*Screenshots use made-up demo data.*

| Folder | Platform | Start here |
|---|---|---|
| [`mac/`](mac) | macOS 11+ (menu-bar app) | [mac/README.md](mac/README.md) |
| [`win/`](win) | Windows 10/11, plus sessions in WSL | [win/README.md](win/README.md) |

**Download:** get the zip for your computer from the [latest release](https://github.com/Savi1984/grill/releases/latest)
and follow `HOW TO INSTALL.txt` inside. Already have gRill? **Settings → This app → Update from package…** and pick the zip.

## Privacy and security

Everything runs on your own computer. The app's server listens on `127.0.0.1` only, and gRill never
reads or stores your passwords or tokens. Phone access is off by default. When on, only devices in your own
Tailscale network can reach it, each phone must be paired with a one-time code, and replies from the phone
are off by default, limited per account, rate-limited and logged.

## Status

A personal project, shared as-is. It's built around my own setup, so expect some rough edges.
Issues and suggestions are welcome.

gRill is not affiliated with or endorsed by Anthropic. "Claude" and "Claude Code" are Anthropic's
names for its products.

## License

[MIT](LICENSE). Bundled third-party code: see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
