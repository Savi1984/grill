"""gRill - desktop app (Windows).

A native Windows window (Edge WebView2 via pywebview) around the scanner and UI in ./app, plus a system tray
icon. Double-click this file (it runs with pythonw, so no console window), or use the shortcut Install.ps1
makes.

Requires:  python -m pip install --user -r requirements.txt   (pywebview, pywinpty; Install.ps1 does this)
"""
import ctypes
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
from ctypes import wintypes as _w

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(HERE, "app")
sys.path.insert(0, WEB)
import winos  # noqa: E402  (sets the data folder; repairs std handles)

DATA = winos.DATA_DIR
ICON = os.path.join(HERE, "icon.ico")
TITLE = "gRill"
APP_ID = "AgentDashboard.Desktop"   # internal id kept (taskbar pinning / grouping of existing installs)
INSTANCE = os.path.join(DATA, "instance.json")

os.makedirs(DATA, exist_ok=True)
LOG = os.path.join(DATA, "desktop.log")
user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
# 64-bit handles: declare types so ctypes doesn't truncate them to 32-bit ints.
user32.FindWindowW.restype = _w.HWND
user32.FindWindowW.argtypes = [_w.LPCWSTR, _w.LPCWSTR]
user32.LoadImageW.restype = _w.HANDLE
user32.LoadImageW.argtypes = [_w.HINSTANCE, _w.LPCWSTR, _w.UINT, ctypes.c_int, ctypes.c_int, _w.UINT]
user32.SendMessageW.restype = ctypes.c_ssize_t
user32.SendMessageW.argtypes = [_w.HWND, _w.UINT, _w.WPARAM, _w.LPARAM]
user32.ShowWindow.argtypes = [_w.HWND, ctypes.c_int]
user32.SetForegroundWindow.argtypes = [_w.HWND]
user32.MessageBoxW.argtypes = [_w.HWND, _w.LPCWSTR, _w.LPCWSTR, _w.UINT]
user32.IsIconic.argtypes = [_w.HWND]
user32.GetWindowThreadProcessId.argtypes = [_w.HWND, ctypes.POINTER(_w.DWORD)]
user32.GetWindowTextW.argtypes = [_w.HWND, _w.LPWSTR, ctypes.c_int]
user32.IsWindowVisible.argtypes = [_w.HWND]
WNDENUMPROC = ctypes.WINFUNCTYPE(_w.BOOL, _w.HWND, _w.LPARAM)
user32.EnumWindows.argtypes = [WNDENUMPROC, _w.LPARAM]


def log(msg):
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except OSError:
        pass


def fatal(msg):
    log("FATAL " + msg)
    user32.MessageBoxW(None, msg + f"\n\nLog: {LOG}", TITLE, 0x10)
    sys.exit(1)


_hwnd = {"h": None}


def app_hwnd():
    """This process's main gRill window."""
    h = _hwnd["h"]
    if h and ctypes.windll.user32.IsWindow(_w.HWND(h)):
        return h
    me, found = os.getpid(), []

    def cb(hwnd, _):
        pid = _w.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == me and user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, buf, 256)
            if buf.value == TITLE:
                found.append(hwnd)
                return False
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    _hwnd["h"] = found[0] if found else None
    return _hwnd["h"]


def single_instance():
    """Only one copy per data folder: if one is already running, bring its window to the front and quit."""
    tag = hashlib.sha1(DATA.lower().encode()).hexdigest()[:12]
    kernel32.CreateMutexW(None, False, "Local\\gRillDesktop-" + tag)
    if kernel32.GetLastError() != 183:  # ERROR_ALREADY_EXISTS
        return
    try:
        with open(INSTANCE, encoding="utf-8") as f:
            port = json.load(f)["port"]
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/app/show", data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json", "X-Agent-Dashboard": "1"})
        urllib.request.urlopen(req, timeout=3).read()
    except Exception:
        hwnd = user32.FindWindowW(None, TITLE)
        if hwnd:
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.SetForegroundWindow(hwnd)
    sys.exit(0)


def set_window_icon(window=None):
    """pywebview can't set the icon on Windows, so do it with Win32 once the window is shown.
    WinForms may apply its default icon after creation, so set it again a moment later."""
    if window is not None:
        window.events.shown.wait(20)
    for _ in range(3):
        hwnd = None
        for _ in range(50):
            hwnd = app_hwnd()
            if hwnd:
                break
            time.sleep(0.1)
        if hwnd:
            for size, which in ((64, 1), (16, 0)):  # ICON_BIG, ICON_SMALL
                h = user32.LoadImageW(None, ICON, 1, size, size, 0x10)  # IMAGE_ICON, LR_LOADFROMFILE
                if h:
                    user32.SendMessageW(hwnd, 0x80, which, h)  # WM_SETICON
        time.sleep(1.0)


def wait_for_previous():
    """After "Restart" the new copy is started with --after <pid>: wait for the old one to exit first."""
    if "--after" in sys.argv:
        try:
            pid = int(sys.argv[sys.argv.index("--after") + 1])
            h = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
            if h:
                kernel32.WaitForSingleObject(h, 20000)
                kernel32.CloseHandle(h)
        except (ValueError, IndexError):
            pass


