<#
.SYNOPSIS
    构建「多媒体工具箱」Windows 便携版（dist\Toolbox-Portable-<版本>-x64）。

.DESCRIPTION
    流程：
      1. 复制应用源码（app.py / launcher.py / toolbox / static / templates / docs）
      2. 准备内置 Python 运行时（默认自动下载 python-build-standalone）
      3. 安装依赖（requirements.txt + requirements-desktop.txt；-IncludeWhisper 追加语音识别）
      4. 复制本机引擎到 bin\（ffmpeg / ffprobe / pandoc / tesseract + tessdata）
      5. 编译 Toolbox.exe，生成兼容脚本 / 调试入口 / 使用说明 / 图标
      6. 冒烟测试（启动桌面命名管道后端，检查应用与引擎）
      7. 压缩为 zip（-SkipZip 可跳过）

    输出：dist\Toolbox-Portable-<版本>-x64\ 与 dist\Toolbox-<版本>-portable-x64.zip

.EXAMPLE
    pwsh -File scripts/build-portable.ps1

.EXAMPLE
    pwsh -File scripts/build-portable.ps1 -SkipZip -IncludeWhisper -WhisperModels "base"

.EXAMPLE
    pwsh -File scripts/build-portable.ps1 -RuntimePython C:\portable-python
#>
[CmdletBinding()]
param(
    [string]$Version = "",
    [string]$RuntimePython = "",
    [string]$PythonRuntimeArchive = "",
    [string]$OfflineWebViewInstaller = "",
    [string]$OutDir = "dist",
    [string]$PythonVersionSeries = "3.12",
    [switch]$IncludeWhisper,
    [string]$WhisperModels = "base",
    [switch]$SkipEngines,
    [switch]$SkipDeps,
    [switch]$SkipSmokeTest,
    [switch]$SkipZip
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
try { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12 } catch { }
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

function Write-Step([string]$Message) { Write-Host "[build] $Message" -ForegroundColor Cyan }
function Write-OK([string]$Message) { Write-Host "[ ok  ] $Message" -ForegroundColor Green }
function Fail([string]$Message) {
    Write-Host "[FAIL] $Message" -ForegroundColor Red
    exit 1
}

function Resolve-Version {
    if ($Version) { return $Version }
    $configText = Get-Content (Join-Path $Root "toolbox\config.py") -Raw
    if ($configText -match 'VERSION\s*=\s*"([0-9][0-9.]*)"') { return $Matches[1] }
    Fail "无法从 toolbox\config.py 读取 VERSION，请用 -Version 指定"
}

function Resolve-StandaloneUrl {
    Write-Step "查询 python-build-standalone 最新版本…"
    $api = "https://api.github.com/repos/astral-sh/python-build-standalone/releases/latest"
    try {
        $release = Invoke-RestMethod -Uri $api -Headers @{ "User-Agent" = "toolbox-build" } -TimeoutSec 30
    } catch {
        Fail "无法访问 GitHub API（$($_.Exception.Message)）。请改用 -PythonRuntimeArchive 指定本地 tar.gz 路径或 URL。"
    }
    $pattern = "cpython-$([regex]::Escape($PythonVersionSeries))\.[0-9]+\+[^-]+-x86_64-pc-windows-msvc-install_only\.tar\.gz$"
    $asset = $release.assets | Where-Object { $_.name -match $pattern } | Select-Object -First 1
    if (-not $asset) {
        $asset = $release.assets | Where-Object { $_.name -match "x86_64-pc-windows-msvc-install_only\.tar\.gz$" } | Select-Object -First 1
    }
    if (-not $asset) { Fail "未找到匹配的 Windows x64 install_only 运行时资源，请用 -PythonRuntimeArchive 指定。" }
    Write-OK "运行时：$($asset.name)"
    return $asset.browser_download_url
}

function Get-RuntimeArchive {
    $cacheDir = Join-Path $Root "dist\.cache"
    New-Item -ItemType Directory -Force -Path $cacheDir | Out-Null
    $source = $PythonRuntimeArchive
    if (-not $source) {
        # 优先复用上次下载的运行时，避免每次都依赖 GitHub API（网络抖动时更稳）。
        $cached = @(Get-ChildItem $cacheDir -File -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -like "cpython-$PythonVersionSeries.*-install_only.tar.gz" } |
            Sort-Object LastWriteTime -Descending)
        if ($cached.Count -gt 0) {
            Write-Step "复用缓存运行时：$($cached[0].Name)"
            return $cached[0].FullName
        }
        $source = Resolve-StandaloneUrl
    }

    if ($source -match '^https?://') {
        $fileName = [System.IO.Path]::GetFileName(([Uri]$source).AbsolutePath)
        $target = Join-Path $cacheDir $fileName
        if (-not (Test-Path $target)) {
            Write-Step "下载运行时（可能 20-30 MB）：$source"
            Invoke-WebRequest -UseBasicParsing -Uri $source -OutFile $target -TimeoutSec 300
        } else {
            Write-Step "复用已下载运行时：$target"
        }
        return $target
    }
    if (-not (Test-Path $source)) { Fail "运行时压缩包不存在：$source" }
    return (Resolve-Path $source).Path
}

