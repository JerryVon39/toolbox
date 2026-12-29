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
| 语音 | 本地 Whisper、faster-whisper 和 Qwen3-ASR 语音识别，批量转写、字幕校订与导出 |
| 音视频 | 格式转换、音频裁剪、变速变调、视频转 GIF、视频截帧、字幕烧录、ASS/SSA、WebVTT 与 SRT 转换 |
| 文档 | 文档转换、OCR、PDF 合并、拆分、页面管理、提取文本和压缩 |
| 图片 | 格式转换、缩放、图片合成 PDF |
| 文本与工具 | 文本编码转换、CSV 转 JSON、JSON 转 CSV、二维码生成、文件校验和 Markdown 预览 |

转写或转换得到的字幕可以直接用于烧录。烧录支持 SRT、ASS、SSA 和时间偏移，字幕转换支持 SRT 转 ASS。视频转码和字幕烧录均保留多条音轨。图片缩放支持 GIF、APNG 和动图 WebP。可用格式、参数和输出位置见[工具说明](docs/TOOLS.md)。

### 2.9.1 · 批量媒体预检

[下载 2.9.1](https://github.com/JerryVon39/toolbox/releases/tag/v2.9.1) · [完整更新记录](CHANGELOG.md)

「格式转换」支持 **2–20 个文件批量预检**。多选文件、选好输出格式后，可按需要选择以下操作。预检需要 FFprobe。

| 想做什么 | 操作 |
| --- | --- |
| 先看哪些文件能转 | 点「批量预检」。只生成报告，不启动转换。可展开各项查看轨道，改格式时复用摘要 |
| 只处理没有提示的项目 | 在报告里点「只选无风险项」，再点「开始转换」。下载编号保留原顺序 |
| 处理大文件，尽量只读一次 | 直接勾选「转换前逐项预检，遇到风险暂停确认」，点「开始转换」。每次只检查队首文件，风险项等待确认或跳过 |
| 按原方式直接转换 | 不生成报告、不勾选逐项预检，直接开始 |

整批报告不保留源文件副本，开始时会重新读取所选文件。打开报告会自动勾选逐项预检，无法转换和检查失败的项目默认不提交。任务查询中断后可继续查询，提交状态未知时请先到任务中心核对。[整批报告](docs/assets/batch-291-overview.png) · [逐项确认](docs/assets/batch-291-confirm.png) · [推送前复验](tests/REPORT.md#27-toolbox-291-推送前复验)

### 2.9.0

在「格式转换」选择**一个文件**，选好输出格式，再点「转换前预检」。可以先查看将保留、转码、省略或需要进一步确认的轨道与附件，再决定是否开始转换。[预检示例](docs/assets/preflight-overview.png) · [验收记录](tests/REPORT.md#25-toolbox-290)

- 修改格式、音轨、裁剪区间、压缩预设或分辨率，预检会自动更新。选段条显示计划截取的范围。若视频有旋转信息，按实际显示方向估算输出尺寸。
- 提取音频时，自动模式优先选默认音轨，其次比较声道数，条件相同选靠前的一条。若目标音轨起点较晚，面板会提示时间差。也可展开「裁剪、音轨与视频压缩」自行选轨。
- 预检需要 FFprobe，不产生任务、历史和成品。首次检查时在本机保留一份临时副本，改设置无需重传。开始转换时会使用这份副本，即使原文件随后有改动。要使用修改后的版本，请重新选择文件。关闭预检、更换文件或离开工具会释放未提交的副本，空闲 10 分钟后自动失效。
- 遇到无法执行的设置，请按提示改选格式、音轨或裁剪区间。关键帧位置和精确裁剪后的字幕内容需要实际处理才能确定。仍可跳过预检直接转换。多选文件沿用原有顺序队列。

### 2.8.1

本次更新覆盖[上一轮审查的 12–22 项](docs/UPDATE_REVIEW_2.8.0.md#操作与恢复)。[完整验收记录](tests/REPORT.md#24-toolbox-281)

- **找回任务**。任务中心会标记部分或全部结果已删除。可打开剩余文件，或重选源文件重新处理。烧录重试时可以替换已删除的字幕，包括 WebVTT。
- **批量操作**。文件校验刷新后保留已有摘要，未完成项可重选。批量转码和转写下载会添加序号，例如 `01-会议.srt`、`02-会议.srt`。内部文件名仍然唯一。
- **转写和校订**。选择「自动」会优先使用可用的原版 Whisper，其次是 faster-whisper 和 Qwen。手选模型不会被替换。字幕搜索会同步更新编辑框，两个 SRT 下载入口都使用同一个成品。
- **文件选择和上限**。当系统未识别 MKV 等格式时，可凭扩展名选择或拖入。一次提交的文件合计上限为 500 MiB，合并 PDF 等工具显示本次总量，顺序队列按单项校验。各工具仍有自己的格式和大小要求。
- **工作台**。长表单的操作按钮位于输入区顶部。修改 Markdown 后旧预览会标记为过期，按 Ctrl+Enter 或点击「渲染预览」更新。

### 2.8.0 RC5

RC5 修复了输出清理范围、桌面上传取消、组件卸载和视频字幕时间问题。[查看验收记录](tests/REPORT.md#23-toolbox-280-rc5)

- 清理成品只处理本次预览中未变化的文件。取消任务时等待实际状态，已开始保存的成果仍会保留。
- 精确裁剪会截断边界字幕并重置时间。不能可靠处理的轨道默认停止，可明确允许省略。批量转换后可逐项查看提示。
- 单文件转换、转写或校验完成后，新选文件默认替换。使用「追加到批次」可把原文件一起重做。
- 二维码和 Markdown 正文默认只在当前页面会话保留。需要跨次恢复时勾选「记住正文」。关闭该选项或点击「清除已存正文」后，请确认清除成功。已生成的二维码文件需另行管理。
- 旧编码存在多种解读时会显示对照。校订字幕前可选「原文件编码」，烧录本地字幕可选「本地字幕编码」。

- 语音识别页新增 **Qwen3-ASR · 0.6B**。仅需文字时选择纯文本，需要校订、烧录或导出 SRT 时选择文字和字幕。
- 通过模型管理按需安装运行库、识别权重、对齐权重和 NVIDIA 加速组件。两种桌面版都支持，默认不会下载模型。[安装与使用](docs/QWEN_DESKTOP.md)
- 保留 2.7 的批量处理与媒体工具。

### 2.7.0 既有功能

- **裁剪、选轨和压缩**。在「格式转换」选择单个文件，展开「裁剪、音轨与视频压缩」。可按秒输入时间或播放到目标位置标记起止点。精确裁剪会重新编码，快速裁剪要求原容器为 MP4、MKV 或 MOV 且同格式输出，起点可能提前。选择音频输出后点击「读取音轨」，即可指定要提取的音轨。
- **WebVTT**。在「字幕格式转换」选择将 SRT 转为 WebVTT，或上传 VTT 转为 SRT。可直接校订、预览并烧录。复杂样式、说话人标记和定位可能丢失，请保留原件。
- **批量文件校验**。多选文件后逐个计算 MD5 和 SHA-256，可复制摘要或导出 UTF-8 JSON 清单。清单按序号区分同名文件，包含失败与跳过原因。
- **批量语音识别**。最多选择 20 段录音，固定引擎、设备、语言和识别方式后依次处理。可逐条校订或下载，选择「打包成功项」生成 ZIP。静音只导出诊断 JSON。请在刷新前保存草稿，未上传的文件需重选。

### 任务与字幕

- **任务中心**。点击顶栏的列表图标，查看转写、音视频转换、视频转 GIF 和字幕烧录。任务提交后可选「留在后台，提交新任务」。同一时间只进行一次语音推理，其他录音会排队。返回工作台或刷新页面后可以从任务中心找回已提交的任务。
- **字幕校订**。在转写结果、历史记录中点「校订字幕」，也可在「字幕格式转换」打开本地 SRT 或 VTT。查找字幕，选择条目修改起止时间和文字。拆分前将光标放在分界处。可选择本地音视频试听。另存生成新的 SRT，保留原件，支持下载或直接烧录。切换工具时保留未保存草稿，刷新或退出会清空草稿。
- **批量转换**。格式转换一次可选 20 个文件，同一批次使用相同输出格式，按顺序上传和转换。可取消当前项、停止后续、重选文件或只重试失败项。保持窗口开启即可切换工具。刷新后，尚未上传的文件需重选。

PDF 页面管理支持缩略图预览、重排、旋转和删页，切换工具时保留草稿。提取文本时，可对没有文字层的页面启用 OCR。CSV 转换可选择分隔符和单元格格式，导出时可选 Excel 适用的 UTF-8 BOM。

图片格式转换和缩放支持最多 20 张依次处理。切换工具时保留当前标签页的队列和失败原因，可用键盘或触屏排序，并将成功结果一键下载为 ZIP。

## 从源码运行

当前源码版本为 **2.9.1**，构建步骤见 [Windows 构建指南](docs/DISTRIBUTION.md)。需要 Windows 和 Python 3.10+。在仓库根目录打开 PowerShell，创建虚拟环境并启动。

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

源码模式默认打开 [http://127.0.0.1:5000](http://127.0.0.1:5000)。端口已被占用时，可用 `app.py --port 5055` 指定端口。显式端口优先于 `TOOLBOX_PORT`，可用范围为 1–65535。桌面命名管道不使用此变量。`run.bat` 也可以启动源码模式。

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

   大文件持续慢速且服务器支持分段时，应用会尝试最多四路下载。界面显示「分段下载中」，进度按写入顺序更新。服务器或代理限制总带宽时，速度可能没有提升。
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
- Whisper 默认整段识别。录音中不同语言交替出现且有明显停顿时，可在「识别方式」选「按停顿分段」，并将「录音语言」设为「自动检测」。手动指定的语言会用于所有段落。分段可能更慢，短句也可能误判语言。自然夹杂的短句建议先用整段识别。若时间戳不完整，应用会保留正文并提示核对字幕。
- 点击右上角的时钟或工具结果栏的「历史记录」，按日期浏览处理结果。支持按工具、标题或文件名搜索最近 100 条记录，多文件任务可分别下载。删除记录会保留输出文件，删除文件则需要再次确认。
- `Ctrl+K` 搜索工具，`Ctrl+Enter` 提交当前任务，`Esc` 关闭浮层。
- 「取消转写」和媒体任务的取消操作会请求后端停止。清理完成后才显示已取消。已开始保存时会保留成品。失败或已取消的任务可在任务中心按原参数重试，刷新后需要重新选择本地文件。任务只在服务运行期间保留，已结束任务最多保留 1 小时。长期查找成品请使用历史记录。

[工具操作区](docs/assets/tool-workspace.png) · [历史记录](docs/assets/history.png) · [深色界面](docs/assets/home-dark.png) · [窄窗口界面](docs/assets/home-mobile.png) · [语音识别结果](docs/assets/transcribe-result.png)

## 开发与测试

[后续更新计划](docs/ROADMAP.md)汇总各版待办、实施顺序和验收条件。已完成的改动见[更新记录](CHANGELOG.md)。

`toolbox/` 是 Flask 应用，`static/` 和 `templates/` 包含界面，`desktop/` 是 Windows 入口，`scripts/` 和 `installer/` 提供本地构建。

完整回归需要 FFmpeg、FFprobe、Pandoc 和 Tesseract。先生成夹具、运行单元测试并安装界面测试所需的 Playwright。

```powershell
.\.venv\Scripts\python.exe tests/make_fixtures.py
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"
.\.venv\Scripts\python.exe -m pip install playwright
.\.venv\Scripts\python.exe -m playwright install chromium
```

如需同时验证转写字幕烧录，可设置环境变量 `TOOLBOX_TEST_SPEECH_WAV` 指向一段本地英语 PCM WAV，并提前准备 Whisper base。完整回归会分别启动隔离服务，使用独立的临时数据目录。可在 PowerShell 中直接从虚拟环境运行。

```powershell
.\.venv\Scripts\python.exe tests/test_api.py
.\.venv\Scripts\python.exe tests/ui_check.py
```

构建便携目录后，可用真实 WebView2 验证端口、文件传输和媒体预览。

```powershell
.\.venv\Scripts\python.exe tests/desktop_check.py dist/Toolbox-Portable-2.9.1-x64
.\.venv\Scripts\python.exe tests/desktop_preflight_check.py dist/Toolbox-Portable-2.9.1-x64 --upload-mib 500
.\.venv\Scripts\python.exe tests/desktop_batch_preflight_check.py dist/Toolbox-Portable-2.9.1-x64
```

测试含 Whisper 和 base 模型的便携版时，可在命令末尾加上 `--speech-sample .\spoken.wav`，用一段清晰的人声录音验证转写、SRT 生成和字幕烧录。

[Windows 回归工作流](.github/workflows/regression.yml)运行单元、API、Playwright 界面测试和桌面启动检查。完整验证范围和跳过项见[测试报告](tests/REPORT.md)。需要可选引擎的用例按测试环境判断是否执行。

[API](docs/API.md) · [界面设计](docs/DESIGN.md) · [本地构建和 Windows 打包](docs/DISTRIBUTION.md) · [第三方依赖与许可](THIRD_PARTY_NOTICES.md)

## 许可证

Toolbox 原创源码和文档采用 [MIT 许可证](LICENSE)，版权归 JerryVon39。外部引擎、Python 依赖和安装器语言文件各自适用相应上游许可。详见[第三方依赖与许可](THIRD_PARTY_NOTICES.md)。
