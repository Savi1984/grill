"""gRill in the Windows system tray (the Mac app's menu bar icon): the app icon with a badge for the number of
sessions waiting for you (orange when something needs you or the default account is over the plan-limit
warning level); the tooltip carries the full title ("2 waiting · 19%"), and the menu lists those sessions and
every Claude account's limits. The same icon shows the Windows notifications (balloons / toasts).

The icon lives on its own thread with a hidden window and message loop. Menu actions hand off to a worker
thread, because pywebview calls (show the window, run JS) must not run on a GUI thread they wait for.
New tray icons start in the hidden overflow (^): this is logged, and a one-time notification says how to keep
it on the taskbar.
"""
from __future__ import annotations

import ctypes
import os
import threading
import time
import traceback
from ctypes import wintypes as w

import agentscan
import limitwatch

attention = {"input": 0, "done": 0, "items": []}  # set by the page (server.attention_summary)
_hooks = {}
_ui = {"hwnd": None, "added": False, "model": None, "sig": None, "icon": None, "icon_sig": None,
       "thread": None, "ready": threading.Event(), "pending_balloon": []}
_lock = threading.Lock()
HERE = os.path.dirname(os.path.abspath(__file__))
ICON_PATH = os.path.normpath(os.path.join(HERE, "..", "icon.ico"))
TRAY_ID = 0xADB2
WM_TRAY = 0x8000 + 1      # WM_APP + 1: tray icon mouse messages
WM_REFRESH = 0x8000 + 2   # WM_APP + 2: redraw from _ui["model"]
WM_BALLOON = 0x8000 + 3   # WM_APP + 3: show queued balloons
WM_QUIT_TRAY = 0x8000 + 4

# --------------------------------------------------------------------------- Win32
user32 = ctypes.WinDLL("user32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32")
gdi32 = ctypes.WinDLL("gdi32")
kernel32 = ctypes.WinDLL("kernel32")
LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", w.UINT), ("style", w.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", w.HINSTANCE), ("hIcon", w.HICON), ("hCursor", w.HANDLE),
                ("hbrBackground", w.HBRUSH), ("lpszMenuName", w.LPCWSTR), ("lpszClassName", w.LPCWSTR),
                ("hIconSm", w.HICON)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", w.DWORD), ("hWnd", w.HWND), ("uID", w.UINT), ("uFlags", w.UINT),
                ("uCallbackMessage", w.UINT), ("hIcon", w.HICON), ("szTip", w.WCHAR * 128),
                ("dwState", w.DWORD), ("dwStateMask", w.DWORD), ("szInfo", w.WCHAR * 256),
                ("uTimeoutOrVersion", w.UINT), ("szInfoTitle", w.WCHAR * 64), ("dwInfoFlags", w.DWORD),
                ("guidItem", ctypes.c_byte * 16), ("hBalloonIcon", w.HICON)]


class ICONINFO(ctypes.Structure):
    _fields_ = [("fIcon", w.BOOL), ("xHotspot", w.DWORD), ("yHotspot", w.DWORD), ("hbmMask", w.HBITMAP),
                ("hbmColor", w.HBITMAP)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", w.DWORD), ("biWidth", w.LONG), ("biHeight", w.LONG), ("biPlanes", w.WORD),
                ("biBitCount", w.WORD), ("biCompression", w.DWORD), ("biSizeImage", w.DWORD),
                ("biXPelsPerMeter", w.LONG), ("biYPelsPerMeter", w.LONG), ("biClrUsed", w.DWORD),
                ("biClrImportant", w.DWORD)]


class MSG(ctypes.Structure):
    _fields_ = [("hwnd", w.HWND), ("message", w.UINT), ("wParam", w.WPARAM), ("lParam", w.LPARAM),
                ("time", w.DWORD), ("pt", w.POINT)]


