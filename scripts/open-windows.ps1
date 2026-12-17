[CmdletBinding()]
param([string]$InstallDir = "")

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "windows-common.ps1")

$InstallDir = Get-XyInstallDir $InstallDir
$pythonw = Join-Path $InstallDir ".venv\Scripts\pythonw.exe"
$port = Get-XyPort
$healthUrl = "http://127.0.0.1:${port}/health"
$viewUrl = "http://127.0.0.1:${port}/v1/journal/view"

function Test-XyHealth {
    try {
        $response = Invoke-WebRequest -Uri $healthUrl -UseBasicParsing -TimeoutSec 2
        return $response.StatusCode -eq 200
    }
    catch {
        return $false
    }
}

if (-not (Test-XyHealth)) {
    if (-not (Test-Path -LiteralPath $pythonw -PathType Leaf)) {
        throw "Xiaoying Journal is not installed at $InstallDir."
    }
    $env:XIAOYING_JOURNAL_BIND = "127.0.0.1"
    $env:XIAOYING_JOURNAL_PORT = [string]$port
    Start-Process -FilePath $pythonw -ArgumentList "-m app.main" `
        -WorkingDirectory $InstallDir -WindowStyle Hidden
    $ready = $false
    for ($attempt = 0; $attempt -lt 30; $attempt++) {
        Start-Sleep -Milliseconds 500
        if (Test-XyHealth) {
            $ready = $true
            break
        }
    }
    if (-not $ready) {
        throw "The service did not become ready. Run scripts\run-windows.ps1 to see startup errors."
    }
}

Start-Process $viewUrl
