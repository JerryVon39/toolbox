<#
.SYNOPSIS
    用 Inno Setup 6 把已构建的便携版目录编译成 Windows 安装包（dist\Toolbox-Setup-<版本>-x64.exe）。

.DESCRIPTION
    前置：先运行 scripts/build-portable.ps1 生成 dist\Toolbox-Portable-<版本>-x64。
    ISCC.exe 查找顺序：-ISCC 参数 → PATH → Program Files (x86)\Inno Setup 6 → Program Files\Inno Setup 6。
    未安装 Inno Setup 时只提示下载地址并退出（不算构建失败）。

.EXAMPLE
    pwsh -File scripts/build-installer.ps1
#>
[CmdletBinding()]
param(
    [string]$Version = "",
    [string]$ISCC = "",
    [string]$OutDir = "dist"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

function Write-Step([string]$Message) { Write-Host "[installer] $Message" -ForegroundColor Cyan }
function Write-OK([string]$Message) { Write-Host "[ ok  ] $Message" -ForegroundColor Green }
function Fail([string]$Message) { Write-Host "[FAIL] $Message" -ForegroundColor Red; exit 1 }

if (-not $Version) {
    $configText = Get-Content (Join-Path $Root "toolbox\config.py") -Raw
    if ($configText -match 'VERSION\s*=\s*"([0-9][0-9.]*)"') { $Version = $Matches[1] } else { Fail "无法读取版本号" }
}

if ($Version -notmatch '^\d+\.\d+\.\d+$') { Fail "版本号必须为三段数字，例如 2.3.0" }
$outputDirectory = if ([IO.Path]::IsPathRooted($OutDir)) { $OutDir } else { Join-Path $Root $OutDir }
$outputDirectory = [IO.Path]::GetFullPath($outputDirectory)
$stage = Join-Path $outputDirectory "Toolbox-Portable-$Version-x64"
if (-not (Test-Path $stage)) {
    Fail "未找到便携版目录：$stage。请先运行 scripts/build-portable.ps1"
}
if (-not (Test-Path (Join-Path $stage "Toolbox.exe"))) {
    Fail "便携版目录不完整（缺少 Toolbox.exe）：$stage"
}

function Resolve-Iscc {
    if ($ISCC) {
        if (Test-Path $ISCC) { return (Resolve-Path $ISCC).Path }
        Fail "-ISCC 指定的文件不存在：$ISCC"
    }
    $command = Get-Command ISCC -ErrorAction SilentlyContinue
    if ($command) { return $command.Source }
    $candidates = @(
        (Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"),
        (Join-Path ${env:ProgramFiles(x86)} "Inno Setup 7\ISCC.exe"),
        (Join-Path $env:ProgramFiles "Inno Setup 6\ISCC.exe"),
        (Join-Path $env:ProgramFiles "Inno Setup 7\ISCC.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 7\ISCC.exe")
    )
    foreach ($candidate in $candidates) {
        if ($candidate -and (Test-Path $candidate)) { return $candidate }
    }
    return $null
}

$iscc = Resolve-Iscc
if (-not $iscc) {
    Write-Host "[skip] 未安装 Inno Setup 6，跳过安装包编译。" -ForegroundColor Yellow
    Write-Host "       下载：https://jrsoftware.org/isdl.php（安装后重跑本脚本）"
    Write-Host "       或手动打开 installer\toolbox.iss 编译。"
    exit 0
}

$iss = Join-Path $Root "installer\toolbox.iss"
if (-not (Test-Path $iss)) { Fail "缺少 installer\toolbox.iss" }

Write-Step "使用 ISCC：$iscc"
Write-Step "编译安装包：$iss（版本 $Version）"
& $iscc "/DMyAppVersion=$Version" "/DStageDir=$stage" "/O$outputDirectory" $iss
if ($LASTEXITCODE -ne 0) { Fail "Inno Setup 编译失败（退出码 $LASTEXITCODE）" }

$exe = Join-Path $outputDirectory "Toolbox-Setup-$Version-x64.exe"
if (-not (Test-Path $exe)) { Fail "编译完成但未找到安装包：$exe" }
$sizeMb = [math]::Round((Get-Item $exe).Length / 1MB, 1)
Write-OK "安装包：$exe（$sizeMb MB）"
