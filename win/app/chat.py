"""Claude chat in your own browsers (was the chat_edge extension).

A fixed list of chat accounts (Settings: chatAccounts, default Personal / Enterprise). Clicking one shows a
menu of the browser profiles on this PC (Edge and Chrome, read from each browser's "Local State": profile
folder, name, signed-in account), and claude.ai opens in the one you pick, as an app window (no tabs /
address bar):
    msedge.exe --profile-directory=<dir> --app=https://claude.ai/
A real browser profile is used (not an embedded window) so a managed PC's work sign-in (SSO / Conditional
Access) and Google sign-in work. The last choice per account is remembered and listed first. Nothing here
reads cookies, passwords or chats, and nothing ever deletes or changes a browser profile.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading

import agentscan
import winos

URL = "https://claude.ai/"
CHOICES = os.path.join(agentscan.DATA_DIR, "chat-choices.json")
# the chat_edge extension's choices (old app), read once as a starting point; never written
OLD_CHOICES = os.path.join(winos.LOCALAPPDATA, "AgentDashboard", "extensions", "chat_edge", "choices.json")
BROWSERS = {
    "edge": {"label": "Edge", "app": "Microsoft Edge", "data": os.path.join(winos.LOCALAPPDATA, "Microsoft", "Edge", "User Data")},
    "chrome": {"label": "Chrome", "app": "Google Chrome", "data": os.path.join(winos.LOCALAPPDATA, "Google", "Chrome", "User Data")},
}
# first choice before anything was picked (the Enterprise account is signed in to the work Edge profile)
DEFAULT_CHOICE = {"enterprise": {"browser": "edge", "profile": "Default"}}
PROFILE_RE = re.compile(r"[\w .\-]{1,60}")
_lock = threading.Lock()


def _choices():
    c = agentscan._read_json(CHOICES, None)
    if c is None:
        c = agentscan._read_json(OLD_CHOICES, {}) or {}
    return {k: v for k, v in c.items() if isinstance(v, dict) and v.get("browser") in BROWSERS}


def _accounts_cfg(settings=None):
    settings = settings or agentscan.load_settings()
    return [a for a in settings.get("chatAccounts") or [] if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", a.get("id") or "")]


def _exe(browser):
    return winos.app_installed(BROWSERS[browser]["app"])


def browser_profiles():
    """[{browser, label, profile, name, account}] for every Edge / Chrome profile on this PC."""
    out = []
    for b, spec in BROWSERS.items():
        if not _exe(b):
            continue
        cache = ((agentscan._read_json(os.path.join(spec["data"], "Local State"), {}) or {}).get("profile") or {}).get("info_cache") or {}
        if not cache:
            cache = {"Default": {"name": "Default"}}
        for d, info in sorted(cache.items(), key=lambda kv: (kv[0] != "Default", kv[0])):
            if PROFILE_RE.fullmatch(d):
                out.append({"browser": b, "label": spec["label"], "profile": d,
                            "name": info.get("name") or d, "account": info.get("user_name") or ""})
    return out


def _account(cid):
    a = next((x for x in _accounts_cfg() if x["id"] == cid), None)
    if not a:
        raise ValueError("unknown chat account")
    return a


def _choice(a, ch=None):
    ch = _choices() if ch is None else ch
    return ch.get(a["id"]) or DEFAULT_CHOICE.get(a["id"])


def accounts(settings=None):
    ch = _choices()
    out = []
    for a in _accounts_cfg(settings):
        c = _choice(a, ch)
        out.append({"id": a["id"], "name": a.get("name") or a["id"], "open": False, "hasProfile": True,
                    "last": c, "browser": BROWSERS[c["browser"]]["label"] if c else None})
    return out


def browsers(body):
    a = _account(body.get("id"))
    last = _choice(a)
    opts = browser_profiles()
    if last:
        opts.sort(key=lambda p: not (p["browser"] == last["browser"] and p["profile"] == last["profile"]))
    return {"account": a.get("name"), "options": opts, "last": last}


def launch(cid, browser, profile):
    a = _account(cid)
    settings = agentscan.load_settings()
    if browser not in BROWSERS or not PROFILE_RE.fullmatch(profile or ""):
        raise ValueError("pick a browser profile")
    spec = BROWSERS[browser]
    exe = _exe(browser)
    if not exe:
        raise ValueError(f"{spec['label']} isn't installed")
    argv = [exe, f"--profile-directory={profile}"] + ([f"--app={URL}"] if settings.get("chatAppWindow", True) else [URL])
    # detached: the browser outlives gRill; a running browser takes the arguments over itself
    subprocess.Popen(argv, close_fds=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, creationflags=0x00000008 | 0x00000200)
    known = next((p for p in browser_profiles() if p["browser"] == browser and p["profile"] == profile), None)
    where = f"{spec['label']} · {known['name'] if known else profile}"
    with _lock:
        ch = _choices()
        ch[a["id"]] = {"browser": browser, "profile": profile}
        os.makedirs(agentscan.DATA_DIR, exist_ok=True)
        tmp = CHOICES + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(ch, f, indent=1)
        os.replace(tmp, CHOICES)
    return {"ok": True, "message": f"Opening Claude · {a.get('name')} in {where}"
            + ("" if known else " (a new profile: sign in to claude.ai once)")}


def open_window(cid):
    """Open with the last choice, else the first profile found."""
    a = _account(cid)
    c = _choice(a) or next(({"browser": p["browser"], "profile": p["profile"]} for p in browser_profiles()), None)
    if not c:
        raise ValueError("no Edge or Chrome found")
    return launch(cid, c["browser"], c["profile"])
