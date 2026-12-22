"""
agentscan - discovers AI agents running on this Mac, which account each one runs under, and usage
stats from local files.

Everything is read locally. Nothing here reads or returns credentials/tokens: only account identity
metadata (email/login, org, plan) and usage numbers.
"""
from __future__ import annotations

import glob
import json
import os
import re
import signal
import threading
import time
import traceback
from datetime import datetime, timedelta

import gitinfo
import macos

HOME = macos.HOME
CPU_COUNT = os.cpu_count() or 1
HERE = os.path.dirname(os.path.abspath(__file__))
# Settings are per-computer (not in the app folder), so a copied app starts with a fresh setup.
DATA_DIR = macos.DATA_DIR
SETTINGS_PATH = os.path.join(DATA_DIR, "settings.json")
DEFAULT_SETTINGS = {
    "claudePath": "",            # empty = auto-detect (login-shell PATH, ~/.local/bin, Homebrew, npm)
    "claudeProfiles": [],        # [{"name": "Work", "dir": "/Users/me/.claude-work"}] (default ~/.claude is implicit)
    "labels": {},                # {"email": "Personal" | "Work" | "School" | any text}
    "openSessionsIn": "app",     # app | tab (iTerm tab, else Terminal) | window (Terminal window)
    "defaultFolder": "",
    "refreshSeconds": 4,
    "ragScripts": "~/ClaudeVault/Scripts",   # the Local RAG pipeline (code, venv, indexes); vaults are found from it
    "ragVaults": [],             # vaults with their own .rag folder (sync_once.py, like Local-RAG-Win on Windows)
    "ragUpdateOnSessionEnd": True,  # update the linked vault when a Claude session stops/closes
    # Claude chat: a fixed list; each opens claude.ai in a browser profile you pick
    "chatAccounts": [{"id": "personal", "name": "Personal"}, {"id": "enterprise", "name": "Enterprise"}],
    "chatAppWindow": True,       # open claude.ai as an app window (no tabs / address bar) in Chrome / Edge
    "notifications": True,       # macOS notification when a session finishes / needs input while you're away
    "dockBounce": True,          # bounce the Dock icon until you come back
    "autoResume": False,
    "defaultProfile": "",        # Claude config dir new sessions use first ("" = ~/.claude)
    "limitWarnPct": 85,          # warn when a plan limit reaches this % and suggest another account (0 = off)
    "menuBar": True,             # gRill icon in the macOS menu bar (waiting sessions, plan usage)
    # Phone alerts through ntfy (phone.py): off until switched on in Settings
    "phoneAlerts": False,
    "ntfyTopic": "",             # the topic the phone's ntfy app subscribes to
    "ntfyServer": "https://ntfy.sh",
    "phoneOnInput": True, "phoneOnDone": True, "phoneOnLimit": True,
    "phoneWhen": "away",         # away (gRill not in front) | always
    "phoneAccess": False,        # phone page over Tailscale (phone_server.py)
    "phonePort": 10784,
    "phoneAllowReplies": False,  # phone may type into Personal sessions in gRill tabs
    "phoneKeepAwake": False,     # caffeinate while phone access runs and sessions exist
    "phoneHttps": True,          # tailscale serve (when HTTPS certificates are on for the tailnet)
    "phonePush": True,           # notifications to phones that turned them on
    "phoneAccountModes": {},     # account id -> reply | view | hidden (default: Personal reply, Work view)
    "phoneDetail": "short",      # short ("Work session needs your input") | name (adds the session name)         # reopen the sessions that were open when the app closed
    "copilotProfiles": [{"name": "Default", "home": "~/.copilot"}, {"name": "Personal", "home": "~/.copilot-personal"}],
}
OPEN_MODES = ("app", "tab", "window")

PERSONAL_DOMAINS = {
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "msn.com",
    "icloud.com", "me.com", "mac.com", "yahoo.com", "proton.me", "protonmail.com", "aol.com",
}


# --------------------------------------------------------------------------- helpers
def _read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _iso_to_ms(s):
    if not s:
        return None
    try:
        return int(datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp() * 1000)
    except Exception:
        return None


def _ms(v):
    """Epoch seconds / ms / ISO text -> epoch ms."""
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return int(v * 1000 if v < 1e12 else v)
    return _iso_to_ms(v)


def _status(raw):
    """Claude Code session status -> busy / waiting / idle. Anything else it reports while working
    (e.g. "shell" while a command runs) counts as busy."""
    if not raw:
        return None
    return raw if raw in ("busy", "waiting", "idle") else "busy"


def _clean_prompt(text):
    """Turn a raw user message into a readable prompt; None for system/command noise."""
    if not text:
        return None
    text = re.sub(r"<system-reminder>.*?</system-reminder>", "", text, flags=re.S).strip()
    m = re.match(r"<command-name>(.*?)</command-name>.*?(?:<command-args>(.*?)</command-args>)?", text, re.S)
    if m:
        text = (m.group(1) + " " + (m.group(2) or "")).strip()
    elif text.startswith("<") and re.match(r"<(local-command|bash-|command-|task-notification|user-memory)", text):
        return None
    text = re.sub(r"<pasted_content[^>]*>.*?</pasted_content[^>]*>", "[pasted text]", text, flags=re.S)
    text = re.sub(r"\s+", " ", text).strip()
    return (text[:500] + "…") if len(text) > 500 else (text or None)


def clean_child_env():
    """Environment for launching a fresh `claude` / `copilot`.

    If this app was started from inside a Claude Code session it inherits that session's private markers
    (CLAUDECODE, CLAUDE_PID, CLAUDE_CODE_*). A resumed claude would then think it is a child session and
    disable transcript saving. Strip them, and use the login shell's PATH (a Dock-started app has a
    minimal one).
    """
    env = dict(os.environ)
    for name in list(env):
        u = name.upper()
        if u in ("CLAUDECODE", "CLAUDE_PID", "CLAUDE_CONFIG_DIR", "COPILOT_HOME") or u.startswith("CLAUDE_CODE_"):
            del env[name]
    env["PATH"] = macos.login_path()
    env.setdefault("LANG", "en_US.UTF-8")
    env.setdefault("TERM", "xterm-256color")
    return env


def _norm(p):
    return os.path.normpath(os.path.abspath(os.path.expanduser(p))) if p else ""


def load_settings():
    """Saved settings merged over defaults, plus derived keys used by the scanner."""
    saved = _read_json(SETTINGS_PATH, None)
    first_run = saved is None
    saved = saved or {}
    s = {**DEFAULT_SETTINGS, **{k: v for k, v in saved.items() if k in DEFAULT_SETTINGS}}
    s["claudeConfigDirs"] = [p["dir"] for p in s["claudeProfiles"] if p.get("dir")]
    s["resumeIn"] = s["openSessionsIn"]
    s["firstRun"] = first_run
    return s


