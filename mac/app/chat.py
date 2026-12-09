"""Claude chat in your own browsers (was the chat_edge extension).

A fixed list of chat accounts (Settings: chatAccounts, default Personal / Enterprise). Clicking one shows a
menu of the browser profiles on this Mac (Chrome and Edge, read from each browser's "Local State": profile
folder, name, signed-in account; plus a plain "open in Safari"), and claude.ai opens in the one you pick,
as an app window (no tabs / address bar):
    open -na "Google Chrome" --args --profile-directory=<dir> --app=https://claude.ai/
The last choice per account is remembered and listed first. Nothing here reads cookies, passwords or
chats, and nothing ever deletes or changes a browser profile.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading

import agentscan
import macos

URL = "https://claude.ai/"
CHOICES = os.path.join(agentscan.DATA_DIR, "chat-choices.json")
SUPPORT = os.path.join(macos.HOME, "Library", "Application Support")
BROWSERS = {
    "chrome": {"label": "Chrome", "app": "Google Chrome", "data": os.path.join(SUPPORT, "Google", "Chrome")},
    "edge": {"label": "Edge", "app": "Microsoft Edge", "data": os.path.join(SUPPORT, "Microsoft Edge")},
    "brave": {"label": "Brave", "app": "Brave Browser", "data": os.path.join(SUPPORT, "BraveSoftware", "Brave-Browser")},
}
PROFILE_RE = re.compile(r"[\w .\-]{1,60}")
_lock = threading.Lock()


def _choices():
    return agentscan._read_json(CHOICES, {}) or {}


def _accounts_cfg(settings=None):
    settings = settings or agentscan.load_settings()
    return [a for a in settings.get("chatAccounts") or [] if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", a.get("id") or "")]


def browser_profiles():
    """[{browser, label, profile, name, account}] for every Chrome / Edge / Brave profile, plus Safari."""
    out = []
    for b, spec in BROWSERS.items():
        if not macos.app_installed(spec["app"]):
            continue
        cache = ((agentscan._read_json(os.path.join(spec["data"], "Local State"), {}) or {}).get("profile") or {}).get("info_cache") or {}
        if not cache:
            cache = {"Default": {"name": "Default"}}
        for d, info in sorted(cache.items(), key=lambda kv: (kv[0] != "Default", kv[0])):
            if PROFILE_RE.fullmatch(d):
                out.append({"browser": b, "label": spec["label"], "profile": d,
                            "name": info.get("name") or d, "account": info.get("user_name") or ""})
    if macos.app_installed("Safari") or os.path.isdir("/System/Volumes/Preboot/Cryptexes/App/System/Applications/Safari.app"):
        out.append({"browser": "safari", "label": "Safari", "profile": "Default", "name": "Safari",
                    "account": "your Safari sign-in"})
    return out


def _account(cid):
    a = next((x for x in _accounts_cfg() if x["id"] == cid), None)
    if not a:
        raise ValueError("unknown chat account")
    return a


def accounts(settings=None):
    ch = _choices()
    out = []
    for a in _accounts_cfg(settings):
        c = ch.get(a["id"])
        label = None
        if c:
            label = "Safari" if c["browser"] == "safari" else BROWSERS.get(c["browser"], {}).get("label")
        out.append({"id": a["id"], "name": a.get("name") or a["id"], "open": False, "hasProfile": True,
                    "last": c, "browser": label})
    return out


def browsers(body):
    a = _account(body.get("id"))
    last = _choices().get(a["id"])
    opts = browser_profiles()
    if last:
        opts.sort(key=lambda p: not (p["browser"] == last["browser"] and p["profile"] == last["profile"]))
    return {"account": a.get("name"), "options": opts, "last": last}


def launch(cid, browser, profile):
    a = _account(cid)
    settings = agentscan.load_settings()
    if browser == "safari":
        subprocess.Popen(["open", "-a", "Safari", URL], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
        where = "Safari"
    else:
        if browser not in BROWSERS or not PROFILE_RE.fullmatch(profile or ""):
            raise ValueError("pick a browser profile")
        spec = BROWSERS[browser]
        if not macos.app_installed(spec["app"]):
            raise ValueError(f"{spec['label']} isn't installed")
        args = [f"--profile-directory={profile}"] + ([f"--app={URL}"] if settings.get("chatAppWindow", True) else [URL])
        # -n: a new instance is how macOS passes arguments to an already-running Chrome; it hands them over
        subprocess.Popen(["open", "-na", spec["app"], "--args", *args], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        known = next((p for p in browser_profiles() if p["browser"] == browser and p["profile"] == profile), None)
        where = f"{spec['label']} · {known['name'] if known else profile}"
    with _lock:
        ch = _choices()
        ch[a["id"]] = {"browser": browser, "profile": profile or "Default"}
        os.makedirs(agentscan.DATA_DIR, exist_ok=True)
        with open(CHOICES, "w", encoding="utf-8") as f:
            json.dump(ch, f, indent=1)
    return {"ok": True, "message": f"Opening Claude · {a.get('name')} in {where}"}


def open_window(cid):
    """Open with the last choice, else the first profile found."""
    a = _account(cid)
    c = _choices().get(a["id"]) or next(({"browser": p["browser"], "profile": p["profile"]} for p in browser_profiles()), None)
    if not c:
        raise ValueError("no browser found")
    return launch(cid, c["browser"], c["profile"])
