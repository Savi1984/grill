#!/usr/bin/env python3
"""Claude Code status line for gRill: records the plan usage Claude Code reports.

Claude Code runs this after each update with a JSON description of the session on stdin. Only its
`rate_limits` part (current session / week: percent used and reset time; spend limit where reported) is
saved, to <config folder>/agent-dashboard-usage.json, where gRill reads it. Nothing else from
the session (prompts, paths, ...) is stored. Prints a short usage line for the status bar.
"""
import json
import os
import sys
import time


def fmt_reset(v):
    try:
        t = float(v)
        t = t / 1000 if t > 1e12 else t
    except (TypeError, ValueError):
        return ""
    left = t - time.time()
    if left <= 0:
        return ""
    h, m = int(left // 3600), int(left % 3600 // 60)
    return f"{h // 24}d {h % 24}h" if h >= 24 else (f"{h}h {m}m" if h else f"{m}m")


def main():
    raw = sys.stdin.read()
    try:
        d = json.loads(raw or "{}")
    except ValueError:
        d = {}
    rl = d.get("rate_limits") or {}
    if rl:
        cfg = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
        rec = {"at": int(time.time() * 1000), "rate_limits": rl}
        try:
            os.makedirs(cfg, exist_ok=True)
            p = os.path.join(cfg, "agent-dashboard-usage.json")
            tmp = p + f".{os.getpid()}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(rec, f)
            os.replace(tmp, p)
        except OSError:
            pass
    parts = []
    for key, label in (("five_hour", "Session"), ("seven_day", "Week")):
        v = rl.get(key)
        if isinstance(v, dict) and v.get("used_percentage") is not None:
            r = fmt_reset(v.get("resets_at"))
            parts.append(f"{label} {round(float(v['used_percentage']))}%" + (f" (resets {r})" if r else ""))
    sp = rl.get("spend_limit")
    if isinstance(sp, dict) and sp.get("used_usd") is not None:
        parts.append(f"Spend ${sp['used_usd']:.2f}/${sp.get('limit_usd', 0):.2f}")
    print(" | ".join(parts))


if __name__ == "__main__":
    main()
