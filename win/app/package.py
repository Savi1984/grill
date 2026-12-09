"""Copy the app to another PC (export a zip) and update this install from such a zip.

Only code goes in the package. Everything personal (settings, sign-ins, Local RAG links and vaults, logs,
window storage) lives in %LOCALAPPDATA%\\AgentDashboard, the vaults in WSL and each tool's own folders, so an
update replaces the code and leaves all of that untouched.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile

import agentscan

APP_ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))  # the Win folder
SKIP_DIRS = {"__pycache__", ".git", ".venv", "venv", "node_modules", "build", "dist", "chroma_db", "models",
             "state", "logs"}
SKIP_EXT = {".pyc", ".pyo", ".log", ".tmp", ".part"}
SKIP_FILES = {".DS_Store", "sessions.json", "settings.json", "accounts.json", "Thumbs.db"}

INSTRUCTIONS = """gRill {version}
=====================================
Full guide: README.md in this folder.

NEW PC
  1. Install Python 3.11+ from python.org (tick "Add python.exe to PATH") and Claude Code
     (for Windows, and/or inside WSL: curl -fsSL https://claude.ai/install.sh | bash).
  2. Unzip this package to a folder you'll keep, e.g. C:\\DIM\\AgentDashboard\\Win
  3. Right-click Install.ps1 > Run with PowerShell
     (installs pywebview + pywinpty and makes the gRill Start menu / desktop shortcuts)
  4. Open "gRill", then finish setup in Settings (accounts / sign-in incl. WSL, Claude chat, Local RAG).

UPDATE A PC THAT ALREADY HAS IT
  In the app: Settings > This app > Update from package... and pick this zip.
  (Or unzip it over the existing folder and run Install.ps1 again.)
  Settings, sign-ins and Local RAG links are stored in %LOCALAPPDATA%\\AgentDashboard,
  so updating never touches them.
"""


def version(root=APP_ROOT):
    try:
        with open(os.path.join(root, "VERSION"), encoding="utf-8") as f:
            return f.read().strip() or "0"
    except OSError:
        return "0"


def _vtuple(v):
    return tuple(int(x) if x.isdigit() else 0 for x in v.replace("-", ".").split("."))


def _files(root):
    for dirpath, dirnames, files in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.endswith(".app")]
        for fn in files:
            if os.path.splitext(fn)[1].lower() in SKIP_EXT or fn in SKIP_FILES or ".bak-" in fn:
                continue
            full = os.path.join(dirpath, fn)
            yield full, os.path.relpath(full, root)


def export_package(dest_dir):
    dest_dir = os.path.abspath(os.path.expanduser(dest_dir or ""))
    if not os.path.isdir(dest_dir):
        raise ValueError(f"folder not found: {dest_dir}")
    v = version()
    out = os.path.join(dest_dir, f"gRill-win-{v}.zip")
    tmp = out + ".part"
    count = 0
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for full, rel in _files(APP_ROOT):
            info = zipfile.ZipInfo.from_file(full, "AgentDashboard/" + rel.replace(os.sep, "/"))
            with open(full, "rb") as f:
                z.writestr(info, f.read(), zipfile.ZIP_DEFLATED)
            count += 1
        z.writestr("AgentDashboard/HOW TO INSTALL.txt", INSTRUCTIONS.format(version=v))
    os.replace(tmp, out)
    return {"ok": True, "path": out, "version": v, "files": count,
            "message": f"Saved gRill-win-{v}.zip ({count} files, {os.path.getsize(out) // 1024} KB). "
                       "Copy it to the other PC and follow HOW TO INSTALL.txt inside."}


def _req_hash(root):
    try:
        with open(os.path.join(root, "requirements.txt"), "rb") as f:
            return hashlib.sha1(f.read()).hexdigest()
    except OSError:
        return ""


def apply_update(zip_path):
    zip_path = os.path.abspath(os.path.expanduser(zip_path or ""))
    if not zipfile.is_zipfile(zip_path):
        raise ValueError("that file isn't a zip package")
    with zipfile.ZipFile(zip_path) as z:
        names = z.namelist()
        prefix = next((n[: -len("AgentDashboard.pyw")] for n in names if n.endswith("AgentDashboard.pyw")), None)
        if prefix is None or prefix + "app/server.py" not in names or prefix + "app/winos.py" not in names:
            raise ValueError("this zip isn't a gRill package for Windows")
        for n in names:  # no path tricks
            parts = n.replace("\\", "/").split("/")
            if ".." in parts or n.startswith("/"):
                raise ValueError("package contains an unsafe path")
        new_v = z.read(prefix + "VERSION").decode().strip() if prefix + "VERSION" in names else "0"
        old_v = version()
        stage = tempfile.mkdtemp(prefix="agentdash-update-")
        try:
            for info in z.infolist():
                z.extract(info, stage)
            src = os.path.join(stage, *prefix.rstrip("/").split("/")) if prefix else stage
            old_req = _req_hash(APP_ROOT)
            copied = 0
            for full, rel in _files(src):
                if rel == "HOW TO INSTALL.txt":
                    continue
                target = os.path.join(APP_ROOT, rel)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                shutil.copy2(full, target)
                copied += 1
        finally:
            shutil.rmtree(stage, ignore_errors=True)
    msg = f"Updated {old_v} → {new_v} ({copied} files)."
    if _vtuple(new_v) < _vtuple(old_v):
        msg = f"Installed {new_v}, which is OLDER than {old_v} ({copied} files)."
    if _req_hash(APP_ROOT) != old_req:  # new Python packages needed
        py = os.path.join(os.path.dirname(sys.executable), "python.exe")
        r = subprocess.run([py if os.path.isfile(py) else sys.executable, "-m", "pip", "install", "--user",
                            "--disable-pip-version-check", "--quiet", "-r", os.path.join(APP_ROOT, "requirements.txt")],
                           capture_output=True, timeout=900, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        msg += " New packages installed." if r.returncode == 0 else " Installing new packages failed; run Install.ps1."
    return {"ok": True, "oldVersion": old_v, "newVersion": new_v, "message": msg + " Restart the app to use it."}


def info():
    return {"version": version(), "folder": APP_ROOT, "dataFolder": agentscan.DATA_DIR}