user32.DefWindowProcW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
user32.RegisterClassExW.restype = w.ATOM
user32.CreateWindowExW.argtypes = [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID]
user32.CreateWindowExW.restype = w.HWND
user32.PostMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
user32.GetMessageW.argtypes = [ctypes.POINTER(MSG), w.HWND, w.UINT, w.UINT]
user32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
user32.LoadImageW.argtypes = [w.HINSTANCE, w.LPCWSTR, w.UINT, ctypes.c_int, ctypes.c_int, w.UINT]
user32.LoadImageW.restype = w.HANDLE
user32.LoadIconW.argtypes = [w.HINSTANCE, w.LPCWSTR]
user32.LoadIconW.restype = w.HICON
user32.CreatePopupMenu.restype = w.HMENU
user32.AppendMenuW.argtypes = [w.HMENU, w.UINT, ctypes.c_size_t, w.LPCWSTR]
user32.TrackPopupMenu.argtypes = [w.HMENU, w.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, w.HWND, w.LPVOID]
user32.DestroyMenu.argtypes = [w.HMENU]
user32.SetForegroundWindow.argtypes = [w.HWND]
user32.GetCursorPos.argtypes = [ctypes.POINTER(w.POINT)]
user32.DrawIconEx.argtypes = [w.HDC, ctypes.c_int, ctypes.c_int, w.HICON, ctypes.c_int, ctypes.c_int, w.UINT,
                              w.HBRUSH, w.UINT]
user32.CreateIconIndirect.argtypes = [ctypes.POINTER(ICONINFO)]
user32.CreateIconIndirect.restype = w.HICON
user32.DestroyIcon.argtypes = [w.HICON]
user32.GetDC.argtypes = [w.HWND]
user32.GetDC.restype = w.HDC
user32.ReleaseDC.argtypes = [w.HWND, w.HDC]
user32.DrawTextW.argtypes = [w.HDC, w.LPCWSTR, ctypes.c_int, ctypes.POINTER(w.RECT), w.UINT]
user32.RegisterWindowMessageW.argtypes = [w.LPCWSTR]
user32.RegisterWindowMessageW.restype = w.UINT
user32.DestroyWindow.argtypes = [w.HWND]
shell32.Shell_NotifyIconW.argtypes = [w.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
shell32.Shell_NotifyIconW.restype = w.BOOL
gdi32.CreateCompatibleDC.argtypes = [w.HDC]
gdi32.CreateCompatibleDC.restype = w.HDC
gdi32.CreateDIBSection.argtypes = [w.HDC, ctypes.c_void_p, w.UINT, ctypes.POINTER(ctypes.c_void_p), w.HANDLE, w.DWORD]
gdi32.CreateDIBSection.restype = w.HBITMAP
gdi32.CreateBitmap.argtypes = [ctypes.c_int, ctypes.c_int, w.UINT, w.UINT, ctypes.c_void_p]
gdi32.CreateBitmap.restype = w.HBITMAP
gdi32.SelectObject.argtypes = [w.HDC, w.HGDIOBJ]
gdi32.SelectObject.restype = w.HGDIOBJ
gdi32.DeleteObject.argtypes = [w.HGDIOBJ]
gdi32.DeleteDC.argtypes = [w.HDC]
gdi32.CreateSolidBrush.argtypes = [w.COLORREF]
gdi32.CreateSolidBrush.restype = w.HBRUSH
gdi32.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int, w.COLORREF]
gdi32.CreatePen.restype = w.HPEN
gdi32.Ellipse.argtypes = [w.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
gdi32.SetBkMode.argtypes = [w.HDC, ctypes.c_int]
gdi32.SetTextColor.argtypes = [w.HDC, w.COLORREF]
gdi32.CreateFontW.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, w.DWORD, w.DWORD,
                              w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.LPCWSTR]
gdi32.CreateFontW.restype = w.HFONT
kernel32.GetModuleHandleW.argtypes = [w.LPCWSTR]
kernel32.GetModuleHandleW.restype = w.HMODULE

NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 0x1, 0x2, 0x4, 0x10
NIIF_INFO, NIIF_WARNING = 0x1, 0x2
WM_LBUTTONUP, WM_RBUTTONUP, WM_CONTEXTMENU, NIN_BALLOONUSERCLICK = 0x202, 0x205, 0x7B, 0x405
MF_STRING, MF_GRAYED, MF_SEPARATOR = 0x0, 0x1, 0x800
TPM_RIGHTBUTTON, TPM_RETURNCMD, TPM_NONOTIFY = 0x2, 0x100, 0x80
ORANGE = 0x0040A0FF   # COLORREF 0x00BBGGRR: #FFA040
WHITE = 0x00FFFFFF


