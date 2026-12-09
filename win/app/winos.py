"""Windows platform layer: everything that is macOS-specific in the Mac app (app/macos.py there) lives here,
with the same function names, so the other modules read the same on both platforms.

- process list with one Windows API call (NtQuerySystemInformation; was the native_scan extension), falling
  back to PowerShell's Get-CimInstance (pwsh.exe when group policy blocks powershell.exe: pwsh_fallback)
- killing a process tree (taskkill /T)
- opening sessions in a Windows Terminal tab or a new console window (PowerShell launcher script)
- notifications (tray balloon) and taskbar flashing, through menubar.py's tray icon
- the "Start with Windows" shortcut (Startup folder)
- opening files / folders / URLs (Explorer, the default browser)

Nothing here reads credentials or tokens.
"""
from __future__ import annotations

import base64
import ctypes
import json
import os
import re
import shutil
import struct
import subprocess
import threading
import webbrowser
from ctypes import wintypes as w

HOME = os.path.expanduser("~")
LOCALAPPDATA = os.environ.get("LOCALAPPDATA", os.path.join(HOME, "AppData", "Local"))
APPDATA = os.environ.get("APPDATA", os.path.join(HOME, "AppData", "Roaming"))
# Data folder: %LOCALAPPDATA%\AgentDashboard, the same one gRill 1.3.0 used (its settings, names and tabs carry
# over). GRILL_DATA_DIR overrides it (e.g. %LOCALAPPDATA%\AgentDashboard-Win-test for a separate test copy).
DATA_DIR = os.environ.get("GRILL_DATA_DIR") or os.path.join(LOCALAPPDATA, "AgentDashboard")
LAUNCHER_MARKER = "# agent-dashboard-launcher v2"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
STARTUP_DIR = os.path.join(APPDATA, r"Microsoft\Windows\Start Menu\Programs\Startup")

try:
    import psutil  # only for one process's environment / folder (Copilot outside WSL)
except ImportError:
    psutil = None


# --------------------------------------------------------------------------- std handles
def _repair_std_handles():
    """Give this process valid stdin/stdout/stderr handles (pointing at NUL) if it has broken ones.

    A windowless app (pythonw) can inherit std handles from whatever launched it. If that launcher has since
    exited, those handles are invalid and every subprocess call fails with "[WinError 6] The handle is invalid".
    """
    import msvcrt
    k = ctypes.windll.kernel32
    k.GetStdHandle.restype = w.HANDLE
    k.GetStdHandle.argtypes = [w.DWORD]
    k.SetStdHandle.argtypes = [w.DWORD, w.HANDLE]
    k.GetHandleInformation.argtypes = [w.HANDLE, ctypes.POINTER(w.DWORD)]
    for std_id, mode in ((-10 & 0xFFFFFFFF, os.O_RDONLY), (-11 & 0xFFFFFFFF, os.O_WRONLY), (-12 & 0xFFFFFFFF, os.O_WRONLY)):
        h = k.GetStdHandle(std_id)
        flags = w.DWORD()
        if h and h != w.HANDLE(-1).value and k.GetHandleInformation(h, ctypes.byref(flags)):
            continue
        fd = os.open(os.devnull, mode | os.O_NOINHERIT)  # kept open for the life of the process
        k.SetStdHandle(std_id, msvcrt.get_osfhandle(fd))


_repair_std_handles()


# --------------------------------------------------------------------------- PATH / PowerShell
def login_path():
    return os.environ.get("PATH", "")


def which(cmd):
    return shutil.which(cmd)


_ps = {"exe": None}


def powershell():
    """powershell.exe, or pwsh.exe (PowerShell 7) when group policy blocks Windows PowerShell for apps."""
    if _ps["exe"]:
        return _ps["exe"]
    exe = "powershell.exe"
    try:
        subprocess.run([exe, "-NoProfile", "-NonInteractive", "-Command", "exit 0"], capture_output=True,
                       stdin=subprocess.DEVNULL, timeout=20, creationflags=NO_WINDOW)
    except OSError:  # WinError 1260 (blocked by policy) or not found
        for cand in (shutil.which("pwsh"),
                     os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "PowerShell", "7", "pwsh.exe")):
            if cand and os.path.isfile(cand):
                exe = cand
                break
    except subprocess.TimeoutExpired:
        pass
    _ps["exe"] = exe
    return exe


