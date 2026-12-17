[CmdletBinding()]
param([string]$Python = "")

$ErrorActionPreference = "Stop"
$repo = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))
Set-Location -LiteralPath $repo

function Find-HostPython {
    param([string]$Requested)
    if ($Requested) {
        $command = Get-Command $Requested -ErrorAction Stop
        & $command.Source -c "import sys; sys.exit(0 if (3,12) <= sys.version_info[:2] < (3,15) else 1)"
        if ($LASTEXITCODE -ne 0) {
            throw "The selected Python must be 3.12-3.14."
        }
        return @{ Source = $command.Source; Prefix = @() }
    }
    foreach ($candidate in @(
        @{ Name = "py"; Prefix = @("-3.12") },
        @{ Name = "python"; Prefix = @() }
    )) {
        $command = Get-Command $candidate.Name -ErrorAction SilentlyContinue
        if (-not $command) {
            continue
        }
        $previous = $ErrorActionPreference
        try {
            $ErrorActionPreference = "Continue"
            & $command.Source @($candidate.Prefix) -c "import sys; sys.exit(0 if (3,12) <= sys.version_info[:2] < (3,15) else 1)" 2>$null
            $pythonExit = $LASTEXITCODE
        } finally {
            $ErrorActionPreference = $previous
        }
        if ($pythonExit -eq 0) {
            return @{ Source = $command.Source; Prefix = @($candidate.Prefix) }
        }
    }
    throw "Python 3.12-3.14 is required."
}

$choice = Find-HostPython $Python
$buildRoot = Join-Path $repo ".build"
$venv = Join-Path $buildRoot "venv"
$buildPython = Join-Path $venv "Scripts\python.exe"
if (-not (Test-Path -LiteralPath $buildPython -PathType Leaf)) {
    New-Item -ItemType Directory -Path $buildRoot -Force | Out-Null
    & $choice.Source @($choice.Prefix) -m venv $venv
    if ($LASTEXITCODE -ne 0) {
        throw "Could not create the Windows build environment."
    }
}

