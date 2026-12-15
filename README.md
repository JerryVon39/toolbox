# Toolbox 工具箱

Toolbox 是一个面向 Windows 的本地多媒体和文档工作台，提供 24 项工具。双击 Toolbox.exe 打开独立的 WebView2 窗口，应用通过 Windows 命名管道调用本地处理功能，无需监听 TCP 端口。源码也可以在浏览器中运行。

**当前源码版本 2.3.2** · [更新记录](CHANGELOG.md) · [工具说明](docs/TOOLS.md) · [Windows 构建指南](docs/DISTRIBUTION.md)

仓库提供源码和构建脚本。标准构建会打包构建机上可用的媒体、文档和 OCR 引擎。使用语音识别时，请安装可选依赖或[构建带 Whisper 的便携版](docs/DISTRIBUTION.md#2-构建便携版开发者)。

![Toolbox 首页](docs/assets/home-light.png)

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

需要 Windows 和 Python 3.10+。在仓库根目录打开 PowerShell，创建虚拟环境并启动。

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

源码模式默认打开 [http://127.0.0.1:5000](http://127.0.0.1:5000)。端口已被占用时，可用 `app.py --port 5055` 指定端口。`run.bat` 也可以启动源码模式。

按需安装外部引擎，让 `ffmpeg`、`ffprobe`、`pandoc` 或 `tesseract` 在 `PATH` 中可用。首页会显示引擎状态。

| 组件 | 用途 | 获取方式 |
| --- | --- | --- |
| FFmpeg 与 FFprobe | 音视频处理、字幕烧录、读取媒体信息 | [FFmpeg 下载](https://ffmpeg.org/download.html) |
| Pandoc | 文档转换 | [Pandoc 安装](https://pandoc.org/installing.html) |
| Tesseract 和语言数据 | 图片文字识别 | [Tesseract 安装](https://tesseract-ocr.github.io/tessdoc/Installation.html) |
| Whisper | 语音识别，可选。首次使用未缓存的模型时会下载到本机 | [语音识别依赖清单](requirements-whisper.txt) |

使用语音识别前，在同一个虚拟环境中执行 `.\.venv\Scripts\python.exe -m pip install -r requirements-whisper.txt`，然后重启 Toolbox。语音识别还需要 FFmpeg 和 FFprobe。

## 数据与操作

- 源码模式把结果放在仓库的 `output/`。本地构建的 Windows 安装版和便携版默认使用 `%LOCALAPPDATA%\Toolbox`。可通过 `TOOLBOX_DATA_DIR` 指定数据目录。
- 右上角的历史记录可找回已处理的文件，侧栏存储管理可以查看占用和清理输出。
- `Ctrl+K` 搜索工具，`Ctrl+Enter` 提交当前任务，`Esc` 关闭浮层。
- 「取消转换」可停止后台转码。语音识别的「取消等待」会解除当前任务与页面的关联，重新运行会提交新任务。其他工具的「取消等待」让界面恢复操作，已经开始的任务可能继续运行，成品可在历史记录中找回。

[深色界面](docs/assets/home-dark.png) · [窄窗口界面](docs/assets/home-mobile.png) · [语音识别结果](docs/assets/transcribe-result.png)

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
.\.venv\Scripts\python.exe tests/desktop_check.py dist/Toolbox-Portable-2.3.2-x64
```

测试含 Whisper 和 base 模型的便携版时，可在命令末尾加上 `--speech-sample .\spoken.wav`，用一段清晰的人声录音验证转写、SRT 生成和字幕烧录。

[Windows 回归工作流](.github/workflows/regression.yml)运行单元、API、Playwright 界面测试和桌面启动检查。完整验证范围和跳过项见[测试报告](tests/REPORT.md)。需要可选引擎的用例按测试环境判断是否执行。

[API](docs/API.md) · [界面设计](docs/DESIGN.md) · [本地构建和 Windows 打包](docs/DISTRIBUTION.md) · [第三方依赖与许可](THIRD_PARTY_NOTICES.md)

## 许可证

Toolbox 原创源码和文档采用 [MIT 许可证](LICENSE)，版权归 JerryVon39。外部引擎、Python 依赖和安装器语言文件各自适用相应上游许可。详见[第三方依赖与许可](THIRD_PARTY_NOTICES.md)。
