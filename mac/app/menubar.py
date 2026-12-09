"""gRill in the macOS menu bar: a flame icon with the number of sessions waiting for you and the
default account's plan usage; its menu lists those sessions and every Claude account's limits.

All AppKit work runs on the main thread (AppHelper.callAfter). Menu actions hand off to a worker thread,
because pywebview calls (show the window, run JS) wait on the main thread and would deadlock there.
"""
from __future__ import annotations

import os
import threading
import time
import traceback

import agentscan
import limitwatch

attention = {"input": 0, "done": 0, "items": []}  # set by the page (server.attention_summary)
_ui = {"item": None, "target": None, "sig": None}
_hooks = {}


def _target():
    if _ui["target"] is None:
        from AppKit import NSApplication
        from Foundation import NSObject

        class GrillMenuTarget(NSObject):
            def openApp_(self, sender):
                _later(_hooks.get("show"))

            def openItem_(self, sender):
                tid = sender.representedObject()
                js = f"openTerminalTab({str(tid)!r})" if tid else "showView('running')"
                _later(_hooks.get("show"), lambda: _hooks["js"](js) if _hooks.get("js") else None)

            def openUsage_(self, sender):
                _later(_hooks.get("show"), lambda: _hooks["js"]("showView('usage')") if _hooks.get("js") else None)

            def togglePhone_(self, sender):
                def go():
                    import phone_server
                    on = not agentscan.load_settings().get("phoneAccess")
                    agentscan.save_settings({"phoneAccess": on})
                    phone_server.kick()
                    _ui["sig"] = None
                    if _hooks.get("js"):
                        _hooks["js"]("typeof loadSettings==='function' && document.getElementById('phoneAccessCard') && loadSettings()")
                _later(go)

            def quitApp_(self, sender):
                NSApplication.sharedApplication().terminate_(None)  # same as ⌘Q (asks first if sessions run)

        _ui["target"] = GrillMenuTarget.alloc().init()
    return _ui["target"]


def _later(*fns):
    def run():
        for fn in fns:
            if fn:
                try:
                    fn()
                except Exception:
                    traceback.print_exc()
    threading.Thread(target=run, daemon=True).start()


def _limits_line(acc):
    now = time.time() * 1000
    bits = []
    for key in ("five_hour", "seven_day", "spend"):
        l = limitwatch.live_limits(acc).get(key)
        if not l:
            continue
        label = {"five_hour": "Session", "seven_day": "Week", "spend": "Month"}[key]
        extra = ""
        if key == "five_hour" and l.get("resetsAt"):
            extra = f" ({limitwatch.fmt_left(l['resetsAt'] - now)})"
        elif key == "spend" and l.get("detail"):
            extra = f" ({l['detail']})"
        bits.append(f"{label} {l['pct']:g}%{extra}")
    return " · ".join(bits) or "no usage reading yet"


def model(scanner):
    """Plain data for the menu (testable without AppKit)."""
    settings = agentscan.load_settings()
    accounts = limitwatch.claude_accounts(scanner.snapshot().get("accounts", []))
    default = agentscan._norm(settings.get("defaultProfile") or os.path.join(agentscan.HOME, ".claude"))
    main = next((a for a in accounts if agentscan._norm(a.get("configDir") or "") == default), None) or \
        (accounts[0] if accounts else None)
    pct = limitwatch.peak(main) if main else None
    warn = settings.get("limitWarnPct") or 101
    n_in = attention.get("input", 0)
    title = " ".join(x for x in (f"{n_in}" if n_in else "", f"{pct:g}%" if pct is not None else "") if x)
    return {
        "enabled": bool(settings.get("menuBar", True)),
        "title": title,
        "alert": bool(n_in) or (pct is not None and pct >= warn),
        "items": [(i.get("kind"), str(i.get("name") or "")[:60], i.get("terminalId")) for i in attention.get("items", [])][:10],
        "input": n_in, "done": attention.get("done", 0),
        "accounts": [(limitwatch.name(a), _limits_line(a), (limitwatch.peak(a) or 0) >= warn) for a in accounts],
        "mainName": limitwatch.name(main) if main else None,
        "phone": _phone_line(settings),
    }