Write-Host "Installing tray and packaging tools..."
& $buildPython -m pip install --disable-pip-version-check --quiet --upgrade pip
& $buildPython -m pip install --disable-pip-version-check --quiet `
    "$repo" "pyinstaller>=6.10,<7"
if ($LASTEXITCODE -ne 0) {
    throw "Could not install tray build dependencies."
}
foreach ($generatedName in @("build", "xiaoying_journal_desktop.egg-info")) {
    $generated = Join-Path $repo $generatedName
    if (Test-Path -LiteralPath $generated) {
        $resolvedGenerated = [System.IO.Path]::GetFullPath($generated)
        if (-not $resolvedGenerated.StartsWith(
            $repo + [System.IO.Path]::DirectorySeparatorChar,
            [System.StringComparison]::OrdinalIgnoreCase
        )) {
            throw "Refusing to clean unexpected build path: $resolvedGenerated"
        }
        Remove-Item -LiteralPath $resolvedGenerated -Recurse -Force
    }
}

$iconDir = Join-Path $buildRoot "icon"
New-Item -ItemType Directory -Path $iconDir -Force | Out-Null
$icon = Join-Path $iconDir "XiaoyingJournal.ico"
& $buildPython -c "from app.tray import tray_icon_image; import sys; tray_icon_image(256).save(sys.argv[1], format='ICO', sizes=[(16,16),(24,24),(32,32),(48,48),(64,64),(128,128),(256,256)])" $icon
if ($LASTEXITCODE -ne 0) {
    throw "Could not generate the Windows icon."
}

$dist = Join-Path $repo "dist"
$work = Join-Path $buildRoot "pyinstaller"
$spec = Join-Path $buildRoot "spec"
New-Item -ItemType Directory -Path $dist -Force | Out-Null
New-Item -ItemType Directory -Path $work -Force | Out-Null
New-Item -ItemType Directory -Path $spec -Force | Out-Null

Write-Host "Building XiaoyingJournal.exe..."
$pyInstallerArgs = @(
    "-m", "PyInstaller",
    "--noconfirm",
    "--clean",
    "--onefile",
    "--windowed",
    "--name", "XiaoyingJournal",
    "--paths", $repo,
    "--icon", $icon,
    "--add-data", "$repo\app\journal_web.html;app",
    "--add-data", "$repo\app\static;app\static",
    "--collect-submodules", "uvicorn",
    "--collect-submodules", "websockets",
    "--workpath", $work,
    "--specpath", $spec,
    "--distpath", $dist,
    "$repo\scripts\windows_entry.py"
)
& $buildPython @pyInstallerArgs
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller build failed."
}

$exe = Join-Path $dist "XiaoyingJournal.exe"
if ($env:XIAOYING_WINDOWS_CERTIFICATE) {
    $certificate = [System.IO.Path]::GetFullPath(
        $env:XIAOYING_WINDOWS_CERTIFICATE
    )
    if (-not (Test-Path -LiteralPath $certificate -PathType Leaf)) {
        throw "Windows signing certificate was not found: $certificate"
    }
    $signtool = $env:XIAOYING_WINDOWS_SIGNTOOL
    if (-not $signtool) {
        $command = Get-Command signtool.exe -ErrorAction SilentlyContinue
        if ($command) {
            $signtool = $command.Source
        } else {
            $kits = Join-Path ${env:ProgramFiles(x86)} "Windows Kits\10\bin"
            $signtool = Get-ChildItem -Path $kits -Filter signtool.exe -Recurse `
                -ErrorAction SilentlyContinue |
                Where-Object { $_.FullName -match '\\x64\\' } |
                Sort-Object FullName -Descending |
                Select-Object -First 1 -ExpandProperty FullName
        }
    }
    if (-not $signtool -or -not (Test-Path -LiteralPath $signtool -PathType Leaf)) {
        throw "signtool.exe is required when XIAOYING_WINDOWS_CERTIFICATE is set."
    }
    if (-not $env:XIAOYING_WINDOWS_CERTIFICATE_PASSWORD) {
        throw "XIAOYING_WINDOWS_CERTIFICATE_PASSWORD is required for the signing certificate."
    }
    $timestamp = if ($env:XIAOYING_WINDOWS_TIMESTAMP_URL) {
        $env:XIAOYING_WINDOWS_TIMESTAMP_URL
    } else {
        "http://timestamp.digicert.com"
    }
    Write-Host "Signing XiaoyingJournal.exe..."
    & $signtool sign /fd SHA256 /td SHA256 /tr $timestamp `
        /f $certificate /p $env:XIAOYING_WINDOWS_CERTIFICATE_PASSWORD `
        /d "Xiaoying Journal" $exe
    if ($LASTEXITCODE -ne 0) {
        throw "signtool could not sign XiaoyingJournal.exe."
    }
    & $signtool verify /pa /v $exe
    if ($LASTEXITCODE -ne 0) {
        throw "signtool verification failed."
    }
} else {
    Write-Host "XIAOYING_WINDOWS_CERTIFICATE is not set; building an unsigned exe."
}

$package = Join-Path $dist "XiaoyingJournal-windows-x64"
if (Test-Path -LiteralPath $package) {
    $resolvedPackage = [System.IO.Path]::GetFullPath($package)
    $resolvedDist = [System.IO.Path]::GetFullPath($dist)
    if (-not $resolvedPackage.StartsWith(
        $resolvedDist + [System.IO.Path]::DirectorySeparatorChar,
        [System.StringComparison]::OrdinalIgnoreCase
    )) {
        throw "Refusing to replace an unexpected package path: $resolvedPackage"
    }
    Remove-Item -LiteralPath $resolvedPackage -Recurse -Force
}
New-Item -ItemType Directory -Path $package -Force | Out-Null
Copy-Item -LiteralPath $exe -Destination $package -Force
foreach ($name in @(
    "README.md",
    "CHANGELOG.md",
    "SECURITY.md",
    "LICENSE"
)) {
    Copy-Item -LiteralPath (Join-Path $repo $name) -Destination $package -Force
}
Copy-Item -LiteralPath (Join-Path $repo "docs") `
    -Destination (Join-Path $package "docs") -Recurse -Force
foreach ($name in @(
    "install-bundled-windows.ps1",
    "uninstall-bundled-windows.ps1"
)) {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot $name) -Destination $package -Force
}

$hash = (Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash.ToLowerInvariant()
"$hash  XiaoyingJournal.exe" | Set-Content -LiteralPath (
    Join-Path $package "SHA256SUMS.txt"
) -Encoding ASCII
Write-Host "Built $package"
Write-Host "SHA-256: $hash"
