[CmdletBinding()]
param(
    [string]$InstallDir = "",
    [switch]$Pause
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "windows-common.ps1")

$InstallDir = Get-XyInstallDir $InstallDir
$marker = Join-Path $InstallDir "pyproject.toml"
if (-not (Test-Path -LiteralPath $marker -PathType Leaf)) {
    throw "Refusing to remove $InstallDir because the Xiaoying Journal package marker is missing."
}
if ((Get-Content -LiteralPath $marker -Raw) -notmatch 'name\s*=\s*"xiaoying-journal-desktop"') {
    throw "Refusing to remove $InstallDir because it is not a Xiaoying Journal install."
}

$startupShortcut = Join-Path ([Environment]::GetFolderPath("Startup")) "Xiaoying Journal.lnk"
$shell = New-Object -ComObject WScript.Shell
if (Test-Path -LiteralPath $startupShortcut -PathType Leaf) {
    $shortcut = $shell.CreateShortcut($startupShortcut)
    if (
        $shortcut.Arguments -like "*$InstallDir*" -or
        $shortcut.WorkingDirectory -ieq $InstallDir
    ) {
        Remove-Item -LiteralPath $startupShortcut -Force
    }
}
$startMenu = Join-Path ([Environment]::GetFolderPath("Programs")) "Xiaoying Journal"
if (Test-Path -LiteralPath $startMenu) {
    Get-ChildItem -LiteralPath $startMenu -Filter "*.lnk" -File | ForEach-Object {
        $shortcut = $shell.CreateShortcut($_.FullName)
        if (
            $shortcut.Arguments -like "*$InstallDir*" -or
            $shortcut.WorkingDirectory -ieq $InstallDir
        ) {
            Remove-Item -LiteralPath $_.FullName -Force
        }
    }
    if (-not (Get-ChildItem -LiteralPath $startMenu -Force)) {
        Remove-Item -LiteralPath $startMenu -Force
    }
}

foreach ($name in @(".venv", "app", "scripts", "tests", "build", ".github")) {
    $target = Join-Path $InstallDir $name
    if (Test-Path -LiteralPath $target) {
        Remove-Item -LiteralPath $target -Recurse -Force
    }
}
foreach ($name in @("pyproject.toml", "README.md", "SECURITY.md", "LICENSE", ".gitignore")) {
    $target = Join-Path $InstallDir $name
    if (Test-Path -LiteralPath $target) {
        Remove-Item -LiteralPath $target -Force
    }
}
Get-ChildItem -LiteralPath $InstallDir -Filter "*.egg-info" -Directory |
    ForEach-Object {
        Remove-Item -LiteralPath $_.FullName -Recurse -Force
    }
if ((Test-Path -LiteralPath $InstallDir) -and -not (Get-ChildItem -LiteralPath $InstallDir -Force)) {
    Remove-Item -LiteralPath $InstallDir -Force
}

Write-Host "Removed the Xiaoying Journal service."
Write-Host "Journal data was preserved at $(Get-XyDataRoot)."
if ($Pause) {
    Read-Host "Press Enter to close" | Out-Null
}
