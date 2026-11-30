# CLAUDE.md

本文件为在此仓库工作的 AI/开发者提供指引。

## Overview

本机多媒体工具箱：单进程 Flask + 原生 ES Modules 前端，23 个工具分 5 组（语音 / 音视频 / 文档 / 图片 / 文本与工具）。核心工具：Whisper 语音识别、FFmpeg 音视频转换与媒体处理、Pandoc 文档转换、Tesseract OCR、pypdf/pdfplumber PDF 工具、Pillow 图片工具、文本/二维码/校验和。全部处理在本机完成。

交付三种形态：**源码运行**（`py app.py` / `run.bat`，本机开发与排障的保底方式）、**便携版 zip**（内置 Python + 引擎，解压即用）、**Inno Setup 安装包**（per-user，中文界面）。三种形态共用同一份代码；打包只改变数据目录与引擎查找路径。构建与合规说明见 `docs/DISTRIBUTION.md`。

界面设计语言为「仪器台 Instrument Bench」：冷灰台面 + 深炭文字 + 单一信号橙，等宽微标签、引擎状态灯。完整令牌与组件契约见 `docs/DESIGN.md`。

## Running

```bash
py -m pip install -r requirements.txt
py app.py                    # 源码模式 http://127.0.0.1:5000（自动打开浏览器）
py app.py --port 5055 --no-browser --debug
# Windows 一键：双击 run.bat（检测 Python/引擎/依赖）

# 桌面形态（与打包版一致：waitress + 托盘 + 自动端口 + 数据目录）
py -m pip install -r requirements-desktop.txt
py launcher.py --port 5099 --no-window --no-tray

# 打包（详见 docs/DISTRIBUTION.md）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-release.ps1   # 一键：先修编码 → 便携版 → 安装包
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/install-inno.ps1    # 首次
# 单独构建（跑之前先 normalize-encodings.ps1；部分编辑器/AI 工具会保存丢 BOM，PS 5.1 会把中文误解析成语法错误）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/normalize-encodings.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-portable.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-installer.ps1
# 停止运行中的桌面实例（校验 runtime.json 的 pid 与服务一致）：runtime\python.exe launcher.py --stop
```

依赖引擎：`ffmpeg`、`pandoc`、`tesseract`（OCR 语言包可选）。缺失引擎只禁用对应工具，应用仍可启动；首页引擎状态灯可见。源码模式读 PATH；打包模式优先读 `bin/`（详见 `toolbox/config.py` 的 `BIN_DIRS`）。Whisper 为可选依赖（`requirements-whisper.txt`），源码模式缓存于 `~/.cache/whisper`，打包模式缓存于数据目录 `models/whisper`（`TOOLBOX_WHISPER_DIR`）。

## Architecture

### 后端：`toolbox/` 包 + 薄 `app.py` / `launcher.py`