def save_settings(new):
    """Validate and persist user-editable settings; returns the merged settings."""
    cur = {k: v for k, v in load_settings().items() if k in DEFAULT_SETTINGS}
    for k, v in (new or {}).items():
        if k not in DEFAULT_SETTINGS:
            continue
        if k == "openSessionsIn" and v not in OPEN_MODES:
            raise ValueError("openSessionsIn must be one of " + ", ".join(OPEN_MODES))
        if k == "refreshSeconds":
            v = max(2, min(60, int(v)))
        if k == "claudePath" and v and not os.path.isfile(os.path.expanduser(v)):
            raise ValueError(f"claude program not found at: {v}")
        if k == "claudeProfiles":
            seen, clean = set(), []
            for p in v or []:
                if not p.get("dir"):
                    continue
                d = _norm(os.path.expandvars(str(p["dir"]).strip()))
                if d in seen or d == _norm(os.path.join(HOME, ".claude")):
                    continue  # the default profile is always included
                seen.add(d)
                clean.append({"name": (p.get("name") or os.path.basename(d).lstrip(".")).strip()[:40], "dir": d})
            v = clean
        if k == "defaultProfile":
            v = _norm(os.path.expandvars(str(v).strip())) if v else ""
            if v == _norm(os.path.join(HOME, ".claude")):
                v = ""
        if k == "ntfyTopic":
            v = str(v or "").strip()
            if v and not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", v):
                raise ValueError("The ntfy topic can only use letters, numbers, - and _ (up to 64)")
        if k == "ntfyServer":
            v = str(v or "").strip().rstrip("/") or "https://ntfy.sh"
            if not re.fullmatch(r"https?://[A-Za-z0-9.\-]+(:\d+)?(/[A-Za-z0-9._~\-/]*)?", v):
                raise ValueError("The ntfy server must look like https://ntfy.sh")
        if k == "phoneWhen" and v not in ("away", "always"):
            v = "away"
        if k == "phonePort":
            try:
                v = int(v)
            except (TypeError, ValueError):
                raise ValueError("Port must be a number.")
            if not 1024 <= v <= 65530:
                raise ValueError("Port must be between 1024 and 65530.")
        if k == "phoneAccountModes":
            if not isinstance(v, dict):
                raise ValueError("bad account modes")
            v = {str(a)[:300]: m for a, m in v.items() if m in ("reply", "view", "hidden")}
        if k == "phoneDetail" and v not in ("short", "name"):
            v = "short"
        if k in ("phoneAlerts", "phoneOnInput", "phoneOnDone", "phoneOnLimit", "phoneAccess",
                 "phoneAllowReplies", "phoneKeepAwake", "phoneHttps", "phonePush"):
            v = bool(v)
        if k == "limitWarnPct":
            v = max(0, min(100, int(v or 0)))
        if k in ("ragUpdateOnSessionEnd", "chatAppWindow", "notifications", "dockBounce", "autoResume", "menuBar"):
            v = bool(v)
        if k == "chatAccounts":
            v = [{"id": x["id"], "name": str(x.get("name") or x["id"]).strip()[:40]}
                 for x in (v or []) if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", str(x.get("id", "")))]
        if k == "copilotProfiles":
            seen, clean = set(), []
            for x in v or []:
                name, home = str(x.get("name") or "").strip()[:40], str(x.get("home") or "").strip()
                if re.fullmatch(r"[\w .\-]+", name) and re.fullmatch(r"~?/[\w./\-]+", home) and name not in seen:
                    seen.add(name)
                    clean.append({"name": name, "home": home})
            v = clean
        if k == "ragVaults":
            v = [{"name": (str(x.get("name") or "") or os.path.basename(str(x["path"]).rstrip("/"))).strip()[:40],
                  "path": _norm(str(x["path"]))} for x in (v or []) if x.get("path")]
        if k == "ragScripts":
            v = str(v or DEFAULT_SETTINGS["ragScripts"]).strip()
        if k == "labels":
            v = {str(e).lower(): str(l).strip()[:30] for e, l in (v or {}).items() if str(l).strip()}
        cur[k] = v
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = SETTINGS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cur, f, indent=2)
    os.replace(tmp, SETTINGS_PATH)
    return load_settings()


def claude_exe(settings=None):
    settings = settings or load_settings()
    p = os.path.expanduser(settings.get("claudePath") or "")
    if p and os.path.isfile(p):
        return p
    found = macos.which("claude")
    if found:
        return found
    for cand in (os.path.join(HOME, ".local", "bin", "claude"), os.path.join(HOME, ".claude", "local", "claude"),
                 "/opt/homebrew/bin/claude", "/usr/local/bin/claude", os.path.join(HOME, ".npm-global", "bin", "claude")):
        if os.path.isfile(cand):
            return cand
    return None


def detect_tools(settings=None):
    """What's installed on this Mac (for the Settings page)."""
    import subprocess
    exe = claude_exe(settings)
    version = None
    if exe:
        try:
            r = subprocess.run([exe, "--version"], capture_output=True, timeout=15, env=clean_child_env(),
                               stdin=subprocess.DEVNULL)
            version = r.stdout.decode(errors="replace").strip() or None
        except Exception:
            pass
    tools = {"claude": {"name": "Claude Code", "path": exe, "version": version}}
    for key, name, cmd in (("copilot", "GitHub Copilot CLI", "copilot"), ("codex", "OpenAI Codex CLI", "codex"),
                           ("gemini", "Gemini CLI", "gemini"), ("gh", "GitHub CLI", "gh"), ("code", "VS Code", "code")):
        tools[key] = {"name": name, "path": macos.which(cmd)}
    if not tools["code"]["path"]:
        tools["code"]["path"] = macos.app_installed("Visual Studio Code")
    tools["iterm"] = {"name": "iTerm", "path": macos.app_installed("iTerm")}
    for key, name in (("chrome", "Google Chrome"), ("edge", "Microsoft Edge")):
        tools[key] = {"name": name, "path": macos.app_installed(name)}
    return tools


def guess_label(email, org_type=None, settings=None):
    settings = settings or {}
    labels = {k.lower(): v for k, v in settings.get("labels", {}).items()}
    if email and email.lower() in labels:
        return labels[email.lower()]
    if org_type and any(t in org_type for t in ("team", "enterprise")):
        return "Work"
    if email and "@" in email:
        domain = email.split("@")[1].lower()
        if domain in PERSONAL_DOMAINS:
            return "Personal"
        if domain.endswith(".edu") or ".edu." in domain or ".ac." in domain:
            return "School"
        return "Work"
    return "Unknown"


# --------------------------------------------------------------------------- processes
list_processes = macos.list_processes

