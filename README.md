# Toolbox 工具箱

[![最新稳定版](https://img.shields.io/github/v/release/JerryVon39/toolbox?label=Release)](https://github.com/JerryVon39/toolbox/releases/latest)
[![Windows 回归](https://github.com/JerryVon39/toolbox/actions/workflows/regression.yml/badge.svg?branch=main)](https://github.com/JerryVon39/toolbox/actions/workflows/regression.yml)

Toolbox 是一个面向 Windows 的本地多媒体和文档工作台，提供 24 项工具。双击 Toolbox.exe 打开独立的 WebView2 窗口，应用通过 Windows 命名管道调用本地处理功能，无需监听 TCP 端口。源码也可以在浏览器中运行。

**[下载 Windows x64 稳定版](https://github.com/JerryVon39/toolbox/releases/latest)** · [更新记录](CHANGELOG.md) · [工具说明](docs/TOOLS.md) · [反馈问题或建议](https://github.com/JerryVon39/toolbox/issues/new/choose)

## 选哪个版本

在发布页的 Assets 中下载以下文件。三个应用包都自带 Python，GitHub 自动生成的 Source code 压缩包供开发者使用。

| 适用场景 | 下载文件 | 如何启动 |
| --- | --- | --- |
| 日常使用，推荐 | `Toolbox-Setup-…-Core-x64.exe` | 安装后从开始菜单打开 |
| 无需安装 | `Toolbox-…-Core-portable-x64.zip` | 完整解压到新目录，双击 `Toolbox.exe` |
| 本地语音转写 | `Toolbox-…-Whisper-portable-x64.zip` | 同便携版，含 CPU 运行库和 base 模型，另需 FFmpeg 和 FFprobe |

Core 的 15 项工具可直接使用，包括图片处理、PDF 文字层提取、文本和字幕格式转换。音视频、文档转换及 OCR 需[配置对应组件](#可选组件)。公开下载包与开发者自行打包的内容可能不同。

**首次运行**

- 系统缺少 WebView2 时需要联网补装。离线电脑可先[准备运行时](docs/DISTRIBUTION.md#14-离线电脑)。
- 当前安装包未签名，Windows 可能显示未知发布者。请从项目发布页下载，用 PowerShell 运行 `Get-FileHash 文件名 -Algorithm SHA256`，对照同一版本的 `SHA256SUMS.txt`。
- 升级前请等待任务完成，从托盘退出程序。便携版也会沿用本机的输出、偏好和历史记录。

![Toolbox 2.5.0 首页，已配置全部引擎](docs/assets/home-light.png)

[查看 Core 版引擎管理界面](docs/assets/engine-manager.png)

## 功能

| 分组 | 工具 |
| --- | --- |
| 语音 | 本地 Whisper 语音识别，导出 TXT、SRT 和 JSON |
| 音视频 | 格式转换、音频裁剪、变速变调、视频转 GIF、视频截帧、字幕烧录、ASS/SSA 与 SRT 转换 |
| 文档 | 文档转换、OCR、PDF 合并、拆分、页面管理、提取文本和压缩 |
| 图片 | 格式转换、缩放、图片合成 PDF |
| 文本与工具 | 文本编码转换、CSV 转 JSON、JSON 转 CSV、二维码生成、文件校验和 Markdown 预览 |

转写或转换得到的字幕可以直接用于烧录。烧录支持 SRT、ASS、SSA 和时间偏移，字幕转换支持 SRT 转 ASS。视频转码和字幕烧录均保留多条音轨。图片缩放支持 GIF、APNG 和动图 WebP。可用格式、参数和输出位置见[工具说明](docs/TOOLS.md)。

音视频格式转换、视频转 GIF 和字幕烧录支持后台处理与取消。切换工具后返回原页面即可继续查看进度。

PDF 页面管理支持缩略图预览、重排、旋转和删页，切换工具时保留草稿。提取文本时，可对没有文字层的页面启用 OCR。CSV 转换可选择分隔符和单元格格式，导出时可选 Excel 适用的 UTF-8 BOM。

图片格式转换和缩放支持最多 20 张依次处理。切换工具时保留当前标签页的队列和失败原因，可用键盘或触屏排序，并将成功结果一键下载为 ZIP。

## 从源码运行

当前源码版本为 **2.5.0**，构建步骤见 [Windows 构建指南](docs/DISTRIBUTION.md)。需要 Windows 和 Python 3.10+。在仓库根目录打开 PowerShell，创建虚拟环境并启动。

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

源码模式默认打开 [http://127.0.0.1:5000](http://127.0.0.1:5000)。端口已被占用时，可用 `app.py --port 5055` 指定端口。`run.bat` 也可以启动源码模式。

## 可选组件

在「管理引擎」查看程序版本、来源、路径、可用语言和字幕滤镜。点击对应的「管理」按钮，或从「模型管理 → 外部组件」进入组件管理。Toolbox 会检查 Windows 安装记录、常用目录、WinGet、Chocolatey、Scoop 和 `PATH`。可以选择具体程序、填写目录或恢复自动查找。停用只解除关联，不会删除系统程序。

| 组件 | 用途 | 获取方式 |
| --- | --- | --- |
| FFmpeg 与 FFprobe | 音视频处理、字幕烧录、读取媒体信息 | [FFmpeg 下载](https://ffmpeg.org/download.html) |
| Pandoc | 文档转换 | [Pandoc 安装](https://pandoc.org/installing.html) |
| Tesseract 和语言数据 | 图片文字识别 | [Tesseract 安装](https://tesseract-ocr.github.io/tessdoc/Installation.html) |
| Whisper | 可选。仅在模型管理中确认后下载 | [语音识别依赖清单](requirements-whisper.txt) |

从源码使用语音识别前，在同一个虚拟环境中执行 `.\.venv\Scripts\python.exe -m pip install -r requirements-whisper.txt`，然后重启 Toolbox。语音识别还需要 FFmpeg 和 FFprobe。

### 组件安装与卸载

- Windows x64 支持 FFmpeg 与 FFprobe 套件、Pandoc、Tesseract 和五种 OCR 语言包。查看来源、体积、安装位置后确认下载，也可导入[清单](toolbox/component_catalog.py)中对应的原始文件。启动和检测不会触发下载。
- Tesseract 在线安装会一并获取并校验 7-Zip 解包工具，不运行系统安装向导。离线请先导入清单中的 7-Zip MSI，再导入 Tesseract EXE。识别语言需另选。安装完成后可单独移除解包工具。
- 安装到用户数据目录的 `components/managed`，不改系统 PATH。校验和试运行通过后启用。已手选路径或停用时，点「恢复自动查找」可使用新副本。更新保留旧版，可单独卸载。
- 桌面版在组件或模型管理中选择「清理本机数据」。Windows 交互卸载也会提供相同选项。默认保留数据，标准卸载清除托管组件、运行库、模型与下载缓存，彻底卸载再清理日志、偏好、收藏及历史。可逐项调整。静默卸载与覆盖升级保留数据。
- 所有预设都保留输出。删除成果需单独勾选并再次确认。只处理有记录的副本和明确归属的应用文件，保留外部原件、未登记的旧文件、被修改或共享的文件。第三方 WebView2 配置目录不作整目录删除。

### 语音加速

1. 在「模型管理」找到 **faster-whisper**，分别安装运行库和专用 base 模型。两项合计下载约 216 MiB，不包含在主程序里。在线安装运行库时会从 GitHub 和 PyPI 下载三个文件，分别验证 SHA-256。
2. 在「语音识别」的模型列表选择 **faster-whisper · base**。默认使用 CPU INT8。原版 Whisper 和已有 `.pt` 缓存仍可用，两种格式不能混用。加速模型单独保存在数据目录的 `models/faster-whisper`。
3. 可选 NVIDIA GPU FP16，需要兼容的驱动、CUDA 12 的 cuBLAS 和 cuDNN 9。可在「外部组件」指定可信的 DLL 目录，或用环境变量 `TOOLBOX_CUDA_DIR` 指定多个目录（分号分隔）。应用不会下载驱动或 CUDA 库。GPU 执行失败会自动重试 CPU，并在结果中标明。
4. 加速引擎内置 PyAV 解码，WAV 可直接处理。其他格式仍需 FFprobe 读取时长。与原版共用 TXT、SRT、JSON、历史记录和字幕烧录入口。可分别卸载加速运行库和模型。

**离线安装加速引擎**

以下以稳定版 2.5.0 为例。使用其他版本时，请从对应版本的发布页获取配套 ZIP。将以下三个文件放入同一文件夹，保留原名，在加速运行库中点「导入三个文件」后一起选中。无需解压或手动运行 pip。随后在加速模型中单独导入 [base 模型 ZIP](https://github.com/JerryVon39/toolbox/releases/download/v2.5.0/Toolbox-2.5.0-faster-base-x64.zip)。

- [Toolbox 2.5.0 加速运行库主包](https://github.com/JerryVon39/toolbox/releases/download/v2.5.0/Toolbox-2.5.0-faster-runtime-x64.zip)
- [PyAV 16.1.0 · CPython 3.12 Windows x64](https://files.pythonhosted.org/packages/c8/b9/275df9607f7fb44317ccb1d4be74827185c0d410f52b6e2cd770fe209118/av-16.1.0-cp312-cp312-win_amd64.whl)
- [CTranslate2 4.8.1 · CPython 3.12 Windows x64](https://files.pythonhosted.org/packages/c0/82/0a5f7f2b03b4e10aacb3146715724e1b96bb993cc7d199be28c9825aa120/ctranslate2-4.8.1-cp312-cp312-win_amd64.whl)

### 模型管理

从侧栏或「语音识别」页进入[模型管理](docs/assets/model-manager.png)。启动、浏览模型、选择模型、切换模型和提交转写都不会自动下载。尚未安装所选模型时，转写按钮保持禁用。

1. **准备运行库**。完整构建中的 Core 支持单独安装 CPU 语音运行库。可以直接导入同一次构建提供的 `Toolbox-<版本>-Whisper-runtime-x64.zip`，无需手动解压。在线安装依赖对应版本的 GitHub Release 附件，也可离线导入。Whisper 便携版已包含运行库和 base。
2. **选择模型**。可选 tiny、base、small、medium、turbo 和 large-v3。点「安装」查看预计体积、来源和保存位置，再点「确认下载并安装」。也可以导入对应的 OpenAI 原版 `.pt` 文件。导入和下载都会核对 SHA-256。转写需要另行配置 FFmpeg 和 FFprobe。
3. **继续或取消**。一次处理一项。关闭面板后下载可继续。中断或取消后手动选择「继续下载」，若服务器不支持断点续传，会重新下载。也可清除临时文件。导入本地文件期间请勿刷新或退出程序。

   短暂网络故障会触发自动重试，每个文件最多三次。若提示速度较慢，可继续等待，或取消后检查网络和代理。通过「未完成」筛选找到模型或运行库，再选择「继续下载」或「导入」。确认离线导入会替换该项的下载临时文件。
4. **管理空间**。只允许移除本应用登记的模型副本，内置和外部模型保留。「更换目录」会将模型复制到本地文件夹下的 `Toolbox-Whisper` 子目录，校验通过后切换。原文件保留，确认新目录可用后可自行清理。设置了 `TOOLBOX_WHISPER_DIR` 时以环境变量为准。

### 常见问题

- **FFmpeg 可用，仍无法截帧或转写**。确认同一目录有 `ffprobe.exe`。字幕烧录还需要支持 libass 的构建。
- **扫描 PDF 没有提取出文字**。安装 Tesseract 和所需语言包，在「提取文本」中启用扫描页识别。简体中文需要 `chi_sim`，中英混合还需 `eng`。
- **第一次转写要联网吗？** Whisper 便携版已带 base 模型，配好外部引擎后可离线转写。其他模型可离线导入或手动确认下载。

## 数据与操作

- 源码模式把结果放在仓库的 `output/`。本地构建的 Windows 安装版和便携版默认使用 `%LOCALAPPDATA%\Toolbox`。可通过 `TOOLBOX_DATA_DIR` 指定数据目录。
- 可以按分类查找工具，在顶部按名称、格式或用途筛选，或点「仅看可用」隐藏缺少组件的工具。引擎管理旁的数字表示满足默认组件要求的工具数量。
- 点星标收藏工具，最近收藏的三项会出现在首页。首次打开预设 PDF 合并、图片格式转换和文件校验。可在「我的收藏」逐项取消，也可以全部清空。
- 转写默认自动检测语言。若短录音被识别成其他语言，可在「录音语言」指定中文、英语、日语等。CPU 上建议先用 base，遇到错字可截取一段用 turbo 或 large-v3 对照，未安装的模型请先在模型管理中安装。
- 点击右上角的时钟或工具结果栏的「历史记录」，按日期浏览处理结果。支持按工具、标题或文件名搜索最近 100 条记录，多文件任务可分别下载。删除记录会保留输出文件，删除文件则需要再次确认。
- `Ctrl+K` 搜索工具，`Ctrl+Enter` 提交当前任务，`Esc` 关闭浮层。
- 「取消转换」可停止后台转码。语音识别的「取消等待」会解除当前任务与页面的关联，重新运行会提交新任务。其他工具的「取消等待」让界面恢复操作，已经开始的任务可能继续运行，成品可在历史记录中找回。

[工具操作区](docs/assets/tool-workspace.png) · [历史记录](docs/assets/history.png) · [深色界面](docs/assets/home-dark.png) · [窄窗口界面](docs/assets/home-mobile.png) · [语音识别结果](docs/assets/transcribe-result.png)

## 开发与测试

`toolbox/` 是 Flask 应用，`static/` 和 `templates/` 包含界面，`desktop/` 是 Windows 入口，`scripts/` 和 `installer/` 提供本地构建。

完整回归需要 FFmpeg、FFprobe、Pandoc 和 Tesseract。先生成夹具、运行单元测试并安装界面测试所需的 Playwright。

```powershell
.\.venv\Scripts\python.exe tests/make_fixtures.py
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_unit_hardening.py
.\.venv\Scripts\python.exe -m pip install playwright
.\.venv\Scripts\python.exe -m playwright install chromium
```

完整回归会分别启动隔离服务，使用独立的临时数据目录。可在 PowerShell 中直接从虚拟环境运行。

```powershell
.\.venv\Scripts\python.exe tests/test_api.py
.\.venv\Scripts\python.exe tests/ui_check.py
```

构建便携目录后，可用真实 WebView2 验证端口、文件传输和媒体预览。

```powershell
.\.venv\Scripts\python.exe tests/desktop_check.py dist/Toolbox-Portable-2.5.0-x64
```

测试含 Whisper 和 base 模型的便携版时，可在命令末尾加上 `--speech-sample .\spoken.wav`，用一段清晰的人声录音验证转写、SRT 生成和字幕烧录。

[Windows 回归工作流](.github/workflows/regression.yml)运行单元、API、Playwright 界面测试和桌面启动检查。完整验证范围和跳过项见[测试报告](tests/REPORT.md)。需要可选引擎的用例按测试环境判断是否执行。

[API](docs/API.md) · [界面设计](docs/DESIGN.md) · [本地构建和 Windows 打包](docs/DISTRIBUTION.md) · [第三方依赖与许可](THIRD_PARTY_NOTICES.md)

## 许可证

Toolbox 原创源码和文档采用 [MIT 许可证](LICENSE)，版权归 JerryVon39。外部引擎、Python 依赖和安装器语言文件各自适用相应上游许可。详见[第三方依赖与许可](THIRD_PARTY_NOTICES.md)。
