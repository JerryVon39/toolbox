# Build release artifacts (portable zip + Windows installer).
# ASCII-only on purpose: Windows PowerShell 5.1 parses ASCII files correctly even
# without a UTF-8 BOM, so this wrapper survives edits made by tools that strip the BOM.
[CmdletBinding()]
param(
    [switch]$SkipInstaller,
    [switch]$SkipPortable,
    [string]$OfflineWebViewInstaller = '',
    [string]$OutDir = 'dist',
    [string]$ISCC = ''
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Push-Location $root
try {
    $normalizeExit = 0
    Write-Host '=== normalize encodings ==='
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'normalize-encodings.ps1')
    $normalizeExit = $LASTEXITCODE
    if ($normalizeExit -ne 0) { exit $normalizeExit }

    $config = Get-Content -Raw -LiteralPath (Join-Path $root 'toolbox/config.py')
    if ($config -notmatch 'VERSION\s*=\s*"([0-9]+\.[0-9]+\.[0-9]+)"') { throw 'Cannot read Toolbox version.' }
    $version = $Matches[1]
    $target = if ([IO.Path]::IsPathRooted($OutDir)) { $OutDir } else { Join-Path $root $OutDir }
    $target = [IO.Path]::GetFullPath($target)
    if (-not $SkipPortable) {
        Write-Host '=== build portable ==='
        $portableArgs = @('-OutDir', $target, '-Version', $version)
        if ($OfflineWebViewInstaller) { $portableArgs += @('-OfflineWebViewInstaller', $OfflineWebViewInstaller) }
        & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'build-portable.ps1') @portableArgs
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        $zip = Join-Path $target "Toolbox-$version-portable-x64.zip"
        if (-not (Test-Path -LiteralPath $zip -PathType Leaf)) { throw "Portable archive missing: $zip" }
    }
    if (-not $SkipInstaller) {
        if ($OfflineWebViewInstaller) {
            $runtime = Join-Path $target "Toolbox-Portable-$version-x64/prerequisites/MicrosoftEdgeWebView2RuntimeInstallerX64.exe"
            if (-not (Test-Path -LiteralPath $runtime -PathType Leaf)) { throw 'The staged package is missing the requested offline runtime.' }
            if ((Get-FileHash -LiteralPath $runtime).Hash -ne (Get-FileHash -LiteralPath $OfflineWebViewInstaller).Hash) {
                throw 'The staged offline runtime differs from the requested file.'
            }
        }
        Write-Host '=== build installer ==='
        $installerArgs = @('-OutDir', $target, '-Version', $version)
        if ($ISCC) { $installerArgs += @('-ISCC', $ISCC) }
        & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'build-installer.ps1') @installerArgs
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        $installer = Join-Path $target "Toolbox-Setup-$version-x64.exe"
        if (-not (Test-Path -LiteralPath $installer -PathType Leaf)) { throw "Installer missing: $installer" }
    }
    exit 0
} finally {
    Pop-Location
}
