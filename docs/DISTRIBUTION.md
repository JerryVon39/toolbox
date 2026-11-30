# 分发与部署（Windows）

本文说明「多媒体工具箱」的三种交付形态、构建流程、数据目录与合规注意事项。
面向两类读者：**只想用**的人看第 1 节；**要构建/发布**的人看第 2 节以后。

---

## 1. 使用方式

### 1.1 安装包（推荐给普通用户）

1. 下载 `Toolbox-Setup-<版本>-x64.exe`，双击安装（**无需管理员权限**，装到当前用户目录）。
2. 安装器检查 Microsoft Edge WebView2 Runtime，缺少时调用随包提供的 Microsoft 引导程序联网安装。
3. 从开始菜单、桌面快捷方式或 `Toolbox.exe` 打开独立工作台。关闭窗口后任务可以在托盘继续，从托盘菜单选择「退出 Toolbox」会关闭工作台。

- 安装位置：`%LOCALAPPDATA%\Programs\Toolbox`
- 用户数据（输出文件、历史、日志、模型、工作台偏好）：`%LOCALAPPDATA%\Toolbox`
- 卸载时**保留**数据目录，删除应用本体。

### 1.2 便携版（免安装）

1. 完整解压 `Toolbox-<版本>-portable-x64.zip`。
2. 双击 `Toolbox.exe` 启动。缺少 WebView2 时，首次运行会询问是否联网安装。用 `stop.cmd` 停止程序，或用 `Toolbox-debug.cmd` 查看调试输出。
3. 数据写在 `%LOCALAPPDATA%\Toolbox`（不污染便携目录）；如需完全绿色，可在启动前设置 `TOOLBOX_DATA_DIR=<便携目录>\data`。

### 1.3 源码运行（开发者/本机使用，保持原方式）

```bash
py -m pip install -r requirements.txt
py app.py                    # http://127.0.0.1:5000，自动打开浏览器
py app.py --port 5055 --no-browser --debug
```

或双击 `run.bat`。源码模式下数据目录就是仓库内的 `output/`、`uploads/`，与旧版完全一致；`tests/` 的用法也不变。

> 本地保留 `py app.py` / `run.bat` 是刻意设计：分发形态出问题时，源码方式永远可用。

---

## 2. 构建便携版（开发者）

前置环境包括 Windows 10/11 x64、Python 3.10+（本机 `py`）、PowerShell 5.1 或更新版本，以及首次下载 Python、WebView2 SDK 和运行时引导程序所需的网络连接。首次构建安装包前安装 Inno Setup（见第 3 节）。

```powershell
# 推荐：一键构建便携版 + 安装包（会先自动修正脚本编码）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-release.ps1

# 只构建便携版
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-portable.ps1
# 快速迭代（跳过压缩）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-portable.ps1 -SkipZip
# 指定本机 Python 作为运行时（离线构建）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-portable.ps1 -RuntimePython C:\portable-python
# 带 AI 语音识别（体积 +0.8~2.5 GB）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-portable.ps1 -IncludeWhisper -WhisperModels "base"
```

> **脚本编码注意**：`.ps1/.iss/.cmd` 必须是 UTF-8 with BOM，否则 Windows PowerShell 5.1 会把中文按 ANSI 解析而产生假的语法错误。部分编辑器/AI 工具保存时会丢 BOM——改过脚本后先跑 `scripts/normalize-encodings.ps1`（`build-release.ps1` 会自动执行）。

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

