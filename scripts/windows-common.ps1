function Get-XyInstallDir {
    param([string]$InstallDir)
    if ($InstallDir) {
        return [System.IO.Path]::GetFullPath($InstallDir)
    }
    return Join-Path $env:LOCALAPPDATA "Programs\XiaoyingJournal"
}

function Get-XyDataRoot {
    if ($env:XIAOYING_JOURNAL_DATA) {
        return [System.IO.Path]::GetFullPath(
            [Environment]::ExpandEnvironmentVariables($env:XIAOYING_JOURNAL_DATA)
        )
    }
    if ($env:LOCALAPPDATA) {
        return Join-Path $env:LOCALAPPDATA "XiaoyingJournal"
    }
    return Join-Path $HOME ".xiaoying-journal"
}

function Get-XyPort {
    if ($env:XIAOYING_JOURNAL_PORT) {
        return [int]$env:XIAOYING_JOURNAL_PORT
    }
    return 8788
}

function Get-XyToken {
    if ($env:XIAOYING_JOURNAL_TOKEN) {
        return $env:XIAOYING_JOURNAL_TOKEN.Trim()
    }
    $tokenFile = Join-Path (Get-XyDataRoot) "token.txt"
    if (-not (Test-Path -LiteralPath $tokenFile -PathType Leaf)) {
        throw "Desktop token not found at $tokenFile. Start the service once first."
    }
    $token = (Get-Content -LiteralPath $tokenFile -Raw).Trim()
    if (-not $token) {
        throw "Desktop token file is empty: $tokenFile"
    }
    return $token
}

function Invoke-XyAdminApi {
    param(
        [Parameter(Mandatory = $true)][string]$Method,
        [Parameter(Mandatory = $true)][string]$Path,
        [string]$BaseUrl = "http://127.0.0.1:8788",
        $Body = $null
    )
    $headers = @{ Authorization = "Bearer $(Get-XyToken)" }
    $parameters = @{
        Method = $Method
        Uri = $BaseUrl.TrimEnd("/") + $Path
        Headers = $headers
        ErrorAction = "Stop"
    }
    if ($null -ne $Body) {
        $parameters.Body = $Body | ConvertTo-Json -Depth 6
        $parameters.ContentType = "application/json; charset=utf-8"
    }
    try {
        return Invoke-RestMethod @parameters
    }
    catch {
        $message = $_.Exception.Message
        if ($_.ErrorDetails -and $_.ErrorDetails.Message) {
            $message = $_.ErrorDetails.Message
        }
        throw "Desktop API request failed: $message"
    }
}
