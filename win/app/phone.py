"""Phone alerts through ntfy (https://ntfy.sh, free, no account): the phone's ntfy app subscribes to a topic,
gRill posts short messages to it when a session needs input / finishes, or a plan limit is close.

Privacy: a public ntfy topic is like an unlisted link (anyone who knows the name can read it) and messages
pass through ntfy's server unencrypted. So by default the text is only "<Account> session needs your input";
session names are sent only when Settings > Phone alerts > Detail is "With session name". Nothing is sent
unless phone alerts are switched on. Sending happens on a background thread (never blocks the app).
"""
from __future__ import annotations

import re
import secrets
import threading
import urllib.error
import urllib.request

import agentscan
import phone_server

TOPIC_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
SERVER_RE = re.compile(r"https?://[A-Za-z0-9.\-]+(:\d+)?(/[A-Za-z0-9._~\-/]*)?")
_last = {"ok": None, "error": None}


def random_topic():
    return "grill-" + secrets.token_urlsafe(12).replace("_", "").replace("-", "").lower()[:14]


def _post(server, topic, title, message, priority=3, tags="", click=None):
    url = server.rstrip("/") + "/" + topic
    headers = {"Title": title.encode("utf-8").decode("latin-1", "replace"),  # header must be latin-1
               "Priority": str(priority), "Tags": tags, "User-Agent": "gRill"}
    if click:
        headers["Click"] = click  # tapping the alert opens the session on the gRill phone page
    req = urllib.request.Request(url, data=message.encode("utf-8"), method="POST", headers=headers)
    with urllib.request.urlopen(req, timeout=10) as r:
        r.read()


def send(title, message, priority=3, tags="", force=False, settings=None, wait=False, click=None):
    """Queue one alert. Returns False when phone alerts are off or not set up."""
    s = settings or agentscan.load_settings()
    if not (force or s.get("phoneAlerts")):
        return False
    topic, server = s.get("ntfyTopic") or "", s.get("ntfyServer") or "https://ntfy.sh"
    if not TOPIC_RE.fullmatch(topic) or not SERVER_RE.fullmatch(server):
        return False
    clean = lambda v, n: re.sub(r"[\x00-\x1f\x7f]", " ", str(v or "")).strip()[:n]  # noqa: E731

    def go():
        try:
            _post(server, topic, clean(title, 80), clean(message, 300), priority, tags,
                  click if click and re.fullmatch(r"https?://[^\s]{1,500}", click) else None)
            _last.update(ok=True, error=None)
        except (urllib.error.URLError, OSError, ValueError) as e:
            _last.update(ok=False, error=str(getattr(e, "reason", e))[:200])
    if wait:
        go()
        return _last["ok"]
    threading.Thread(target=go, daemon=True, name="ntfy").start()
    return True


def session_alert(kind, account, name, away, session_id=None, account_id=None):
    """A session needs input / finished (called with the page's attention events): ntfy alert and/or a
    notification on paired phones (gRill phone page), both linking to the session when phone access is on."""
    s = agentscan.load_settings()
    if kind == "input" and not s.get("phoneOnInput", True):
        return False
    if kind == "done" and not s.get("phoneOnDone", True):
        return False
    if s.get("phoneWhen", "away") == "away" and not away:
        return False
    who = account or "Claude"
    what = "needs your input" if kind == "input" else "finished"
    msg = f"{who}: {name} {what}" if s.get("phoneDetail") == "name" and name else f"{who} session {what}"
    url = phone_server.session_url(session_id, account_id)
    pushed = 0
    if phone_server.state["server"] and phone_server.account_mode(account_id) != "hidden":
        # the phone page is ours (over Tailscale), so it always gets the session name
        pushed = phone_server.push("gRill", f"{who}: {name} {what}" if name else msg, url=url,
                                   tag=f"s-{session_id}" if session_id else None)
    sent = False
    if s.get("phoneAlerts"):
        sent = send("gRill", msg, priority=4 if kind == "input" else 3,
                    tags="warning" if kind == "input" else "white_check_mark", settings=s, click=url)
    return bool(sent or pushed)


def limit_alert(title, message):
    s = agentscan.load_settings()
    if not s.get("phoneOnLimit", True):
        return False
    pushed = phone_server.push(title, message, url=phone_server.base_url() if phone_server.state["server"] else None,
                               tag="limit") if phone_server.state["server"] else 0
    sent = send(title, message, priority=3, tags="hourglass", settings=s) if s.get("phoneAlerts") else False
    return bool(sent or pushed)


def test(body):
    """Settings > Send test alert (uses the values in the form, even before they're saved)."""
    s = {**agentscan.load_settings(), **{k: body[k] for k in ("ntfyTopic", "ntfyServer") if k in body}}
    if not TOPIC_RE.fullmatch(s.get("ntfyTopic") or ""):
        raise ValueError("The topic can only use letters, numbers, - and _ (up to 64).")
    if not SERVER_RE.fullmatch(s.get("ntfyServer") or ""):
        raise ValueError("The server must look like https://ntfy.sh")
    ok = send("gRill test alert", "Phone alerts work. You'll get one when a session needs you.", priority=3,
              tags="tada", force=True, settings=s, wait=True)
    if not ok:
        raise ValueError("Couldn't reach " + s["ntfyServer"] + ": " + (_last["error"] or "no answer"))
    return {"ok": True, "message": f"Sent to “{s['ntfyTopic']}”. It should show on your phone in a few seconds."}
