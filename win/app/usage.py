"""Live plan usage (was the usage_limits extension; the reading side is in agentscan._limits).

Claude Code only hands the 5-hour session and weekly limits (% used, reset time) to its status line.
statusline.py, set as each account's statusLine, saves just those numbers to
<config folder>/agent-dashboard-usage.json and prints "Session 29% (resets 58m) | Week 39% (resets 3d 21h)".
install() adds it to each signed-in account's settings.json (backup: settings.json.bak-agentdash) and leaves
accounts that already have their own status line alone.
"""
from __future__ import annotations

import json
import os
import shutil
import sys

import agentscan
import wsl

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT_SRC = os.path.join(HERE, "statusline.py")
SCRIPT = os.path.join(agentscan.DATA_DIR, "statusline.py")  # outside the app folder: survives moving the app
WSL_SCRIPT = "~/.local/share/agent-dashboard/statusline.py"  # inside the distro, run by its python3


def command(prof=None):
    if prof and prof.get("wsl"):
        return f"python3 {WSL_SCRIPT}  # agent-dashboard usage recorder"
    py = os.path.join(os.path.dirname(sys.executable), "python.exe")  # not pythonw: the status line prints
    if not os.path.isfile(py):
        py = shutil.which("python") or sys.executable
    return f'"{py}" "{SCRIPT}"  # agent-dashboard usage recorder'


def _copy_script(prof):
    w = prof.get("wsl")
    if w:  # copy the recorder into the distro (Linux python3 runs it there)
        dst = wsl.unc(w["distro"], w["home"].rstrip("/") + "/.local/share/agent-dashboard")
        os.makedirs(dst, exist_ok=True)
        shutil.copy(SCRIPT_SRC, os.path.join(dst, "statusline.py"))
    else:
        os.makedirs(agentscan.DATA_DIR, exist_ok=True)
        shutil.copy(SCRIPT_SRC, SCRIPT)


def install_one(prof):
    if prof.get("offline"):  # never start a stopped WSL distro for this
        return "skipped (WSL isn't running)"
    state = agentscan.recorder_state(prof["configDir"])
    if state in ("on", "other"):
        if state == "on":
            _copy_script(prof)  # keep the copy current after an app update
        return state
    _copy_script(prof)
    p = os.path.join(prof["configDir"], "settings.json")
    try:
        with open(p, encoding="utf-8") as f:
            s = json.load(f) or {}
        if not os.path.exists(p + ".bak-agentdash"):
            shutil.copy(p, p + ".bak-agentdash")
    except FileNotFoundError:
        s = {}
    s["statusLine"] = {"type": "command", "command": command(prof)}
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(s, f, indent=2)
    os.replace(tmp, p)
    return "installed"


def install(body):
    settings = agentscan.load_settings()
    want = body.get("profileDir")
    out = {}
    for prof in agentscan.claude_profiles(settings):
        if want and not agentscan.same_dir(prof["configDir"], want):
            continue
        if not prof["account"].get("signedIn"):
            continue
        try:
            out[prof["account"]["profileName"]] = install_one(prof)
        except Exception as e:
            out[prof["account"]["profileName"]] = f"failed: {e}"
    if os.path.isfile(SCRIPT):  # keep the copy current after an app update
        shutil.copy(SCRIPT_SRC, SCRIPT)
    nice = {"installed": "added", "on": "already on", "other": "has its own status line (left alone)"}
    if not out:
        return {"ok": True, "results": {}, "message": "No signed-in Claude accounts yet. Sign in first."}
    return {"ok": True, "results": out,
            "message": "Live plan usage: " + "; ".join(f"{k} {nice.get(v, v)}" for k, v in out.items())
                       + ". It updates while a Claude session runs (new sessions pick it up)."}