def _rgb_alpha_fix(bits, n, cx, cy, r):
    """GDI draws with alpha 0: make the badge circle opaque in the 32-bit DIB (BGRA, top-down)."""
    buf = (ctypes.c_uint8 * (n * n * 4)).from_address(bits)
    r2 = (r + 0.5) ** 2
    for y in range(max(0, int(cy - r - 1)), min(n, int(cy + r + 2))):
        for x in range(max(0, int(cx - r - 1)), min(n, int(cx + r + 2))):
            if (x + 0.5 - cx) ** 2 + (y + 0.5 - cy) ** 2 <= r2:
                buf[(y * n + x) * 4 + 3] = 255


def _make_icon(count, alert):
    """The app icon, with an orange badge (the count, or a dot) when something needs you."""
    n = max(16, user32.GetSystemMetrics(49))  # SM_CXSMICON
    base = user32.LoadImageW(None, ICON_PATH, 1, n, n, 0x10) if os.path.isfile(ICON_PATH) else None  # LR_LOADFROMFILE
    if not base:
        base = user32.LoadIconW(None, ctypes.c_wchar_p(32512))  # IDI_APPLICATION
    if not count and not alert:
        return base
    screen = user32.GetDC(None)
    dc = gdi32.CreateCompatibleDC(screen)
    bmi = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), n, -n, 1, 32, 0, 0, 0, 0, 0, 0)
    bits = ctypes.c_void_p()
    color = gdi32.CreateDIBSection(dc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
    mask = gdi32.CreateBitmap(n, n, 1, 1, None)
    old = gdi32.SelectObject(dc, color)
    ctypes.memset(bits, 0, n * n * 4)
    user32.DrawIconEx(dc, 0, 0, base, n, n, 0, None, 0x3)  # DI_NORMAL
    d = round(n * (0.62 if count else 0.42))
    x0, y0 = n - d, n - d
    brush, pen = gdi32.CreateSolidBrush(ORANGE), gdi32.CreatePen(0, 1, ORANGE)
    ob, op = gdi32.SelectObject(dc, brush), gdi32.SelectObject(dc, pen)
    gdi32.Ellipse(dc, x0, y0, n, n)
    if count:
        font = gdi32.CreateFontW(-round(d * 0.85), 0, 0, 0, 800, 0, 0, 0, 0, 0, 0, 4, 0, "Segoe UI")
        of = gdi32.SelectObject(dc, font)
        gdi32.SetBkMode(dc, 1)  # TRANSPARENT
        gdi32.SetTextColor(dc, WHITE)
        rc = w.RECT(x0, y0, n, n)
        user32.DrawTextW(dc, str(count) if count < 10 else "9+", -1, ctypes.byref(rc), 0x25)  # CENTER|VCENTER|SINGLELINE
        gdi32.SelectObject(dc, of)
        gdi32.DeleteObject(font)
    gdi32.SelectObject(dc, ob)
    gdi32.SelectObject(dc, op)
    gdi32.DeleteObject(brush)
    gdi32.DeleteObject(pen)
    _rgb_alpha_fix(bits.value, n, x0 + d / 2, y0 + d / 2, d / 2)
    gdi32.SelectObject(dc, old)
    ii = ICONINFO(True, 0, 0, mask, color)
    icon = user32.CreateIconIndirect(ctypes.byref(ii))
    gdi32.DeleteObject(color)
    gdi32.DeleteObject(mask)
    gdi32.DeleteDC(dc)
    user32.ReleaseDC(None, screen)
    return icon or base


# --------------------------------------------------------------------------- model (same as the Mac)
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
    """Plain data for the tray icon and its menu (testable without the GUI)."""
    settings = agentscan.load_settings()
    accounts = limitwatch.claude_accounts(scanner.snapshot().get("accounts", []))
    default = settings.get("defaultProfile") or agentscan.DEFAULT_DIR
    main = next((a for a in accounts if agentscan.same_dir(a.get("configDir") or "", default)), None) or \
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
        "mainPct": pct,
        "phone": _phone_line(settings),
    }


def _phone_line(settings):
    """Tray item for phone access (shown once a phone has been paired, or while it's on)."""
    try:
        import phone_server
    except Exception:
        return None
    if not settings.get("phoneAccess"):
        return "Phone access: off (turn on)" if phone_server._load_devices() else None
    if phone_server.state["server"]:
        return "Phone access: on" + (" · replies on" if settings.get("phoneAllowReplies") else "") + " (turn off)"
    return "Phone access: not running (turn off)"


