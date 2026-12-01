[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$StageDir,
    [Parameter(Mandatory)][string]$Version,
    [string]$OfflineWebViewInstaller = ""
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$root = Split-Path -Parent $PSScriptRoot
$cache = Join-Path $root "dist\.cache"
$sdkVersion = "1.0.4370.26"
$sdk = Join-Path $cache "webview2-sdk-$sdkVersion.nupkg"
$bootstrapper = Join-Path $cache "MicrosoftEdgeWebview2Setup.exe"
$prerequisites = Join-Path $StageDir "prerequisites"
New-Item -ItemType Directory -Force -Path $cache, $prerequisites | Out-Null

function Get-BuildAsset([string]$Uri, [string]$Path) {
    if (Test-Path -LiteralPath $Path -PathType Leaf) { return }
    & curl.exe --fail --location --silent --show-error --retry 2 --max-time 120 $Uri -o "$Path.download"
    if ($LASTEXITCODE -ne 0) { throw "无法下载 $Uri" }
    Move-Item -LiteralPath "$Path.download" -Destination $Path -Force
}

Get-BuildAsset "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/$sdkVersion/microsoft.web.webview2.$sdkVersion.nupkg" $sdk
Get-BuildAsset "https://go.microsoft.com/fwlink/p/?LinkId=2124703" $bootstrapper
function Copy-MicrosoftInstaller([string]$Path, [string]$FileName) {
    $signature = Get-AuthenticodeSignature -LiteralPath $Path
    if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch 'CN=Microsoft Corporation(?:,|$)') {
        throw "WebView2 安装程序的 Microsoft 签名验证失败：$Path"
    }
    Copy-Item -LiteralPath $Path -Destination (Join-Path $prerequisites $FileName)
}
Copy-MicrosoftInstaller $bootstrapper "MicrosoftEdgeWebview2Setup.exe"
if ($OfflineWebViewInstaller) {
    Copy-MicrosoftInstaller $OfflineWebViewInstaller "MicrosoftEdgeWebView2RuntimeInstallerX64.exe"
}

Add-Type -AssemblyName System.IO.Compression.FileSystem
$archive = [IO.Compression.ZipFile]::OpenRead($sdk)
try {
    $entries = @{
        "lib/net462/Microsoft.Web.WebView2.Core.dll" = "Microsoft.Web.WebView2.Core.dll"
        "lib/net462/Microsoft.Web.WebView2.WinForms.dll" = "Microsoft.Web.WebView2.WinForms.dll"
        "runtimes/win-x64/native/WebView2Loader.dll" = "WebView2Loader.dll"
        "LICENSE.txt" = "prerequisites\WebView2-LICENSE.txt"
        "NOTICE.txt" = "prerequisites\WebView2-NOTICE.txt"
    }
    foreach ($entry in $entries.GetEnumerator()) {
        [IO.Compression.ZipFileExtensions]::ExtractToFile($archive.GetEntry($entry.Key), (Join-Path $StageDir $entry.Value), $true)
    }
} finally {
    $archive.Dispose()
}

$compiler = Join-Path $env:SystemRoot "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (-not (Test-Path -LiteralPath $compiler)) { throw "找不到 Windows .NET Framework C# 编译器：$compiler" }
$sources = @(Get-ChildItem -LiteralPath (Join-Path $root "desktop") -Filter "*.cs" -File | ForEach-Object FullName)
$exe = Join-Path $StageDir "Toolbox.exe"
$icon = Join-Path $StageDir "Toolbox.ico"
$manifest = Join-Path $root "desktop\Toolbox.manifest"
$versionInfo = Join-Path $StageDir ".desktop-version.cs"
Set-Content -LiteralPath $versionInfo -Encoding ASCII -Value @"
[assembly: System.Reflection.AssemblyVersion("$Version.0")]
[assembly: System.Reflection.AssemblyFileVersion("$Version.0")]
[assembly: System.Reflection.AssemblyProduct("Toolbox")]
"@
try {
    $compilerArgs = @(
        "/nologo", "/target:winexe", "/platform:x64", "/optimize+", "/codepage:65001",
        "/out:$exe", "/win32manifest:$manifest", "/reference:System.Windows.Forms.dll",
        "/reference:System.Drawing.dll", "/reference:System.Web.Extensions.dll",
        "/reference:$(Join-Path $StageDir 'Microsoft.Web.WebView2.Core.dll')",
        "/reference:$(Join-Path $StageDir 'Microsoft.Web.WebView2.WinForms.dll')"
    )
    if (Test-Path -LiteralPath $icon) { $compilerArgs += "/win32icon:$icon" }
    & $compiler @compilerArgs @sources $versionInfo
    if ($LASTEXITCODE -ne 0) { throw "Toolbox.exe 编译失败（$LASTEXITCODE）。" }
} finally {
    Remove-Item -LiteralPath $versionInfo -ErrorAction SilentlyContinue
}
