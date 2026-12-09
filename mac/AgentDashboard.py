"""gRill - desktop app.

A native macOS window (WKWebView via pywebview's Cocoa backend) around the scanner and UI in ./app.
Start it with ./run.sh, or the "gRill" app that install.sh puts in ~/Applications.

Requires:  pip install -r requirements.txt   (pywebview, psutil; install.sh does this in .venv)
"""
from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
import threading
import time
import traceback
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(HERE, "app")
DATA = os.path.join(os.path.expanduser("~"), "Library", "Application Support", "AgentDashboard")
ICON = os.path.join(HERE, "icon.png")
TITLE = "gRill"
INSTANCE = os.path.join(DATA, "instance.json")

os.makedirs(DATA, exist_ok=True)
LOG = os.path.join(DATA, "desktop.log")


def log(msg):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")


def fatal(msg):
    log("FATAL " + msg)
    try:
        subprocess.run(["osascript", "-e", "on run argv", "-e",
                        f'display alert "{TITLE}" message (item 1 of argv) as critical', "-e", "end run",
                        (msg + "\n\nLog: " + LOG)[:1500]], timeout=120)
    except Exception:
        print(msg, file=sys.stderr)
    sys.exit(1)


def single_instance():
    """Only one copy: if one is already running, bring its window to the front and quit."""
    fd = os.open(os.path.join(DATA, "app.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd  # keep it open for the life of the process
    except OSError:
        pass
    try:
        with open(INSTANCE, encoding="utf-8") as f:
            port = json.load(f)["port"]
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/app/show", data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json", "X-Agent-Dashboard": "1"})
        urllib.request.urlopen(req, timeout=3).read()
    except Exception:
        pass
    sys.exit(0)


def wait_for_previous():
    """After "Restart" the new copy is started with --after <pid>: wait for the old one to exit first."""
    if "--after" in sys.argv:
        try:
            pid = int(sys.argv[sys.argv.index("--after") + 1])
        except (ValueError, IndexError):
            return
        for _ in range(200):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            except PermissionError:
                return
            time.sleep(0.1)


def mac_app_identity():
    """Show 'gRill' (not 'Python') in the menu bar / Dock, with the app's icon."""
    try:
        from Foundation import NSBundle
        info = NSBundle.mainBundle().infoDictionary()
        if info is not None:
            info["CFBundleName"] = TITLE
            info["CFBundleDisplayName"] = TITLE
    except Exception:
        pass


def set_dock_icon():
    try:
        from AppKit import NSApplication, NSImage
        img = NSImage.alloc().initWithContentsOfFile_(ICON)
        if img:
            NSApplication.sharedApplication().setApplicationIconImage_(img)
    except Exception:
        pass