- 需要 [Inno Setup 6](https://jrsoftware.org/isdl.php)（`ISCC.exe` 在 PATH、默认安装位置或 `%LOCALAPPDATA%\Programs\Inno Setup 6` 即可；未安装时脚本只提示并跳过）。
- 脚本把 `dist\Toolbox-Portable-<版本>-x64` 编译为 `dist\Toolbox-Setup-<版本>-x64.exe`（中文/英文双语安装界面）。
- 安装包配置在 `installer/toolbox.iss`：per-user 安装、可选桌面/开机启动、卸载保留数据目录；中文语言文件为 `installer/ChineseSimplified.isl`。
- 支持静默安装/卸载（用于自动化验证）：`Toolbox-Setup-<版本>-x64.exe /VERYSILENT /CURRENTUSER`；卸载 `%LOCALAPPDATA%\Programs\Toolbox\unins000.exe /VERYSILENT`。静默模式不弹任何确认框（`InitializeUninstall` 里只允许用 `UninstallSilent` 判断，**不能用 `WizardSilent`**，后者在卸载脚本中运行时会报 fatal）。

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
├─ Toolbox.exe            # WebView2 桌面窗口、托盘和服务生命周期
├─ Toolbox.cmd / Toolbox-debug.cmd / stop.cmd / stop-silent.cmd
├─ launcher.py            # 选端口并启动 waitress，兼容源码运行
├─ prerequisites/        # WebView2 引导程序与许可文件
├─ app.py                 # Flask CLI（保留源码用法）
├─ toolbox/ static/ templates/      # 不随包附带 docs/（内部设计/审计文档）
├─ runtime/               # 内置 Python（不加入 git）
├─ bin/                   # 便携引擎（ffmpeg/pandoc/tesseract…）
└─ runtime.json           # 运行中实例的端口/pid（退出时删除）

数据目录（默认 %LOCALAPPDATA%\Toolbox，可用 TOOLBOX_DATA_DIR 覆盖）
├─ output/                # 结果文件 + .history.json
├─ uploads/               # 临时上传
├─ logs/                  # toolbox.log（打包版滚动日志）
├─ models/                # Whisper 模型 / AI 组件（可选）
└─ components/            # 可选组件（如内置引擎的额外语言包）
```

- 源码模式：数据目录 = 仓库根目录（`output/`、`uploads/`），日志写 stderr。
- 打包模式：数据目录 = `%LOCALAPPDATA%\Toolbox`；日志写 `logs\toolbox.log`。
- 引擎查找顺序：`<应用>/bin` → `<数据>/bin` → `<数据>/components/bin` → PATH。因此打包版优先用自带引擎，不读系统里版本不一致的二进制。

## 5. 启动器与端口

`launcher.py` 行为：

- 默认从 `5000` 起（`TOOLBOX_PORT` 或 `--port` 可覆盖）找空闲端口：2.1.1 起用**独占绑定**探测（Windows 上 `SO_EXCLUSIVEADDRUSE`，不再只看 connect 结果），避免「看似空闲、实际已被占用」导致启动失败；
- 端口确认可用后启动 waitress（桌面模式）或 Flask（`--server flask`），等 `/api/health` 返回 `ok` 才写 `runtime.json`（含 `port`/`pid`/`started_at`/`url`）——不会留下指向失败进程的陈旧记录；
- 单实例按**数据目录**判重（互斥名由数据目录路径哈希得到）：同一数据目录只允许一个实例，安装版与便携版互不干扰；
- 默认自动打开浏览器（Edge/Chrome `--app` 优先，退回默认浏览器），`--no-browser` 关闭；
- 托盘模式（`pystray` 可用时）：打开浏览器 / 退出；`--no-window` 供快捷方式使用，不弹控制台；
- 已有实例运行时：直接打开已有页面（读取 `runtime.json` 并校验 `/api/health`），避免重复监听；
- `--stop`：停止由 `runtime.json` 记录的实例——先核对 `/api/health` 返回的 `pid` 与记录一致再终止，不一致则拒绝（防止误杀被系统复用的 pid）；
- 数据目录不可写或运行时启动失败：弹 Windows 错误对话框并写日志（不再静默退出、无任何提示）；
- 启动器设 `sys.dont_write_bytecode=True`：不在程序目录生成 `__pycache__`；
- 可用参数：`--port`、`--host`、`--no-browser`、`--no-window`、`--server flask|waitress`、`--data-dir`、`--stop`。

> 端口随机/可配的意义：避免 5000 与用户本机其他 Flask 应用冲突。

## 6. 合规、签名与体积

- **许可证**：FFmpeg 若使用 GPL 构建（本机 `ffmpeg.exe` 通常含 GPL 解码器）→ 分发时随包提供 FFmpeg 的 GPLv3 文本与源码地址；Pandoc 为 GPL-2.0+；Tesseract 为 Apache-2.0；Whisper 模型权重为 MIT。建议在「关于」页放第三方声明。
- **代码签名**：目前 `Toolbox-Setup-*.exe` 与 `Toolbox.exe` 未签名，SmartScreen 可能显示「未知发布者」。随包提供的 WebView2 引导程序由 Microsoft 签名。
- **体积来源（2.1.1 实测）**：内置 Python 瘦身后约 98 MB（未瘦身约 198 MB，`Slim-Runtime` 去掉 pdb/pip/venv/tcl 等）；FFmpeg + FFprobe 各约 97 MB（本机为全量静态构建，含全部编解码器）、Pandoc 约 221 MB、Tesseract 约 55 MB（含 5 种语言包 16 MB）。**Pandoc 与 FFmpeg 是体积大户**：不需要文档转换时可用 `-SkipEngines` 后手工挑选 `bin\` 内容；想要更小的 FFmpeg 可换 essentials 构建（代价是少部分格式不可用）。Whisper 模型 75 MB–1.5 GB（可选组件）。
- **离线使用**：WebView2 准备好后，文件处理在本机完成。补装 WebView2 或首次下载可选 Whisper 模型时需要网络。

## 7. 常见问题

| 现象 | 处理 |
| --- | --- |
| 双击后没反应 | 用 `Toolbox-debug.cmd` 看控制台报错；或检查 `%LOCALAPPDATA%\Toolbox\logs\toolbox.log` |
| 停止程序 | 右键托盘「退出」；或双击 `stop.cmd`；命令行 `runtime\python.exe launcher.py --stop` |
| 桌面窗口无法启动 | 检查 `%LOCALAPPDATA%\Toolbox\logs\desktop.log` 和 `launcher.log`，或运行 `Toolbox-debug.cmd` |
| 端口被占用 | 启动器会自动换端口；也可 `launcher.py --port 5099` |
| 杀软拦截 | 添加信任；正式发布请签名 |
| 某工具不可用 | 首页引擎状态灯会显示缺失；检查 `bin\` 是否缺 exe 或 `tessdata` |
| 想彻底删除 | 卸载应用（删应用目录），再手动删 `%LOCALAPPDATA%\Toolbox` |
| 中文用户名/路径 | 已做兼容；仍建议安装路径避免特殊字符 |

## 8. 与 M3（AI 组件）的关系

`requirements-whisper.txt` 提供可选的语音识别依赖；`-IncludeWhisper` 构建会在打包时安装它并（可选）预下载模型。完整「AI 组件包」方案（TTS/OCR 增强/本地 LLM）见 `docs/AUDIT.md` 与后续版本说明；默认包不包含，以保证基础包体积与启动速度。

## 9. 本机构建验证记录（2026-10-24）

### 9.1 Toolbox 2.1.1（第二轮修复版，当前交付）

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