# id, display name, vendor, category
AGENT_KINDS = {
    "claude-code":   ("Claude Code", "Anthropic", "CLI agent"),
    "claude-desktop": ("Claude Desktop", "Anthropic", "Desktop app"),
    "ms-copilot":    ("Microsoft Copilot", "Microsoft", "Desktop app"),
    "gh-copilot-cli": ("GitHub Copilot CLI", "GitHub", "CLI agent"),
    "codex":         ("OpenAI Codex", "OpenAI", "CLI agent"),
    "chatgpt":       ("ChatGPT Desktop", "OpenAI", "Desktop app"),
    "gemini-cli":    ("Gemini CLI", "Google", "CLI agent"),
    "aider":         ("Aider", "Aider", "CLI agent"),
    "opencode":      ("opencode", "SST", "CLI agent"),
    "amp":           ("Amp", "Sourcegraph", "CLI agent"),
    "cursor":        ("Cursor", "Anysphere", "AI IDE"),
    "windsurf":      ("Windsurf", "Windsurf", "AI IDE"),
    "vscode":        ("VS Code", "Microsoft", "IDE"),
    "ollama":        ("Ollama", "Ollama", "Local models"),
    "lmstudio":      ("LM Studio", "LM Studio", "Local models"),
}

_APP_MAIN = re.compile(r"/([^/]+)\.app/contents/macos/[^/]+$")


def outer_app(exe):
    """'claude' for /Applications/Claude.app/Contents/MacOS/Claude; None for helpers inside an app's
    Frameworks folder (they're part of the main process's tree) and for non-app binaries."""
    xl = (exe or "").lower()
    if xl.count(".app/") != 1:
        return None
    m = _APP_MAIN.search(xl)
    return m.group(1) if m else None


def classify(p):
    n = (p.get("n") or "").lower()
    x = (p.get("x") or "")
    xl = x.lower()
    argv = p.get("argv") or []
    a0 = os.path.basename(argv[0]).lower() if argv else ""
    c = (p.get("c") or "").lower()
    app = outer_app(x)
    if app:
        return {"claude": "claude-desktop", "chatgpt": "chatgpt", "cursor": "cursor", "windsurf": "windsurf",
                "visual studio code": "vscode", "visual studio code - insiders": "vscode", "ollama": "ollama",
                "lm studio": "lmstudio", "copilot": "ms-copilot", "microsoft copilot": "ms-copilot"}.get(app)
    if ".app/" in xl and "/claude.app/" in xl:
        return None  # Claude Desktop helpers
    if a0 == "claude" or n == "claude" or "/.local/share/claude/versions/" in xl or re.search(r"/claude-code/[^/]+/claude$", xl):
        return "claude-code"
    if n in ("node", "bun", "deno") or a0 in ("node", "bun", "deno"):
        if "@anthropic-ai/claude-code" in c:
            return "claude-code"
        if "@github/copilot" in c and "language-server" not in c:
            return "gh-copilot-cli"
        if "@openai/codex" in c:
            return "codex"
        if "gemini-cli" in c or "@google/gemini" in c:
            return "gemini-cli"
        if "@sourcegraph/amp" in c:
            return "amp"
        return None
    if a0 == "copilot" or n == "copilot":
        return None if "language-server" in c else "gh-copilot-cli"
    if a0 == "codex" or n == "codex":
        return "codex"
    if a0 == "gemini" or n == "gemini":
        return "gemini-cli"
    if a0 == "aider" or n == "aider" or (n.startswith("python") and re.search(r"[/ ]aider( |$)", c)):
        return "aider"
    if a0 == "opencode" or n == "opencode":
        return "opencode"
    if a0 == "amp" or n == "amp":
        return "amp"
    if n == "ollama" or a0 == "ollama":
        return "ollama"
    if n == "lms":
        return "lmstudio"
    return None


HOST_APPS = {
    "terminal": "Terminal", "iterm": "iTerm", "iterm2": "iTerm", "visual studio code": "VS Code", "cursor": "Cursor",
    "windsurf": "Windsurf", "warp": "Warp", "ghostty": "Ghostty", "wezterm": "WezTerm", "alacritty": "Alacritty",
    "kitty": "kitty", "intellij idea": "IntelliJ IDEA", "pycharm": "PyCharm", "webstorm": "WebStorm",
    "rider": "Rider", "zed": "Zed", "tabby": "Tabby", "hyper": "Hyper", "claude": "Claude Desktop",
}


def host_of(p):
    app = outer_app(p.get("x"))
    if app in HOST_APPS:
        return HOST_APPS[app]
    n = (p.get("n") or "").lower()
    if n in ("tmux", "screen"):
        return n
    if "agentdashboard.py" in (p.get("c") or "").lower():
        return "gRill"
    return None


