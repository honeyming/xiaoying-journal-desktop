param(
    [Parameter(Mandatory = $true)]
    [string]$RepositoryRoot,
    [string]$ForbiddenValuesFile = "",
    [switch]$Json
)

$ErrorActionPreference = "Stop"
$repo = (Resolve-Path -LiteralPath $RepositoryRoot).Path
$findings = New-Object System.Collections.ArrayList

function Add-Finding {
    param(
        [string]$Category,
        [string]$Path,
        [int]$Line,
        [string]$Detail
    )
    $findings.Add([PSCustomObject]@{
        Category = $Category
        Path = $Path
        Line = $Line
        Detail = $Detail
    }) | Out-Null
}

function Read-PrivateValues {
    param([string]$Path)
    $values = @()
    if ([string]::IsNullOrWhiteSpace($Path)) {
        return $values
    }
    if (-not (Test-Path -LiteralPath $Path)) {
        throw "Forbidden values file not found: $Path"
    }
    $index = 0
    foreach ($raw in Get-Content -LiteralPath $Path -Encoding UTF8) {
        $line = $raw.Trim()
        if (-not $line -or $line.StartsWith("#")) {
            continue
        }
        $index += 1
        if ($line.Contains("|")) {
            $parts = $line.Split("|", 2)
            $label = $parts[0].Trim()
            $value = $parts[1]
        } else {
            $label = "private-value-$index"
            $value = $line
        }
        if (-not [string]::IsNullOrWhiteSpace($value)) {
            $values += [PSCustomObject]@{
                Label = $label
                Value = $value
            }
        }
    }
    return $values
}

function Test-TextBytes {
    param([byte[]]$Bytes)
    $limit = [Math]::Min($Bytes.Length, 4096)
    for ($i = 0; $i -lt $limit; $i += 1) {
        if ($Bytes[$i] -eq 0) {
            return $false
        }
    }
    return $true
}

function Find-FirstLine {
    param([string]$Text, [int]$Index)
    if ($Index -le 0) {
        return 1
    }
    return ($Text.Substring(0, $Index).Split("`n").Count)
}

if (-not (Test-Path -LiteralPath (Join-Path $repo ".git"))) {
    throw "Repository root is not a Git checkout: $repo"
}

$privateValues = @(Read-PrivateValues -Path $ForbiddenValuesFile)
$tracked = @(& git -C $repo ls-files)
if ($LASTEXITCODE -ne 0) {
    throw "Could not list tracked files."
}

$forbiddenNames = @(
    @{ Name = "environment-file"; Pattern = '(^|/)\.env$|(^|/)\.env\.(?!example$)' },
    @{ Name = "signing-material"; Pattern = '\.(pfx|p12|pem|jks|keystore)$|(^|/)(keystore|signing)\.properties$' },
    @{ Name = "local-secret"; Pattern = '(^|/)(token\.txt|devices\.json|credentials\.json)$' },
    @{ Name = "user-data-or-backup"; Pattern = '\.(db|sqlite|sqlite3|bak|part|log)$|(^|/)(data|logs|backups|media)/' },
    @{ Name = "generated-output"; Pattern = '(^|/)(\.build|dist|build|__pycache__|\.pytest_cache)/' }
)

$secretPatterns = @(
    @{ Name = "private-key-block"; Regex = '-----BEGIN ([A-Z0-9 ]+ )?PRIVATE KEY-----' },
    @{ Name = "github-token"; Regex = '\b(gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{20,})\b' },
    @{ Name = "openai-style-key"; Regex = '\bsk-[A-Za-z0-9_-]{20,}\b' },
    @{ Name = "aws-access-key"; Regex = '\bAKIA[0-9A-Z]{16}\b' },
    @{ Name = "telegram-bot-token"; Regex = '\b[0-9]{8,10}:[A-Za-z0-9_-]{35}\b' },
    @{ Name = "local-user-path"; Regex = '[A-Za-z]:\\Users\\[^\\\s"'']+\\|(^|[\s("''])/(home|Users)/[A-Za-z0-9._-]+/' }
)

foreach ($relative in $tracked) {
    $normalized = $relative.Replace("\", "/")
    foreach ($rule in $forbiddenNames) {
        if ($normalized -match $rule.Pattern) {
            Add-Finding "forbidden-file" $normalized 0 $rule.Name
        }
    }
    $absolute = Join-Path $repo $relative
    if (-not (Test-Path -LiteralPath $absolute -PathType Leaf)) {
        continue
    }
    $item = [IO.FileInfo]::new($absolute)
    if (-not $item.Exists) {
        continue
    }
    if ($item.Length -gt 6MB) {
        continue
    }
    $bytes = [IO.File]::ReadAllBytes($absolute)
    if (-not (Test-TextBytes $bytes)) {
        continue
    }
    $text = [Text.Encoding]::UTF8.GetString($bytes)
    foreach ($rule in $secretPatterns) {
        $match = [regex]::Match(
            $text,
            $rule.Regex,
            [Text.RegularExpressions.RegexOptions]::IgnoreCase
        )
        if ($match.Success) {
            Add-Finding "secret-or-path" $normalized (
                Find-FirstLine -Text $text -Index $match.Index
            ) $rule.Name
        }
    }
    foreach ($private in $privateValues) {
        $index = $text.IndexOf(
            $private.Value,
            [StringComparison]::OrdinalIgnoreCase
        )
        if ($index -ge 0) {
            Add-Finding "private-value" $normalized (
                Find-FirstLine -Text $text -Index $index
            ) $private.Label
        }
    }
}

$summary = [PSCustomObject]@{
    Repository = $repo
    TrackedFiles = $tracked.Count
    Findings = $findings.Count
    FindingsByCategory = @($findings | Group-Object Category | ForEach-Object {
        [PSCustomObject]@{ Category = $_.Name; Count = $_.Count }
    })
}
$report = [PSCustomObject]@{
    Summary = $summary
    Items = @($findings)
}

if ($Json) {
    $report | ConvertTo-Json -Depth 6
} else {
    $summary | Format-List
    if ($findings.Count -gt 0) {
        $findings | Select-Object -First 200 | Format-Table -AutoSize
    }
}

if ($findings.Count -gt 0) {
    exit 1
}
exit 0