def main():
    wait_for_previous()
    lock_fd = single_instance()  # noqa: F841 (held open)
    try:
        import webview
    except ImportError:
        fatal("pywebview is not installed. Run ./install.sh in the app folder.")
    if not os.path.isfile(os.path.join(WEB, "server.py")):
        fatal(f"Can't find the app code in: {WEB}")
    mac_app_identity()

    # If started from inside a Claude Code session, don't let child `claude` processes inherit its markers.
    for k in list(os.environ):
        if k.upper() in ("CLAUDECODE", "CLAUDE_PID") or k.upper().startswith("CLAUDE_CODE_"):
            os.environ.pop(k, None)

    sys.path.insert(0, WEB)
    import macos
    import server

    server.start_background()
    httpd = server.make_server(0)  # random free port, localhost only
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    with open(INSTANCE, "w", encoding="utf-8") as f:
        json.dump({"port": port, "pid": os.getpid()}, f)
    url = f"http://127.0.0.1:{port}/?app=desktop"
    log(f"started, serving {url}")

    state = {}

    class Api:
        """Native helpers callable from the page as window.pywebview.api.*"""

        def pick_folder(self, start=""):
            start = os.path.expanduser(start or "")
            res = window.create_file_dialog(webview.FileDialog.FOLDER, directory=start if os.path.isdir(start) else "")
            return res[0] if res else None

        def pick_file(self, start=""):
            start = os.path.expanduser(start or "")
            res = window.create_file_dialog(webview.FileDialog.OPEN, directory=start if os.path.isdir(start) else "")
            return res[0] if res else None

        def pick_zip(self, start=""):
            res = window.create_file_dialog(webview.FileDialog.OPEN, directory=os.path.expanduser("~/Downloads"),
                                            file_types=("gRill package (*.zip)", "All files (*.*)"))
            return res[0] if res else None

        def open_path(self, path):
            p = os.path.expanduser(path or "")
            if os.path.isfile(p) and p.endswith(".log"):
                subprocess.Popen(["open", "-a", "Console", p])  # logs open in Console
            else:
                macos.open_path(p)

        def open_url(self, url):
            macos.open_url(url)

        def restart(self):
            """Start a fresh copy (it waits for this one to exit), then close this window."""
            subprocess.Popen([sys.executable, os.path.abspath(__file__), "--after", str(os.getpid())], cwd=HERE,
                             close_fds=True, start_new_session=True, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            state["skip_close_prompt"] = True
            window.destroy()

    window = webview.create_window(
        TITLE, url, width=1380, height=920, min_size=(960, 640), background_color="#0b0b0b",
        text_select=True, js_api=Api(),
    )

    def show():
        def go():
            from AppKit import NSApplication
            NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        try:
            window.restore()
            window.show()
        except Exception:
            pass
        macos._on_main(go)

    server.window_hooks["show"] = show
    server.window_hooks["js"] = lambda code: window.evaluate_js(code)
    server.window_hooks["log"] = log

    def on_closing():
        if state.get("skip_close_prompt"):  # restart already confirmed in the page
            return True
        live = [t for t in server.terminals.list() if t["alive"]]
        if live and not confirm_close(
                f"{len(live)} session(s) are running inside the app.",
                "Closing gRill will stop them (they're listed under “From last time” next time)."):
            return False
        return True

    def confirm_close(message, info):
        """Ask before closing. pywebview runs the closing event on the main thread (⌘Q, the red button), and
        window.create_confirmation_dialog() would queue the dialog onto that same thread and wait for it:
        a deadlock that froze the app. So show the alert directly when already on the main thread."""
        if threading.current_thread() is not threading.main_thread():
            return window.create_confirmation_dialog(TITLE, message + "\n\n" + info + " Close anyway?")
        from AppKit import NSAlert, NSApplication, NSAlertFirstButtonReturn
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        alert = NSAlert.alloc().init()
        alert.setMessageText_(message)
        alert.setInformativeText_(info + " Close anyway?")
        alert.addButtonWithTitle_("Close")
        alert.addButtonWithTitle_("Cancel")
        return alert.runModal() == NSAlertFirstButtonReturn

    def on_closed():
        try:
            import menubar
            macos._on_main(menubar.remove)
        except Exception:
            pass
        server.terminals.shutdown()
        server.rag_search.shutdown()
        try:
            server.phone_server.shutdown()  # stops tailscale serve and caffeinate too
        except Exception:
            pass
        httpd.shutdown()
        try:
            os.remove(INSTANCE)
        except OSError:
            pass

    def on_start():
        macos.window_running(True)
        macos._on_main(set_dock_icon)
        try:
            import menubar
            menubar.start(server.scanner, server.window_hooks)
        except Exception:
            log("menu bar failed: " + traceback.format_exc()[-800:])

    window.events.closing += on_closing
    window.events.closed += on_closed
    webview.start(on_start, private_mode=False, storage_path=os.path.join(DATA, "webview"))


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        fatal("gRill crashed:\n\n" + traceback.format_exc()[-1500:])