function Expand-Runtime([string]$Archive, [string]$StageDir) {
    $runtimeDir = Join-Path $StageDir "runtime"
    $tempDir = Join-Path $StageDir ".runtime-extract"
    if (Test-Path $tempDir) { Remove-Item -Recurse -Force $tempDir }
    New-Item -ItemType Directory -Force -Path $tempDir | Out-Null

    if ($Archive -match '\.zip$') {
        Expand-Archive -Path $Archive -DestinationPath $tempDir -Force
    } else {
        if (-not (Get-Command tar.exe -ErrorAction SilentlyContinue)) {
            Fail "系统缺少 tar.exe（Windows 10+ 自带）。请改用 -RuntimePython 指定目录。"
        }
        & tar.exe -xzf $Archive -C $tempDir
        if ($LASTEXITCODE -ne 0) { Fail "解压运行时失败：$Archive" }
    }

    $pythonExe = Get-ChildItem $tempDir -Recurse -Filter "python.exe" -File | Select-Object -First 1
    if (-not $pythonExe) { Fail "运行时压缩包内未找到 python.exe" }
    $runtimeSource = $pythonExe.Directory
    if ($runtimeSource.Parent.FullName -ne (Resolve-Path $tempDir).Path) {
        # 压缩包里常见顶层 python/ 目录
        $runtimeSource = $runtimeSource.Parent
    }
    Move-Item -Path $runtimeSource.FullName -Destination $runtimeDir
    Remove-Item -Recurse -Force $tempDir -ErrorAction SilentlyContinue
    Write-OK "内置运行时就绪：$runtimeDir"
}

function Copy-Executable([string]$Name, [string]$DestinationDir, [switch]$Required) {
    $command = Get-Command $Name -ErrorAction SilentlyContinue
    if (-not $command) {
        if ($Required) { Fail "未找到引擎 $Name，请先安装（winget install $Name）或使用 -SkipEngines。" }
        Write-Warning "未找到引擎 $Name，包内将缺少该引擎（对应工具不可用）"
        return $null
    }
    Copy-Item $command.Source (Join-Path $DestinationDir ([System.IO.Path]::GetFileName($command.Source))) -Force
    return $command.Source
}

function Copy-Engines([string]$StageDir) {
    $binDir = Join-Path $StageDir "bin"
    New-Item -ItemType Directory -Force -Path $binDir | Out-Null
    foreach ($name in @("ffmpeg", "ffprobe", "pandoc")) {
        $source = Copy-Executable -Name $name -DestinationDir $binDir
        if ($source) { Write-OK "引擎 $name ← $source" }
    }

    $tesseract = Get-Command "tesseract" -ErrorAction SilentlyContinue
    if ($tesseract) {
        $tessDir = Split-Path $tesseract.Source
        Copy-Item $tesseract.Source (Join-Path $binDir "tesseract.exe") -Force
        Get-ChildItem $tessDir -Filter "*.dll" -File -ErrorAction SilentlyContinue |
            Copy-Item -Destination $binDir -Force
        $tessdata = Join-Path $tessDir "tessdata"
        if (Test-Path $tessdata) {
            Copy-Item $tessdata (Join-Path $binDir "tessdata") -Recurse -Force
            Write-OK "引擎 tesseract + tessdata ← $tessDir"
        } else {
            Write-Warning "tesseract 已找到，但缺少 tessdata 目录（OCR 语言包），OCR 可能不可用"
        }
    } else {
        Write-Warning "未找到 tesseract，包内将缺少 OCR 引擎"
    }

    Ensure-TessdataLanguages -BinDir $binDir
}

