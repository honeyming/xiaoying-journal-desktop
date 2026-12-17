[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$DeviceId,
    [string]$BaseUrl = "http://127.0.0.1:8788",
    [switch]$Pause
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "windows-common.ps1")

try {
    Invoke-XyAdminApi -Method "POST" -Path "/v1/journal/admin/devices/$DeviceId/revoke" `
        -BaseUrl $BaseUrl | Out-Null
    Write-Host "Revoked device $DeviceId. This device token can no longer access journal APIs."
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