def _phone_line(settings):
    try:
        import phone_server
    except Exception:
        return None
    if not settings.get("phoneAccess"):
        return "Phone access: off (turn on)" if phone_server._load_devices() else None
    if phone_server.state["server"]:
        return "Phone access: on" + (" · replies on" if settings.get("phoneAllowReplies") else "") + " (turn off)"
    return "Phone access: not running (turn off)"


def _apply(m):
    from AppKit import (NSFont, NSMenu, NSMenuItem, NSStatusBar, NSVariableStatusItemLength,
                        NSImage, NSColor, NSAttributedString, NSForegroundColorAttributeName, NSFontAttributeName)
    bar = NSStatusBar.systemStatusBar()
    if not m["enabled"]:
        if _ui["item"] is not None:
            bar.removeStatusItem_(_ui["item"])
            _ui["item"] = None
        return
    if _ui["item"] is None:
        _ui["item"] = bar.statusItemWithLength_(NSVariableStatusItemLength)
        try:
            _ui["item"].setAutosaveName_("gRill")  # macOS remembers where you ⌘-drag it
            _ui["item"].setVisible_(True)
        except Exception:
            pass
        _log("menu bar icon added")
    item, t = _ui["item"], _target()
    btn = item.button()
    img = NSImage.imageWithSystemSymbolName_accessibilityDescription_("flame.fill" if m["alert"] else "flame", "gRill")
    if img is not None:
        img.setTemplate_(True)
        btn.setImage_(img)
    title = (" " + m["title"]) if m["title"] else ""
    attrs = {NSFontAttributeName: NSFont.monospacedDigitSystemFontOfSize_weight_(0, 0)}
    if m["alert"]:
        attrs[NSForegroundColorAttributeName] = NSColor.systemOrangeColor()
    btn.setAttributedTitle_(NSAttributedString.alloc().initWithString_attributes_(title, attrs))
    btn.setToolTip_("gRill" + (f": {m['input']} session(s) need your input" if m["input"] else ""))

    menu = NSMenu.alloc().init()
    menu.setAutoenablesItems_(False)

    def add(text, action=None, enabled=True, obj=None):
        it = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(text, action, "")
        if action:
            it.setTarget_(t)
        it.setEnabled_(enabled)
        if obj is not None:
            it.setRepresentedObject_(obj)
        menu.addItem_(it)
        return it

    def header(text):
        if hasattr(NSMenuItem, "sectionHeaderWithTitle_"):
            menu.addItem_(NSMenuItem.sectionHeaderWithTitle_(text))
        else:
            add(text, enabled=False)

    header("Sessions")
    if m["items"]:
        for kind, nm, tid in m["items"]:
            add(("●  Needs input: " if kind == "input" else "✓  Finished: ") + nm, "openItem:", obj=tid or "")
    else:
        add("Nothing needs you right now", enabled=False)
    menu.addItem_(NSMenuItem.separatorItem())
    header("Plan usage")
    for nm, line, hot in m["accounts"] or [("No Claude accounts", "", False)]:
        add(f"{'⚠︎ ' if hot else ''}{nm}: {line}" if line else nm, "openUsage:")
    menu.addItem_(NSMenuItem.separatorItem())
    if m.get("phone"):
        add(m["phone"], "togglePhone:")
    add("Open gRill", "openApp:")
    add("Quit gRill", "quitApp:")
    item.setMenu_(menu)


def _log(msg):
    fn = _hooks.get("log")
    if fn:
        try:
            fn(msg)
        except Exception:
            pass


def _apply_safe(m):
    try:
        _apply(m)
    except Exception:
        _ui["sig"] = None  # try again next tick
        _log("menu bar failed: " + traceback.format_exc()[-600:])


def start(scanner, hooks):
    """Keep the menu bar item current (every 3 s; only redraws when something changed)."""
    _hooks.update(hooks)
    from PyObjCTools import AppHelper

    def loop():
        while True:
            try:
                m = model(scanner)
                sig = repr(m)
                if sig != _ui["sig"]:
                    _ui["sig"] = sig
                    AppHelper.callAfter(_apply_safe, m)
            except Exception:
                _log("menu bar update failed: " + traceback.format_exc()[-600:])
            time.sleep(3)

    threading.Thread(target=loop, daemon=True, name="menubar").start()


def remove():
    if _ui["item"] is not None:
        try:
            from AppKit import NSStatusBar
            NSStatusBar.systemStatusBar().removeStatusItem_(_ui["item"])
        except Exception:
            pass
        _ui["item"] = None
