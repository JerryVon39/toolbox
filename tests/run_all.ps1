#!/usr/bin/env pwsh
# ============================================================================
# Toolbox 2.1 QA 一键复跑（Windows PowerShell 5.1+ / PowerShell 7+）
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File tests/run_all.ps1              # 生成夹具 → 静态检查/单元测试 → API 冒烟 → UI 巡检
#   powershell -NoProfile -ExecutionPolicy Bypass -File tests/run_all.ps1 -Base http://127.0.0.1:5000   # 复用 Lead 服务
#   powershell -NoProfile -ExecutionPolicy Bypass -File tests/run_all.ps1 -SkipFixtures
#   powershell -NoProfile -ExecutionPolicy Bypass -File tests/run_all.ps1 -SkipUnit
#
# 端口约定：独立测试用 5099；绝不占用 5000（Lead 总联调端口）。
# ============================================================================
param(
    [string]$Base = "",
    [int]$Port = 5099,
    [string]$Python = $(if ($env:VIRTUAL_ENV) { Join-Path $env:VIRTUAL_ENV 'Scripts\python.exe' } else { 'py' }),
    [switch]$SkipFixtures,
    [switch]$SkipUnit,
    [switch]$SkipUi
)

$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$env:TOOLBOX_NO_BROWSER = '1'
if ($Base -ne "") { $env:TEST_BASE = $Base }

Write-Host ""
Write-Host "==============================================================" -ForegroundColor Cyan
Write-Host " Toolbox 2.1 QA 一键复跑  (root=$root)" -ForegroundColor Cyan
Write-Host "==============================================================" -ForegroundColor Cyan

$fixturesExit = 0
$staticExit = 0
$unitExit = 0
$apiExit = 0
$uiExit = 0

if (-not $SkipFixtures) {
    Write-Host ""
    Write-Host "=== [1/4] 生成测试夹具 ===" -ForegroundColor Yellow
    & $Python tests/make_fixtures.py
    $fixturesExit = $LASTEXITCODE
}
else {
    Write-Host ""
    Write-Host "=== [1/4] 跳过夹具生成（-SkipFixtures） ===" -ForegroundColor Yellow
}

Write-Host ""
Write-Host "=== [2/4] 静态检查与单元测试 ===" -ForegroundColor Yellow
& $Python -m compileall -q toolbox app.py launcher.py
$staticExit = $LASTEXITCODE
if ($staticExit -ne 0) { Write-Host "[FAIL] Python 编译检查失败" -ForegroundColor Red }

foreach ($js in Get-ChildItem -Path 'static/js' -Filter '*.js' -File) {
    # ES Module 用 stdin + --input-type=module 做语法检查
    $tmp = Get-Content -Raw -Encoding UTF8 -LiteralPath $js.FullName
    $tmp | node --input-type=module --check
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[FAIL] JS 语法检查失败：$($js.Name)" -ForegroundColor Red
        $staticExit = 1
    }
}

if (-not $SkipUnit) {
    if (Test-Path 'tests/test_unit_hardening.py') {
        Write-Host "--- 单元测试：tests/test_unit_hardening.py" -ForegroundColor DarkGray
        & $Python tests/test_unit_hardening.py
        $unitExit = $LASTEXITCODE
    }
    else {
        Write-Host "--- 未找到 tests/test_unit_hardening.py，跳过单元测试" -ForegroundColor DarkGray
    }
}

Write-Host ""
Write-Host "=== [3/4] API 冒烟 ===" -ForegroundColor Yellow
if ($Base -ne "") {
    & $Python tests/test_api.py --base $Base
}
else {
    & $Python tests/test_api.py --port $Port
}
$apiExit = $LASTEXITCODE

Start-Sleep -Seconds 1

if ($SkipUi) {
    Write-Host ""
    Write-Host "=== [4/4] 跳过 UI 巡检（-SkipUi） ===" -ForegroundColor Yellow
}
else {
    Write-Host ""
    Write-Host "=== [4/4] UI 巡检（Playwright chromium headless） ===" -ForegroundColor Yellow
    if ($Base -ne "") {
        & $Python tests/ui_check.py --base $Base
    }
    else {
        & $Python tests/ui_check.py --port $Port
    }
    $uiExit = $LASTEXITCODE
}

Write-Host ""
Write-Host "==============================================================" -ForegroundColor Cyan
Write-Host " 各阶段退出码（0=通过）：fixtures=$fixturesExit  static=$staticExit  unit=$unitExit  api=$apiExit  ui=$uiExit" -ForegroundColor Cyan
Write-Host " 截图：$root\screenshots\qa\" -ForegroundColor Cyan
Write-Host " 详细结果：$env:TEMP\toolbox-qa\ 与 tests\.artifacts\" -ForegroundColor Cyan
Write-Host "==============================================================" -ForegroundColor Cyan

if ($fixturesExit -ne 0 -or $staticExit -ne 0 -or $unitExit -ne 0 -or $apiExit -ne 0 -or $uiExit -ne 0) { exit 1 }
exit 0
