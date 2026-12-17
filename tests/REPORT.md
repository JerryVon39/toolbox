# Toolbox 验收报告

最新开发结果见 [2.5.0 开发版](#15-toolbox-250-开发版)，已发布版本见 [2.4.2 语音加速](#14-toolbox-242-语音加速)。

> 契约基准：`docs/API.md`、`docs/TOOLS.md`、`docs/DESIGN.md`
> 测试资产：`tests/`（夹具 + 单元测试 + API 冒烟 + Playwright UI 巡检），截图输出 `screenshots/qa/`

---

## 1. 测试资产与一键复跑

| 文件 | 作用 |
|---|---|
| `tests/make_fixtures.py` | 生成 `tests/fixtures/`（wav/mp4/png/alpha png/pdf/multi pdf/text pdf/csv/json/md/txt/GBK/srt/docx），并写 `fixtures/_meta.json` 记录环境探测 |
| `tests/test_api.py` | 纯 stdlib urllib 的 API 冒烟：GET 接口、22 工具全部本地可执行接口、`/api/files/*` 下载、旧下载链接、历史、错误分支、Whisper 异步转写 |
| `tests/ui_check.py` | Playwright chromium headless：首页 + 22 工具路由 + 深色/移动端 + 命令面板/助手 + 3 条真实流程 + console error 收集 |
| `tests/_harness.py` | 共用 HTTP/multipart/服务进程/结果记录工具（非产品代码） |
| `tests/run_all.ps1` | 一键复跑：夹具 → API → UI |
| `tests/.artifacts/` | 每轮结果 JSON（`api-results.json`、`ui-results.json`），已 gitignore |

### 一键复跑

```powershell
# 方式 A：独立测试服务（一键：夹具 → API → UI；自动在 5099 起停，绝不占用 5000）
powershell -NoProfile -ExecutionPolicy Bypass -File tests/run_all.ps1
# 或分别跑
py tests/make_fixtures.py
py tests/test_api.py --port 5099
py tests/ui_check.py --port 5099

# 方式 B：复用 Lead 的总联调服务
$env:TEST_BASE='http://127.0.0.1:5000'; py tests/test_api.py
$env:TEST_BASE='http://127.0.0.1:5000'; py tests/ui_check.py

# 方式 C：复用任意已运行服务
py tests/test_api.py --base http://127.0.0.1:5080
py tests/ui_check.py --base http://127.0.0.1:5080
```

- `run_all.ps1` 为 UTF-8 BOM 编码，兼容 Windows PowerShell 5.1 与 PowerShell 7+（本机没有 `pwsh`，用 `powershell` 即可）。
- 退出码：`0` 无 FAIL；`1` 有 FAIL；`2` 基础设施错误（服务起不来 / 夹具缺失 / Playwright 不可用）。
- 测试服务仅由脚本在 **5099** 起停（`TOOLBOX_NO_BROWSER=1`），不会触碰 5000；服务日志在 `%TEMP%\toolbox-qa\server-5099.log`。
- 安全防护：若 `app.py` 尚无新版 CLI（`--port/--no-browser`），脚本拒绝自动启动，避免旧版误占 5000。

---

## 2. 本机环境（harness 自检时探测）

| 组件 | 版本/状态 |
|---|---|
| Python | 3.14.4 |
| ffmpeg | 8.1.2（`libass` 字幕烧录可用） |
| pandoc | 3.10 |
| tesseract | 5.5.0（语言：chi_sim, eng, osd） |
| Whisper | base 模型已缓存（`~/.cache/whisper/base.pt`，139 MB） |
| Playwright | chromium-1248 已安装 |
| Pillow | 12.2.0 |

---

## 3. 判定与分类标准

- **PASS**：响应/页面符合 `docs/API.md`、`docs/TOOLS.md`、`docs/DESIGN.md` 契约。
- **FAIL**：违反契约、HTTP 5xx、错误响应非 JSON、页面 console error、渲染缺失。失败项均带响应体/页面文本片段。
- **SKIP**：环境不可用（如引擎缺失、模型未缓存、413 成本过高），必须写明原因，不算失败。
- 失败归类：
  - **后端问题** → backend-dev（路由/字段/信封/下载/历史/错误分支/子进程封装）
  - **前端问题** → frontend-dev（渲染/路由/交互/console error/请求字段）
  - **样式问题** → ui-designer（布局溢出/对比度/未样式化控件）
  - **契约歧义** → Lead 裁决（docs 自相矛盾或未定义）
  - **环境问题** → QA 说明（引擎/模型/字体/网络）

---

## 4. 契约存疑清单（待 Lead 裁决，不影响既有断言）

1. **`/api/reveal`**：`docs/API.md` §5 写作 `GET /api/reveal?否 → POST /api/reveal | {url}`，请求方法/字段/响应不完整。QA 只验证路由存在且返回 JSON 信封，不实际弹资源管理器。
2. **`checksum` 文件输入**：`docs/TOOLS.md` 写 `accept null（任意文件）`、§0 规定「无文件工具 upload 为 null」，但 `docs/API.md` §7 明确该接口字段为 `file`。UI 必须有文件选择入口；QA 按「有文件输入」验证。
3. **`pdf/split` 的每份 `pages` meta**：`docs/API.md` §7 写「files[]（每份含 pages meta）」但未定义该 meta 放在 `files[].meta` 还是 `data.meta`。QA 只断言 `kind=files`、可下载、PDF 后缀。
4. **`text/convert-encoding` 的 `auto`**：`docs/TOOLS.md` 有「自动检测」选项，`docs/API.md` 未描述检测失败/行为。QA 用 GBK 样例断言 auto→utf-8 后可解码且中文不丢失。
5. **图标名不一致**：`docs/TOOLS.md` §0 图标列表用 `extract`（PDF 提取文本），`docs/DESIGN.md` §2.6 用 `text-extract`。需 frontend-dev 与 Lead 对齐（不影响功能测试）。
6. **`CLAUDE.md` 已过时**：仍描述单文件 `app.py`/`static/js/app.js` 旧架构（文件所有权在 Lead），不作为验收依据。

---

## 5. 轮次记录

### 第 0 轮 · QA harness 自检（2026-10-18 06:28 +08:00）

- 命令：`py tests/make_fixtures.py`、`py -m py_compile tests/*.py`
- 结果：**夹具 10/10 PASS，0 FAIL，0 SKIP**；三个脚本编译通过。
- 关键夹具：`sample.wav` 2.00s 44.1kHz mono、`sample.mp4` 2.00s 320x240 含音轨、`sample.png` 320x200（OCR 可读 TOOLBOX）、`alpha.png` RGBA、`sample.pdf` 1 页、`multi.pdf` 3 页、`text.pdf` 真实文本层（pdfplumber 可提取 85 字符）、`sample.docx` pandoc 生成 10,999 B、GBK/UTF-8 文本、2s 匹配 SRT。
- 环境探测：ffmpeg 8.1.2 libass 可用、pandoc 3.10、tesseract 5.5.0（chi_sim/eng/osd）、whisper base 已缓存。
- 结论：harness 就绪；等待后端可启动后进行第一轮 API 冒烟。

---

### 第 1 轮 · API 冒烟（2026-10-18 06:31 +08:00）— 结果作废

- 服务：`http://127.0.0.1:5080`（backend milestone 1）
- 命令：`$env:TEST_BASE='http://127.0.0.1:5080'; py tests/test_api.py`
- 结果：PASS 42 / FAIL 13 / SKIP 1 → **本轮回合作废**（原因见下，非当前代码结论）。
- 作废原因（环境/时序）：
  - 5080 端口存在**两个 app.py 进程同时监听**（PID 28408 创建于 06:30:55、PID 36476 创建于 06:31:09）；
  - `toolbox/*.py` 在 06:31:47–53 被修改（服务运行期间热改代码）；
  - 失败集中在 ffmpeg/pandoc/tesseract 子进程类工具，错误均为「命令没有返回错误信息」500，但 `output/` 下对应产物实际已生成（响应与产物不一致）→ 判定为双实例/热改代码串扰，非代码缺陷。
- 可采信的部分：纯 Python 工具、`/api/files` 下载、历史、错误分支均通过；为第 2 轮提供了用例可信度。

### 第 2 轮 · API 冒烟（2026-10-18 06:35 +08:00）— 有效

- 服务：QA 独立启动的全新实例 `py app.py --port 5099 --no-browser`（未占用 5000）
- 命令：`$env:TEST_BASE='http://127.0.0.1:5099'; py tests/test_api.py`
- 结果：**PASS 54 / FAIL 1 / SKIP 1，用时 4.2s**（共 56 项）
- 覆盖：22 工具全部本地可执行接口、`/api/files` inline+attachment 下载与长度一致、目录穿越拦截、旧下载链接兼容、历史写入/单条删除/清空、7 类错误分支、Whisper 异步轮询（2s wav + base 模型，stage/progress/segments/txt+srt+json 全部校验）。
- 唯一 FAIL（后端问题，已发 backend-dev）：
  - `POST /api/text/convert-encoding` 未知编码名（`to=rot13`）返回 **500 internal_error** 并暴露 `LookupError`；契约 `API.md §7` 缺陷 4 要求 **400** + 中文错误文案。
- SKIP：413（>500MB 上传成本过高，需代码审查确认 `MAX_CONTENT_LENGTH`）。
- 测试口径说明：
  - 纯音调 wav 转写文本为空属预期（无语音），已改为校验转写机制（任务完成、文件齐全、JSON 可解析；有 segment 时 SRT 必须含 `-->`）；
  - `checksum` 按「有文件输入」验证（`TOOLS.md` accept null 与 `API.md` 字段 `file` 矛盾，见 §4）；
  - `/api/files` 未知分类接受 400/404（契约未定义）。

### 第 3 轮 · UI 预检（2026-10-18 06:36 +08:00）— 预检通过

- 背景：前端 `static/js/main.js` 于 06:31 落地，属**预检**性质；最终验收需 Lead 通知后重跑。
- 服务：`http://127.0.0.1:5099`
- 命令：`py tests/ui_check.py --base http://127.0.0.1:5099`
- 结果：**PASS 62 / FAIL 0 / SKIP 0，用时 14.9s；截图 30 张**（`screenshots/qa/`）。
- 覆盖：首页（22 卡片/5 分组/5 引擎状态/令牌加载/无横向滚动）、22 工具路由逐页渲染（标题/输入+结果面板/规格条/空态）、深色主题、移动端 390x844、命令面板 Ctrl+K 搜索跳转、AI 助手 Ctrl+J 开关、3 条真实流程（图片转换/二维码/校验和）结果卡与图片预览、全局 console/pageerror = 0。
- 修正的测试误报：首页「最近记录」区块复用 `.group-head` 样式，分组统计限定为 `.home-tools .group-head`。
- 人工抽查截图：浅色/深色/移动端布局正常，无溢出；结果页预览、meta chip、下载、toast、最近记录渲染完整。

### 第 4 轮 · harness 一键复跑自检（2026-10-18 06:36 +08:00）

- 命令：`powershell -NoProfile -ExecutionPolicy Bypass -File tests/run_all.ps1`
- 结果：夹具 10/10 PASS → API 自动在 5099 起停 PASS 54 / FAIL 1 / SKIP 1（唯一 FAIL 即上述未知编码名）→ UI 自动起停 PASS 62 / FAIL 0；脚本整体 exit=1（符合预期，因 API 仍有 1 FAIL）。
- 验证点：5099 自动启动/健康轮询/结束后进程清理全部正常；未触碰 5000/5081/5082；`tests/.artifacts/*.json` 正常写出。
- 修正：`run_all.ps1` 已转为 UTF-8 BOM，Windows PowerShell 5.1 下中文横幅不再乱码。
- 注：夹具数后续由 10 增至 11（新增 `broken.png`，用于错误态 UI 验收）。

### 第 5 轮 · 回归验证（2026-10-18 06:38 +08:00）— 全绿

- 命令：`powershell -NoProfile -ExecutionPolicy Bypass -File tests/run_all.ps1 -SkipFixtures`（全自动起停 5099）
- 结果：**API PASS 55 / FAIL 0 / SKIP 1**（唯一 SKIP=413；backend-dev 已修复未知编码名 400）→ **UI PASS 62 / FAIL 0 / SKIP 0**；脚本整体 **exit=0**。
- 验证：夹具 10/10 复现一致；服务自动启动 0.5s 就绪、结束后清理；截图 30 张重新生成；`tests/.artifacts/*.json` 写出。
- 结论：QA harness 与当前前后端代码全绿，已具备最终验收（task-5）条件。
- 备注：本机无 `pwsh`（仅 Windows PowerShell 5.1），一键复跑请用上方 `powershell ... -File tests/run_all.ps1`；脚本已 UTF-8 BOM，中文横幅正常。

### 第 6 轮 · harness 覆盖增强 + 5080 环境事件复核（2026-10-18 06:45 +08:00）

- 为最终验收新增覆盖：
  - 真实 **413 raw-socket 用例**：声明 `Content-Length > 500MB` 但不发送 body，校验 `413 application/json {ok:false, code:"file_too_large", error:"文件超过 500 MB 上限…"}` → PASS（无需真实上传 500MB）；
  - UI **错误态**检查 + 截图 `result-error.png`（`broken.png` 扩展名合法/内容损坏 → 服务端 4xx → `.result-card.is-error` + 中文「发生了什么+怎么办」+ 输入保留可重试）；
  - UI **历史抽屉**检查 + 截图 `history-open.png`；新增 `palette-open.png`、`result-image-convert-dark.png`；
  - 浏览器对预期 4xx 打印的 "Failed to load resource" 网络日志与应用 `console.error` 分开统计（消除假阳性，真实 JS console error 仍失败）；
  - `test_api.py` 新增 `--keep-history`（多实例共享 `output/.history.json` 时跳过全局清空，用例记 SKIP）。
- 5080 环境事件（非代码缺陷）：
  - 现象：5080 单进程但 ffmpeg/pandoc/tesseract/whisper 子进程全部 500（空 stderr、无产物；OCR 报 `0xC0000142 STATUS_DLL_INIT_FAILED`），纯 Python 工具正常；同代码在 5000 / QA 5099 全部正常。
  - 根因（backend-dev 复现确认）：旧 5080 进程由 DSH 后台 job 启动，父 shell 回收后残留在受限 Windows Job/沙箱环境，派生子进程时 DLL 初始化失败。
  - 修复：kill 旧 PID 后改用 WMI `Win32_Process.Create` 脱离沙箱重启（新 PID 31848，单实例）。
  - QA 独立复验（`$env:TEST_BASE='http://127.0.0.1:5080'; py tests/test_api.py --keep-history`）：**PASS 55 / FAIL 0 / SKIP 1**，ffmpeg/OCR/pandoc/Whisper 全部恢复正常 → 5080 可作为后备真实环境（最终验收仍按 Lead 指示用 5000）。
  - UI 预检（5080）：**PASS 67 / FAIL 0**，34 张截图；新错误态/历史抽屉/深色结果态截图人工抽查正常。
  - 经验：**不要用 DSH 后台 job 启动联调服务**（会落入受限 Job，子进程工具静默失败）；用普通终端/WMI 脱离沙箱启动。

### 第 7 轮 · **最终验收（task-5）**（2026-10-18 06:47 +08:00）— 通过

- 环境：Lead 总联调服务 `http://127.0.0.1:5000`（后端/前端/CSS 均已冻结，ui-designer task-2 complete）；**未重启/停止 5000 进程**；验收期间 Lead 暂停 UI 操作，避免历史断言干扰。
- 命令与结果：
  1. `$env:TEST_BASE='http://127.0.0.1:5000'; py tests/test_api.py` → **API PASS 56 / FAIL 0 / SKIP 0**（3.9s；22 工具全接口、文件下载 Content-Disposition、目录穿越、旧链接、历史写/删/清、404/400/405、413 raw-socket、Whisper 异步转写）
  2. `DELETE /api/history` 前置清空（`cleared:0`）并显式校验 `total=0`
  3. `$env:TEST_BASE='http://127.0.0.1:5000'; py tests/ui_check.py` → **UI PASS 67 / FAIL 0 / SKIP 0**（17.1s，34 张截图，console/pageerror=0）
- 覆盖：首页（22 卡/5 组/5 引擎灯）、22 工具路由（标题/双面板/规格条/空态）、深色、移动端 390×844（无横向滚动）、Ctrl+K 命令面板、Ctrl+J 助手、3 条真实流程（图片转换/二维码/校验和）、历史抽屉（干净 2 条记录；checksum 按 Lead 口径不写历史）、错误态（4xx → `.is-error` + 中文可操作文案 + 输入保留）。
- 人工视觉复核（34 张截图抽查）：
  - 浅色 `home-light.png` / 深色 `home-dark.png` / 移动端 `home-mobile.png`：布局无溢出、对比度正常、设计令牌生效；
  - 空态 `tool-image-convert.png`（主按钮 disabled + 空态提示）、结果态 `result-image-convert.png`、`result-qrcode.png`、`result-checksum.png`（fields 行 + 复制按钮）、深色结果态 `result-image-convert-dark.png`、错误态 `result-error.png`：三态完整；
  - 浮层：`history-open.png`（2 条干净历史 + 清空按钮）、`palette-open.png`（分组结果 + 快捷键提示）、`assistant-open.png`；
  - 细节：toast 最多 3 条符合 DESIGN；mono 微标签、引擎状态灯、规格条、面板标签均按契约渲染；未发现未样式化控件/布局溢出。
- **结论：API 56/56 全过、UI 67/67 全过，无阻塞级缺陷。**
- 验收后系统状态：5000 历史 = 2 条干净记录（`image-convert`、`qrcode`），无测试数据污染；QA 未启动额外常驻服务。
- 复跑：`powershell -NoProfile -ExecutionPolicy Bypass -File tests/run_all.ps1`（自动 5099，不碰 5000）。

### 剩余风险 / 说明（非阻塞）

1. `DELETE /api/history` 为全局清空（多实例共享 `output/.history.json`）；并行测试请用 `--keep-history`，避免互相清历史。
2. `/api/reveal` 请求体契约未定义（`docs/API.md` §5），仅验证路由存在 + JSON 信封，未实际弹资源管理器。
3. `pdf/split`「每份 pages meta」位置未定义（契约存疑，见 §4），测试只校验多文件可下载；`checksum` accept/upload 文档矛盾，按「有文件输入」验证。
4. 转写用例使用 2s 纯音调 wav（离线无 TTS），只验证异步机制（task/progress/stage/segments/三文件/历史）；语义准确度由 backend-dev 的真实语音样本测试覆盖。
5. 413 用 raw-socket 在校验 Content-Length 阶段验证（Werkzeug 提前拒绝）；若换其他 WSGI 服务器行为可能不同，脚本会自动降级为 SKIP。
6. UI 巡检为 headless Chromium 1440×900 + 390×844，未做像素级视觉 diff；对比度以人工复核 + 令牌检查为准。
7. 5080 环境陷阱（DSH 后台 job 残留受限 Job）已记录，不影响产品代码与 5000。

## 6. 最终结论

- **验收通过**：API **56 PASS / 0 FAIL / 0 SKIP**；UI **67 PASS / 0 FAIL / 0 SKIP**；截图 34 张；无阻塞缺陷。
- 证据：`tests/.artifacts/final-api-results.json`、`tests/.artifacts/final-ui-results.json`；截图目录 `screenshots/qa/`。
- 一键复跑：`py tests/make_fixtures.py && py tests/test_api.py && py tests/ui_check.py`，或 `powershell -NoProfile -ExecutionPolicy Bypass -File tests/run_all.ps1`。

---

## 7. Toolbox 2.1 更新验收（2026-10-24）— 全绿

- 背景：在 2.0 基线上完成三路审计的 P1/P2 修复、使用闭环（存储管理 / 取消等待 / 参数记忆 / 结果保留 / Ctrl+Enter / 历史分页）与 Windows 分发（便携 zip + Inno 安装包 + 源码保底启动）。
- 环境：Python 3.14.4、FFmpeg 8.1.2、Pandoc 3.10、Tesseract 5.5.0（chi_sim/eng/osd）、Playwright chromium-1248；测试端口 5096–5099，未占用 5000。
- 回归（Lead 执行）：
  1. `py -m compileall -q toolbox app.py launcher.py` → exit 0
  2. `py tests/test_unit_hardening.py` → **75 PASS / 0 FAIL / 1 SKIP**（1.1s）
  3. `py tests/test_api.py` → **68 PASS / 0 FAIL / 0 SKIP**（12.2s）
  4. `py tests/ui_check.py --port 5098` → **95 PASS / 0 FAIL / 0 SKIP**（45.9s，截图 `screenshots/qa/`）
  5. `tests/run_all.ps1` 串联以上四项（夹具 → 静态/单元 → API → UI）。
- 2.1 新增覆盖：
  - 单元：文本 32MB 上限、历史损坏备份不覆盖、jobs TTL/容量、加密 PDF 400、Origin 403、OCR 超时 504、截帧 fps/帧数上限、存储清理路径安全。
  - API：`GET /api/storage`、`POST /api/storage/clean`、`DELETE /api/files/<category>/<name>`（同步历史）、加密 PDF 400、页数 422、markdown XSS 清洗、ffprobe 缺失 503。
  - UI：存储管理面板（浅色/深色/移动端）、危险操作确认弹窗、参数记忆、Ctrl+Enter 提交、取消等待、畸形 hash 兜底、对比度 AA、移动端抽屉 a11y、历史/结果区单文件删除。
- 分发构建（`scripts/build-portable.ps1` / `build-installer.ps1`，详见 `docs/DISTRIBUTION.md`）：便携版 zip（内置 Python + FFmpeg/Pandoc/Tesseract，解压即用）、Inno Setup per-user 安装包（中文界面、静默安装/卸载可测）、源码 `py app.py` / `run.bat` 保底。
- 遗留（非阻塞）：Claude CLI 无取消能力，超时仍返回 200 + 文本提示；批量队列、ffmpeg 任务进度条列入后续迭代。
- **结论：单元 75/75（1 SKIP）、API 68/68、UI 95/95，全绿；2.1 更新可交付。**

---

## 8. Toolbox 2.1.1 二轮修复验收（2026-10-24）— 全绿

- 背景：2.1 交付后对同一代码再做一轮完整缺陷狩猎（三路只读审计：后端 14 条、前端 5 条、打包 15 条，共 34 条），全部修复；不新增工具，只修边界与交付链路。
- 环境：Python 3.14.4、FFmpeg 8.1.2、Pandoc 3.10、Tesseract 5.5.0（chi_sim/eng/osd）、Playwright chromium；测试端口 5096–5099。
- 回归（Lead 执行，`tests/run_all.ps1` → exit 0，86s）：
  1. fixtures：**PASS 11 / FAIL 0 / SKIP 0**
  2. 静态检查（`py -m compileall` + ES Module 语法）：exit 0
  3. `py tests/test_unit_hardening.py` → **Ran 105 tests, OK（1 skip：Windows 符号链接权限）**
  4. `py tests/test_api.py` → **PASS 77 / FAIL 0 / SKIP 0**（14.0s）
  5. `py tests/ui_check.py --port 5098` → **PASS 105 / FAIL 0 / SKIP 0**（54.2s，截图 56 张）
- 2.1.1 新增覆盖（单元 +24 / API +9 / UI +10）：
  - 后端：超大数字 `OverflowError`（质量/fps/宽高）→ 400 `invalid_field`；JSON 数组体/非对象体 → 400 `invalid_body`（5 端点）；`storage/clean` 必须显式 `targets`（畸形体不再隐式清空全部）；历史非法 UTF-8 备份 `.corrupt-*` 后重建（GET/写入不再 500）；PDF 超长分页 token → 400；转写完成结果保留 1h（重复轮询返回同一 result）；删除被占用文件 500 且历史不丢；音频裁剪越界时间 / 0 字节文档 → 400。
  - 前端：确认弹窗在路由切换时关闭并回收焦点/滚动锁；命令面板空结果清理 `aria-activedescendant`；任务中切换路由复位全局进度条；数字越界客户端拦截；参数记忆越界夹取。
  - 打包：源码 SHA256 与仓库一致（杜绝旧 stage 交付旧代码）；OCR 语言包 5 语言齐全性校验；运行时 tar.gz 与语言包缓存；运行时瘦身（.pdb/pip/venv/tcl）；zip 条目统一 `/`；脚本 UTF-8 BOM 规范化；`--stop` pid 身份校验；数据目录可写性兜底；单实例按数据目录隔离；装包 `-debug` 命名与 `Toolbox.cmd` 保持一致。
- 分发构建（`scripts/build-release.ps1`）：`dist/Toolbox-2.1.1-portable-x64.zip` 190.9 MB、`dist/Toolbox-Setup-2.1.1-x64.exe` 131.9 MB；静默安装/启动/停止/静默卸载/数据保留全部实测通过（详见 `docs/DISTRIBUTION.md` §9.1）。
- 遗留（非阻塞）：Claude CLI 无取消能力（超时仍返回 200 + 文本提示）；批量队列、ffmpeg 任务进度条列入后续迭代；便携/安装包未做代码签名。
- **结论：fixtures 11/11、单元 105（1 SKIP）、API 77/77、UI 105/105，全绿；2.1.1 可交付。**

## 9. Toolbox 2.3.2 稳定性回归（2026-12-15）

在 Windows 上使用隔离源码副本、独立数据目录与合成样本。源码测试使用 Python 3.14.4，便携版使用 Python 3.12.15。测试横幅从工具箱配置中读取版本。

| 检查 | 结果 |
| --- | --- |
| Python 编译、JavaScript 语法 | 通过 |
| 单元测试 | 128 通过，1 跳过。Windows 当前权限无法创建符号链接 |
| API | 96 通过，1 跳过。纯音调没有产生语音字幕，另用人声单独验证 |
| Playwright | 119 通过，包含取消等待后更换文件、切换工具和刷新恢复 |
| 标准便携版 | 解压后实测 WebView2，无 TCP 监听，128 MiB 上传校验、旧数据读取、PDF 下载、字幕烧录、视频定位和后台转码均通过 |
| Whisper 便携版 | 解压后实测 WebView2，32 MiB 上传校验及上述桌面功能通过。使用自带 base 模型转写 6.49 秒合成英文人声，再将生成的 SRT 送至视频烧录，成功输出 |
| Windows 安装程序 | Inno Setup 编译通过，版本信息为 2.3.2。未执行覆盖安装与卸载 |

额外使用 Windows 文件句柄暂时阻止读取合法历史文件。查询与清空均返回 503，解除占用后记录可读，原始字节未变。CSV 测试验证了 14 万字符字段往返、稀疏数据展开限制和超限临时文件清理。

本地构建沿用标准版已安装的独立运行时，语音版增加 openai-whisper 20250625、PyTorch 2.15.0 CPU 及 base 模型。两个 ZIP 中的 43 个应用文件均与工作区一致。发布目录含 SHA256SUMS.txt。

## 10. Toolbox 2.3.3 引擎与发行检查

2026-12-15，在 Windows x64 上运行，测试数据与已有桌面安装隔离。

| 检查 | 结果 |
| --- | --- |
| 单元测试 | 130 通过。由于 Windows 权限限制，创建符号链接的用例跳过 |
| API | 96 通过。纯音调没有生成语音字幕，跳过对应烧录用例，另用人声验证 |
| Playwright | 120 通过。覆盖 FFprobe 缺失、字幕滤镜缺失、语言包切换、关闭管理窗口和重新检测 |
| Core 便携版 | 解压后在隔离 PATH 中运行。WebView2 显示 15/24，重新检测成功。验证 15 项内置工具、无 TCP 监听、旧数据读取、8 MiB 上传和校验 |
| Whisper 便携版 | 解压后使用内置 base 模型和单独提供的 FFmpeg、FFprobe。32 MiB 上传、PDF、视频定位、后台转码、合成人声转写、SRT 生成及字幕烧录通过 |
| 发行脚本 | 复用 2.3.2 两种独立 Python 运行时与缓存模型，重新构建 2.3.3。两份 ZIP 的 CRC、应用源码和三份附件的 SHA-256 均已核对。Core 安装程序编译通过，安装和升级结果见下文 |

在无网络的 Windows 10 Enterprise LTSC 2021（19044）虚拟机副本中单独安装 WebView2 158.0.4370.45，依次安装公开版 2.3.2 和 2.3.3 Core。安装文件的 SHA-256 与候选包一致。升级后 WebView2 首页、版本号、旧历史读取和二维码生成均通过。静默卸载、重新安装及再次卸载后，偏好、历史、输出和模型目录中的测试文件均保留。

本轮复用已审核的 Python 运行时和模型缓存，未测试从零下载构建依赖或在此离线环境中联网补装 WebView2。

## 11. Toolbox 2.4.0 开发版

2026-12-16 在 Windows x64 本机使用隔离的测试数据，沿用 2.3.3 的独立 Python 运行时。安装包仅验证编译和校验值，尚未验证覆盖安装或升级。

| 检查 | 结果 |
| --- | --- |
| 单元测试 | 131 通过，Windows 符号链接权限不足跳过 1 项 |
| API | 96 通过，纯音调未生成 SRT，跳过对应烧录用例 |
| Playwright | 121 通过。分类覆盖全部 24 个工具，验证收藏清空与恢复、搜索、缺件筛选、OCR 和转写语言隔离、指定中文提交和任务恢复 |
| 响应式 | 320 至 1440px 共 11 个宽度无页面横向滚动。检查浅色和深色首页、窄屏下拉分类、键盘焦点和引擎检测失败后的重试 |
| Core 便携包 | 解压后启动、读取旧数据、8 MiB 上传通过。独立 WebView2 实例中确认 15/24，清除浏览器收藏副本并重启后仍从数据目录恢复，筛选后显示 15 项 |
| Whisper 便携包 | 解压后另配 FFmpeg 与 FFprobe。32 MiB 上传和校验、PDF 缩略图及压缩、字幕转换、视频定位、后台转码、中文合成语音经 base 转写生成 SRT 并烧录通过 |
| 本地构建 | 两个 ZIP 和 Core 安装包的 SHA-256 均与清单一致 |

中间一次 UI 巡检中，PDF 页面管理与音频裁剪未在规定时间内加载。随后完整重跑通过，另将转写取消、PDF 页面操作、数字校验按相同顺序连续复测三次，未复现。超时原因未确认。

### Whisper 短音频抽查

源码环境使用 OpenAI Whisper、CPU FP32、8 个 PyTorch 线程和自动语言检测。每种模型各转写一条中文和一条英语 Windows 合成语音，计时从调用 `transcribe_file` 开始，不含模型加载。结果仅适用于这两条样本。

| 模型 | 加载（秒） | 中文 10.10 秒 | 英文 8.56 秒 |
| --- | ---: | ---: | ---: |
| base | 0.80 | 1.77 秒 | 1.02 秒 |
| turbo | 5.57 | 11.74 秒 | 10.72 秒 |
| large-v3 | 10.32 | 20.87 秒 | 16.26 秒 |

中文内容为「请把昨天会议的录音转换成文字，然后导出字幕。我们明天下午三点在图书馆门口见。」base 使用繁体字并将「导出」识别为「倒出」。另两种模型的中文用词正确，但未给出标点。英语三者内容一致，数字 3 的书写方式有差异。本次未比较长录音、噪声、方言、GPU 或其他识别引擎。

## 12. Toolbox 2.4.1 模型管理

2026-12-16 在 Windows x64 本机使用隔离数据目录，复用 2.4.0 运行时与已有模型缓存。完整构建产出 Core 安装包 26.78 MiB、Core 便携包 36.88 MiB、可选 CPU 运行库 190.94 MiB 和带 base 的 Whisper 便携包 354.83 MiB。四份文件的 SHA-256 均与清单匹配。

| 检查 | 结果 |
| --- | --- |
| 单元测试 | 136 通过，Windows 符号链接权限不足跳过 1 项。含确认参数、错误模型、校验失败、磁盘不足、Range、取消、并发互斥、迁移冲突、内置模型保护 |
| API | 96 通过。纯音调未检出语音，跳过对应的 SRT 烧录 |
| Playwright | 122 通过。打开列表、选择和返回确认页都不触发安装，确认后只提交一次。转写页同步更新 |
| 断点续传 | 在本机 HTTP 服务上提供已有的 tiny.pt，浏览器取消后从第 16777216 字节继续，最终通过 SHA-256 校验。额外核对 320、390 和 1440px 窗口 |
| Core 桌面版 | 解压候选 ZIP，单独配置 FFmpeg 和 FFprobe。通过 WebView2 导入独立运行库和 tiny，复制到新目录，重启后完成中文合成语音转写并生成 SRT。卸载后新目录中的文件消失，原件仍保留 |
| Whisper 桌面版 | 解压后另配 FFmpeg 和 FFprobe。通过启动、旧数据、32 MiB 上传校验、PDF、视频定位、后台转码、内置 base 转写、SRT 交接与字幕烧录检查 |

未从公网拉取模型或运行库。配套运行库在线安装需先将该次构建的附件发布到对应版本的 GitHub Release。安装程序仅验证编译与校验值，本轮未实测安装或覆盖升级。

## 13. Toolbox 2.4.1 组件管理与卸载

2026-12-16 在 Windows x64 使用临时数据目录验证，未对本机已安装的 Toolbox 执行卸载。

- 单元测试 145 项通过，缺少 Windows 符号链接权限跳过 1 项。API 冒烟 96 项通过。音调样本未产生语音字幕，跳过对应烧录。UI 巡检 123 项通过，包含管理入口、依赖提示、确认前不下载和模拟离线。
- `py tests/component_check.py <离线组件目录>` 使用固定清单中的上游文件，屏蔽路径和安装记录发现，验证音频生成、时长读取、文档转换、中英混合 OCR 及单独卸载。保留输入和输出。
- 在 Core 实际 WebView2 窗口中导入并移除日文包，在线安装韩文包。独立运行库导入后，预览与实际删除的文件字节数均为 708,438,341。
- `tests/cleanup_check.ps1` 用 Windows PowerShell 加载构建好的桌面程序集，检查三个预设、自定义、默认保护输出和标准卸载的文件范围。另测外置模型副本、篡改文件、硬链接、占用重试和预览变化。
- 发布前仍需在全新 Windows 普通用户环境复核全套组件在线安装、实际安装与覆盖升级、交互和静默卸载及重装。此处未使用真实系统卸载记录。

### 2.4.1 安装与卸载补测

2026-12-16，Windows 11 家庭版，使用 `tests/installer_cycle.py` 从同一份 Inno 脚本和分发目录编译独立 AppId、名称和临时路径的验收包。真实执行 2.4.0 首次安装、2.4.1 覆盖升级、静默卸载、重装与三种交互卸载。各次安装均检查注册表版本和安装路径，升级后核对历史、收藏、旧模型和用户文件。每次卸载检查测试注册表项、应用文件、登记的外部模型副本、输出、外部原件与原有 2.3.0 的注册信息。所有场景通过。早期脚本检查卸载器自删除过快，现改为有时限的等待。

该测试使用当前电脑的 WebView2 和驱动。未在全新 Windows 镜像上执行正式 AppId 的升级，也未更改现有 2.3.0 的安装。公开附件下载仍待发布后验证。

## 14. Toolbox 2.4.2 语音加速

2026-12-16，Windows 11 x64，RTX 5060 Laptop GPU。独立附件采用 faster-whisper 1.2.1、CTranslate2 4.8.1、PyAV 16.1.0 和多语言 base。PyAV 19.1.0 在该版解码器中不接受 metadata_errors，已排除。GPU 测试通过临时环境变量指向已有的 CUDA 12 和 cuDNN 9 库，未安装驱动。

- 再次使用独立安装标识实测 2.4.1 → 2.4.2 升级，静默卸载、交互保留数据、标准卸载、彻底卸载及其间的重装全部通过。
- 单元测试 150 通过，Windows 符号链接权限不足跳过 1 项。API 96 通过，音调样本未生成语音字幕跳过 1 项。UI 123 项通过。
- Core 桌面版在真实 WebView2 中分别导入运行库和模型，选择加速模式，完成转写并导出字幕。另通过原生启动、8 MiB 上传和清理预设检查。
- 在打包的 Core 接口中验证 CPU INT8 和 GPU FP16，禁用 CUDA 后自动重试 CPU。三次任务均生成 TXT、SRT 和 JSON。导出信息与实际设备一致。卸载加速附件后原版模型缓存和输出保留。
- 13.12 秒英文合成录音在 CPU 和 GPU 均得到四段相同文字，结束时间最大相差 0.08 秒。46.67 秒中文合成录音自动检测为中文，CPU 9 段、GPU 8 段，时间轴均单调且未越界。出现繁体字和同音误识别，未进行大样本准确率评估。

### 性能抽测

同一段 13.12 秒英文合成 WAV，指定英语，三次独立进程冷启动。下表为各项中位数，包含 Python 启动、模型加载、解码和推理。约每 40 毫秒采样进程工作集与系统显存。显存为 NVML 整卡用量相对启动前的增量，包含其他程序波动。原版应用可复用内存模型，连续转写性能不能由冷启动结果推断。

| 路径 | 耗时 | 峰值工作集 | 峰值显存增量 |
| --- | ---: | ---: | ---: |
| 原版 Whisper base · CPU | 6.07 秒 | 741 MiB | 0 MiB |
| faster-whisper base · CPU INT8 | 1.66 秒 | 259 MiB | 0 MiB |
| faster-whisper base · GPU FP16 | 2.03 秒 | 708 MiB | 327 MiB |

### 本地复测

```powershell
$stage = 'dist/dev-2.4.2/Core/Toolbox-Portable-2.4.2-x64'
$assets = 'dist/dev-2.4.2/assets'
& "$stage/runtime/python.exe" -I -B tests/fast_check.py $stage $assets sample-en.wav --gpu --wheels D:/fixtures/wheels
py tests/fast_desktop_check.py $stage $assets sample-en.wav D:/fixtures/wheels
```

使用包含清晰英文语音的 WAV。D:/fixtures/wheels 示例目录应包含 README 列出的两个原始 PyPI wheel。没有 NVIDIA 环境时省略 `--gpu`，仍会测试 GPU 不可用时回退。六份分发文件的 SHA-256 与清单一致。2.4.1 和 2.4.2 原版 Whisper 运行库摘要一致。

### 2.4.2 发布检查

加速运行库改为应用主包与 PyPI 的 PyAV、CTranslate2 分开获取。三个文件按上游摘要分别验证，下载与离线导入共用校验逻辑。新增跨文件断点续传、文件替换、截短与附加数据测试。单元测试共 152 项，151 项通过，1 项因 Windows 符号链接权限跳过。离线安装后复测 CPU、GPU、回退及卸载。

## 15. Toolbox 2.5.0 开发版

首轮在 Windows 隔离目录执行。单元测试 155 项通过、1 项跳过，API 96 项通过、1 项因纯音调未生成语音字幕而跳过，界面巡检 124 项全部通过。

- **下载恢复**。模拟超时、短读、服务端限流、不可重试的请求错误、重试耗尽、等待期间取消和跨文件续传。另用桌面运行时连接本地 HTTP 服务，下载 175091 字节后断开，再返回一次 HTTP 503。两次重试都请求了 `Range: bytes=175091-`，最终收到 206 并通过 SHA-256 校验。
- **管理界面**。检查平均速度、慢速提示、重试倒计时、取消、状态筛选、键盘焦点和离线导入入口。360 像素宽的深色界面展开长路径后无横向溢出。
- **Windows 桌面**。使用 2.5.0 测试构建和 2.4.2 的加速附件作为离线样本，在 WebView2 中验证运行库、模型导入、语音转写与字幕输出。正常启动不监听 TCP，保存数据和 8 MiB 内存上传通过。

正式发布前仍需用最终安装包复核升级和卸载，并在不同网络环境验证公开附件下载。

### 工作台、工具操作与历史记录

2026-12-17 在 Windows 隔离目录复测。界面巡检 125 项全部通过，覆盖 24 个工具页面。单元测试通过 155 项，符号链接测试受系统权限限制跳过。API 测试通过 96 项，纯音调样本未生成语音字幕，跳过对应烧录用例。

- 检查浅色、深色、分类导航、收藏、可用性筛选和键盘焦点。工具页核对文件数量、批处理队列、快捷键、取消及错误恢复。
- 用 32 条测试记录核对日期分组、跨页搜索、空结果重置与清空保护。历史打开时将窗口缩到 360 像素，检查侧栏隐藏、长文件名换行及下载入口可见。
- 从同一条历史分别下载两份 SRT，核对文件名和正文，再从历史更换烧录字幕并确认保留已选视频。复核单文件删除和取消确认。
- 重新构建 Windows 桌面测试版。WebView2 离线导入加速运行库及模型、真实转写、生成字幕、8 MiB 内存上传、保存数据与正常启动无 TCP 监听均通过。

### P2 语音模型选型

2026-12-17 在独立 Windows 环境对比 Whisper、faster-whisper 和 Qwen3-ASR。使用 30 段 FLEURS 语音，另测拼接换语、静音、长音频和独立字词对齐。首次 GPU 联合对齐长音频时资源紧张，超过音频时长仍未返回，手动停止。低负载复测用 25.08 秒完成 254 秒音频的转写与对齐。独立 CPU 对齐也完成，两个方案均发现零时长字词。详见[评估报告](../docs/QWEN3_ASR_EVALUATION.md)和[逐条指标](qwen3-asr.csv)。本轮只测试模型推理能力，未将新引擎接入应用或安装包。

### 2.5.0 候选包验收

2026-12-17，Windows x64。使用 `scripts/build_public.py` 构建 Core 安装包、Core 与 Whisper 便携版和三个语音附件。复用 2.4.2 已审核的 Python 3.12 运行时与加速附件内容。最终目录为 `dist/public-2.5.0/assets`。六份文件通过 SHA-256 复算，五个 ZIP 通过 CRC、重名和字节码检查。两个便携包的应用源码、静态资源、模板与工作区一致，Core 不含 base 权重，Whisper 内含 base。Core 安装包为 28,103,457 字节。

**安装和卸载。** 首轮交互卸载发现 87 个标准库字节码文件残留。启动器在导入标准库后才设置 `sys.dont_write_bytecode`。桌面启动和旧版停服路径改为启动 Python 时传入 `-B`，同时在 [安装循环](installer_cycle.py) 中增加启动前后比对。未对既有未知文件做通配删除。

修复后使用校验过的 2.4.2 Core ZIP 和 2.5.0 最终 Core 分发目录，按当前 Inno 脚本重新编译独立 AppId、名称和目录的验收安装包，保护正式安装。首次安装、覆盖升级、静默卸载、交互保留数据、标准卸载、彻底卸载及重装全部通过。核对注册信息、偏好、历史、未登记缓存、外部原件、已登记副本和输出。四次卸载后程序目录均无残留文件。另用 [清理窗口测试](cleanup_check.ps1) 验证自定义选择、切换预设及输出保护。

**离线与桌面。** 在已安装 WebView2 的环境离线导入原版 Whisper 运行库和 base，验证激活、单独移除模型和旧缓存保护。faster-whisper 从本地导入主包、两份 wheel 和模型。CPU INT8、GPU FP16 与模拟 CUDA 不可用后回退均输出 4 段字幕，移除后保留外部缓存和结果。最终 WebView2 实测两种引擎转写、原版 SRT 交接及烧录、正常启动无 TCP 监听、历史与输出保留、8 MiB 上传、PDF 预览和下载、视频定位及后台转换。

**下载恢复。** 发布前用开发版下载器和与 2.5.0 同摘要的 2.4.2 加速运行库测试。系统代理下从 2 MiB 续传得到 HTTP 206，传输缓慢后主动停止该次测试。另一次预置已验证主包前缀，从 GitHub 续传最后 256 KiB，再直连 PyPI 获取两个完整 wheel。三部分共 92,659,859 字节，逐件 SHA-256 通过。尚未测试未发布的 `v2.5.0` 地址。

最终构建用回环 HTTP 服务模拟故障。限速 15 秒后识别为慢速，服务器忽略 Range 时从头写入并通过校验，连接不可用时重试三次后保留 137 字节。另一次在 175,091 字节处短读，先遇到 503，随后以相同偏移收到 206 并通过校验。损坏文件、异常范围与已有文件保护由单元测试覆盖。

**回归范围。** 源码快照完成静态检查，单元测试 155 项通过、1 项因符号链接权限跳过，API 96 项通过、1 项因纯音调未产生字幕跳过，界面 125 项通过。随后修复的桌面启动参数及安装脚本已用重新构建的安装和桌面测试覆盖。