def ask(message, info):
    """Yes/No question as a native message box: safe on any thread, including pywebview's UI thread (its own
    confirmation dialog would wait for that thread and freeze the app, as happened on the Mac)."""
    MB_YESNO, MB_ICONWARNING, MB_DEFBUTTON2, MB_SETFOREGROUND, MB_TOPMOST = 0x4, 0x30, 0x100, 0x10000, 0x40000
    r = user32.MessageBoxW(app_hwnd(), f"{message}\n\n{info} Close anyway?", TITLE,
                           MB_YESNO | MB_ICONWARNING | MB_DEFBUTTON2 | MB_SETFOREGROUND | MB_TOPMOST)
    return r == 6  # IDYES


def main():
    wait_for_previous()
    single_instance()
    # Own taskbar entry + icon instead of being grouped under "Python".
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)

    try:
        import webview
    except ImportError:
        fatal("pywebview is not installed.\n\nRun:  python -m pip install --user pywebview pywinpty")
    if not os.path.isfile(os.path.join(WEB, "server.py")):
        fatal(f"Can't find the app code in:\n{WEB}")

    # If started from inside a Claude Code session, don't let child `claude` processes inherit its markers.
    for k in list(os.environ):
        if k.upper() in ("CLAUDECODE", "CLAUDE_PID") or k.upper().startswith("CLAUDE_CODE_"):
            os.environ.pop(k, None)

    import server

    server.start_background()
    httpd = server.make_server(0)  # random free port, localhost only
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    with open(INSTANCE, "w", encoding="utf-8") as f:
        json.dump({"port": port, "pid": os.getpid()}, f)
    url = f"http://127.0.0.1:{port}/?app=desktop"
    log(f"started, serving {url} (data: {DATA})")

    state = {}

    class Api:
        """Native helpers callable from the page as window.pywebview.api.*"""

        def pick_folder(self, start=""):
            start = os.path.expandvars(os.path.expanduser(start or ""))
            res = window.create_file_dialog(webview.FileDialog.FOLDER, directory=start if os.path.isdir(start) else "")
            return res[0] if res else None

        def pick_file(self, start=""):
            start = os.path.expandvars(os.path.expanduser(start or ""))
            res = window.create_file_dialog(webview.FileDialog.OPEN, directory=start if os.path.isdir(start) else "",
                                            file_types=("Programs (*.exe;*.cmd;*.bat)", "All files (*.*)"))
            return res[0] if res else None

        def pick_zip(self, start=""):
            dl = os.path.join(os.path.expanduser("~"), "Downloads")
            res = window.create_file_dialog(webview.FileDialog.OPEN, directory=dl if os.path.isdir(dl) else "",
                                            file_types=("gRill package (*.zip)", "All files (*.*)"))
            return res[0] if res else None

        def open_path(self, path):
            winos.open_path(os.path.expandvars(os.path.expanduser(path or "")))

        def open_url(self, url):
            winos.open_url(url)

        def restart(self):
            """Start a fresh copy (it waits for this one to exit), then close this window."""
            pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
            subprocess.Popen([pyw if os.path.isfile(pyw) else sys.executable, os.path.abspath(__file__),
                              "--after", str(os.getpid())], cwd=HERE, close_fds=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=0x00000008 | 0x00000200)  # detached, new process group
            state["skip_close_prompt"] = True
            window.destroy()

    window = webview.create_window(
        TITLE, url, width=1380, height=920, min_size=(960, 640), background_color="#0b0b0b",
        text_select=True, js_api=Api(),
    )

    def show():
        try:
            window.restore()
            window.show()
        except Exception:
            pass
        h = app_hwnd()
        if h:
            if user32.IsIconic(h):
                user32.ShowWindow(h, 9)  # SW_RESTORE
            user32.SetForegroundWindow(h)

    def live_sessions():
        return [t for t in server.terminals.list() if t["alive"]]

    def quit_app():
        """Tray > Quit gRill: same as closing the window (asks first if sessions run in the app)."""
        live = live_sessions()
        if live and not ask(f"{len(live)} session(s) are running inside the app.",
                            "Quitting gRill will stop them (they're listed under “From last time” next time)."):
            return
        state["skip_close_prompt"] = True
        window.destroy()

    server.window_hooks["show"] = show
    server.window_hooks["js"] = lambda code: window.evaluate_js(code)
    server.window_hooks["log"] = log
    server.window_hooks["quit"] = quit_app

    def on_closing():
        if state.get("skip_close_prompt"):  # restart / quit already confirmed
            return True
        live = live_sessions()
        if live and not ask(f"{len(live)} session(s) are running inside the app.",
                            "Closing gRill will stop them (they're listed under “From last time” next time)."):
            return False
        return True

    def on_closed():
        try:
            import menubar
            menubar.remove()
        except Exception:
            pass
        server.terminals.shutdown()  # in parallel (terminals.py)
        for fn in (server.rag_search.shutdown, server.phone_server.shutdown):
            try:
                fn()
            except Exception:
                pass
        try:
            import wsl
            wsl.stop_helpers()
        except Exception:
            pass
        httpd.shutdown()
        try:
            os.remove(INSTANCE)
        except OSError:
            pass

    def on_start(win):
        winos.window_running(True, app_hwnd)
        try:
            import menubar
            menubar.start(server.scanner, server.window_hooks)
        except Exception:
            log("tray failed: " + traceback.format_exc()[-800:])
        set_window_icon(win)

    window.events.closing += on_closing
    window.events.closed += on_closed
    webview.start(on_start, window, private_mode=False, storage_path=os.path.join(DATA, "webview"),
                  gui="edgechromium")


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        fatal("gRill crashed:\n\n" + traceback.format_exc()[-1500:])