def run_ps(script, timeout=60):
    return subprocess.run([powershell(), "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                          stdin=subprocess.DEVNULL, timeout=timeout, creationflags=NO_WINDOW)


# --------------------------------------------------------------------------- processes (Windows API)
_SystemProcessInformation = 5
_ProcessCommandLineInformation = 60
_STATUS_INFO_LENGTH_MISMATCH = 0xC0000004
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_EPOCH_DIFF = 116444736000000000  # 1601 -> 1970 in 100 ns
_O_CREATE, _O_NAME_LEN, _O_NAME_PTR, _O_PID, _O_PPID, _O_WS = 32, 56, 64, 80, 88, 144  # SYSTEM_PROCESS_INFORMATION (x64)

_ntdll = ctypes.WinDLL("ntdll")
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_ntdll.NtQuerySystemInformation.argtypes = [ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)]
_ntdll.NtQuerySystemInformation.restype = ctypes.c_long
_ntdll.NtQueryInformationProcess.argtypes = [w.HANDLE, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)]
_ntdll.NtQueryInformationProcess.restype = ctypes.c_long
_k32.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
_k32.OpenProcess.restype = w.HANDLE
_k32.CloseHandle.argtypes = [w.HANDLE]
_k32.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
_k32.QueryFullProcessImageNameW.restype = w.BOOL
_k32.GetExitCodeProcess.argtypes = [w.HANDLE, ctypes.POINTER(w.DWORD)]
_k32.SetThreadExecutionState.argtypes = [w.DWORD]
_k32.SetThreadExecutionState.restype = w.DWORD