- `toolbox/__init__.py` — `create_app()`：环境初始化（TESSDATA_PREFIX、打包模式文件日志）、蓝图注册、跨站 Origin/Referer 写请求拦截（403 `cross_origin_forbidden`）、JSON 错误处理（400/404/405/413/415/422/500 全部中文信封）。
- `config.py` — 版本、路径与限制。**数据目录解析**：`TOOLBOX_DATA_DIR` > 打包模式 `%LOCALAPPDATA%\Toolbox` > 源码模式仓库根目录；`IS_FROZEN`/`IS_PACKAGED` 判定；`BIN_DIRS` 引擎查找顺序；常量 `MAX_CONTENT_LENGTH` 500MB、`TEXT_FILE_LIMIT` 32MB、`PDF_PAGE_LIMIT` 500（PDF 页数与图片张数共用）、`HISTORY_LIMIT` 100、超时 `TIMEOUT_FFMPEG` 600 / `TIMEOUT_PANDOC` 300 / `TIMEOUT_TESSERACT` 120；格式表、模型大小/速度、工具名映射。
- `capabilities.py` — 引擎探测（ffmpeg/pandoc/tesseract + Whisper 包），3s 超时、缓存快照；探测在锁外执行，模型加载数分钟期间 `/api/capabilities` 仍即时返回。
- `textio.py` — 大文件与输出安全助手：`read_upload_bytes`（413 `file_too_large`）、`read_text_file`、`chunked_hash`、`ensure_pdf_pages` / `ensure_image_count`（422）、`sanitize_html`（stdlib 白名单清洗 markdown/pandoc 生成的 HTML）。
- `storage.py` — 上传保存、输出分类目录（transcriptions/conversions/documents/media）、`files[]` 条目、安全文件服务（防目录穿越、inline/attachment；`.html` 响应附加 `CSP sandbox + nosniff`）、按进程锁定临时上传与未完成输出，成品发布后可独立于历史保留，`output/.history.json` 历史存储（锁 + 原子写，最多 100 条；读取损坏时备份为 `.history.corrupt-*.json` 再重建，绝不静默覆盖）、`cleanup_paths` 失败清理、存储统计/清理（`GET /api/storage`、`POST /api/storage/clean`）。
- `whisper_service.py` — Whisper 惰性加载/切换/缓存检测；**顶层绝不 import whisper/torch**，启动不加载模型；模型名用独立快照锁，加载期间读取不阻塞。
- `jobs.py` — 转写后台任务注册表（线程安全；终态 1h 回收、上限 20、满则 503 `too_many_tasks`）。
- `subprocess_utils.py` — 子进程封装（超时 504 `timeout`、stderr 尾行、`ensure_success`、`media_duration`、`media_sample_rate`）。
- `helpers.py` — `ToolError`、`ok()` 信封、`@tool_route`、参数解析、时间戳、文本解码、文件名安全化。
- `blueprints/` — `pages`（页面/health/capabilities/history/files/reveal + 文件删除）、`transcribe`（models/model/transcribe 轮询）、`convert`（ffmpeg）、`documents`（pandoc/ocr，formats 探测缓存 300s）、`pdf`（统一加密 PDF 400、页数上限）、`images`（句柄 with 化、数量上限）、`text_tools`、`media`（截帧 fps/帧数上限、ffprobe 缺失 503）。

### 前端：`static/js/` 原生 ES Modules

- `registry.js` — `GROUPS` + `TOOLS`（23 个工具的 accept/字段/endpoint/文案），是首页卡片、侧栏、命令面板、工作台的唯一数据源。**新增工具只需加注册表项 + 后端路由**。
- `api.js` — fetch 信封解析、XHR 上传进度（可 abort）、转写轮询（可停止）、capabilities/models/history/storage。
- `ui.js` — DOM helper、内联 SVG 图标（`ICONS`）、toast、格式化、复制/下载、overlay 与确认弹窗（`confirmDialog`：Esc、焦点圈定、危险操作红色）、滚动锁定。
- `sanitize.js` — markdown 预览 HTML 白名单清洗（与后端 `textio.sanitize_html` 同规则），禁止直接 `innerHTML` 渲染用户内容。
- `main.js` — bootstrap、hash 路由（畸形 hash 回首页不白屏）、侧栏导航、主题、历史抽屉在路由切换时关闭、快捷键（Ctrl/Cmd+K 命令面板、Esc、移动端抽屉）。
- `home.js` / `workspace.js` / `history.js` / `palette.js` / `storage.js` — 首页、通用工作台（字段渲染、文件队列、上传、取消等待、Ctrl/Cmd+Enter 提交、参数记忆、结果持久）、历史抽屉（含删除文件）、命令面板、存储管理面板。

### 样式：`static/css/`

`style.css` 仅 `@import` 汇总；`tokens.css`（设计令牌、reset、字体、动效、a11y）、`layout.css`（shell、侧栏、topbar、首页、工作台、响应式）、`components.css`（全部组件）。所有颜色走 CSS 变量；浅色 `:root` / 深色 `[data-theme="dark"]`；系统字体，无外网资源；对比度与点击目标满足 WCAG AA（`--ink-3` ≥4.5:1、移动端点击目标 ≥44px）。

### 约定（重要）

**统一响应信封**：

```json
{"ok": true, "message": "转换完成", "data": {
  "kind": "file|files|text|html|fields|transcript|data",
  "files": [{"name","url","inline_url","size_bytes","mime","kind","category"}],
  "text": null, "html": null, "fields": null,
  "meta": [{"label","value"}], "preview": {"type","url"} | null}}
```

失败：`{"ok": false, "error": "中文可操作文案", "code": "..."}`，HTTP 状态码正确。所有工具请求携带 `tool`、`tool_name` 供历史记录。

