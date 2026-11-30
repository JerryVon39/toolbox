# Toolbox 工具箱

Toolbox 是一个面向 Windows 的本地多媒体和文档工作台，提供 23 项工具。C# 桌面入口使用 WebView2，界面由 Flask 和原生 JavaScript 提供。源码模式可以直接在浏览器中使用。

![Toolbox 首页](docs/assets/home-light.png)

## 功能

| 分组 | 工具 |
| --- | --- |
| 语音 | 本地 Whisper 语音识别，导出 TXT、SRT 和 JSON |
| 音视频 | 格式转换、音频裁剪、变速变调、视频转 GIF、视频截帧、字幕烧录、ASS/SSA 转 SRT |
| 文档 | 文档转换、OCR、PDF 合并、拆分、提取文本和压缩 |
| 图片 | 格式转换、缩放、图片合成 PDF |
| 文本与工具 | 文本编码转换、CSV 转 JSON、JSON 转 CSV、二维码生成、文件校验和 Markdown 预览 |

转写或转换得到的 SRT 可以直接送到字幕烧录工具。视频转码保留多条音轨。图片缩放支持 GIF、APNG 和动图 WebP。可用格式、参数和输出位置见[工具说明](docs/TOOLS.md)。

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
- 「取消等待」会立即让界面恢复操作。已经开始的处理可能继续在后台运行，完成后的文件可从历史记录找回。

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

使用虚拟环境时，先在一个 PowerShell 窗口启动临时测试服务，避免测试写入日常使用的数据目录。

```powershell
$qaData = Join-Path ([IO.Path]::GetTempPath()) ("toolbox-qa-" + [Guid]::NewGuid())
.\.venv\Scripts\python.exe app.py --port 5099 --no-browser --data-dir $qaData
```

在另一个 PowerShell 窗口运行测试，完成后在服务窗口按 `Ctrl+C`。

```powershell
.\.venv\Scripts\python.exe tests/test_api.py --base http://127.0.0.1:5099
.\.venv\Scripts\python.exe tests/ui_check.py --base http://127.0.0.1:5099
```

通过 `--base` 连接时，需要直接检查服务数据目录的 API 用例会跳过。要运行这些用例，可用已安装项目依赖的非虚拟环境 Python 执行 `py tests/test_api.py`，由脚本启动隔离服务。

[API](docs/API.md) · [界面设计](docs/DESIGN.md) · [本地构建和 Windows 打包](docs/DISTRIBUTION.md) · [第三方依赖与许可](THIRD_PARTY_NOTICES.md)

## 许可证

Toolbox 原创源码和文档采用 [MIT 许可证](LICENSE)，版权归 JerryVon39。外部引擎、Python 依赖和安装器语言文件各自适用相应上游许可。详见[第三方依赖与许可](THIRD_PARTY_NOTICES.md)。
