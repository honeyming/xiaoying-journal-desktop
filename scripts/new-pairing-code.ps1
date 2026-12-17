[CmdletBinding()]
param(
    [string]$BaseUrl = "http://127.0.0.1:8788",
    [string]$ServerUrl = "",
    [ValidateRange(30, 600)][int]$TtlSeconds = 120,
    [switch]$Pause
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "windows-common.ps1")

try {
    $body = @{ ttl_seconds = $TtlSeconds }
    if ($ServerUrl) {
        $body.server_url = $ServerUrl
    }
    $result = Invoke-XyAdminApi -Method "POST" -Path "/v1/journal/admin/pairing-code" `
        -BaseUrl $BaseUrl -Body $body
    Write-Host ""
    Write-Host "Pairing code : $($result.code)"
    Write-Host "Expires      : $($result.expires_at)"
    Write-Host "Server URL   : $($result.server_url)"
    Write-Host "Pairing URI  : $($result.pairing_uri)"
    try {
        Set-Clipboard -Value $result.pairing_uri
        Write-Host ""
        Write-Host "The pairing URI was copied to the clipboard."
    }
    catch {
        Write-Host "Could not copy the pairing URI to the clipboard."
    }
}
catch {
    Write-Host $_.Exception.Message -ForegroundColor Red
    if ($Pause) {
        Read-Host "Press Enter to close" | Out-Null
    }
    exit 1
}

if ($Pause) {
    Read-Host "Press Enter to close" | Out-Null
}