**文件服务**：`GET /api/files/<category>/<name>`（inline；`?download=1` 附件）；`DELETE /api/files/<category>/<name>` 删除单个输出文件并同步历史（404 不存在 / 400 非法类别或路径）。旧下载路径保留兼容。

**存储管理**：`GET /api/storage` 返回 `data.fields`（4 个统计）、`data.categories`（四类明细）、`data.history{count,missing}`、`data.uploads`、`data.total`；`POST /api/storage/clean` body `{"targets":[...]}` 支持 `documents/media/transcriptions/conversions/uploads/history/orphans`，必须防目录穿越且绝不删 `output/.history.json`。`orphans` 仅针对已结束进程的未完成输出。

**转写**：`POST /api/transcribe` 立即返回 `task_id`；`GET /api/transcribe/<id>` 轮询 `{status, stage: loading_model|transcribing, progress}`，完成后 `data.result`（kind=transcript）+ 三个输出文件（txt/srt/json，`output/transcriptions/`）+ 历史。任务表有 TTL 与容量上限。

**模型管理**：`/api/models` 缓存检测；`/api/model` 同步切换（转写中 409）；`_MODEL_SPEED` 估算进度（tiny 1.5 … large-v3 30）。

**能力降级**：引擎缺失时工具应返回 `503 + 中文说明`，不要 500/崩溃；启动与前端首页状态灯均依赖 `/api/capabilities`。

**安全边界**：所有子进程用 list argv、禁止 `shell=True`；路径一律 `resolve()` + `relative_to()` 校验；上传/输出大小与数量有上限（413/422）；HTML 输出必须过 `sanitize_html` 或附加 CSP sandbox；跨站写请求 403。

## API

完整契约见 `docs/API.md`；工具字段与注册表见 `docs/TOOLS.md`。路由分组：页面/系统、转写、ffmpeg、doc/ocr、pdf、image、text/tools、media、storage。

## File structure

```
app.py                     # Flask CLI 入口（--host/--port/--debug/--no-browser/--server/--data-dir）
launcher.py                # 桌面启动器：数据目录/单实例/自动端口/waitress/托盘/浏览器
toolbox/                   # Flask 应用包（见上）
templates/index.html       # 应用外壳（JS 渲染视图，仅保留固定容器）
static/{css,js}/           # 设计系统 + ES Modules
static/favicon.svg
docs/{DESIGN,API,TOOLS,AUDIT,DISTRIBUTION}.md
tests/                     # 夹具 + 单元测试 + API 冒烟（stdlib）+ Playwright UI 巡检 + run_all.ps1
scripts/                   # 构建/打包/图标脚本（build-portable.ps1、build-installer.ps1、install-inno.ps1…）
installer/                 # Inno Setup 脚本与中文语言文件（toolbox.iss、ChineseSimplified.isl）
requirements.txt           # 源码运行核心依赖（不含 Whisper）
requirements-desktop.txt   # 桌面启动器：waitress/pystray/Pillow
requirements-whisper.txt   # 可选语音识别依赖
output/                    # 结果文件 + .history.json（gitignored；打包版在数据目录）
uploads/                   # 临时上传（自动清理，gitignored）
models/                    # 本地模型（gitignored）
run.bat                    # Windows 一键启动（源码模式，保持可用）
dist/  build/  runtime/    # 构建产物（gitignored）
```

## Testing

```bash
py -m compileall -q toolbox app.py launcher.py
py tests/make_fixtures.py          # 生成测试夹具（一次性）
py tests/test_unit_hardening.py    # 单元测试（textio/jobs/PDF/Origin/OCR 超时/截帧/存储清理…）
py tests/test_api.py               # 自动起 5099 端口，全量 API 冒烟
py tests/ui_check.py               # Playwright UI 巡检 + 截图
powershell -NoProfile -ExecutionPolicy Bypass -File tests/run_all.ps1   # 一键复跑（夹具→静态/单元→API→UI）
```

改后端后至少跑 `test_unit_hardening.py` + `test_api.py`；改前端/CSS 后跑 `ui_check.py` 并检查 console error、深色/移动端截图。不要占用 5000 端口做独立测试（用 5096–5099）。自启动测试服务使用独立临时数据目录。复用外部服务时跳过全局清理和破坏性文件用例。打包相关改动需重跑 `build-portable.ps1`（自带冒烟测试）并验证 `build-installer.ps1`；静默安装/卸载验证命令见 `docs/DISTRIBUTION.md`。