def _toggle_phone():
    import phone_server
    on = not agentscan.load_settings().get("phoneAccess")
    agentscan.save_settings({"phoneAccess": on})
    phone_server.kick()
    if _hooks.get("js"):
        _hooks["js"]("typeof loadSettings==='function' && document.getElementById('phoneAccessCard') && loadSettings()")


def tooltip(m):
    """Tray icons can't show text beside them, so the tooltip carries the Mac menu bar title."""
    parts = []
    if m["input"]:
        parts.append(f"{m['input']} need{'s' if m['input'] == 1 else ''} your input")
    if m["done"]:
        parts.append(f"{m['done']} finished")
    if m.get("mainPct") is not None:
        parts.append(f"{m['mainName']}: {m['mainPct']:g}% of plan")
    return ("gRill" + (" - " + ", ".join(parts) if parts else ""))[:127]


# --------------------------------------------------------------------------- tray icon (GUI thread)
def _nid():
    d = NOTIFYICONDATAW()
    d.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
    d.hWnd, d.uID = _ui["hwnd"], TRAY_ID
    return d


def _apply():
    m = _ui["model"]
    if m is None:
        return
    if not m["enabled"]:
        _remove_icon()
        return
    isig = (min(m["input"], 10), m["alert"])
    if isig != _ui["icon_sig"]:
        old = _ui["icon"]
        _ui["icon"] = _make_icon(m["input"], m["alert"])
        _ui["icon_sig"] = isig
    else:
        old = None
    d = _nid()
    d.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
    d.uCallbackMessage = WM_TRAY
    d.hIcon = _ui["icon"]
    d.szTip = tooltip(m)
    if not _ui["added"]:
        _ui["added"] = bool(shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(d)))
        _log("tray icon added" if _ui["added"] else "tray icon could not be added")
        if _ui["added"]:
            _first_time_hint()
    else:
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(d))
    if old and old != _ui["icon"]:
        user32.DestroyIcon(old)


def _remove_icon():
    if _ui["added"]:
        shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(_nid()))
        _ui["added"] = False


def _first_time_hint():
    """Windows puts new tray icons in the hidden overflow (^). Say once how to keep gRill on the taskbar."""
    try:
        if agentscan.load_settings().get("trayHintShown"):
            return
        agentscan.save_settings({"trayHintShown": True})
    except Exception:
        return
    _ui["pending_balloon"].append(("gRill is in the system tray",
                                   "If you don't see it, click ^ next to the clock and drag the gRill icon onto the "
                                   "taskbar. It shows sessions waiting for you and your plan usage."))
    _show_balloons()


def _show_balloons():
    if not _ui["added"]:
        return
    while _ui["pending_balloon"]:
        title, msg = _ui["pending_balloon"].pop(0)
        d = _nid()
        d.uFlags = NIF_INFO
        d.szInfoTitle = title[:63]
        d.szInfo = msg[:255]
        d.dwInfoFlags = NIIF_WARNING if title.startswith(("Needs your input", "⚠")) or "limit" in title else NIIF_INFO
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(d))


def _menu():
    m = _ui["model"] or {}
    menu = user32.CreatePopupMenu()
    actions, nid = {}, [100]

    def add(text, fn=None, enabled=True):
        nid[0] += 1
        user32.AppendMenuW(menu, MF_STRING | (0 if enabled and fn else MF_GRAYED), nid[0], text.replace("&", "&&"))
        if fn:
            actions[nid[0]] = fn

    def sep():
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)

    js = lambda code: (lambda: _hooks["js"](code) if _hooks.get("js") else None)  # noqa: E731
    add("Sessions", enabled=False)
    if m.get("items"):
        for kind, nm, tid in m["items"]:
            code = f"openTerminalTab({str(tid)!r})" if tid else "showView('running')"
            add(("●  Needs input: " if kind == "input" else "✓  Finished: ") + nm,
                lambda c=code: _later(_hooks.get("show"), js(c)))
    else:
        add("Nothing needs you right now", enabled=False)
    sep()
    add("Plan usage", enabled=False)
    for nm, line, hot in m.get("accounts") or [("No Claude accounts", "", False)]:
        add(f"{'⚠ ' if hot else ''}{nm}: {line}" if line else nm,
            lambda: _later(_hooks.get("show"), js("showView('usage')")))
    if m.get("phone"):
        sep()
        add(m["phone"], lambda: _later(_toggle_phone))
    sep()
    add("Open gRill", lambda: _later(_hooks.get("show")))
    add("Quit gRill", lambda: _later(_hooks.get("quit")))
    return menu, actions


