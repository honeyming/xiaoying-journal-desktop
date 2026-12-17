[CmdletBinding()]
param(
    [string]$BaseUrl = "http://127.0.0.1:8788",
    [switch]$Pause
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "windows-common.ps1")

try {
    $result = Invoke-XyAdminApi -Method "GET" -Path "/v1/journal/admin/devices" -BaseUrl $BaseUrl
    $devices = if ($null -eq $result.devices) { @() } else { @($result.devices) }
    if ($devices.Count -eq 0) {
        Write-Host "No paired devices."
    }
    else {
        $devices | Select-Object id, name, created_at, last_seen_at, active | Format-Table -AutoSize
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
