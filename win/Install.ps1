# gRill (Windows) - set up on this PC.
#   Right-click > Run with PowerShell, or:  powershell -ExecutionPolicy Bypass -File .\Install.ps1
# Installs the Python packages it needs (for this user only) and creates Start Menu + Desktop shortcuts.
# Everything else (Claude path, accounts incl. WSL, sign-in, Local RAG) is set up in the app's Settings page.
#   -NoDesktopShortcut   only the Start Menu shortcut
#   -ReplaceOld          also remove the old "The gRill" / "Agent Dashboard" shortcuts (when this replaces the 1.3.0 app)
param([switch]$NoDesktopShortcut, [switch]$ReplaceOld)
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path

$py = Get-Command python.exe -ErrorAction SilentlyContinue
if (-not $py -or $py.Source -like '*WindowsApps*') {
    Write-Host 'Python 3.10+ is required. Install it from https://www.python.org/downloads/windows/' -ForegroundColor Yellow
    Write-Host '(tick "Add python.exe to PATH" in the installer), then run this script again.'
    exit 1
}
$ver = & python -c "import sys; print('%d.%d' % sys.version_info[:2])"
if ([version]$ver -lt [version]'3.10') { Write-Host "Python $ver found; 3.10 or newer is required." -ForegroundColor Yellow; exit 1 }
Write-Host "Python ${ver}: $($py.Source)"

Write-Host 'Installing Python packages (pywebview, pywinpty, psutil)...'
& python -m pip install --user --disable-pip-version-check --quiet -r (Join-Path $here 'requirements.txt')
if ($LASTEXITCODE -ne 0) { Write-Host 'pip install failed.' -ForegroundColor Red; exit 1 }

if (-not (Get-Command claude -ErrorAction SilentlyContinue) -and -not (Get-Command wsl.exe -ErrorAction SilentlyContinue)) {
    Write-Host 'Note: Claude Code (claude) was not found. Install it (on Windows or inside WSL), or set its location in Settings.' -ForegroundColor Yellow
}

$scArgs = @{}
if ($NoDesktopShortcut) { $scArgs['NoDesktop'] = $true }
if ($ReplaceOld) { $scArgs['ReplaceOld'] = $true }
& (Join-Path $here 'Create-Shortcuts.ps1') @scArgs
Write-Host ''
Write-Host 'Done. Start "gRill" from the Start Menu, then use Settings (banner on the Dashboard) to finish setup.' -ForegroundColor Green