function Ensure-TessdataLanguages([string]$BinDir) {
    # UI 提供 eng/chi_sim/chi_tra/jpn/kor 及组合（static/js/registry.js），
    # 包内必须带齐这 5 种语言 + osd，否则对应选项会 400。
    $tessdata = Join-Path $BinDir "tessdata"
    if (-not (Test-Path $tessdata)) { return }
    $wanted = @("eng", "chi_sim", "chi_tra", "jpn", "kor", "osd")
    $keep = @($wanted | ForEach-Object { "$_.traineddata" })
    # 先清掉无关文件（旧安装的 jar/pdf.ttf/configs 等），以及上一次下载失败留下的 0 字节残骸。
    Get-ChildItem $tessdata -File -ErrorAction SilentlyContinue |
        Where-Object { $keep -notcontains $_.Name } |
        Remove-Item -Force -ErrorAction SilentlyContinue
    foreach ($lang in $wanted) {
        $target = Join-Path $tessdata "$lang.traineddata"
        if ((Test-Path $target) -and ((Get-Item $target).Length -lt 102400)) {
            Write-Warning "发现不完整的 OCR 语言包 $lang（$((Get-Item $target).Length) B），删除后重下"
            Remove-Item $target -Force -ErrorAction SilentlyContinue
        }
    }

    # 镜像顺序：jsDelivr（对国内网络更稳）→ raw.githubusercontent.com。两者内容一致，均为 tessdata_fast。
    # 下载结果缓存到 dist\.cache\tessdata，重复构建/离线构建不再重复下载。
    $cacheDir = Join-Path $Root "dist\.cache\tessdata"
    New-Item -ItemType Directory -Force -Path $cacheDir | Out-Null
    $sources = @(
        "https://cdn.jsdelivr.net/gh/tesseract-ocr/tessdata_fast@main",
        "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/main"
    )
    foreach ($lang in $wanted) {
        $target = Join-Path $tessdata "$lang.traineddata"
        if (Test-Path $target) { continue }
        $cached = Join-Path $cacheDir "$lang.traineddata"
        if ((Test-Path $cached) -and ((Get-Item $cached).Length -ge 102400)) {
            Copy-Item $cached $target -Force
            Write-OK "OCR 语言包使用缓存：$lang"
            continue
        }
        $downloaded = $false
        foreach ($base in $sources) {
            foreach ($attempt in 1..2) {
                Write-Step "下载 OCR 语言包 $lang（第 $attempt 次，$(([uri]$base).Host)）…"
                try {
                    Invoke-WebRequest -UseBasicParsing -Uri "$base/$lang.traineddata" -OutFile $target -TimeoutSec 180
                    $size = (Get-Item $target).Length
                    if ($size -ge 102400) {
                        Copy-Item $target $cached -Force
                        Write-OK "OCR 语言包已补充：$lang（$([math]::Round($size / 1MB, 2)) MB）"
                        $downloaded = $true
                        break
                    }
                    Write-Warning "下载内容过小（$size B），疑似失败，重试"
                } catch {
                    Write-Warning "下载失败（$($_.Exception.Message)）"
                }
                Remove-Item $target -Force -ErrorAction SilentlyContinue
            }
            if ($downloaded) { break }
        }
        if (-not $downloaded) {
            Write-Warning "OCR 语言包 $lang 下载失败（该语言将不可用；可稍后重跑构建，或手动放入 bin\tessdata）"
        }
    }
    $missing = @($wanted | Where-Object { -not (Test-Path (Join-Path $tessdata "$_.traineddata")) })
    if ($missing.Count -gt 0) {
        Write-Warning ("包内 OCR 语言不完整，缺少：" + ($missing -join ", "))
    } else {
        Write-OK "OCR 语言包齐备：$($wanted -join ', ')"
    }
}

