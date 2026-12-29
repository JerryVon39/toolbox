# 第三方依赖与许可

本文件说明 Toolbox 源码如何使用第三方组件。许可证列以所用版本的上游文件为准。依赖的传递组件与本地构建生成的 Windows 二进制也可能附有独立的版权和许可声明。

## Python 依赖

三份 `requirements*.txt` 分别列出日常运行、可选桌面启动和语音识别依赖。以下为直接依赖。

| 组件 | 主要用途 | 上游许可证 |
| --- | --- | --- |
| Flask | 本机 HTTP 服务和页面 | [BSD-3-Clause](https://github.com/pallets/flask/blob/main/LICENSE.txt) |
| pypdf | PDF 合并、拆分和压缩 | [BSD-3-Clause](https://github.com/py-pdf/pypdf/blob/main/LICENSE) |
| pdfplumber | PDF 文本提取 | [MIT](https://github.com/jsvine/pdfplumber/blob/stable/LICENSE.txt) |
| pypdfium2 / PDFium | PDF 页面缩略图 | [pypdfium2 许可和 PDFium 第三方声明](https://github.com/pypdfium2-team/pypdfium2/tree/main/licenses) |
| Pillow | 图片及动图处理 | [MIT-CMU](https://pillow.readthedocs.io/en/stable/about.html#license) |
| pytesseract | 旧版依赖，复用旧运行时时可能随包保留。当前 OCR 直接调用 Tesseract | [Apache-2.0](https://github.com/madmaze/pytesseract/blob/master/LICENSE) |
| Python-Markdown | Markdown 预览 | [BSD-3-Clause](https://github.com/Python-Markdown/markdown/blob/master/LICENSE.md) |
| openpyxl | 项目运行依赖清单中的电子表格库 | [MIT](https://openpyxl.readthedocs.io/en/stable/) |
| qrcode | 生成二维码 | [BSD-3-Clause](https://github.com/lincolnloop/python-qrcode/blob/main/LICENSE) |
| Waitress | 可选桌面启动器的 WSGI 服务 | [ZPL-2.1](https://github.com/Pylons/waitress/blob/main/LICENSE.txt) |
| pystray | Python 启动器的可选托盘功能 | [LGPL 3.0](https://github.com/moses-palmer/pystray) |
| OpenAI Whisper | 可选本地转写库和模型 | [MIT，含上游模型权重](https://github.com/openai/whisper#license) |

开发测试使用 [Playwright](https://github.com/microsoft/playwright-python/blob/main/LICENSE)。一键测试脚本使用 [Node.js](https://github.com/nodejs/node/blob/main/LICENSE) 检查 JavaScript 语法。

## 可选 Qwen 语音组件

2.9.1 的 Core 和 Whisper 仅包含调用代码与下载清单。选择 Qwen 后，须在模型管理确认安装或导入。[Qwen3-ASR 0.6B](https://huggingface.co/Qwen/Qwen3-ASR-0.6B) 和 [Qwen3-ForcedAligner 0.6B](https://huggingface.co/Qwen/Qwen3-ForcedAligner-0.6B) 的模型卡标注 Apache-2.0，固定版本及文件摘要见 [权重清单](toolbox/qwen-assets.json)。

[CPU 运行库](toolbox/qwen-runtime.json)从 PyPI 获取原始 wheel，用于本机离线推理。包含 qwen-asr、Transformers、PyTorch、NumPy、SciPy、faster-whisper、CTranslate2、PyAV 等，保留各 wheel 内附的许可和声明。可选 [CUDA 版 PyTorch](toolbox/qwen-cuda.json) 来自 PyTorch 官方下载站，包含独立许可的 NVIDIA 组件。权重和 wheel 不随本项目的公开附件再分发。

## 外部引擎与 Windows 构建

| 组件 | 集成方式 | 许可证与条款 |
| --- | --- | --- |
| FFmpeg 与 FFprobe | 作为独立命令行进程运行 | 上游基础许可证为 LGPL，具体发行构建可能适用 GPL 和额外组件条款。参见 [FFmpeg 许可说明](https://ffmpeg.org/legal.html) |
| Pandoc | 作为独立命令行进程运行 | [GPL-2.0-or-later](https://pandoc.org/MANUAL.html#authors) |
| Tesseract 和 OCR 语言数据 | 作为外部程序和本地数据使用 | [Tesseract Apache-2.0](https://github.com/tesseract-ocr/tesseract/blob/main/LICENSE) · [tessdata_fast Apache-2.0](https://github.com/tesseract-ocr/tessdata_fast/blob/main/LICENSE) |
| CPython | 源码解释器，或者本地打包时的运行时 | [Python 官方许可说明](https://docs.python.org/3/license.html) · [python-build-standalone](https://github.com/astral-sh/python-build-standalone) |
| WebView2 | Windows 桌面窗口，构建时获取 SDK，运行时使用 Microsoft WebView2 Runtime | [SDK 包](https://www.nuget.org/packages/Microsoft.Web.WebView2)和 [Runtime 分发说明](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/distribution)。构建脚本随本地 Windows 包附带 SDK 的 `LICENSE.txt` 和 `NOTICE.txt` |
| Inno Setup | 生成 Windows 安装包 | [Inno Setup 许可证](https://jrsoftware.org/files/is/license.txt) |

## 仓库随附的简体中文翻译

[`installer/ChineseSimplified.isl`](installer/ChineseSimplified.isl) 随源码分发，保留原文件头中的著作权信息和上游地址。维护者为 Zhenghan Yang，随附 [翻译项目的 MIT 声明](installer/ChineseSimplified.LICENSE.txt)。[上游翻译项目](https://github.com/kira-96/Inno-Setup-Chinese-Simplified-Translation) · [Inno Setup 官方翻译列表](https://jrsoftware.org/inno-setup/translations)

## 源码与二进制发布范围

首次 GitHub 发布范围为 Toolbox 源码及其文档。引擎可执行文件、Python 和 WebView2 二进制、Whisper 权重、测试夹具、用户文件以及安装包均通过上游获取或在本地生成。

如需公开发布 Windows 安装包或便携包，应按实际构建清点文件，保留应附带的许可和版权声明，并提供适用许可证要求的对应源码。当前本地打包的 FFmpeg 启用了 GPL 和 version3，应以该构建的确切版本、编译选项和随附第三方库为准。详见[发布准备](docs/OPEN_SOURCE.md)。

## 按需获取的 Windows x64 组件

公开构建不附带以下外部工具。仅在用户确认后按[固定版本与 SHA-256 清单](toolbox/component_catalog.py)从上游获取，或从本机导入。向第三方再分发这些文件时，仍需核对各构建所含依赖、版权声明和对应源码义务。

- [Gyan FFmpeg essentials](https://www.gyan.dev/ffmpeg/builds/) 包含 FFmpeg 和 FFprobe，按该构建的 GPL 条款使用。
- [Pandoc Windows ZIP](https://pandoc.org/installing.html) 用于文档转换，见 [Pandoc 许可](https://github.com/jgm/pandoc/blob/main/COPYRIGHT)。
- [Tesseract 5.5.3](https://github.com/tesseract-ocr/tesseract/releases/tag/5.5.3) 与 [tessdata_fast 4.1.0](https://github.com/tesseract-ocr/tessdata_fast/tree/4.1.0) 分别获取。安装器中的动态库另有各自的许可证。
- [7-Zip 许可说明](https://www.7-zip.org/license.txt) 涵盖 LGPL、BSD 等条款及 unRAR 限制。仅在提取 OCR 程序时临时使用，不执行 MSI 安装。

## 可选语音加速附件

- [faster-whisper](https://github.com/SYSTRAN/faster-whisper) 通过 [CTranslate2](https://github.com/OpenNMT/CTranslate2) 执行本地推理。运行库 Python 版本清单见 [requirements-faster-whisper.txt](requirements-faster-whisper.txt)。PyAV、FFmpeg 动态库、ONNX Runtime 等仍适用各自的授权与第三方声明。
- [Systran/faster-whisper-base](https://huggingface.co/Systran/faster-whisper-base/tree/ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66) 是独立的多语言模型附件，保留 [OpenAI Whisper MIT 声明](https://github.com/openai/whisper/blob/main/LICENSE)。
- 加速运行库附件不含 PyAV、CTranslate2 或其原生库。用户确认安装时，应用从 PyPI 直接获取 [PyAV 16.1.0](https://pypi.org/project/av/16.1.0/) 与 [CTranslate2 4.8.1](https://pypi.org/project/ctranslate2/4.8.1/) 的 Windows x64 wheel，或由用户离线提供。各文件沿用上游授权。GPU 还需本机提供兼容的 NVIDIA 库。