def _popup(hwnd):
    menu, actions = _menu()
    pt = w.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    user32.SetForegroundWindow(hwnd)  # so the menu closes when you click elsewhere
    cmd = user32.TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_RETURNCMD | TPM_NONOTIFY, pt.x, pt.y, 0, hwnd, None)
    user32.PostMessageW(hwnd, 0, 0, 0)  # WM_NULL (documented TrackPopupMenu quirk)
    user32.DestroyMenu(menu)
    fn = actions.get(cmd)
    if fn:
        fn()


_taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")


@WNDPROC
def _wndproc(hwnd, msg, wparam, lparam):
    try:
        if msg == WM_TRAY:
            ev = lparam & 0xFFFF
            if ev in (WM_RBUTTONUP, WM_CONTEXTMENU):
                _popup(hwnd)
            elif ev == WM_LBUTTONUP or ev == NIN_BALLOONUSERCLICK:
                _later(_hooks.get("show"))
            return 0
        if msg == WM_REFRESH:
            _apply()
            return 0
        if msg == WM_BALLOON:
            _show_balloons()
            return 0
        if msg == _taskbar_created:  # Explorer restarted: add the icon again
            _ui["added"] = False
            _apply()
            return 0
        if msg == WM_QUIT_TRAY:
            _remove_icon()
            user32.DestroyWindow(hwnd)
            user32.PostQuitMessage(0)
            return 0
    except Exception:
        _log("tray failed: " + traceback.format_exc()[-600:])
    return user32.DefWindowProcW(hwnd, msg, wparam, lparam)


def _gui():
    hinst = kernel32.GetModuleHandleW(None)
    wc = WNDCLASSEXW()
    wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
    wc.lpfnWndProc = _wndproc
    wc.hInstance = hinst
    wc.lpszClassName = "gRillTray"
    user32.RegisterClassExW(ctypes.byref(wc))
    _ui["hwnd"] = user32.CreateWindowExW(0, "gRillTray", "gRill tray", 0, 0, 0, 0, 0, None, None, hinst, None)
    _ui["ready"].set()
    msg = MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))


def _ensure_gui():
    with _lock:
        if _ui["thread"] is None:
            _ui["thread"] = threading.Thread(target=_gui, daemon=True, name="tray")
            _ui["thread"].start()
    _ui["ready"].wait(5)
    return _ui["hwnd"]


# --------------------------------------------------------------------------- public
def balloon(title, message):
    """A Windows notification from gRill's tray icon (shown as a toast on Windows 10/11)."""
    hwnd = _ensure_gui()
    if not hwnd:
        return False
    if not _ui["added"]:  # tray turned off: show the icon just for the notification
        if _ui["model"] is None or not _ui["model"].get("enabled"):
            d = _nid()
            d.uFlags = NIF_ICON | NIF_TIP | NIF_MESSAGE
            d.uCallbackMessage = WM_TRAY
            d.hIcon = _make_icon(0, False)
            d.szTip = "gRill"
            _ui["added"] = bool(shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(d)))
    _ui["pending_balloon"].append((str(title)[:63], str(message)[:255]))
    user32.PostMessageW(hwnd, WM_BALLOON, 0, 0)
    return True


def _log(msg):
    fn = _hooks.get("log")
    if fn:
        try:
            fn(msg)
        except Exception:
            pass


def start(scanner, hooks):
    """Keep the tray icon current (every 3 s; only redraws when something changed).
    hooks: show(), js(code), quit(), log(msg)."""
    _hooks.update(hooks)
    hwnd = _ensure_gui()
    if not hwnd:
        _log("tray failed: no window")
        return

    def loop():
        while True:
            try:
                m = model(scanner)
                sig = repr(m)
                if sig != _ui["sig"]:
                    _ui["sig"] = sig
                    _ui["model"] = m
                    user32.PostMessageW(hwnd, WM_REFRESH, 0, 0)
            except Exception:
                _log("tray update failed: " + traceback.format_exc()[-600:])
            time.sleep(3)

    threading.Thread(target=loop, daemon=True, name="tray-model").start()


def remove():
    if _ui["hwnd"]:
        user32.PostMessageW(_ui["hwnd"], WM_QUIT_TRAY, 0, 0)
        time.sleep(0.2)
