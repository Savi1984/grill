"""Plan-limit warnings: when an account's 5-hour / weekly / monthly limit reaches Settings > limitWarnPct,
show one Windows notification per limit window and say which other signed-in account still has room.

It only reads the usage numbers gRill already has (agentscan._limits). It never switches accounts or
touches sign-ins: you pick the account yourself in the New session dialog.
"""
from __future__ import annotations

import json
import os
import threading
import time
import traceback

import agentscan
import winos
import phone

STATE = os.path.join(agentscan.DATA_DIR, "limit_warnings.json")  # limit windows already warned about
KIND = {"five_hour": "5-hour limit", "seven_day": "weekly limit", "seven_day_opus": "weekly Opus limit",
        "seven_day_sonnet": "weekly Sonnet limit", "spend": "monthly spend limit"}


def _now_ms():
    return time.time() * 1000


def live_limits(acc):
    """{key: limit} without readings whose window has already reset."""
    now = _now_ms()
    return {k: l for k, l in (acc.get("limits") or {}).items()
            if l.get("pct") is not None and not (l.get("resetsAt") and l["resetsAt"] < now and not l.get("resetsEstimated"))}


def peak(acc):
    """Highest live % for an account, or None when nothing is known."""
    vals = [l["pct"] for l in live_limits(acc).values()]
    return max(vals) if vals else None


def claude_accounts(accounts):
    return [a for a in accounts or [] if a.get("product") == "Claude Code" and a.get("signedIn")]


def alternatives(acc, accounts, threshold):
    """Other Claude accounts under the threshold, most room first (unknown usage last)."""
    out = []
    for a in claude_accounts(accounts):
        if a["id"] == acc["id"]:
            continue
        p = peak(a)
        if p is None or p < threshold:
            out.append((p if p is not None else 999, a))
    return [a for _, a in sorted(out, key=lambda x: x[0])]


def name(acc):
    return acc.get("label") or acc.get("profileName") or acc.get("identity") or "Claude"


def fmt_left(ms):
    s = max(0, int(ms / 1000))
    d, h, m = s // 86400, s % 86400 // 3600, s % 3600 // 60
    return f"{d}d {h}h" if d else f"{h}h {m}m" if h else f"{m}m"


class Watcher:
    def __init__(self, scanner):
        self.scanner = scanner
        try:
            with open(STATE, encoding="utf-8") as f:
                self.done = dict(json.load(f))
        except Exception:
            self.done = {}

    def start(self):
        threading.Thread(target=self._loop, daemon=True, name="limitwatch").start()

    def _loop(self):
        time.sleep(15)  # let the first scans settle
        while True:
            try:
                self.check()
            except Exception:
                traceback.print_exc()
            time.sleep(30)

    def check(self):
        settings = agentscan.load_settings()
        threshold = settings.get("limitWarnPct") or 0
        if threshold <= 0:
            return []
        accounts = self.scanner.snapshot().get("accounts", [])
        sent, now = [], _now_ms()
        for acc in claude_accounts(accounts):
            for key, l in live_limits(acc).items():
                if l["pct"] < threshold:
                    continue
                # one warning per account + limit + window (reset times are rounded: the two sources differ by seconds)
                tag = f"{acc['id']}|{key}|{int((l.get('resetsAt') or 0) // 600000)}"
                if tag in self.done:
                    continue
                self.done[tag] = l.get("resetsAt") or now + 31 * 86400000
                title = f"{name(acc)}: {KIND.get(key, l.get('name', 'limit'))} at {l['pct']:g}%"
                parts = []
                if l.get("resetsAt") and not l.get("resetsEstimated"):
                    parts.append(f"Resets in {fmt_left(l['resetsAt'] - now)}.")
                alt = alternatives(acc, accounts, threshold)
                if alt:
                    p = peak(alt[0])
                    parts.append(f"{name(alt[0])} has room{f' ({p:g}% used)' if p is not None else ''}: "
                                 "pick it in New session.")
                winos.notify(title, " ".join(parts) or "Close to the limit.", "gRill")
                phone.limit_alert(title, " ".join(parts) or "Close to the limit.")
                sent.append(title)
        if sent:
            self._save(now)
        return sent

    def _save(self, now):
        self.done = {k: v for k, v in self.done.items() if v > now - 86400000}
        try:
            tmp = STATE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.done, f)
            os.replace(tmp, STATE)
        except OSError:
            pass
