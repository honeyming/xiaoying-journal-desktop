[CmdletBinding()]
param(
    [string]$InstallDir = "",
    [switch]$NoShortcuts
)

$ErrorActionPreference = "Stop"
if (-not $env:LOCALAPPDATA) {
    throw "LOCALAPPDATA is unavailable."
}
if (-not $InstallDir) {
    $InstallDir = Join-Path $env:LOCALAPPDATA "Programs\XiaoyingJournal"
}
$InstallDir = [System.IO.Path]::GetFullPath($InstallDir)
$targetExe = Join-Path $InstallDir "XiaoyingJournal.exe"
if (-not (Test-Path -LiteralPath $targetExe -PathType Leaf)) {
    throw "Xiaoying Journal is not installed at $InstallDir."
}

$running = Get-Process -Name "XiaoyingJournal" -ErrorAction SilentlyContinue |
    Where-Object {
        try { $_.Path -and ([System.IO.Path]::GetFullPath($_.Path) -ieq $targetExe) }
        catch { $false }
    }
if ($running) {
    throw "Exit Xiaoying Journal from its tray menu before uninstalling."
}

$runKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
if (Test-Path $runKey) {
    $value = (Get-ItemProperty -Path $runKey -Name "XiaoyingJournal" `
        -ErrorAction SilentlyContinue).XiaoyingJournal
    if ($value -and ($value -like "*$targetExe*")) {
        Remove-ItemProperty -Path $runKey -Name "XiaoyingJournal" -ErrorAction SilentlyContinue
    }
}

if (-not $NoShortcuts) {
    $menuDir = Join-Path ([Environment]::GetFolderPath("Programs")) "Xiaoying Journal"
    $linkPath = Join-Path $menuDir "Xiaoying Journal.lnk"
    if (Test-Path -LiteralPath $linkPath -PathType Leaf) {
        $shell = New-Object -ComObject WScript.Shell
        $shortcut = $shell.CreateShortcut($linkPath)
        if ($shortcut.TargetPath -ieq $targetExe) {
            Remove-Item -LiteralPath $linkPath -Force
        }
    }
    if (
        (Test-Path -LiteralPath $menuDir) -and
        -not (Get-ChildItem -LiteralPath $menuDir -Force)
    ) {
        Remove-Item -LiteralPath $menuDir -Force
    }
}

Remove-Item -LiteralPath $targetExe -Force
$uninstaller = Join-Path $InstallDir "uninstall-bundled-windows.ps1"
if (Test-Path -LiteralPath $uninstaller -PathType Leaf) {
    Remove-Item -LiteralPath $uninstaller -Force
}
if (
    (Test-Path -LiteralPath $InstallDir) -and
    -not (Get-ChildItem -LiteralPath $InstallDir -Force)
) {
    Remove-Item -LiteralPath $InstallDir -Force
}
Write-Host "Removed Xiaoying Journal. Data in $env:LOCALAPPDATA\XiaoyingJournal was preserved."