def _snapshot():
    """[(pid, ppid, name, create 100ns-since-1601, user+kernel 100ns, working set)] for all processes."""
    size = 1 << 20
    while True:
        buf = ctypes.create_string_buffer(size)
        need = ctypes.c_ulong()
        st = _ntdll.NtQuerySystemInformation(_SystemProcessInformation, buf, size, ctypes.byref(need)) & 0xFFFFFFFF
        if st == _STATUS_INFO_LENGTH_MISMATCH:
            size = max(size * 2, need.value + 65536)
            continue
        if st != 0:
            raise OSError(f"NtQuerySystemInformation failed: 0x{st:08x}")
        break
    raw, out, off = buf.raw, [], 0
    while True:
        nxt = struct.unpack_from("<I", raw, off)[0]
        create, user, kernel = struct.unpack_from("<qqq", raw, off + _O_CREATE)
        nlen = struct.unpack_from("<H", raw, off + _O_NAME_LEN)[0]
        nptr = struct.unpack_from("<Q", raw, off + _O_NAME_PTR)[0]
        pid, ppid = struct.unpack_from("<QQ", raw, off + _O_PID)
        ws = struct.unpack_from("<Q", raw, off + _O_WS)[0]
        name = ctypes.wstring_at(nptr, nlen // 2) if nptr and nlen else ("System Idle Process" if pid == 0 else "")
        out.append((pid, ppid, name, create, user + kernel, ws))
        if not nxt:
            return out
        off += nxt


def _path_and_cmdline(pid):
    h = _k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return None, None
    try:
        exe = None
        n = w.DWORD(32768)
        b = ctypes.create_unicode_buffer(n.value)
        if _k32.QueryFullProcessImageNameW(h, 0, b, ctypes.byref(n)):
            exe = b.value
        cmd, size = None, 8192
        for _ in range(3):
            cb = ctypes.create_string_buffer(size)
            need = ctypes.c_ulong()
            st = _ntdll.NtQueryInformationProcess(h, _ProcessCommandLineInformation, cb, size, ctypes.byref(need)) & 0xFFFFFFFF
            if st == _STATUS_INFO_LENGTH_MISMATCH:
                size = need.value + 64
                continue
            if st == 0:
                length = struct.unpack_from("<H", cb.raw, 0)[0]
                ptr = struct.unpack_from("<Q", cb.raw, 8)[0]
                cmd = ctypes.wstring_at(ptr, length // 2) if ptr and length else None
            break
        return exe, cmd
    finally:
        _k32.CloseHandle(h)


_pcache = {}  # (pid, create) -> (exe, cmd): they never change for a process
_plock = threading.Lock()
_scan_failures = [0]

_PS_SCRIPT = r"""
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Get-CimInstance Win32_Process | ForEach-Object {
  $s = 0; if ($_.CreationDate) { $s = [DateTimeOffset]::new($_.CreationDate).ToUnixTimeMilliseconds() }
  [pscustomobject]@{ p=$_.ProcessId; pp=$_.ParentProcessId; n=$_.Name; x=$_.ExecutablePath;
    c=$_.CommandLine; s=$s; m=$_.WorkingSetSize; t=($_.KernelModeTime + $_.UserModeTime) }
} | ConvertTo-Json -Compress
"""


def _list_processes_ps():
    out = run_ps(_PS_SCRIPT, timeout=30).stdout.decode("utf-8", "replace")
    data = json.loads(out) if out.strip() else []
    res = {}
    for d in data if isinstance(data, list) else [data]:
        d["t"] = (d.get("t") or 0) / 1e7
        d["argv"] = []
        res[d["p"]] = d
    return res


def list_processes():
    """{pid: {p, pp, n, x, c, s, m, t, argv}}: pid, parent, name, executable, command line, start (ms),
    memory (working set bytes), cumulative CPU seconds. One NtQuerySystemInformation call (what Task Manager
    uses); path and command line are cached per process. Falls back to PowerShell if that ever fails."""
    try:
        out, seen = {}, set()
        for pid, ppid, name, create, cpu, ws in _snapshot():
            key = (pid, create)
            seen.add(key)
            with _plock:
                hit = _pcache.get(key)
            if hit is None:
                hit = _path_and_cmdline(pid) if pid > 4 else (None, None)
                with _plock:
                    _pcache[key] = hit
            out[pid] = {"p": pid, "pp": ppid, "n": name, "x": hit[0], "c": hit[1], "argv": [],
                        "s": (create - _EPOCH_DIFF) // 10000 if create > _EPOCH_DIFF else 0,
                        "m": ws, "t": cpu / 1e7}
        with _plock:
            for k in [k for k in _pcache if k not in seen]:
                del _pcache[k]
        _scan_failures[0] = 0
        return out
    except Exception:
        _scan_failures[0] += 1
        return _list_processes_ps()


def process_env(pid):
    if psutil is None:
        return {}
    try:
        return psutil.Process(pid).environ()
    except Exception:
        return {}


def process_cwd(pid):
    if psutil is None:
        return None
    try:
        return psutil.Process(pid).cwd()
    except Exception:
        return None


def kill_tree(pid, sig=None, grace=None):
    """Stop a process and everything it started (claude spawns shells and MCP servers)."""
    r = subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"], capture_output=True,
                       stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    return r.returncode == 0 or not pid_alive(pid)


def pid_alive(pid):
    h = _k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h:
        return False
    try:
        code = w.DWORD()
        return bool(_k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
    finally:
        _k32.CloseHandle(h)


# --------------------------------------------------------------------------- open things
_SAFE_OPEN = (".md", ".markdown", ".txt", ".log", ".json", ".html", ".htm", ".png", ".jpg", ".zip")


def open_path(path):
    """Open a folder in Explorer, or a document with its app. Never runs programs or scripts."""
    if not path or not os.path.exists(path):
        return False
    if os.path.isdir(path) or os.path.splitext(path)[1].lower() in _SAFE_OPEN:
        os.startfile(path)
        return True
    return reveal(path)


def reveal(path):
    """Show a file selected in Explorer (folders open)."""
    if not path or not os.path.exists(path):
        return False
    if os.path.isdir(path):
        os.startfile(path)
    else:
        subprocess.Popen(["explorer.exe", "/select,", os.path.normpath(path)], creationflags=NO_WINDOW)
    return True


def open_url(url):
    if isinstance(url, str) and re.match(r"(https?|obsidian)://", url):
        if url.startswith("obsidian://"):
            os.startfile(url)
        else:
            webbrowser.open(url)
        return True
    return False


def _uninstall_entries():
    try:
        import winreg
    except ImportError:
        return []
    out = []
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for key in (r"Software\Microsoft\Windows\CurrentVersion\Uninstall",
                    r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"):
            try:
                with winreg.OpenKey(root, key) as k:
                    for i in range(winreg.QueryInfoKey(k)[0]):
                        try:
                            with winreg.OpenKey(k, winreg.EnumKey(k, i)) as sub:
                                name = winreg.QueryValueEx(sub, "DisplayName")[0]
                                try:
                                    loc = winreg.QueryValueEx(sub, "InstallLocation")[0]
                                except OSError:
                                    loc = ""
                                try:
                                    icon = winreg.QueryValueEx(sub, "DisplayIcon")[0]
                                except OSError:
                                    icon = ""
                                out.append((str(name), str(loc or ""), str(icon or "")))
                        except OSError:
                            continue
            except OSError:
                continue
    return out


_APP_PATHS = {
    "Microsoft Edge": [r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
                       r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"],
    "Google Chrome": [r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
                      r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
                      r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"],
    "Visual Studio Code": [r"%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe", r"%ProgramFiles%\Microsoft VS Code\Code.exe"],
    "Obsidian": [r"%LOCALAPPDATA%\Programs\Obsidian\Obsidian.exe", r"%LOCALAPPDATA%\Obsidian\Obsidian.exe",
                 r"%ProgramFiles%\Obsidian\Obsidian.exe"],
    "Windows Terminal": [r"%LOCALAPPDATA%\Microsoft\WindowsApps\wt.exe"],
    "Tailscale": [r"%ProgramFiles%\Tailscale\tailscale.exe"],
}
_app_cache = {}


def app_installed(name):
    """Path of an installed Windows app's program (Edge, Chrome, VS Code, Obsidian, ...), else None."""
    if name in _app_cache:
        return _app_cache[name]
    found = None
    for p in _APP_PATHS.get(name, []):
        p = os.path.expandvars(p)
        if os.path.isfile(p):
            found = p
            break
    if not found and name == "Obsidian":  # also registered as the obsidian:// handler
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"obsidian\shell\open\command") as k:
                cmd = winreg.QueryValueEx(k, "")[0]
            m = re.match(r'"([^"]+)"', cmd or "")
            if m and os.path.isfile(m.group(1)):
                found = m.group(1)
        except OSError:
            pass
    if not found:
        for disp, loc, icon in _uninstall_entries():
            if disp.lower().startswith(name.lower()):
                exe = icon.split(",")[0].strip('"') if icon else ""
                if exe.lower().endswith(".exe") and os.path.isfile(exe):
                    found = exe
                    break
    _app_cache[name] = found
    return found


# --------------------------------------------------------------------------- Windows Terminal / console
RESET_TERMINAL = ("$e[?1000l$e[?1002l$e[?1003l$e[?1006l$e[?1015l$e[?1004l$e[?2004l$e[?9001l$e[<u$e[?1049l"
                  "$e[?25h$e[0m")


def _q(v):
    return "'" + str(v).replace("'", "''") + "'"


def launcher_command(argv, cwd, title, set_env=None):
    """PowerShell command line (list) that runs argv in cwd the way the app's launcher always did: it drops
    inherited Claude session markers (keeping ones the user set permanently), sets the account's environment,
    runs the program, resets the terminal modes it enabled (mouse tracking etc.) and keeps the window open
    briefly if it failed straight away. Recognisable later by LAUNCHER_MARKER (is_launcher)."""
    lines = [
        LAUNCHER_MARKER,
        "Get-ChildItem Env: | Where-Object { $_.Name -match '^(CLAUDECODE$|CLAUDE_PID$|CLAUDE_CODE_|CLAUDE_CONFIG_DIR$|COPILOT_HOME$)'"
        " -and -not [Environment]::GetEnvironmentVariable($_.Name,'User')"
        " -and -not [Environment]::GetEnvironmentVariable($_.Name,'Machine') } | Remove-Item",
    ]
    for k, v in (set_env or {}).items():
        lines.append(f"$env:{k} = {_q(v)}")
    lines += [
        f"$Host.UI.RawUI.WindowTitle = {_q(title)}",
        f"Set-Location -LiteralPath {_q(cwd)}",
        "$t0 = Get-Date",
        f"& {_q(argv[0])} " + " ".join(_q(a) for a in argv[1:]),
        "$code = $LASTEXITCODE",
        "$e = [char]27",
        f'[Console]::Write("{RESET_TERMINAL}")',
        "if ($code -ne 0 -and ((Get-Date) - $t0).TotalSeconds -lt 5) { Write-Host \"exited with code $code\"; Read-Host 'Press Enter to close' }",
        "exit 0",
    ]
    encoded = base64.b64encode("\n".join(lines).encode("utf-16-le")).decode()
    return [powershell(), "-NoProfile", "-EncodedCommand", encoded]


def open_in_terminal(argv, cwd, title, mode, env=None):
    """Start argv (already a full command line: a launcher_command() or a wsl.exe call) in a Windows Terminal
    tab (mode 'tab', when wt.exe exists) or a new console window. Returns where it opened."""
    title = title[:60].replace(";", ",")  # ';' separates wt sub-commands
    wt = shutil.which("wt") if mode in ("tab", "app") else None
    if wt:
        # -w 0 = the most recently used Windows Terminal window (creates one if none is open)
        subprocess.Popen([wt, "-w", "0", "new-tab", "--title", title, *argv], env=env, stdin=subprocess.DEVNULL,
                         creationflags=NO_WINDOW)
        return "a Windows Terminal tab"
    subprocess.Popen(argv, cwd=cwd if cwd and os.path.isdir(cwd) else None, env=env, creationflags=NEW_CONSOLE)
    return "a new window"


def launcher_kind(cmdline):
    """'current' for a PowerShell window opened by gRill's launcher (survives app restarts), 'legacy' for the
    old -NoExit ones, else None."""
    if not cmdline or "-encodedcommand" not in cmdline.lower():
        return None
    m = re.search(r"-EncodedCommand\s+(\S+)", cmdline, re.I)
    try:
        script = base64.b64decode(m.group(1)).decode("utf-16-le") if m else ""
    except Exception:
        return None
    if LAUNCHER_MARKER in script:
        return "current"
    if "--resume" in script and "-noexit" in cmdline.lower():
        return "legacy"
    return None


def is_launcher(cmdline):
    return launcher_kind(cmdline) is not None


# --------------------------------------------------------------------------- notifications / taskbar
# The tray icon (menubar.py) owns the notification area entry; these forward to it. window_hooks: set by
# AgentDashboard.pyw ({"hwnd": fn -> HWND of the app window}).
_app_hooks = {"window": False, "hwnd": None}

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.GetForegroundWindow.restype = w.HWND
user32.FindWindowW.restype = w.HWND
user32.FindWindowW.argtypes = [w.LPCWSTR, w.LPCWSTR]
user32.IsWindow.argtypes = [w.HWND]
user32.IsIconic.argtypes = [w.HWND]


class _FLASHWINFO(ctypes.Structure):
    _fields_ = [("cbSize", w.UINT), ("hwnd", w.HWND), ("dwFlags", w.DWORD), ("uCount", w.UINT), ("dwTimeout", w.DWORD)]


user32.FlashWindowEx.argtypes = [ctypes.POINTER(_FLASHWINFO)]


def window_running(flag=True, hwnd_fn=None):
    _app_hooks["window"] = flag
    if hwnd_fn is not None:
        _app_hooks["hwnd"] = hwnd_fn


def app_hwnd():
    fn = _app_hooks.get("hwnd")
    try:
        h = fn() if fn else None
    except Exception:
        h = None
    return h if h and user32.IsWindow(h) else None


def _on_main(fn):
    """Run fn off the calling thread (the Mac version queues onto the AppKit main thread; on Windows the tray
    has its own thread and pywebview calls must not run on its GUI thread)."""
    threading.Thread(target=fn, daemon=True).start()
    return True


def notify(title, message, subtitle=""):
    """A Windows notification (tray balloon; shown as a toast on Windows 10/11)."""
    try:
        import menubar
        return menubar.balloon(title, message + (("\n" + subtitle) if subtitle else ""))
    except Exception:
        return False


def bounce_dock(critical=True):
    """Flash the taskbar button until the app is in front (critical) or a few times."""
    h = app_hwnd()
    if not h or user32.GetForegroundWindow() == h:
        return False
    FLASHW_TRAY, FLASHW_TIMERNOFG = 0x2, 0xC
    f = _FLASHWINFO(ctypes.sizeof(_FLASHWINFO), h, FLASHW_TRAY | (FLASHW_TIMERNOFG if critical else 0),
                    0 if critical else 3, 0)
    user32.FlashWindowEx(ctypes.byref(f))
    return True


def dock_badge(text):
    """The Mac shows a count on the Dock icon; on Windows the tray icon carries the badge (menubar.py)."""
    return False


def app_active():
    h = app_hwnd()
    if not h:
        return None
    return user32.GetForegroundWindow() == h and not user32.IsIconic(h)


# --------------------------------------------------------------------------- keep awake
ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001


def keep_awake(on):
    """Keep the PC from sleeping (not the screen) while on. Call from one long-lived thread."""
    return bool(_k32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0)))


# --------------------------------------------------------------------------- Start with Windows
def shortcut(path, target, args="", cwd="", icon=""):
    """Create a .lnk shortcut (WScript.Shell): through PowerShell, or through cscript (VBScript) when group
    policy blocks PowerShell."""
    try:
        ps = (f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut({_q(path)});"
              f"$s.TargetPath={_q(target)};$s.Arguments={_q(args)};$s.WorkingDirectory={_q(cwd)};"
              + (f"$s.IconLocation={_q(icon)};" if icon else "") + "$s.Save()")
        run_ps(ps, timeout=30)
    except Exception:
        pass
    if os.path.isfile(path):
        return True
    import tempfile
    vb = lambda x: '"' + str(x).replace('"', '""') + '"'  # noqa: E731  VBScript string literal
    lines = ['Set s = CreateObject("WScript.Shell").CreateShortcut(' + vb(path) + ')',
             's.TargetPath = ' + vb(target), 's.Arguments = ' + vb(args), 's.WorkingDirectory = ' + vb(cwd)]
    if icon:
        lines.append('s.IconLocation = ' + vb(icon))
    lines.append('s.Save')
    fd, tmp = tempfile.mkstemp(suffix=".vbs")
    try:
        with os.fdopen(fd, "w", encoding="mbcs", errors="replace") as f:  # cscript reads the ANSI code page
            f.write("\r\n".join(lines) + "\r\n")
        subprocess.run(["cscript.exe", "//nologo", "//B", tmp], timeout=30, capture_output=True,
                       stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        pass
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    return os.path.isfile(path)


def computer_name():
    return os.environ.get("COMPUTERNAME") or "This PC"


# --------------------------------------------------------------------------- clipboard (Win32)
def _clip_api():
    u, k = ctypes.windll.user32, ctypes.windll.kernel32
    from ctypes import wintypes as w
    u.OpenClipboard.argtypes = [w.HWND]; u.OpenClipboard.restype = w.BOOL
    u.GetClipboardData.argtypes = [w.UINT]; u.GetClipboardData.restype = w.HANDLE
    u.SetClipboardData.argtypes = [w.UINT, w.HANDLE]; u.SetClipboardData.restype = w.HANDLE
    k.GlobalAlloc.argtypes = [w.UINT, ctypes.c_size_t]; k.GlobalAlloc.restype = w.HGLOBAL
    k.GlobalLock.argtypes = [w.HGLOBAL]; k.GlobalLock.restype = ctypes.c_void_p
    k.GlobalUnlock.argtypes = [w.HGLOBAL]; k.GlobalFree.argtypes = [w.HGLOBAL]
    return u, k


def _open_clipboard(u):
    for _ in range(20):  # another program may hold it for a moment
        if u.OpenClipboard(None):
            return True
        time.sleep(0.025)
    return False


def set_clipboard(text):
    """Put text on the Windows clipboard (CF_UNICODETEXT). True when it worked."""
    u, k = _clip_api()
    data = (str(text) + "\0").encode("utf-16-le")
    h = k.GlobalAlloc(0x0002, len(data))  # GMEM_MOVEABLE
    if not h:
        return False
    p = k.GlobalLock(h)
    ctypes.memmove(p, data, len(data))
    k.GlobalUnlock(h)
    if not _open_clipboard(u):
        k.GlobalFree(h)
        return False
    try:
        u.EmptyClipboard()
        if not u.SetClipboardData(13, h):  # CF_UNICODETEXT; the clipboard owns h from here
            k.GlobalFree(h)
            return False
        return True
    finally:
        u.CloseClipboard()


def get_clipboard():
    """Text on the Windows clipboard ('' when none)."""
    u, k = _clip_api()
    if not _open_clipboard(u):
        return ""
    try:
        h = u.GetClipboardData(13)
        if not h:
            return ""
        p = k.GlobalLock(h)
        try:
            return ctypes.wstring_at(p) if p else ""
        finally:
            k.GlobalUnlock(h)
    finally:
        u.CloseClipboard()