function Slim-Runtime([string]$StageDir) {
    # 依赖安装完成后瘦身：去掉调试符号、pip、venv、tcl、测试包等（约省 100 MB 解压体积）。
    # 注意：必须在 Install-Dependencies 之后执行（pip 已用完）。
    $runtime = Join-Path $StageDir "runtime"
    if (-not (Test-Path $runtime)) { return }
    Write-Step "瘦身内置运行时（*.pdb / pip / venv / tcl 等）…"
    $before = (Get-ChildItem $runtime -Recurse -File -ErrorAction SilentlyContinue |
        Measure-Object Length -Sum).Sum
    Get-ChildItem $runtime -Recurse -File -Filter "*.pdb" -ErrorAction SilentlyContinue |
        Remove-Item -Force -ErrorAction SilentlyContinue
    foreach ($junk in @("include", "libs", "tcl")) {
        $p = Join-Path $runtime $junk
        if (Test-Path $p) { Remove-Item -Recurse -Force $p -ErrorAction SilentlyContinue }
    }
    foreach ($junk in @("Lib\venv", "Lib\ensurepip", "Lib\idlelib", "Lib\tkinter", "Lib\turtledemo")) {
        $p = Join-Path $runtime $junk
        if (Test-Path $p) { Remove-Item -Recurse -Force $p -ErrorAction SilentlyContinue }
    }
    # pip 只在构建期使用；连同 Scripts 下的 pip/setuptools 入口一起删（保留其它脚本）
    $sitePip = Join-Path $runtime "Lib\site-packages\pip"
    if (Test-Path $sitePip) { Remove-Item -Recurse -Force $sitePip -ErrorAction SilentlyContinue }
    # pip/setuptools/wheel 的 dist-info（含 licenses）也一并清掉，交付包内不再残留构建期组件。
    Get-ChildItem (Join-Path $runtime "Lib\site-packages") -Directory -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -match '^(pip|setuptools|wheel|easy_install)[-.]' } |
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    Get-ChildItem (Join-Path $runtime "Scripts") -File -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -match '^(pip|easy_install|wheel)' } |
        Remove-Item -Force -ErrorAction SilentlyContinue
    $after = (Get-ChildItem $runtime -Recurse -File -ErrorAction SilentlyContinue |
        Measure-Object Length -Sum).Sum
    Write-OK ("运行时瘦身完成：{0:N1} MB -> {1:N1} MB" -f ($before / 1MB), ($after / 1MB))
}

