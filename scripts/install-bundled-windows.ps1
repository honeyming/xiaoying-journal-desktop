[CmdletBinding()]
param(
    [string]$InstallDir = "",
    [switch]$StartWithWindows,
    [switch]$NoShortcuts
)

$ErrorActionPreference = "Stop"
if (-not $env:LOCALAPPDATA) {
    throw "LOCALAPPDATA is unavailable. Run this installer from a normal Windows user session."
}
$sourceExe = Join-Path $PSScriptRoot "XiaoyingJournal.exe"
if (-not (Test-Path -LiteralPath $sourceExe -PathType Leaf)) {
    throw "XiaoyingJournal.exe was not found beside this installer."
}
if (-not $InstallDir) {
    $InstallDir = Join-Path $env:LOCALAPPDATA "Programs\XiaoyingJournal"
}
$InstallDir = [System.IO.Path]::GetFullPath($InstallDir)
New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
$targetExe = Join-Path $InstallDir "XiaoyingJournal.exe"
Copy-Item -LiteralPath $sourceExe -Destination $targetExe -Force
Copy-Item -LiteralPath (
    Join-Path $PSScriptRoot "uninstall-bundled-windows.ps1"
) -Destination $InstallDir -Force

if (-not $NoShortcuts) {
    $programs = [Environment]::GetFolderPath("Programs")
    $menuDir = Join-Path $programs "Xiaoying Journal"
    New-Item -ItemType Directory -Path $menuDir -Force | Out-Null
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut(
        (Join-Path $menuDir "Xiaoying Journal.lnk")
    )
    $shortcut.TargetPath = $targetExe
    $shortcut.WorkingDirectory = $InstallDir
    $shortcut.Description = "Xiaoying Journal desktop tray and local service"
    $shortcut.Save()
}

$runKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
if ($StartWithWindows) {
    New-Item -Path $runKey -Force | Out-Null
    Set-ItemProperty -Path $runKey -Name "XiaoyingJournal" `
        -Value "`"$targetExe`""
    Write-Host "Start with Windows enabled."
}

Write-Host "Installed Xiaoying Journal to $InstallDir"
Write-Host "Launch it from the Start Menu. Journal data is kept in $env:LOCALAPPDATA\XiaoyingJournal."
