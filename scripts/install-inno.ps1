<#
.SYNOPSIS
    安装 Inno Setup 6 编译器（用户级安装，无需管理员），供 scripts/build-installer.ps1 使用。

.DESCRIPTION
    下载官方安装包（GitHub jrsoftware/issrc releases），静默安装到
    %LOCALAPPDATA%\Programs\Inno Setup 6。已安装时直接返回（-Force 可重装）。
    仅供开发/发布机器使用；普通用户无需安装。

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts/install-inno.ps1
#>
[CmdletBinding()]
param(
    [string]$Version = "6.7.3",
    [switch]$Force
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
try { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12 } catch { }

$target = Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6"
$iscc = Join-Path $target "ISCC.exe"
if ((Test-Path $iscc) -and -not $Force) {
    Write-Host "[skip] Inno Setup 已安装：$iscc" -ForegroundColor Yellow
    exit 0
}

$url = "https://github.com/jrsoftware/issrc/releases/download/is-$($Version -replace '\.', '_')/innosetup-$Version.exe"
$tmp = Join-Path $env:TEMP "innosetup-$Version.exe"
Write-Host "[download] $url" -ForegroundColor Cyan
Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $tmp -TimeoutSec 300
if (-not (Test-Path $tmp) -or (Get-Item $tmp).Length -lt 1000000) {
    Write-Host "[FAIL] 下载失败：$tmp" -ForegroundColor Red
    exit 1
}

Write-Host "[install] 静默安装到 $target（用户级）…" -ForegroundColor Cyan
$p = Start-Process -FilePath $tmp -ArgumentList "/VERYSILENT /CURRENTUSER /NORESTART /SUPPRESSMSGBOXES /DIR=`"$target`"" -Wait -PassThru
if ($p.ExitCode -ne 0) {
    Write-Host "[FAIL] 安装失败（退出码 $($p.ExitCode)）" -ForegroundColor Red
    exit $p.ExitCode
}
if (-not (Test-Path $iscc)) {
    Write-Host "[FAIL] 安装后未找到 ISCC.exe：$iscc" -ForegroundColor Red
    exit 1
}
Write-Host "[ ok  ] Inno Setup 已安装：$iscc" -ForegroundColor Green