function Test-StageMatchesRepo([string]$StageDir) {
    # 防止「交付产物含旧代码」：逐文件比较 stage 与仓库源码（只比应用代码，不比 runtime/bin）。
    Write-Step "校验交付源码与仓库一致…"
    $mismatches = @()
    $pairs = @(
        @("app.py", "app.py"),
        @("launcher.py", "launcher.py"),
        @("requirements.txt", "requirements.txt"),
        @("requirements-desktop.txt", "requirements-desktop.txt"),
        @("requirements-whisper.txt", "requirements-whisper.txt"),
        @("run.bat", "run.bat")
    )
    foreach ($pair in $pairs) {
        $src = Join-Path $Root $pair[0]
        $dst = Join-Path $StageDir $pair[1]
        if ((Test-Path $src) -and (Test-Path $dst)) {
            if ((Get-FileHash $src -Algorithm SHA256).Hash -ne (Get-FileHash $dst -Algorithm SHA256).Hash) {
                $mismatches += $pair[0]
            }
        }
    }
    foreach ($dir in @("toolbox", "static", "templates")) {
        $srcDir = Join-Path $Root $dir
        if (-not (Test-Path $srcDir)) { continue }
        Get-ChildItem $srcDir -Recurse -File -ErrorAction SilentlyContinue |
            Where-Object { $_.Extension -in @(".py", ".js", ".css", ".html", ".json", ".md") } |
            ForEach-Object {
                $rel = $_.FullName.Substring($srcDir.Length).TrimStart('\')
                $dst = Join-Path (Join-Path $StageDir $dir) $rel
                if (-not (Test-Path $dst)) { $mismatches += "$dir\$rel (missing)"; return }
                if ((Get-FileHash $_.FullName -Algorithm SHA256).Hash -ne (Get-FileHash $dst -Algorithm SHA256).Hash) {
                    $mismatches += "$dir\$rel"
                }
            }
    }
    if ($mismatches.Count -gt 0) {
        Fail ("交付源码与仓库不一致（疑似旧代码残留）：`n" + (($mismatches | Select-Object -First 20) -join "`n"))
    }
    Write-OK "源码一致性校验通过"
}

function Copy-AppSources([string]$StageDir) {
    $files = @(
        "app.py", "launcher.py", "run.bat",
        "requirements.txt", "requirements-desktop.txt", "requirements-whisper.txt"
    )
    foreach ($file in $files) {
        $source = Join-Path $Root $file
        if (Test-Path $source) { Copy-Item $source $StageDir -Force }
    }
    foreach ($dir in @("toolbox", "static", "templates")) {
        $source = Join-Path $Root $dir
        if (Test-Path $source) { Copy-Item $source $StageDir -Recurse -Force }
    }
    # 注意：不复制 docs/ —— 那是内部设计/审计文档，不属于最终用户交付物。
    # 清理缓存与输出，保证包内干净
    Get-ChildItem $StageDir -Recurse -Directory -Filter "__pycache__" -ErrorAction SilentlyContinue |
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    Get-ChildItem $StageDir -Recurse -File -Filter "*.pyc" -ErrorAction SilentlyContinue |
        Remove-Item -Force -ErrorAction SilentlyContinue
    Write-OK "应用源码已复制"
}

function Install-Dependencies([string]$StageDir) {
    $python = Join-Path $StageDir "runtime\python.exe"
    if (-not (Test-Path $python)) { Fail "缺少内置运行时：$python" }
    Write-Step "安装 Python 依赖（首次约 1-3 分钟）…"
    & $python -m pip --version *> $null
    if ($LASTEXITCODE -ne 0) {
        Write-Step "运行时缺少 pip，执行 ensurepip…"
        & $python -m ensurepip --upgrade *> $null
    }
    $requirements = @("requirements.txt", "requirements-desktop.txt")
    if ($IncludeWhisper) { $requirements += "requirements-whisper.txt" }
    foreach ($name in $requirements) {
        $path = Join-Path $StageDir $name
        if (-not (Test-Path $path)) { continue }
        Write-Step "pip install -r $name"
        & $python -m pip install --disable-pip-version-check --no-warn-script-location -r $path
        if ($LASTEXITCODE -ne 0) { Fail "依赖安装失败：$name（检查网络或 Python 版本）" }
    }
    Write-OK "依赖安装完成"
}

function Install-WhisperModels([string]$StageDir) {
    if (-not $IncludeWhisper) { return }
    $python = Join-Path $StageDir "runtime\python.exe"
    $modelsDir = Join-Path $StageDir "models\whisper"
    New-Item -ItemType Directory -Force -Path $modelsDir | Out-Null
    Write-Step "准备 Whisper 模型：$WhisperModels"
    $code = @'
import os, shutil, sys, whisper
from pathlib import Path
models_dir = Path(sys.argv[1])
cache = os.environ.get("TOOLBOX_WHISPER_DIR")
for name in sys.argv[2].split(","):
    name = name.strip()
    if not name:
        continue
    if cache:
        source = Path(cache) / whisper._MODELS[name].rsplit("/", 1)[-1]
        if source.is_file():
            shutil.copyfile(source, models_dir / source.name)
    # Whisper verifies cached model bytes against its expected SHA-256.
    whisper.load_model(name, device="cpu", download_root=str(models_dir))
print('models ready:', os.listdir(models_dir))
'@
    $tempScript = Join-Path $StageDir ".whisper-download.py"
    Set-Content -Path $tempScript -Value $code -Encoding UTF8
    & $python -B $tempScript $modelsDir $WhisperModels
    $exitCode = $LASTEXITCODE
    Remove-Item $tempScript -Force -ErrorAction SilentlyContinue
    if ($exitCode -ne 0) { Fail "Whisper 模型下载失败" }
    Write-OK "Whisper 模型已内置：$modelsDir"
}

function New-LaunchScripts([string]$StageDir, [string]$Version) {
    $toolboxCmd = @'
@echo off
setlocal
cd /d "%~dp0"
start "" "%~dp0Toolbox.exe" %*
endlocal
'@
    Set-Content -Path (Join-Path $StageDir "Toolbox.cmd") -Value $toolboxCmd -Encoding OEM

    $debugCmd = @'
@echo off
setlocal
cd /d "%~dp0"
title Toolbox - Debug Console
start "" /wait "%~dp0Toolbox.exe" --no-tray %*
echo.
echo [debug] Toolbox exited. Logs: %LOCALAPPDATA%\Toolbox\logs
pause >nul
'@
    Set-Content -Path (Join-Path $StageDir "Toolbox-debug.cmd") -Value $debugCmd -Encoding ASCII

    # 停止：交给 launcher --stop（校验 runtime.json 的 pid 与服务 /api/health 一致，
    # 避免旧版直接 Stop-Process 盲杀 pid）。保持 ASCII 提示，避免 OEM 代码页乱码。
    $stopSilent = @'
@echo off
setlocal
cd /d "%~dp0"
start "" /wait "%~dp0Toolbox.exe" --stop %*
endlocal
'@
    Set-Content -Path (Join-Path $StageDir "stop-silent.cmd") -Value $stopSilent -Encoding ASCII

    $stopCmd = @'
@echo off
call "%~dp0stop-silent.cmd"
echo.
pause >nul
'@
    Set-Content -Path (Join-Path $StageDir "stop.cmd") -Value $stopCmd -Encoding ASCII

    $bundledWebView = Join-Path $StageDir "prerequisites\MicrosoftEdgeWebView2RuntimeInstallerX64.exe"
    $webViewInstructions = if (Test-Path -LiteralPath $bundledWebView -PathType Leaf) {
        "      若系统缺少 WebView2，首次启动时确认使用随包附带的 Microsoft 离线安装程序。"
    } else {
        @'
      若系统缺少 WebView2，首次启动时可选择联网安装 Microsoft 运行时。
      离线电脑可先在另一台电脑从 Microsoft 下载 Evergreen Standalone Installer (x64)，
      将安装程序复制到离线电脑运行，再启动 Toolbox。
'@
    }

    $engineInstructions = if ($SkipEngines) {
        "本包未附外部引擎。从「管理引擎」选择本机路径、按需安装或离线导入。音视频和转写需 FFmpeg 与 FFprobe，文档转换需 Pandoc，OCR 需 Tesseract 与语言包。"
    } else {
        "内置引擎以首页检测结果为准。可通过「管理引擎」配置或按需安装其他组件。"
    }
    $speechInstructions = if ($IncludeWhisper) {
        "  本包包含 Whisper 语音识别组件，内置模型：$WhisperModels。其他模型请在「模型管理」中确认下载或导入本地文件。"
    } else {
        "  本包未预装语音识别组件。请在「模型管理」中查看可用安装方式，或使用含 Whisper 的便携版。"
    }
    $readme = @"
多媒体工具箱 $Version —— 使用说明
=================================

启动：解压后双击 Toolbox.exe，工作台将在独立的 WebView2 窗口打开。
$webViewInstructions
      关闭窗口时可在托盘继续处理任务；双击托盘图标重新打开工作台。
停止：右键托盘图标选择「退出」，或双击 stop.cmd。
调试：双击 Toolbox-debug.cmd 后，按提示到日志目录查看运行记录。

数据位置
  %LOCALAPPDATA%\Toolbox\output     转换/识别结果（按类别分目录）
  %LOCALAPPDATA%\Toolbox\uploads    临时上传（自动清理）
  %LOCALAPPDATA%\Toolbox\logs       运行日志
  %LOCALAPPDATA%\Toolbox\models     本地模型（含 Whisper 缓存）

引擎与可选功能
  $engineInstructions
  缺失的引擎只影响对应工具，其余工具照常可用。
  「模型管理 → 清理本机数据」可按类别预览和移除已登记的文件，输出成果默认保留。
$speechInstructions

隐私
  文件处理在本机完成。

常见问题
  * 双击没反应：查看 %LOCALAPPDATA%\Toolbox\logs\desktop.log 和 launcher.log
  * 删除旧结果：直接清理 output 目录，不影响程序
"@
    Set-Content -Path (Join-Path $StageDir "README-使用说明.txt") -Value $readme -Encoding UTF8
    Write-OK "启动脚本与使用说明已生成"
}

function New-Icon([string]$StageDir) {
    $iconPath = Join-Path $StageDir "Toolbox.ico"
    try {
        & py (Join-Path $Root "scripts\make_icon.py") $iconPath *> $null
        if (Test-Path $iconPath) { Write-OK "图标已生成：$iconPath" }
    } catch {
        Write-Warning "图标生成失败（不影响功能）：$($_.Exception.Message)"
    }
}

function Invoke-SmokeTest([string]$StageDir) {
    $temporary = (Resolve-Path ([IO.Path]::GetTempPath())).Path
    $dataDir = Join-Path $temporary ("toolbox-build-smoke-" + [guid]::NewGuid())
    New-Item -ItemType Directory -Path $dataDir | Out-Null
    $stdout = Join-Path $dataDir "capabilities.json"
    Write-Step "冒烟测试：启动打包版桌面后端…"
    $toolbox = Join-Path $StageDir "Toolbox.exe"
    $process = Start-Process -FilePath $toolbox -ArgumentList @("--verify-backend", "--data-dir", ('"' + $dataDir + '"')) `
        -WorkingDirectory $StageDir -PassThru -WindowStyle Hidden -RedirectStandardOutput $stdout
    # Windows PowerShell 5.1 needs the handle cached before the process exits.
    $null = $process.Handle
    $smokePassed = $false
    try {
        if (-not $process.WaitForExit(55000) -or $process.ExitCode -ne 0) {
            throw "桌面后端冒烟测试失败，请检查 $dataDir\logs"
        }
        $caps = Get-Content -Raw -Encoding UTF8 -LiteralPath $stdout | ConvertFrom-Json
        if (-not $caps.ok) { throw "桌面后端未返回引擎状态，请检查 $dataDir\logs" }
        $failed = @($caps.data.engines | Where-Object {
            -not $SkipEngines -and $_.found -and -not $_.available
        })
        if ($failed.Count) {
            throw ("引擎版本探测失败：" + ($failed.name -join ", ") + "。请检查 $dataDir\logs")
        }
        $engines = ($caps.data.engines | ForEach-Object { "$($_.name)=$($_.available)" }) -join " "
        Write-OK "冒烟测试通过：version=$($caps.data.app.version) engines[$engines]"
        if (-not $SkipEngines) {
            $missing = @($caps.data.engines | Where-Object { $_.id -ne "whisper" -and -not $_.available })
            if ($missing.Count -gt 0) {
                Write-Warning ("包内仍有引擎缺失：" + (($missing | ForEach-Object { $_.name }) -join ", "))
            }
        }
        $smokePassed = $true
    } finally {
        if (-not $process.HasExited) {
            Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
        }
        if ($smokePassed -and (Split-Path -Parent (Resolve-Path -LiteralPath $dataDir).Path) -eq $temporary) {
            Remove-Item -Recurse -LiteralPath $dataDir -Force
        }
    }
}

function Clear-StageJunk([string]$StageDir) {
    # 打包前清掉冒烟测试/运行残留：__pycache__、runtime.json、logs、临时数据目录。
    # 注意：runtime\ 下的 .pyc 属于 Python 标准库，保留以加快启动。
    Write-Step "清理构建残留（__pycache__ / runtime.json / logs）…"
    $removed = 0
    Get-ChildItem -Path $StageDir -Directory -Recurse -Filter '__pycache__' -ErrorAction SilentlyContinue |
        Where-Object { $_.FullName -notlike "$StageDir\runtime\*" } |
        ForEach-Object {
            Remove-Item -Recurse -Force $_.FullName -ErrorAction SilentlyContinue
            $removed++
        }
    foreach ($junk in @('runtime.json', 'logs', 'data', 'uploads')) {
        $p = Join-Path $StageDir $junk
        if (Test-Path $p) { Remove-Item -Recurse -Force $p -ErrorAction SilentlyContinue }
    }
    Get-ChildItem -Path $StageDir -File -Filter '*.log' -ErrorAction SilentlyContinue |
        ForEach-Object { Remove-Item -Force $_.FullName -ErrorAction SilentlyContinue }
    Write-OK "清理完成（移除 $removed 个 __pycache__ 目录）"
}

function New-Zip([string]$StageDir, [string]$DistRoot, [string]$Version) {
    $zip = Join-Path $DistRoot "Toolbox-$Version-portable-x64.zip"
    Write-Step "压缩便携包（体积较大，约 1-3 分钟）…"
    Add-Type -AssemblyName System.IO.Compression | Out-Null
    Add-Type -AssemblyName System.IO.Compression.FileSystem | Out-Null
    # 用 ZipArchive 逐条写入：条目名统一用 /（ZIP 规范），CreateFromDirectory 在 Windows
    # 上会写成反斜杠，跨平台解压会被当成文件名里的字符（审计 F10）。
    $stream = [System.IO.File]::Open($zip, [System.IO.FileMode]::CreateNew)
    try {
        $archive = New-Object System.IO.Compression.ZipArchive(
            $stream,
            [System.IO.Compression.ZipArchiveMode]::Create,
            $false,
            [System.Text.Encoding]::UTF8)
        try {
            $rootFull = (Resolve-Path $StageDir).Path.TrimEnd('\') + '\'
            $files = Get-ChildItem $StageDir -Recurse -File | Sort-Object FullName
            foreach ($file in $files) {
                $entryName = $file.FullName.Substring($rootFull.Length).Replace('\', '/')
                [void][System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
                    $archive,
                    $file.FullName,
                    $entryName,
                    [System.IO.Compression.CompressionLevel]::Optimal)
            }
        } finally {
            $archive.Dispose()
        }
    } finally {
        $stream.Dispose()
    }
    $sizeMb = [math]::Round((Get-Item $zip).Length / 1MB, 1)
    Write-OK "便携包：$zip（$sizeMb MB）"
    return $zip
}

# ── 主流程 ─────────────────────────────────────────────────
$Version = Resolve-Version
if ($Version -notmatch '^\d+\.\d+\.\d+$') { Fail "版本号必须为三段数字，例如 2.3.0" }
$DistRoot = if ([IO.Path]::IsPathRooted($OutDir)) { $OutDir } else { Join-Path $Root $OutDir }
$DistRoot = [IO.Path]::GetFullPath($DistRoot)
$Stage = Join-Path $DistRoot "Toolbox-Portable-$Version-x64"

$spaceArgs = @((Join-Path $PSScriptRoot "build_space.py"), "--out", $DistRoot)
if ($RuntimePython -and $SkipDeps) { $spaceArgs += @("--runtime", $RuntimePython) }
if ($OfflineWebViewInstaller) { $spaceArgs += @("--offline", $OfflineWebViewInstaller) }
if ($IncludeWhisper) { $spaceArgs += @("--models", $WhisperModels) }
if (-not $SkipEngines) { $spaceArgs += "--engines" }
if ($SkipZip) { $spaceArgs += "--no-zip" }
$checker = if (Get-Command py -ErrorAction SilentlyContinue) { "py" } else { "python" }
& $checker -B @spaceArgs
if ($LASTEXITCODE -ne 0) { Fail "磁盘空间预检未通过，已保留原文件。" }

Write-Step "构建 多媒体工具箱 $Version → $Stage"
if ((Test-Path -LiteralPath $Stage) -or
    (-not $SkipZip -and (Test-Path -LiteralPath (Join-Path $DistRoot "Toolbox-$Version-portable-x64.zip")))) {
    Fail "本版本的构建目录或 ZIP 已存在，请用 -OutDir 指定新目录。"
}
New-Item -ItemType Directory -Path $Stage | Out-Null

Copy-AppSources -StageDir $Stage

if ($RuntimePython) {
    if (-not (Test-Path (Join-Path $RuntimePython "python.exe"))) {
        Fail "-RuntimePython 需要指向包含 python.exe 的独立 Python 目录"
    }
    Write-Step "复制现有运行时：$RuntimePython"
    $runtimeTarget = Join-Path $Stage "runtime"
    New-Item -ItemType Directory -Force -Path $runtimeTarget | Out-Null
    Copy-Item (Join-Path $RuntimePython "*") $runtimeTarget -Recurse -Force
} else {
    $archive = Get-RuntimeArchive
    Expand-Runtime -Archive $archive -StageDir $Stage
}

if ($SkipDeps) {
    Write-Warning "-SkipDeps：跳过依赖安装（仅适用于已把依赖放进运行时的调试场景）"
} else {
    Install-Dependencies -StageDir $Stage
}
Install-WhisperModels -StageDir $Stage

if ($SkipEngines) {
    Write-Warning "-SkipEngines：跳过引擎复制"
} else {
    Copy-Engines -StageDir $Stage
}

Slim-Runtime -StageDir $Stage
New-Icon -StageDir $Stage
& (Join-Path $PSScriptRoot "build-desktop.ps1") -StageDir $Stage -Version $Version -OfflineWebViewInstaller $OfflineWebViewInstaller
New-LaunchScripts -StageDir $Stage -Version $Version

if (-not $SkipSmokeTest) { Invoke-SmokeTest -StageDir $Stage }

# 关键：smoke 之后、打包之前，逐文件校验交付源码 == 仓库源码。
# 防止共享 stage 复用旧文件（审计 F15：上次交付成品的 subprocess_utils.py 就是旧版 500 语义）。
Test-StageMatchesRepo -StageDir $Stage

Clear-StageJunk -StageDir $Stage

$zipPath = ""
if (-not $SkipZip) { $zipPath = New-Zip -StageDir $Stage -DistRoot $DistRoot -Version $Version }

$stageMb = [math]::Round(((Get-ChildItem $Stage -Recurse -File | Measure-Object Length -Sum).Sum / 1MB), 1)
$report = [ordered]@{
    version      = $Version
    built_at     = (Get-Date).ToString("s")
    stage_dir    = $Stage
    zip          = $zipPath
    stage_size_mb = $stageMb
    whisper      = $IncludeWhisper.IsPresent
    engines      = (-not $SkipEngines)
    smoke_test   = (-not $SkipSmokeTest)
}
$reportPath = Join-Path $DistRoot "build-report.json"
$report | ConvertTo-Json -Depth 4 | Set-Content -Path $reportPath -Encoding UTF8
Write-Step "构建完成（$stageMb MB）：$Stage"
Write-Step "构建报告：$reportPath"
