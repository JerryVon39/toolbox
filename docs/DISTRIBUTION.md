# 分发与部署（Windows）

本文说明「多媒体工具箱」的三种交付形态、构建流程、数据目录与合规注意事项。
面向两类读者：**只想用**的人看第 1 节；**要构建/发布**的人看第 2 节以后。

---

## 1. 使用方式

从 [GitHub 稳定版](https://github.com/JerryVon39/toolbox/releases/latest) 下载时，文件名带 Core 或 Whisper。公开版均不附带外部引擎，可在组件管理中按需安装。缺少 WebView2 时需联网补装。下文未标注版本类型的文件名对应开发者本地标准构建。

### 1.1 安装包（推荐给普通用户）

1. 下载 `Toolbox-Setup-<版本>-x64.exe`，双击安装（**无需管理员权限**，装到当前用户目录）。
2. 安装器检查 Microsoft Edge WebView2 Runtime。缺少时调用随包提供的离线安装程序或联网引导程序。如果当前网络需要代理，请确认安装账户的 Windows 系统代理可以访问微软的下载服务。若联网安装长时间未完成，等当前安装程序退出后，按下文离线流程先安装 Microsoft Evergreen Standalone Installer（x64），再运行 Toolbox 安装包。不要同时启动多个安装程序。
3. 从开始菜单、桌面快捷方式或 `Toolbox.exe` 打开独立工作台。关闭窗口后任务可以在托盘继续，从托盘菜单选择「退出 Toolbox」会关闭工作台。

- 安装位置：`%LOCALAPPDATA%\Programs\Toolbox`
- 用户数据（输出文件、历史、日志、模型、工作台偏好）：`%LOCALAPPDATA%\Toolbox`
- 卸载默认**保留数据**。可按类别勾选清理范围，删除输出需要额外确认。便携版从「模型管理 → 清理本机数据」进入。
- **升级前请先保存草稿，等待任务完成并从托盘退出。** 正在运行的 2.9.1 会在任务未完成时拒绝维护。用户拒绝丢弃修改时，本版卸载器会中止。静默卸载遇到未保存的修改时会返回失败，处理后可重试。从旧版升级时，退出行为取决于旧宿主。

### 1.2 便携版（免安装）

1. 完整解压 `Toolbox-<版本>-portable-x64.zip`。
2. 双击 `Toolbox.exe` 启动。缺少 WebView2 时，首次运行会询问是否安装。包内有离线安装程序时优先使用它。用 `stop.cmd` 停止程序，或用 `Toolbox-debug.cmd` 查看调试输出。
3. 数据写在 `%LOCALAPPDATA%\Toolbox`（不污染便携目录）；如需完全绿色，可在启动前设置 `TOOLBOX_DATA_DIR=<便携目录>\data`。

### 1.3 源码运行（开发者/本机使用，保持原方式）

```bash
py -m pip install -r requirements.txt
py app.py                    # http://127.0.0.1:5000，自动打开浏览器
py app.py --port 5055 --no-browser --debug
```

或双击 `run.bat`。源码模式下数据目录就是仓库内的 `output/`、`uploads/`，与旧版完全一致；`tests/` 的用法也不变。

### 1.4 离线电脑

1. 在有网络的电脑下载 Toolbox 和 Microsoft 的 **Evergreen Standalone Installer（x64）**。在离线电脑先运行 WebView2 安装程序，再安装或启动 Toolbox。带离线运行时的定制包也可以直接补装。 [Microsoft WebView2 下载](https://developer.microsoft.com/en-us/microsoft-edge/webview2/#download-section)
2. 需要语音识别时，先准备带 Whisper 运行库的包。可以在联网电脑下载所需模型，再将 `.pt` 文件复制到语音识别页面显示的模型目录。默认目录为 `%LOCALAPPDATA%\Toolbox\models\whisper`。
3. 语音识别页面显示每个模型的缓存状态、下载大小和磁盘剩余空间。已有模型经过校验后可离线转写，联网下载时会显示收到的数据量。

---

## 2. 构建便携版（开发者）

前置环境包括 Windows 10/11 x64、Python 3.10+（本机 `py`）、PowerShell 5.1 或更新版本，以及首次下载 Python、WebView2 SDK 和运行时引导程序所需的网络连接。首次构建安装包前安装 Inno Setup（见第 3 节）。

```powershell
# 推荐：一键构建便携版 + 安装包（会先自动修正脚本编码）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-release.ps1

# 带签名校验的 Microsoft WebView2 离线安装程序
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-release.ps1 -OfflineWebViewInstaller C:\downloads\MicrosoftEdgeWebView2RuntimeInstallerX64.exe

# 只构建便携版
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-portable.ps1
# 快速迭代（跳过压缩）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-portable.ps1 -SkipZip
# 指定本机 Python 作为运行时（离线构建）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-portable.ps1 -RuntimePython C:\portable-python
# 带 AI 语音识别（体积 +0.8~2.5 GB）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-portable.ps1 -IncludeWhisper -WhisperModels "base"
```

构建前可将 `TOOLBOX_WHISPER_DIR` 指向本地模型缓存目录。构建脚本只复制指定模型，并通过 Whisper 校验模型文件。模型缺失或校验不通过时，Whisper 会尝试重新下载。

缺少 Inno Setup 或所请求的发行包未生成时，一键构建会返回失败。仅构建便携版时可加 `-SkipInstaller`。

如需随包提供 WebView2 离线安装程序，构建便携目录时传入 `-OfflineWebViewInstaller <Microsoft 离线安装程序路径>`。构建会校验 Microsoft 签名。使用该目录构建的安装程序也会优先从包内补装运行时。

> **脚本编码注意**：含中文的 `.ps1/.iss` 使用 UTF-8 BOM，`.bat/.cmd` 使用无 BOM 的 UTF-8。请保留 PowerShell 脚本的 BOM，否则 Windows PowerShell 5.1 会把中文按 ANSI 解析而产生假的语法错误。部分编辑器/AI 工具保存时会丢 BOM——改过脚本后先跑 `scripts/normalize-encodings.ps1`（`build-release.ps1` 会自动执行）。

产物：

```
dist/Toolbox-Portable-<版本>-x64/     # 便携目录（可直接运行）
dist/Toolbox-<版本>-portable-x64.zip  # 分发包
dist/build-report.json                # 版本、体积、各引擎检测结果
```

构建脚本做的事（详见 `scripts/build-portable.ps1` 顶部注释）：

1. 修正 `.ps1/.iss/.cmd/.bat` 编码（UTF-8 BOM + CRLF，避免 PowerShell 5.1 把中文误读成 ANSI）；
2. 解析 `toolbox/config.py` 的 `VERSION`；
3. 复制 `app.py` / `launcher.py` / `toolbox/` / `static/` / `templates/`（**不复制 docs/**，内部设计文档不属于交付物）；
4. 下载 [python-build-standalone](https://github.com/astral-sh/python-build-standalone) 的 Windows x64 运行时（约 20–30 MB）解压到 `runtime/`；下载缓存于 `dist/.cache/`，重复构建不会重复下载；
5. `runtime\python.exe -m pip install -r requirements.txt -r requirements-desktop.txt`（可选追加 `requirements-whisper.txt`）；无控制台入口为 `runtime\pythonw.exe`；
6. 从本机 PATH 复制 `ffmpeg.exe` / `ffprobe.exe` / `pandoc.exe` / `tesseract.exe` 到 `bin\`；Tesseract 语言包只保留 `eng/chi_sim/chi_tra/jpn/kor/osd`，缺失/损坏（<100 KB）的自动从 [tessdata_fast](https://github.com/tesseract-ocr/tessdata_fast) 下载（jsDelivr 优先、GitHub 兜底，缓存于 `dist/.cache/tessdata/`）。UI 提供的 5 种语言必须齐全，否则对应 OCR 选项会 400；
7. **瘦身运行时**：删除 `*.pdb`、`pip`、`pip-*.dist-info`、`venv`、`tcl`、`tkinter`、`include/libs` 等（约省 100 MB 解压体积；必须在依赖安装之后执行）；
8. 编译独立的 `Toolbox.exe`，复制 WebView2 SDK 和引导程序，生成启动脚本、图标和 `README-使用说明.txt`；
9. 冒烟测试：以 `TOOLBOX_DATA_DIR=<临时目录>` 启动打包结果，检查 `/api/health` 与 `/api/capabilities` 返回；
10. **源码一致性校验**：逐文件 SHA256 对比 stage 与仓库源码（防止复用旧 stage 导致交付旧代码，这正是 2.1.0 包内 `subprocess_utils.py`/`registry.js` 旧版缺陷的根因）；
11. 压缩 zip（`-SkipZip` 可跳过；条目名统一 `/` 以兼容跨平台解压）。

## 3. 构建安装包（开发者）

```powershell
# 首次：用户级安装 Inno Setup 6（无需管理员，已装过会跳过）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/install-inno.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-installer.ps1
```

- 需要 [Inno Setup 6](https://jrsoftware.org/isdl.php)（`ISCC.exe` 在 PATH、默认安装位置或 `%LOCALAPPDATA%\Programs\Inno Setup 6` 即可；未安装时构建安装包会失败，可通过 -SkipInstaller 仅构建便携版）。
- 脚本把 `dist\Toolbox-Portable-<版本>-x64` 编译为 `dist\Toolbox-Setup-<版本>-x64.exe`（中文/英文双语安装界面）。
- 安装包配置在 `installer/toolbox.iss`：per-user 安装、可选桌面/开机启动、交互卸载可选清理，静默卸载与覆盖升级保留数据目录。中文语言文件为 `installer/ChineseSimplified.isl`。
- 支持静默安装/卸载（用于自动化验证）：`Toolbox-Setup-<版本>-x64.exe /VERYSILENT /CURRENTUSER`；卸载 `%LOCALAPPDATA%\Programs\Toolbox\unins000.exe /VERYSILENT`。静默模式不弹任何确认框（`CurUninstallStepChanged` 里只允许用 `UninstallSilent` 判断，**不能用 `WizardSilent`**，后者在卸载脚本中运行时会报 fatal）。

### 发布前检查清单

- [ ] `py tests/test_api.py` 与 `py tests/ui_check.py` 全绿
- [ ] 便携版冒烟测试通过（构建脚本自动做；也可手动双击验证）
- [ ] 版本号已更新（`toolbox/config.py: VERSION`）
- [ ] 在**干净环境**验证：用 Windows Sandbox / 另一台电脑、无 Python、无 ffmpeg
- [ ] 体积在预期内（基础包约 250–400 MB，含 Whisper 约 1.2–2.9 GB）
- [ ] 杀软/SmartScreen：未签名时可能提示「未知发布者」（见第 6 节）

---

## 4. 目录布局与数据

```
安装目录（%LOCALAPPDATA%\Programs\Toolbox 或便携目录）
├─ Toolbox.exe            # WebView2 桌面窗口、托盘和后端进程管理
├─ Toolbox.cmd / Toolbox-debug.cmd / stop.cmd / stop-silent.cmd
├─ launcher.py            # 启动桌面命名管道后端
├─ prerequisites/        # WebView2 引导程序与许可文件
├─ app.py                 # Flask CLI（保留源码用法）
├─ toolbox/ static/ templates/      # 不随包附带 docs/（内部设计/审计文档）
├─ runtime/               # 内置 Python（不加入 git）
└─ bin/                   # 便携引擎（ffmpeg/pandoc/tesseract…）

数据目录（默认 %LOCALAPPDATA%\Toolbox，可用 TOOLBOX_DATA_DIR 覆盖）
├─ output/                # 结果文件 + .history.json
├─ uploads/               # 临时上传
├─ logs/                  # toolbox.log（打包版滚动日志）
├─ models/                # Whisper 模型 / AI 组件（可选）
└─ components/            # 可选组件（如内置引擎的额外语言包）
```

- 源码模式：数据目录 = 仓库根目录（`output/`、`uploads/`），日志写 stderr。
- 打包模式：数据目录 = `%LOCALAPPDATA%\Toolbox`；日志写 `logs\toolbox.log`。
- 手动指定的路径优先，失效时提示重新选择。自动模式依次尝试托管版本、应用或数据目录中的 bin、系统 PATH、Windows 安装记录和常用位置。旧的托管版本可在组件管理中单独卸载。

## 5. 桌面窗口与本地通信

- `Toolbox.exe` 在 WebView2 内拦截工作台本地请求，通过 Windows 命名管道调用 Python 后端。桌面进程及其后端无 TCP 监听，也无需 `runtime.json`。
- 安装版和便携版共用数据目录时只运行一个实例。重新双击启动程序会恢复已有窗口。关闭窗口可保留托盘和后台任务，从托盘退出或运行 `Toolbox.exe --stop` 会停止后端和它启动的处理进程。
- 使用 `Toolbox.exe --data-dir <目录>` 可单独验证或同时运行独立数据目录。使用 `--no-tray` 时关闭窗口即退出。
- 源码调试仍可通过 `py app.py --port 5099` 在本地浏览器中运行。

## 6. 合规、签名与体积

- **许可证**：FFmpeg 若使用 GPL 构建（本机 `ffmpeg.exe` 通常含 GPL 解码器）→ 分发时随包提供 FFmpeg 的 GPLv3 文本与源码地址；Pandoc 为 GPL-2.0+；Tesseract 为 Apache-2.0；Whisper 模型权重为 MIT。建议在「关于」页放第三方声明。
- **代码签名**：目前 `Toolbox-Setup-*.exe` 与 `Toolbox.exe` 未签名，SmartScreen 可能显示「未知发布者」。随包提供的 WebView2 引导程序由 Microsoft 签名。
- **体积来源（2.1.1 实测）**：内置 Python 瘦身后约 98 MB（未瘦身约 198 MB，`Slim-Runtime` 去掉 pdb/pip/venv/tcl 等）；FFmpeg + FFprobe 各约 97 MB（本机为全量静态构建，含全部编解码器）、Pandoc 约 221 MB、Tesseract 约 55 MB（含 5 种语言包 16 MB）。**Pandoc 与 FFmpeg 是体积大户**：不需要文档转换时可用 `-SkipEngines` 后手工挑选 `bin\` 内容；想要更小的 FFmpeg 可换 essentials 构建（代价是少部分格式不可用）。Whisper 模型 75 MB–1.5 GB（可选组件）。
- **离线使用**：WebView2 准备好后，文件处理在本机完成。补装 WebView2 或首次下载可选 Whisper 模型时需要网络。

## 7. 常见问题

| 现象 | 处理 |
| --- | --- |
| 双击后没反应 | 检查 `%LOCALAPPDATA%\Toolbox\logs\desktop.log`、`launcher.log` 和 `toolbox.log` |
| 停止程序 | 右键托盘「退出」，或运行 `Toolbox.exe --stop` |
| 桌面窗口无法启动 | 检查 `%LOCALAPPDATA%\Toolbox\logs\desktop.log` 和 `launcher.log`，或运行 `Toolbox-debug.cmd` |
| 杀软拦截 | 添加信任；正式发布请签名 |
| 某工具不可用 | 在「引擎管理」中查看组件状态，检查 `bin\` 是否缺 exe 或 `tessdata` |
| 想彻底删除 | 选择「彻底卸载」并核对预览。输出另行确认，保留未登记、被修改或无法确定归属的文件 |
| 中文用户名/路径 | 已做兼容；仍建议安装路径避免特殊字符 |

## 8. 与 M3（AI 组件）的关系

`requirements-whisper.txt` 提供可选的语音识别依赖；`-IncludeWhisper` 构建会在打包时安装它并（可选）预下载模型。完整「AI 组件包」方案（TTS/OCR 增强/本地 LLM）见 `docs/AUDIT.md` 与后续版本说明；默认包不包含，以保证基础包体积与启动速度。

## 9. 本机构建验证记录（2026-10-24）

### 9.1 Toolbox 2.1.1（历史版本）

| 项 | 结果 |
| --- | --- |
| 便携版 | `dist/Toolbox-2.1.1-portable-x64.zip`，190.9 MB（解压 604.3 MB）；内置 Python 3.12.15 + FFmpeg 8.1.2 / Pandoc 3.10 / Tesseract 5.5.0 + tessdata 6 语言（eng/chi_sim/chi_tra/jpn/kor/osd）；zip 共 3048 条目、0 反斜杠路径、无 docs/__pycache__/.pdb/pip dist-info |
| 便携版冒烟 | 解压到 `%TEMP%\tb-portable-check`（604.4 MB / 3077 文件，57.6 s）：`runtime\pythonw.exe launcher.py --port 5079 --no-window --no-tray` → `/api/health` 200（pid 一致、version 2.1.1）→ 首页 200 → `/api/capabilities` 三引擎 available / whisper=false → `runtime.json` 在就绪后才写入 → 数据目录 `logs/output(<4 类>)/uploads` 自动创建 → 上传图片转换 200 → `launcher.py --stop` 正常退出 |
| 安装包 | `dist/Toolbox-Setup-2.1.1-x64.exe`，131.9 MB，Inno Setup 6.7.3 编译 |
| 静默安装 | `/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CURRENTUSER /DIR=…` → exit 0（24.4 s），3050 文件 / 609.2 MB；`runtime\python.exe`、`app.py`、`launcher.py`、`bin\ffmpeg.exe`、`bin\pandoc.exe`、`bin\tesseract.exe`、`bin\tessdata\*.traineddata`、`Toolbox.cmd`、`Toolbox-debug.cmd`、`stop-silent.cmd`、`Toolbox.ico` 齐全 |
| 安装版运行 | 启动后 `/api/health` 200（pid 49752、version 2.1.1）；`/api/capabilities` ffmpeg/pandoc/tesseract available（Claude CLI 取本机 PATH）；`--stop` 正常停止 |
| 静默卸载 | `unins000.exe /VERYSILENT /SUPPRESSMSGBOXES` → exit 0，安装目录完全删除（0 文件）；数据目录与保留标记完好（卸载不删数据） |
| 自动化回归 | `tests/run_all.ps1` → exit 0：fixtures 11 / unit 105（1 skip） / API 77 / UI 105② |
| 源码一致性 | 构建脚本逐文件 SHA256 校验 stage 与仓库一致（修复 2.1.0 包内 `subprocess_utils.py`/`registry.js` 旧版缺陷的根因） |

> ② 本轮另修复了打包链路的一个真实问题：`tests/run_all.ps1` 等脚本被编辑器/AI 工具保存时会丢 UTF-8 BOM，PowerShell 5.1 把中文当 ANSI 解析产生假语法错误。现在 `scripts/normalize-encodings.ps1`（含 `tests\*.ps1`）统一修正，`build-release.ps1` 自动先执行。

### 9.2 Toolbox 2.1.0（历史记录）

| 项 | 结果 |
| --- | --- |
| 便携版 | `dist/Toolbox-2.1.0-portable-x64.zip`，219.5 MB；解压后 704.3 MB；内置 Python 3.12.15 + FFmpeg 8.1.2 / Pandoc 3.10 / Tesseract 5.5.0 |
| 便携版冒烟 | 构建脚本自动启动 stage 版本 `/api/health` 通过；解压后手动启动 `runtime\pythonw.exe launcher.py --port 5078 --no-window --no-tray` → 首页 200、`/api/capabilities` 三个引擎 available=true、数据目录 `output/logs/runtime.json` 自动创建（`TOOLBOX_DATA_DIR` 隔离验证） |
| 安装包 | `dist/Toolbox-Setup-2.1.0-x64.exe`，145.9 MB，Inno Setup 6.7.3 编译成功（221 s） |
| 静默安装 | `/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CURRENTUSER /DIR=…` → exit 0，5652 个文件 / 710 MB，`runtime\python.exe`、`bin\ffmpeg.exe`、`bin\pandoc.exe`、`bin\tesseract.exe`、`bin\tessdata`、启动脚本齐全 |
| 静默卸载 | `unins000.exe /VERYSILENT /SUPPRESSMSGBOXES` → exit 0，安装目录被完全删除（修复了旧版 `InitializeUninstall` 在静默模式仍弹确认框导致挂起的问题） |
| 自动化回归 | `tests/run_all.ps1` → fixtures 11 / 静态检查 0 / unit 75（1 skip） / API 68 / UI 95，exit 0 |

## 以实际磁盘为准的构建预检

使用 `py -B scripts/build_space.py` 盘点 dist，或使用 `--inventory 路径1 路径2 --json` 查看机器可读结果。相同物理根目录只统计一次，跳过子目录中的联接。统计为逻辑文件字节数，未计入 NTFS 分配开销。旧版中间目录缺少逐件归属记录，当前仅预览，不自动清理。

打包前按构建输出、临时目录及共享缓存所在卷合并空间预算。预算包含运行环境、模型、外部组件及压缩和暂存副本，属于估算值。空间不足时在复制之前结束。已有同版本目录或便携 ZIP 时改用新的 `-OutDir`。公开包请为 `--out` 传入尚未创建的目录。

## GitHub 公开发行候选包

在 Windows x64 上准备 Python 3.10+、PowerShell 7 和 Inno Setup 6。安装构建依赖后，在仓库根目录运行以下命令。脚本不提交、不上传也不创建标签。

```powershell
py scripts/build_public.py --edition Both
```

- 输出到 `dist/public-<版本>/assets`。Core 生成安装包和便携 ZIP，Whisper 生成带 base 模型的便携 ZIP。只需要其中一种时指定 `--edition Core` 或 `--edition Whisper`。用 `--out` 指定新目录，脚本拒绝覆盖旧目录。构建中间文件和 pending 目录不用于上传。
- 默认下载独立 Python 并安装依赖。也可通过 `--core-runtime` 和 `--whisper-runtime` 指定经过审核、已安装完整依赖的独立 Python 目录，勿使用日常开发环境。使用缓存模型时设置 `TOOLBOX_WHISPER_DIR` 指向含 base.pt 的目录。
- 构建时跳过本机外部引擎，核对 Python 依赖清单、许可文件和模型。依赖有增减时先检查来源与分发要求，再更新脚本清单。两个应用便携包包含 `COMPONENTS.txt`。独立运行库 ZIP 只含语音依赖和相应的包元数据。检查 [第三方说明](../THIRD_PARTY_NOTICES.md) 和 [发布准备](OPEN_SOURCE.md)。
- 在隔离 Windows 环境验证安装、升级、卸载和两种便携包。无外部引擎时检查 15 项内置工具，补齐引擎后用真实音频检查转写与烧录。只将 assets 中的文件放入 Release，核对标签、版本及 SHA-256 后手动发布。

## 独立语音运行库

用 `py scripts/build_public.py --edition Both` 构建全套 Windows x64 包。脚本先构建 Whisper，再从两个 Python 3.12 运行时的 site-packages 中提取语音依赖，生成独立 ZIP。Core 仅带该 ZIP 的 SHA-256 和体积信息。单独使用 `--edition Core` 不会生成配套 ZIP 或安装入口，仍可使用独立 Whisper 便携版。

发布时将同一次构建的全部附件和校验清单放在与源码版本一致的标签下，例如 `v2.9.1`。不要重压缩或混用其他批次的运行库，否则 Core 将拒绝安装。开发版测试直接导入 ZIP。运行库安装在用户数据目录的 `components` 下，模型位置可在应用内另行指定。

## 可选语音加速

在 Windows x64 构建机使用 uv、CPython 3.12 和已审核的运行时。以下操作仅构建本地候选包。选择构建加速附件时才会获取依赖与模型。

```powershell
py scripts/build_fast.py --out dist/fast-2.9.1
py scripts/build_public.py --edition Both --fast-dir dist/fast-2.9.1 --out dist/release-2.9.1
py scripts/verify_release.py dist/release-2.9.1
```

上例使用新建输出目录。[2.9.1 发布页](https://github.com/JerryVon39/toolbox/releases/tag/v2.9.1)提供 7 份附件。重建同一版本时文件名相同，勿混用不同批次的附件。`verify_release.py` 需传入包含 Core、Whisper 和 assets 的完整构建目录。仅复核附件时在 assets 内比对 SHA256SUMS.txt。Qwen 的可选运行库和权重直接从锁定的上游取得，七份发行文件中不含这几项。[组件清单和离线操作](QWEN_DESKTOP.md)

本地 2.7.0 在更新 Pandoc 验证后已重新构建，第二批的核验命令为 `py scripts/verify_release.py dist/release-2.7.0-r2`。只使用同一批次 `assets` 目录中的全部文件。

当前离线包位于 `dist/local-offline-2.9.1-prepush/Toolbox-Setup-2.9.1-Core-WebView2-offline-x64.exe`，内含微软签名的 WebView2 独立运行时，校验清单位于同目录。外部引擎和语音组件仍需单独安装。此包未列入公开候选附件。在断网且缺少 WebView2 的干净系统上仍待复测。

RC4 从桌面宿主启动内置解释器时使用 `-I -B`。即使由 uv 虚拟环境启动，也会使用包内 Python 和依赖，继续读取 Toolbox 的数据目录设置。无需更改系统的 `PYTHONHOME` 或 `PYTHONPATH`。验证步骤见[桌面启动回归](../tests/REPORT.md#22-toolbox-280-rc4)。

检测 Pandoc 时会在临时目录中执行一次 Markdown 转 HTML。若版本查询正常但转换失败，自动模式会尝试其他已发现版本，手动选择和组件安装会拒绝切换。可在组件管理中指定另一份已验证的兼容版本。在关闭 XSAVE、AVX 和 AVX2 的 Windows 10 虚拟机中，3.10 和 3.14 均未通过转换检查。仅凭该结果无法确定物理处理器的最低要求。

加速构建固定依赖版本与上游模型提交，校验四个模型文件并额外收集许可。可通过 `--runtime`、`--weights`、`--notices` 指定可信的本地输入。公开构建核对两个附件摘要，只把 `fast-assets.json` 写入 Core 和 Whisper 主程序。省略 `--fast-dir` 时不提供加速安装入口。源码调试使用 Windows CPython 3.12，设置 `TOOLBOX_FAST_BUNDLE` 为生成的加速附件目录，再启动 app.py。

发布前核对原生库的再分发条件，确认 Release 上传全部对应附件。在线下载指向与应用版本匹配的 GitHub Release。加速运行库主包排除 PyAV 和 CTranslate2，客户端从 PyPI 获取这两个固定轮子。详见 [离线安装方法](../README.md#语音加速)。原版 Whisper 运行库与加速运行库独立升级、独立卸载。