# --------------------------------------------------------------------------- transcripts
class TranscriptCache:
    """Incrementally parses Claude Code .jsonl transcripts (only new bytes each pass)."""

    def __init__(self):
        self.files = {}
        self.lock = threading.Lock()

    def get(self, path):
        with self.lock:
            st = self.files.get(path)
            try:
                size = os.path.getsize(path)
            except OSError:
                return None
            if st is None or size < st["offset"]:
                st = self.files[path] = {
                    "offset": 0, "msgs": {}, "prompts": 0, "tools": 0, "last": None,
                    "first": None, "branch": None, "cwd": None, "title": None, "models": {},
                    "firstPrompt": None, "recentPrompts": [], "files": {}, "toolCounts": {},
                    "lastText": None, "version": None, "entrypoint": None, "cmdDirs": {},
                }
            if size > st["offset"]:
                self._consume(path, st)
            return st

    def _consume(self, path, st):
        with open(path, "rb") as f:
            f.seek(st["offset"])
            chunk = f.read()
        end = chunk.rfind(b"\n")
        if end < 0:
            return
        st["offset"] += end + 1
        for raw in chunk[: end + 1].splitlines():
            try:
                d = json.loads(raw)
            except Exception:
                continue
            t = d.get("type")
            ts = _iso_to_ms(d.get("timestamp"))
            if ts:
                st["last"] = max(st["last"] or 0, ts)
                st["first"] = min(st["first"] or ts, ts)
            if d.get("gitBranch"):
                st["branch"] = d["gitBranch"]
            if d.get("cwd"):
                st["cwd"] = d["cwd"]
            for k in ("customTitle", "aiTitle"):
                if d.get(k):
                    st["title"] = d[k]
            if t == "summary" and d.get("summary") and not st["title"]:
                st["title"] = d["summary"]
            if d.get("version"):
                st["version"] = d["version"]
            if d.get("entrypoint"):
                st["entrypoint"] = d["entrypoint"]
            msg = d.get("message") or {}
            if t == "user" and not d.get("isMeta") and not d.get("isSidechain"):
                content = msg.get("content")
                if isinstance(content, str) or (
                        isinstance(content, list) and content
                        and not any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content)):
                    st["prompts"] += 1
                    text = content if isinstance(content, str) else " ".join(
                        b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
                    text = _clean_prompt(text)
                    if text:
                        if st["firstPrompt"] is None:
                            st["firstPrompt"] = text
                        else:
                            st["recentPrompts"] = (st["recentPrompts"] + [text])[-8:]
            elif t == "assistant":
                content = msg.get("content") or []
                for b in content:
                    if not isinstance(b, dict):
                        continue
                    if b.get("type") == "tool_use":
                        st["tools"] += 1
                        name = b.get("name") or "?"
                        st["toolCounts"][name] = st["toolCounts"].get(name, 0) + 1
                        fp = (b.get("input") or {}).get("file_path") or (b.get("input") or {}).get("notebook_path")
                        if fp and name in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
                            st["files"][fp] = st["files"].get(fp, 0) + 1
                        if name == "Bash":  # folders the command clearly works in (cd / pushd / git -C)
                            for cd in gitinfo.command_dirs((b.get("input") or {}).get("command"), d.get("cwd") or st["cwd"]):
                                st["cmdDirs"][cd] = st["cmdDirs"].get(cd, 0) + 1
                    elif b.get("type") == "text" and (b.get("text") or "").strip() and not d.get("isSidechain"):
                        st["lastText"] = b["text"].strip()[:1500]
                u = msg.get("usage")
                mid = msg.get("id") or d.get("uuid")
                model = msg.get("model")
                if u and mid and model != "<synthetic>":
                    st["msgs"][mid] = (
                        ts or 0, model,
                        u.get("input_tokens") or 0, u.get("output_tokens") or 0,
                        u.get("cache_read_input_tokens") or 0, u.get("cache_creation_input_tokens") or 0,
                    )
                    if model:
                        st["models"][model] = st["models"].get(model, 0) + 1

    @staticmethod
    def totals(st):
        tot = {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "messages": 0}
        for (_, _, i, o, cr, cw) in st["msgs"].values():
            tot["input"] += i; tot["output"] += o; tot["cacheRead"] += cr; tot["cacheWrite"] += cw
            tot["messages"] += 1
        return tot




# --------------------------------------------------------------------------- API-price estimate
# $ per million tokens (input, output) on the Claude API; cache reads cost 0.1x input, cache writes 1.25x.
# Longest matching key wins. An estimate only: Pro/Max plans are flat-rate, Enterprise is billed by the org.
PRICES = {
    "fable-5-2": (8, 40), "mythos-5-2": (8, 40), "fable": (10, 50), "mythos": (10, 50),
    "opus-5-5": (4, 20), "opus-5": (5, 25), "opus-4": (5, 25),
    "sonnet-5": (2, 10), "sonnet-4": (3, 15), "haiku-5": (0.10, 0.50), "haiku-4": (1, 5),
}
_PRICE_KEYS = sorted(PRICES, key=len, reverse=True)


def model_cost(model, i, o, cr, cw):
    """Dollars at API prices for one response, or None for an unknown model."""
    m = (model or "").lower()
    key = next((k for k in _PRICE_KEYS if k in m), None)
    if key is None:
        return None
    pin, pout = PRICES[key]
    return (i * pin + o * pout + cr * pin * 0.1 + cw * pin * 1.25) / 1e6


# --------------------------------------------------------------------------- plan usage (status-line recorder)
USAGE_RECORD = "agent-dashboard-usage.json"
_rec_cache = {}    # record path -> (mtime, data)
_sl_cache = {}     # settings.json path -> (mtime, recorder state)


def _read_usage_record(cfg_dir):
    p = os.path.join(cfg_dir, USAGE_RECORD)
    try:
        mt = os.path.getmtime(p)
    except OSError:
        return None
    hit = _rec_cache.get(p)
    if hit and hit[0] == mt:
        return hit[1]
    data = _read_json(p, None)
    _rec_cache[p] = (mt, data)
    return data


def recorder_state(cfg_dir):
    """'on' | 'off' | 'other' (the account has its own status line)."""
    p = os.path.join(cfg_dir, "settings.json")
    try:
        mt = os.path.getmtime(p)
    except OSError:
        return "off"
    hit = _sl_cache.get(p)
    if hit and hit[0] == mt:
        return hit[1]
    sl = (_read_json(p, {}) or {}).get("statusLine")
    txt = json.dumps(sl or "")
    val = "off" if not sl else ("on" if "statusline.py" in txt and "agent-dashboard" in txt.lower() else "other")
    _sl_cache[p] = (mt, val)
    return val


def _next_month_ms():
    now = datetime.now()
    first = datetime(now.year + (now.month == 12), now.month % 12 + 1, 1)
    return int(first.timestamp() * 1000)


def _money(minor, exp=2):
    try:
        return f"${int(minor) / 10 ** int(exp):,.2f}"
    except (TypeError, ValueError):
        return None


def _limits(cfg_dir, cfg):
    """Plan limits for an account: Claude Code's cached ones, the status-line record when newer
    (personal plans: current session / week), and the Enterprise monthly spend."""
    util = (cfg.get("cachedUsageUtilization") or {})
    limits, fetched = {}, util.get("fetchedAtMs")
    for key, name in (("five_hour", "Current session"), ("seven_day", "Current week"),
                      ("seven_day_opus", "7-day Opus"), ("seven_day_sonnet", "7-day Sonnet")):
        v = (util.get("utilization") or {}).get(key)
        if isinstance(v, dict) and v.get("utilization") is not None:
            limits[key] = {"name": name, "pct": v.get("utilization"), "resetsAt": _iso_to_ms(v.get("resets_at"))}
    source = "cache" if limits else None
    rec = _read_usage_record(cfg_dir)
    if rec and (rec.get("at") or 0) > (fetched or 0):
        rl = rec.get("rate_limits") or {}
        for key, name in (("five_hour", "Current session"), ("seven_day", "Current week")):
            v = rl.get(key)
            if isinstance(v, dict) and v.get("used_percentage") is not None:
                limits[key] = {"name": name, "pct": round(float(v["used_percentage"])), "resetsAt": _ms(v.get("resets_at"))}
        sp = rl.get("spend_limit")
        if isinstance(sp, dict) and sp.get("used_percentage") is not None:
            limits["spend"] = {"name": "Monthly spend", "pct": round(float(sp["used_percentage"]), 1),
                               "resetsAt": _ms(sp.get("resets_at")),
                               "detail": (f"${sp['used_usd']:,.2f} of ${sp.get('limit_usd', 0):,.2f}"
                                          if sp.get("used_usd") is not None else None)}
        fetched, source = rec["at"], "status line"
    # Enterprise / usage-based: the monthly spend cached by Claude Code (no reset date: next month, estimated)
    spend = (util.get("utilization") or {}).get("spend") or {}
    used, lim = (spend.get("used") or {}), (spend.get("limit") or {})
    if "spend" not in limits and spend.get("enabled") and lim.get("amount_minor"):
        pct = 100.0 * (used.get("amount_minor") or 0) / lim["amount_minor"]
        limits["spend"] = {"name": "Monthly spend", "pct": round(pct, 1) if pct < 10 else round(pct),
                           "resetsAt": _next_month_ms(), "resetsEstimated": True,
                           "detail": f"{_money(used.get('amount_minor') or 0, used.get('exponent', 2))} of "
                                     f"{_money(lim['amount_minor'], lim.get('exponent', 2))}"
                                     + ("" if (used.get("currency") or "USD") == "USD" else f" {used.get('currency')}")}
        source = source or "cache"
    return limits, fetched, source


# --------------------------------------------------------------------------- accounts
def claude_profiles(settings):
    """Each Claude Code config dir (CLAUDE_CONFIG_DIR) is one profile = one signed-in account."""
    default = _norm(os.path.join(HOME, ".claude"))
    dirs = [(default, os.path.join(HOME, ".claude.json"))]
    extra = set()
    for pat in (".claude-*", ".claude_*"):
        extra.update(_norm(p) for p in glob.glob(os.path.join(HOME, pat))
                     if os.path.isdir(p) and not re.search(r"\.(lock|bak|backup|old|tmp)$", p, re.I))
    if os.environ.get("CLAUDE_CONFIG_DIR"):
        extra.add(_norm(os.environ["CLAUDE_CONFIG_DIR"]))
    extra.update(_norm(os.path.expandvars(p)) for p in settings.get("claudeConfigDirs", []))
    for d in sorted(extra):
        if d != default:
            dirs.append((d, os.path.join(d, ".claude.json")))
    names = {_norm(p["dir"]): p.get("name") for p in settings.get("claudeProfiles", [])}
    profiles = []
    for i, (cfg_dir, cfg_file) in enumerate(dirs):
        if not os.path.isdir(cfg_dir):
            continue
        profile_name = "Default" if i == 0 else (names.get(cfg_dir) or os.path.basename(cfg_dir).lstrip("."))
        profiles.append(_make_profile(cfg_dir, cfg_file, _read_json(cfg_file, {}) or {}, profile_name, settings))
    # Two profiles can be signed in to the same account (e.g. ~/.claude used by VS Code and ~/.claude-personal).
    # Plan limits are per account, so all of them show the newest reading from any of those profiles.
    newest = {}
    for p in profiles:
        a = p["account"]
        if a["signedIn"] and a["limits"] and (a["limitsFetchedAt"] or 0) >= (newest.get(a["id"], {}).get("limitsFetchedAt") or 0):
            newest[a["id"]] = a
    for p in profiles:
        a, best = p["account"], newest.get(p["account"]["id"])
        if best is not None and best is not a:
            a.update(limits=best["limits"], limitsFetchedAt=best["limitsFetchedAt"], limitsSource=best["limitsSource"])
    return profiles


def _make_profile(cfg_dir, cfg_file, cfg, profile_name, settings):
    """Profile + account record from a parsed .claude.json."""
    oa = cfg.get("oauthAccount") or {}
    email = oa.get("emailAddress")
    limits, fetched, source = _limits(cfg_dir, cfg)
    acc_id = "claude:" + (oa.get("accountUuid") or os.path.basename(cfg_dir))
    return {
        "configDir": cfg_dir,
        "cfg": {"mcpServers": cfg.get("mcpServers") or {}},
        "account": {
            "id": acc_id,
            "provider": "Anthropic",
            "product": "Claude Code",
            "identity": email or ("API key / not signed in" if cfg else "not signed in"),
            "displayName": oa.get("displayName") or oa.get("fullName"),
            "org": oa.get("organizationName"),
            "plan": _claude_plan(oa),
            "role": oa.get("organizationRole"),
            "label": guess_label(email, oa.get("organizationType"), settings),
            "source": cfg_file,
            "configDir": cfg_dir,
            "profileName": profile_name,
            "signedIn": bool(email),
            "limits": limits,
            "limitsFetchedAt": fetched,
            "limitsSource": source,
            "usageRecorder": recorder_state(cfg_dir),
        },
    }


def _claude_plan(oa):
    t = (oa.get("organizationType") or "")
    return {
        "claude_pro": "Pro", "claude_max": "Max", "claude_team": "Team",
        "claude_enterprise": "Enterprise", "claude_free": "Free",
    }.get(t, t.replace("claude_", "").title() or None)


def other_accounts(settings):
    """Accounts for non-Claude agents, keyed by agent kind (Copilot: one per profile)."""
    import copilot
    res = copilot.accounts(settings)
    # OpenAI Codex: only whether it's signed in. Its auth.json holds tokens, so it isn't read.
    if os.path.isfile(os.path.join(HOME, ".codex", "auth.json")):
        res["codex"] = {"id": "openai:codex", "provider": "OpenAI", "product": "Codex",
                        "identity": "signed in (details not read)", "label": "Unknown", "source": "~/.codex"}
    # Gemini CLI
    ga = _read_json(os.path.join(HOME, ".gemini", "google_accounts.json"), {}) or {}
    if ga.get("active"):
        res["gemini-cli"] = {
            "id": "google:" + ga["active"], "provider": "Google", "product": "Gemini CLI",
            "identity": ga["active"], "label": guess_label(ga["active"], None, settings),
            "source": "~/.gemini/google_accounts.json",
        }
    return res


def vscode_ai_extensions():
    seen = {}
    for p in glob.glob(os.path.join(HOME, ".vscode", "extensions", "*")):
        m = re.match(r"(.+?)-(\d+\.\d+\.\d+)", os.path.basename(p))
        if m and re.search(r"copilot|claude|codex|cline|continue|roo|gemini|tabnine|codeium|amazon-q", m.group(1), re.I):
            seen[m.group(1)] = m.group(2)
    return [f"{k} {v}" for k, v in sorted(seen.items())]


# --------------------------------------------------------------------------- scanner
class Scanner:
    def __init__(self, interval=5.0):
        self.interval = interval
        self.transcripts = TranscriptCache()
        self.state = {"agents": [], "accounts": [], "scannedAt": None, "error": None}
        self.history = {"days": [], "accounts": [], "scannedAt": None}
        self.sessions = {}
        self.launching = {}   # sessionId -> time Resume was clicked, until claude shows up
        self.on_session_end = None  # callback(config_dir) when a Claude Code session stops/closes
        self._prev_sessions = None  # {pid: config dir} of Claude Code sessions in the last scan
        self._launchers = {}  # agent pid -> launcher shell pid
        self._prev_cpu = {}
        self._prev_t = None
        self._host = macos.computer_name()
        self.lock = threading.Lock()

    def start(self):
        threading.Thread(target=self._loop, args=(self.scan, self.interval), daemon=True).start()
        threading.Thread(target=self._loop, args=(self.scan_history, 20), daemon=True).start()

    @staticmethod
    def _loop(fn, every):
        while True:
            t0 = time.time()
            try:
                fn()
            except Exception:  # keep the loop alive
                traceback.print_exc()
            time.sleep(max(1.0, every - (time.time() - t0)))

    # ---- live scan
    def scan(self):
        import copilot
        settings = load_settings()
        now = time.time()
        try:
            procs = list_processes()
            err = None
        except Exception as e:
            procs, err = {}, f"process scan failed: {e}"

        # CPU% from consecutive samples of cumulative CPU time (seconds)
        cpu = {}
        if self._prev_t:
            dt = now - self._prev_t
            for pid, p in procs.items():
                prev = self._prev_cpu.get((pid, p.get("s")))
                if prev is not None and p.get("t") is not None and dt > 0:
                    cpu[pid] = max(0.0, (p["t"] - prev) / dt / CPU_COUNT * 100)
        self._prev_cpu = {(pid, p.get("s")): p.get("t") for pid, p in procs.items() if p.get("t") is not None}
        self._prev_t = now

        kinds = {pid: classify(p) for pid, p in procs.items()}
        children = {}
        for pid, p in procs.items():
            children.setdefault(p.get("pp"), []).append(pid)

        def parent_of(pid):
            p = procs.get(pid)
            pp = procs.get(p.get("pp")) if p else None
            # guard against PID reuse: parent must be older than child
            if pp and (pp.get("s") or 0) <= (p.get("s") or 0) + 1000:
                return pp["p"]
            return None

        roots = []
        for pid, k in kinds.items():
            if not k:
                continue
            par = parent_of(pid)
            if par is not None and kinds.get(par) == k:
                continue
            roots.append(pid)
        root_set = set(roots)

        profiles = claude_profiles(settings)
        sessions = {}
        for prof in profiles:
            for f in glob.glob(os.path.join(prof["configDir"], "sessions", "*.json")):
                d = _read_json(f)
                if isinstance(d, dict) and d.get("pid"):
                    sessions.setdefault(d["pid"], []).append((prof, d))
        others = other_accounts(settings)
        accounts = {prof["account"]["id"]: prof["account"] for prof in profiles}

        agents = []
        for pid in roots:
            p = procs[pid]
            k = kinds[pid]
            name, vendor, category = AGENT_KINDS[k]
            # subtree (excluding other agents' subtrees)
            tree, stack = [], [pid]
            while stack:
                q = stack.pop()
                tree.append(q)
                stack.extend(c for c in children.get(q, []) if c not in root_set and parent_of(c) == q)
            mem = sum(procs[q].get("m") or 0 for q in tree)
            cpu_pct = sum(cpu.get(q, 0) for q in tree)
            # host: nearest known ancestor app / other agent
            host, a, hops = None, parent_of(pid), 0
            while a is not None and hops < 12 and not host:
                if a in root_set:
                    host = AGENT_KINDS[kinds[a]][0]
                else:
                    host = host_of(procs[a])
                a, hops = parent_of(a), hops + 1
            ag = {
                "pid": pid, "kind": k, "name": name, "vendor": vendor, "category": category,
                "startedAt": p.get("s") or None, "cpu": round(cpu_pct, 1), "memory": mem,
                "processes": len(tree), "host": host, "exe": p.get("x") or (p.get("argv") or [None])[0],
                "status": "active" if cpu_pct >= 2 else "idle", "accountId": None,
            }
            if k == "claude-code":
                self._attach_claude_session(ag, p, sessions.get(pid, []))
            elif k == "gh-copilot-cli":
                acc = copilot.annotate(ag, settings, others)
                if acc:
                    accounts[acc["id"]] = acc
            elif k in others:
                acc = others[k]
                accounts[acc["id"]] = acc
                ag["accountId"] = acc["id"]
            elif k == "claude-desktop":
                ag["accountNote"] = "claude.ai sign-in inside the app (not stored in a readable local file)"
            elif k == "vscode":
                ag["extensions"] = vscode_ai_extensions()
                ag["accountNote"] = "GitHub/Copilot sign-in is kept in VS Code's encrypted secret store"
            agents.append(ag)

        # Show accounts for other agents even if not running right now
        for acc in others.values():
            if acc["identity"] and "unknown" not in acc["identity"]:
                accounts.setdefault(acc["id"], acc)

        counts = {}
        for ag in agents:
            if ag.get("accountId"):
                counts[ag["accountId"]] = counts.get(ag["accountId"], 0) + 1
        for acc in accounts.values():
            acc["running"] = counts.get(acc["id"], 0)

        agents.sort(key=lambda a: (a["vendor"] != "Anthropic", a["category"] == "IDE", -(a["startedAt"] or 0)))
        launchers = {}
        for ag in agents:
            par = parent_of(ag["pid"])
            if par is not None and macos.is_launcher(procs[par].get("c")):
                launchers[ag["pid"]] = par
                ag["launchedByDashboard"] = True
        # Claude Code sessions that were running last scan and are gone now = stopped or closed
        # (Stop button, closed tab/window, /exit, crash). Skipped if the process scan failed.
        if not err:
            current = {a["pid"]: a.get("configDir") for a in agents if a["kind"] == "claude-code" and a.get("sessionId")}
            if self._prev_sessions is not None and self.on_session_end:
                for cfg in {c for pid, c in self._prev_sessions.items() if pid not in current and c}:
                    try:
                        self.on_session_end(cfg)
                    except Exception:
                        traceback.print_exc()
            self._prev_sessions = current
        with self.lock:
            self._launchers = launchers
            self.state = {
                "agents": agents, "accounts": list(accounts.values()),
                "scannedAt": int(now * 1000), "error": err, "host": self._host,
                "copilotProfiles": copilot.profiles_snapshot(settings),
            }

    def _attach_claude_session(self, ag, proc, candidates):
        start = proc.get("s") or 0
        m = re.search(r"(?:--resume|-r|--session-id)[ =]\"?([0-9a-fA-F-]{36})", proc.get("c") or "")
        if m:
            ag["resumedFrom"] = m.group(1).lower()
        cand = [c for c in candidates if (c[1].get("startedAt") or 0) >= start - 10_000] or candidates
        if not cand and m and m.group(1).lower() in self.sessions:
            # No session file (e.g. child-session mode) - fall back to the id on the command line.
            past = self.sessions[m.group(1).lower()]
            profs = claude_profiles(load_settings())
            prof = (next((p for p in profs if p["configDir"] == past.get("configDir")), None)
                    or next((p for p in profs if p["account"]["id"] == past["accountId"]), None))
            if prof:
                cand = [(prof, {"sessionId": past["sessionId"], "cwd": past["cwd"], "entrypoint": "cli",
                                "version": past["version"], "startedAt": start})]
        if not cand:
            ag["accountNote"] = "no session file - helper/subprocess, or signed in via API key"
            return
        prof, s = max(cand, key=lambda c: c[1].get("startedAt") or 0)
        acc = prof["account"]
        ag.update({
            "accountId": acc["id"], "sessionId": s.get("sessionId"), "cwd": s.get("cwd"),
            "status": _status(s.get("status")) or ag["status"], "statusDetail": s.get("status"),
            "sessionName": s.get("name"),
            "sessionNameSource": s.get("nameSource"),
            "entrypoint": s.get("entrypoint"), "version": s.get("version"),
            "sessionKind": s.get("kind"), "configDir": prof["configDir"],
            "statusSince": s.get("statusUpdatedAt"),
        })
        ep = {"cli": "Terminal", "claude-vscode": "VS Code extension", "claude-desktop": "Claude Desktop",
              "sdk-ts": "Agent SDK (TS)", "sdk-py": "Agent SDK (Python)", "sdk-cli": "Agent SDK"}
        if s.get("entrypoint"):
            ag["entrypointLabel"] = ep.get(s["entrypoint"], s["entrypoint"])
        sid = s.get("sessionId")
        if sid:
            paths = glob.glob(os.path.join(prof["configDir"], "projects", "*", sid + ".jsonl"))
            if paths:
                st = self.transcripts.get(paths[0])
                if st:
                    sub = glob.glob(os.path.join(os.path.dirname(paths[0]), sid, "subagents", "*.jsonl"))
                    sub_tot = {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "messages": 0}
                    sts = [st]
                    for sp in sub:
                        sst = self.transcripts.get(sp)
                        if sst:
                            sts.append(sst)
                            for k2, v in self.transcripts.totals(sst).items():
                                sub_tot[k2] += v
                    models = sorted(st["models"].items(), key=lambda kv: -kv[1])
                    ag.update({
                        "model": models[0][0] if models else None,
                        "models": [m for m, _ in models],
                        "tokens": self.transcripts.totals(st), "subagentTokens": sub_tot,
                        "subagents": len(sub), "prompts": st["prompts"], "toolCalls": st["tools"],
                        "lastActivity": st["last"], "branch": st["branch"], "title": st["title"],
                    })
                    try:
                        ag["repos"] = gitinfo.session_repos(s.get("cwd") or st["cwd"], sts)
                    except Exception:
                        traceback.print_exc()

    # ---- 30-day history from transcripts (per account, per local day; projects and models too)
    def scan_history(self, days=30):
        import switch_account
        settings = load_settings()
        cutoff = time.time() - days * 86400
        today = datetime.now().date()
        day_keys = [(today - timedelta(days=i)).isoformat() for i in range(days - 1, -1, -1)]
        index = {d: n for n, d in enumerate(day_keys)}
        series, projects = [], {}
        for prof in claude_profiles(settings):
            acc = prof["account"]
            per_day = {d: {"tokens": 0, "output": 0, "messages": 0, "cacheRead": 0, "cost": 0.0, "models": {}}
                       for d in day_keys}
            models = {}
            for f in glob.glob(os.path.join(prof["configDir"], "projects", "**", "*.jsonl"), recursive=True):
                try:
                    if os.path.getmtime(f) < cutoff:
                        continue
                except OSError:
                    continue
                st = self.transcripts.get(f)
                if not st:
                    continue
                proj = None
                moved = switch_account.session_id_of(f) in switch_account.moves()
                for (ts, model, i, o, cr, cw) in st["msgs"].values():
                    if not ts:
                        continue
                    if moved and not switch_account.counts_for(prof["configDir"], f, ts):
                        continue  # copied history from before a Switch account: counted for the old account
                    d = datetime.fromtimestamp(ts / 1000).date().isoformat()
                    if d not in per_day:
                        continue
                    tok, cost = i + o + cw, model_cost(model, i, o, cr, cw) or 0.0
                    b = per_day[d]
                    b["tokens"] += tok
                    b["output"] += o
                    b["cacheRead"] += cr
                    b["messages"] += 1
                    b["cost"] += cost
                    if model:
                        models[model] = models.get(model, 0) + tok
                        bm = b["models"].setdefault(model, [0, 0.0])
                        bm[0] += tok
                        bm[1] += cost
                    if proj is None:
                        cwd = st.get("cwd") or os.path.basename(os.path.dirname(f))
                        proj = projects.setdefault(cwd, {"path": cwd, "name": os.path.basename(cwd.rstrip("/")) or cwd,
                                                         "tokens": [0] * days, "cost": [0.0] * days,
                                                         "messages": [0] * days, "accounts": {}})
                    n = index[d]
                    proj["tokens"][n] += tok
                    proj["cost"][n] += cost
                    proj["messages"][n] += 1
                    proj["accounts"][acc["label"] or acc["identity"]] = 1
            series.append({
                "accountId": acc["id"], "identity": acc["identity"], "label": acc["label"],
                "days": [per_day[d] for d in day_keys], "models": models, "configDir": prof["configDir"],
            })
        # one series per account (the same account may be signed in in two config folders)
        merged = {}
        for s in series:
            m = merged.get(s["accountId"])
            if not m:
                merged[s["accountId"]] = {**s, "days": [{**d, "models": {k: list(v) for k, v in d["models"].items()}}
                                                        for d in s["days"]], "models": dict(s["models"])}
                continue
            for a, b in zip(m["days"], s["days"]):
                for k, v in b.items():
                    if k == "models":
                        for mk, (t, c) in v.items():
                            am = a["models"].setdefault(mk, [0, 0.0])
                            am[0] += t
                            am[1] += c
                    else:
                        a[k] += v
            for k, v in s["models"].items():
                m["models"][k] = m["models"].get(k, 0) + v
        top = sorted(projects.values(), key=lambda p: -sum(p["tokens"]))[:60]
        for p in top:
            p["accounts"] = sorted(p["accounts"])
        sessions = self._index_sessions(settings)
        with self.lock:
            self.history = {"days": day_keys, "accounts": list(merged.values()), "profiles": series,
                            "projects": top, "scannedAt": int(time.time() * 1000)}
            self.sessions = sessions

    # ---- past sessions index (top-level transcripts, last 90 days)
    def _index_sessions(self, settings, days=90):
        import switch_account
        cutoff = time.time() - days * 86400
        out = {}
        for prof in claude_profiles(settings):
            acc = prof["account"]
            for f in glob.glob(os.path.join(prof["configDir"], "projects", "*", "*.jsonl")):
                try:
                    if os.path.getmtime(f) < cutoff:
                        continue
                except OSError:
                    continue
                st = self.transcripts.get(f)
                if not st or not st["msgs"]:  # skip sessions with no model replies (e.g. just /exit)
                    continue
                sid = os.path.splitext(os.path.basename(f))[0]
                sub = glob.glob(os.path.join(os.path.dirname(f), sid, "subagents", "*.jsonl"))
                tot = self.transcripts.totals(st)
                for sp in sub:
                    sst = self.transcripts.get(sp)
                    if sst:
                        for k, v in self.transcripts.totals(sst).items():
                            tot[k] += v
                if sid in out:  # same session in two accounts (Switch account): show the copy it lives in now
                    owner = switch_account.current_owner(sid)
                    if owner and _norm(owner) != _norm(prof["configDir"]):
                        continue
                    if not owner and (out[sid]["end"] or 0) >= (st["last"] or 0):
                        continue
                models = sorted(st["models"].items(), key=lambda kv: -kv[1])
                files = sorted(st["files"].items(), key=lambda kv: -kv[1])
                out[sid] = {
                    "sessionId": sid, "accountId": acc["id"], "identity": acc["identity"], "label": acc["label"],
                    "configDir": prof["configDir"], "cwd": st["cwd"], "branch": st["branch"],
                    "title": st["title"], "firstPrompt": st["firstPrompt"], "recentPrompts": st["recentPrompts"],
                    "lastText": st["lastText"], "files": [p for p, _ in files[:25]], "fileCount": len(files),
                    "toolCounts": dict(sorted(st["toolCounts"].items(), key=lambda kv: -kv[1])),
                    "prompts": st["prompts"], "toolCalls": st["tools"], "tokens": tot, "subagents": len(sub),
                    "models": [m for m, _ in models], "start": st["first"], "end": st["last"],
                    "version": st["version"], "entrypoint": st["entrypoint"],
                    "cwdExists": bool(st["cwd"]) and os.path.isdir(st["cwd"]),
                }
        return out

    # ---- actions
    def resume_session(self, session_id, terminals=None, title=None):
        if not re.fullmatch(r"[0-9a-fA-F-]{36}", session_id or ""):
            raise ValueError("invalid session id")
        s = self.sessions.get(session_id)
        if not s:
            raise ValueError("unknown session")
        if any(session_id in (a.get("sessionId"), a.get("resumedFrom")) for a in self.state["agents"]):
            raise ValueError("this session is already running")
        if session_id in self.launching:
            raise ValueError("this session is already starting")
        if not s["cwdExists"]:
            raise ValueError(f"the session's folder no longer exists: {s['cwd']}")
        title = title or s["title"] or session_id
        res = self.launch_claude(s["cwd"], s["configDir"], ["--resume", session_id], title, terminals,
                                 meta={"kind": "claude", "sessionId": session_id, "profileDir": s["configDir"],
                                       "accountId": s["accountId"], "identity": s["identity"]})
        with self.lock:
            self.launching[session_id] = time.time()
        res["message"] = f"Resuming '{title}' as {s['identity']} in {res['where']}"
        return res

    def new_session(self, cwd, config_dir, terminals=None, name=None, tag=None, extra_args=None):
        if isinstance(config_dir, str) and config_dir.startswith("copilot:"):
            import copilot
            return copilot.new_session(cwd, config_dir, terminals, name=name, tag=tag, extra_args=extra_args)
        prof = self._profile(config_dir)
        cwd = os.path.abspath(os.path.expandvars(os.path.expanduser((cwd or "").strip() or HOME)))
        if not os.path.isdir(cwd):
            raise ValueError(f"folder not found: {cwd}")
        args = ["--name", name] if name else []
        res = self.launch_claude(cwd, prof["configDir"], args, name or os.path.basename(cwd) or cwd, terminals,
                                 meta={"kind": "claude", "accountId": prof["account"]["id"],
                                       "identity": prof["account"]["identity"], "profileDir": prof["configDir"],
                                       "launchCwd": cwd, "named": bool(name)})
        res["message"] = (f"'{name}': " if name else "") + \
            f"New Claude session in {cwd} as {prof['account']['identity']} ({res['where']})"
        return res

    def login_profile(self, config_dir, terminals=None):
        """Open claude in a profile so the user can sign in (first run) or switch account (/login).
        Credentials are handled by Claude Code's own browser sign-in; this app never sees them."""
        if config_dir:  # a newly added profile's folder may not exist yet
            os.makedirs(_norm(os.path.expandvars(config_dir)), exist_ok=True)
        prof = self._profile(config_dir)
        res = self.launch_claude(HOME, prof["configDir"], [], f"Sign in: {prof['account']['profileName']}",
                                 terminals, meta={"kind": "login", "profileDir": prof["configDir"]})
        res["message"] = ("Claude Code opened for sign-in. Follow its prompts" +
                          (", or type /login to switch account." if prof["account"]["signedIn"] else "."))
        return res

    def _profile(self, config_dir):
        settings = load_settings()
        # no profile given: the one chosen under Settings > Claude accounts > "Use for new sessions"
        want = _norm(os.path.expandvars(config_dir or settings.get("defaultProfile") or os.path.join(HOME, ".claude")))
        for p in claude_profiles(settings):
            if _norm(p["configDir"]) == want:
                return p
        raise ValueError("unknown Claude profile - add it in Settings first")

    @staticmethod
    def _is_default(config_dir):
        return _norm(config_dir) == _norm(os.path.join(HOME, ".claude"))

    def launch_claude(self, cwd, config_dir, args, title, terminals=None, meta=None, mode=None):
        settings = load_settings()
        mode = mode or settings["openSessionsIn"]
        prof = self._profile(config_dir)
        claude = claude_exe(settings)
        if not claude:
            raise ValueError("Claude Code (claude) was not found. Install it, or set its path in Settings.")
        if mode == "app" and terminals is not None and terminals.available:
            env = clean_child_env()
            env["COLORTERM"] = "truecolor"
            if not self._is_default(prof["configDir"]):
                env["CLAUDE_CONFIG_DIR"] = prof["configDir"]
            term = terminals.create([claude, *args], cwd, env, title[:60], meta=meta)
            return {"ok": True, "terminalId": term.id, "where": "an app tab"}
        set_env = {} if self._is_default(prof["configDir"]) else {"CLAUDE_CONFIG_DIR": prof["configDir"]}
        script = macos.launcher_script([claude, *args], cwd, ("Claude: " + title)[:60], set_env=set_env)
        return {"ok": True, "where": macos.open_in_terminal(script, mode)}

    def stop_agent(self, pid, started_at):
        agent = next((a for a in self.state["agents"] if a["pid"] == pid), None)
        if not agent:
            raise ValueError("that process is not a detected agent (it may have already exited)")
        if started_at and agent.get("startedAt") and abs(agent["startedAt"] - started_at) > 5000:
            raise ValueError("process ID was reused by a different process; refresh and try again")
        # Dashboard launcher: stop only the agent; the launcher script then resets the terminal and exits.
        if not macos.kill_tree(pid, signal.SIGTERM):
            raise ValueError("couldn't stop that process (it may belong to another user)")
        with self.lock:
            self.state["agents"] = [a for a in self.state["agents"] if a["pid"] != pid]
        return {"ok": True, "message": f"Stopped {agent['name']} (PID {pid})"
                + (". Its session can be resumed from Sessions." if agent.get("sessionId") else "")}

    def snapshot(self):
        with self.lock:
            return {**self.state, "history": self.history}

    def sessions_snapshot(self):
        with self.lock:
            running = {}
            for a in self.state["agents"]:
                for sid in (a.get("sessionId"), a.get("resumedFrom")):
                    if sid:
                        running[sid] = a["pid"]
            now = time.time()
            # "starting" = Resume clicked, terminal still open, claude not detected yet (give it 45s)
            self.launching = {sid: t for sid, t in self.launching.items() if sid not in running and now - t < 45}
            items = [{**s, "runningPid": running.get(s["sessionId"]),
                      "starting": s["sessionId"] in self.launching} for s in self.sessions.values()]
        items.sort(key=lambda s: -(s["end"] or 0))
        return {"sessions": items}
