[CmdletBinding()]
param(
    [string]$InstallDir = "",
    [switch]$StartWithWindows,
    [switch]$NoShortcuts
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "windows-common.ps1")

if (-not $env:LOCALAPPDATA) {
    throw "LOCALAPPDATA is unavailable. Run this installer from a normal Windows user session."
}

$sourceRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))
$InstallDir = Get-XyInstallDir $InstallDir
if ($sourceRoot.TrimEnd("\") -ieq $InstallDir.TrimEnd("\")) {
    throw "InstallDir must differ from the source checkout."
}

function Find-Python {
    $commands = @(
        @{ Name = "py"; Prefix = @("-3.12") },
        @{ Name = "python"; Prefix = @() }
    )
    foreach ($candidate in $commands) {
        $command = Get-Command $candidate.Name -ErrorAction SilentlyContinue
        if (-not $command) {
            continue
        }
        & $command.Source @($candidate.Prefix) -c "import sys; sys.exit(0 if (3,12) <= sys.version_info[:2] < (3,15) else 1)" 2>$null
        if ($LASTEXITCODE -eq 0) {
            return $candidate
        }
    }
    throw "Python 3.12-3.14 is required. Install Python 3.12 or 3.13 and run the installer again."
}

function New-XyShortcut {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Target,
        [string]$Arguments = "",
        [string]$WorkingDirectory = "",
        [string]$Description = ""
    )
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($Path)
    $shortcut.TargetPath = $Target
    $shortcut.Arguments = $Arguments
    if ($WorkingDirectory) {
        $shortcut.WorkingDirectory = $WorkingDirectory
    }
    if ($Description) {
        $shortcut.Description = $Description
    }
    $shortcut.Save()
}

$pythonChoice = Find-Python
$pythonCommand = Get-Command $pythonChoice.Name
New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
$venvDir = Join-Path $InstallDir ".venv"
if (-not (Test-Path -LiteralPath (Join-Path $venvDir "Scripts\python.exe") -PathType Leaf)) {
    Write-Host "Creating virtual environment..."
    & $pythonCommand.Source @($pythonChoice.Prefix) -m venv $venvDir
    if ($LASTEXITCODE -ne 0) {
        throw "Could not create the Python virtual environment."
    }
}

$appDestination = Join-Path $InstallDir "app"
New-Item -ItemType Directory -Path $appDestination -Force | Out-Null
Copy-Item -Path (Join-Path $sourceRoot "app\*") -Destination $appDestination -Recurse -Force
New-Item -ItemType Directory -Path (Join-Path $InstallDir "scripts") -Force | Out-Null
Copy-Item -Path (Join-Path $sourceRoot "scripts\*.ps1") -Destination (Join-Path $InstallDir "scripts") -Force
foreach ($file in @("pyproject.toml", "README.md", "SECURITY.md", "LICENSE")) {
    Copy-Item -LiteralPath (Join-Path $sourceRoot $file) -Destination $InstallDir -Force
}

$venvPython = Join-Path $InstallDir ".venv\Scripts\python.exe"
Write-Host "Installing dependencies..."
& $venvPython -m pip install --disable-pip-version-check --quiet $InstallDir
if ($LASTEXITCODE -ne 0) {
    throw "Dependency installation failed. Check the network and Python installation."
}

New-Item -ItemType Directory -Path (Get-XyDataRoot) -Force | Out-Null
Write-Host "Installed to $InstallDir"
Write-Host "Data will be kept in $(Get-XyDataRoot) (uninstall preserves it)."

if (-not $NoShortcuts) {
    $startMenu = Join-Path ([Environment]::GetFolderPath("Programs")) "Xiaoying Journal"
    New-Item -ItemType Directory -Path $startMenu -Force | Out-Null
    $powershell = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
    New-XyShortcut -Path (Join-Path $startMenu "Open Xiaoying Journal.lnk") `
        -Target $powershell `
        -Arguments "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$(Join-Path $InstallDir 'scripts\open-windows.ps1')`" -InstallDir `"$InstallDir`"" `
        -WorkingDirectory $InstallDir -Description "Open Xiaoying Journal"
    New-XyShortcut -Path (Join-Path $startMenu "Pair a Phone.lnk") `
        -Target $powershell `
        -Arguments "-NoProfile -ExecutionPolicy Bypass -File `"$(Join-Path $InstallDir 'scripts\new-pairing-code.ps1')`" -Pause" `
        -WorkingDirectory $InstallDir -Description "Create a one-time phone pairing code"
    New-XyShortcut -Path (Join-Path $startMenu "Paired Devices.lnk") `
        -Target $powershell `
        -Arguments "-NoProfile -ExecutionPolicy Bypass -File `"$(Join-Path $InstallDir 'scripts\list-devices.ps1')`" -Pause" `
        -WorkingDirectory $InstallDir -Description "View paired devices"
    New-XyShortcut -Path (Join-Path $startMenu "Uninstall Xiaoying Journal.lnk") `
        -Target $powershell `
        -Arguments "-NoProfile -ExecutionPolicy Bypass -File `"$(Join-Path $InstallDir 'scripts\uninstall-windows.ps1')`" -InstallDir `"$InstallDir`" -Pause" `
        -WorkingDirectory $InstallDir -Description "Remove the service and keep journal data"
}

if ($StartWithWindows) {
    $startup = [Environment]::GetFolderPath("Startup")
    $powershell = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
    New-XyShortcut -Path (Join-Path $startup "Xiaoying Journal.lnk") `
        -Target $powershell `
        -Arguments "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$(Join-Path $InstallDir 'scripts\run-windows.ps1')`" -InstallDir `"$InstallDir`" -Bind 127.0.0.1" `
        -WorkingDirectory $InstallDir `
        -Description "Start Xiaoying Journal at sign-in (loopback only)"
    Write-Host "Start with Windows enabled (127.0.0.1 only)."
}

Write-Host "Run scripts\run-windows.ps1 for foreground logs, or open the Start Menu shortcut."
