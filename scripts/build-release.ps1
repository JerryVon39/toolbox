# Build release artifacts (portable zip + Windows installer).
# ASCII-only on purpose: Windows PowerShell 5.1 parses ASCII files correctly even
# without a UTF-8 BOM, so this wrapper survives edits made by tools that strip the BOM.
# It first normalizes all .ps1/.iss/.cmd files to UTF-8 BOM, then builds.
param(
    [switch]$SkipInstaller,
    [switch]$SkipPortable
)

$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $PSScriptRoot
Push-Location $root
try {
    $normalizeExit = 0
    Write-Host '=== normalize encodings ==='
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'normalize-encodings.ps1')
    $normalizeExit = $LASTEXITCODE

    $portableExit = 0
    $installerExit = 0
    if (-not $SkipPortable) {
        Write-Host '=== build portable ==='
        & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'build-portable.ps1')
        $portableExit = $LASTEXITCODE
    }
    if (-not $SkipInstaller -and $portableExit -eq 0) {
        Write-Host '=== build installer ==='
        & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'build-installer.ps1')
        $installerExit = $LASTEXITCODE
    }
    Write-Host ("normalize-exit=$normalizeExit portable-exit=$portableExit installer-exit=$installerExit")
    if ($normalizeExit -ne 0) { exit $normalizeExit }
    if ($portableExit -ne 0) { exit $portableExit }
    if ($installerExit -ne 0) { exit $installerExit }
    exit 0
} finally {
    Pop-Location
}
