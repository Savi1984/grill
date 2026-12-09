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

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT_SRC = os.path.join(HERE, "statusline.py")
SCRIPT = os.path.join(agentscan.DATA_DIR, "statusline.py")  # outside the app folder: survives moving the app


def command():
    py = sys.executable or "/usr/bin/python3"
    return f'"{py}" "{SCRIPT}"  # agent-dashboard usage recorder'


def install_one(prof):
    state = agentscan.recorder_state(prof["configDir"])
    if state in ("on", "other"):
        return state
    os.makedirs(agentscan.DATA_DIR, exist_ok=True)
    shutil.copy(SCRIPT_SRC, SCRIPT)
    p = os.path.join(prof["configDir"], "settings.json")
    try:
        with open(p, encoding="utf-8") as f:
            s = json.load(f) or {}
        if not os.path.exists(p + ".bak-agentdash"):
            shutil.copy(p, p + ".bak-agentdash")
    except FileNotFoundError:
        s = {}
    s["statusLine"] = {"type": "command", "command": command()}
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
        if want and agentscan._norm(prof["configDir"]) != agentscan._norm(want):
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
