[CmdletBinding()]
param(
    [string]$InstallDir = "",
    [string]$Bind = "",
    [int]$Port = 0,
    [string]$PublicUrl = "",
    [switch]$AllowNetwork
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "windows-common.ps1")

$InstallDir = Get-XyInstallDir $InstallDir
$python = Join-Path $InstallDir ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "Xiaoying Journal is not installed at $InstallDir. Run scripts\install-windows.ps1 first."
}

if (-not $Bind) {
    $Bind = if ($env:XIAOYING_JOURNAL_BIND) { $env:XIAOYING_JOURNAL_BIND } else { "127.0.0.1" }
}
if ($Port -le 0) {
    $Port = Get-XyPort
}
$loopback = @("127.0.0.1", "::1", "localhost")
if (($loopback -notcontains $Bind) -and (-not $AllowNetwork)) {
    throw "Refusing a network bind without -AllowNetwork. Use Tailscale or HTTPS for remote access."
}

$env:XIAOYING_JOURNAL_BIND = $Bind
$env:XIAOYING_JOURNAL_PORT = [string]$Port
if ($PublicUrl) {
    $env:XIAOYING_JOURNAL_PUBLIC_URL = $PublicUrl
}
Set-Location -LiteralPath $InstallDir
Write-Host "Xiaoying Journal: http://${Bind}:${Port}/v1/journal/view"
& $python -m app.main
exit $LASTEXITCODE
