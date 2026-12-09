# Creates "gRill" shortcuts (Start Menu + Desktop) that launch the desktop app with no console.
# Run:  powershell -ExecutionPolicy Bypass -File .\Create-Shortcuts.ps1
#   -NoDesktop    skip the desktop one
#   -ReplaceOld   remove the old app's "The gRill" / "Agent Dashboard" shortcuts (Start Menu, Desktop, Startup)
param([switch]$NoDesktop, [switch]$ReplaceOld)

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$pythonw = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not $pythonw) { $pythonw = Join-Path (Split-Path (Get-Command python.exe).Source) 'pythonw.exe' }

$programs = [Environment]::GetFolderPath('Programs')
$desktop = [Environment]::GetFolderPath('Desktop')
$startup = [Environment]::GetFolderPath('Startup')
$targets = @($programs)
if (-not $NoDesktop) { $targets += $desktop }

$shell = New-Object -ComObject WScript.Shell
foreach ($dir in $targets) {
    $lnk = $shell.CreateShortcut((Join-Path $dir 'gRill.lnk'))
    $lnk.TargetPath = $pythonw
    $lnk.Arguments = '"' + (Join-Path $here 'AgentDashboard.pyw') + '"'
    $lnk.WorkingDirectory = $here
    $lnk.IconLocation = (Join-Path $here 'icon.ico')
    $lnk.Description = 'See which AI agents are running, under which account, and what they cost'
    $lnk.Save()
    Write-Host "Created $($lnk.FullName)"
}

if ($ReplaceOld) {
    foreach ($dir in @($programs, $desktop, $startup)) {
        foreach ($name in @('The gRill.lnk', 'Agent Dashboard.lnk')) {
            $old = Join-Path $dir $name
            if (Test-Path -LiteralPath $old) {
                Remove-Item -LiteralPath $old
                Write-Host "Removed old shortcut $old"
                if ($dir -eq $startup) {   # it started with Windows: keep that for the new one
                    $lnk = $shell.CreateShortcut((Join-Path $startup 'gRill.lnk'))
                    $lnk.TargetPath = $pythonw
                    $lnk.Arguments = '"' + (Join-Path $here 'AgentDashboard.pyw') + '"'
                    $lnk.WorkingDirectory = $here
                    $lnk.IconLocation = (Join-Path $here 'icon.ico')
                    $lnk.Save()
                    Write-Host "Created $($lnk.FullName)"
                }
            }
        }
    }
}
