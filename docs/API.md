# 工具箱 API 与后端契约

> 本文件是后端重构与前端调用之间的合同。**路径、字段名、状态码、响应信封以本文件为准。**
> 设计目标：统一响应、可恢复的历史记录、统一安全文件服务、能力探测、惰性加载 Whisper、修复旧版缺陷、输出存储管理、可移植分发（源码/便携版/安装包）。

## 1. 后端目标结构

```
app.py                     # 薄入口：create_app() + CLI（--server flask|waitress、--data-dir）
launcher.py                # 桌面后端入口，支持命名管道和兼容的 HTTP 模式
toolbox/
  __init__.py              # create_app()：环境初始化（TESSDATA_PREFIX、打包日志）、Origin 拦截、蓝图注册、错误处理
  config.py                # 数据目录解析、路径/限制/格式常量、版本号、BIN_DIRS、超时
  capabilities.py          # 引擎探测（ffmpeg/ffprobe/pandoc/tesseract/whisper），缓存快照、锁外探测
  textio.py                # 大文件保护（read_upload_bytes/read_text_file/chunked_hash）、页数/张数上限、HTML 清洗
  storage.py               # ID、上传保存、输出分类、文件 URL/mime、安全文件服务（CSP）、历史存储、存储统计/清理
  desktop_server.py        # Windows 命名管道、分块上传和流式响应
  media_tasks.py           # FFmpeg 任务进度、取消及发布
  jobs.py                  # 转写和媒体任务注册表（线程安全、TTL、容量上限）
  whisper_service.py       # Whisper 惰性模型加载/切换/缓存检测（顶层不 import whisper）
  subprocess_utils.py      # run() 封装：超时、错误尾行、返回码、引擎查找
  helpers.py               # 时间戳格式化、路径校验、文本解码探测、ToolError、ok() 信封
  blueprints/
    __init__.py
    pages.py               # /、/api/health、/api/capabilities、/api/history、/api/files/...、/api/storage
    transcribe.py          # /api/models、/api/model、/api/transcribe...
    convert.py             # /api/ffmpeg/...
    documents.py           # /api/doc/...、/api/ocr...
    pdf.py                 # /api/pdf/...
    images.py              # /api/image/...
    text_tools.py          # /api/text/...、/api/tools/...
    media.py               # /api/media/...
```

- **顶层绝不 import whisper / torch / pdfplumber / pandas 等重依赖**：全部在函数内部惰性导入，缺失时返回能力不可用而不是启动崩溃。
- 启动时**不加载 Whisper 模型**；首次转写任务内加载（任务 stage 呈现给前端）。
- 单次提交文件的有效载荷合计上限 500 MiB（524,288,000 字节），包含同名字段和本地字幕。multipart 表单头、分隔符与参数额外预留 1 MiB，编码后的请求体最大 501 MiB。非 multipart 请求体上限仍为 500 MiB。单个工具可以声明更小的上限。写请求跨站 Origin/Referer 校验失败返回 403。
- 数据目录在启动时创建：`uploads/`、`output/{transcriptions,conversions,documents,media}/`、`logs/`；源码模式默认仓库根，打包模式默认 `%LOCALAPPDATA%\Toolbox`（`TOOLBOX_DATA_DIR` 可覆盖）。
- 线程安全：转写任务与历史写入用 `threading.Lock`；历史读取损坏时备份为 `.history.corrupt-*.json` 再重建，绝不静默覆盖。

## 2. 响应约定

### 成功（HTTP 200）

```json
{
  "ok": true,
  "message": "转换完成",
  "data": {
    "kind": "file",
    "files": [
      {
        "name": "photo_a1b2c3.webp",
        "url": "/api/files/documents/photo_a1b2c3.webp?download=1",
        "inline_url": "/api/files/documents/photo_a1b2c3.webp",
        "size_bytes": 86144,
        "mime": "image/webp",
        "kind": "image",
        "category": "documents"
      }
    ],
    "text": null,
    "html": null,
    "fields": null,
    "meta": [{ "label": "格式", "value": "WEBP" }, { "label": "耗时", "value": "1.2s" }],
    "preview": { "type": "image", "url": "/api/files/documents/photo_a1b2c3.webp" }
  }
}
```

`data.kind` 取值与必填字段：

| kind | 用途 | 必填 |
|---|---|---|
| `file` | 单个输出文件 | `files[1]` |
| `files` | 多个输出文件 | `files[n]` |
| `text` | 文本结果（OCR/提取文本/转写纯文本） | `text`, 可选 `files` |
| `html` | Markdown 渲染结果 | `html` |
| `fields` | 键值结果（校验和等） | `fields:[{label,value,copy?}]` |
| `transcript` | 转写结果 | `text`, `segments`, `language`, `files` |
| `data` | 仅状态/统计，无文件 | `meta` |

- `files[].url` 带 `?download=1`（附件下载）；`inline_url` 用于预览（`Content-Disposition: inline`）。
- `files[].kind` ∈ `audio|video|image|document|archive|text|other`，用于前端选图标/预览。
- `files[].category` ∈ `transcriptions|conversions|documents|media`。
- 多文件结果（如 PDF 拆分）允许在单个 file 条目上附带 `pages`、`meta` 等附加字段（前端在文件行内展示）。
- `meta` 统一为 `[{label, value}]`，前端渲染成 chip；文件大小/格式/耗时等由后端给出中文 label。
- `preview.type` ∈ `image|audio|video|pdf|text|none`，`url` 用 inline_url。

### 失败（HTTP 400/404/413/415/422/500/503）

```json
{ "ok": false, "error": "无法读取该音频：文件可能已损坏。请换一个文件重试。", "code": "invalid_audio" }
```

- `error` 是可直接展示给用户的中文句子：**发生了什么 + 怎么办**。
- `code` 可选，机器可读。常用 code：

| HTTP | code | 含义 |
|---|---|---|
| 400 | `invalid_param` / `invalid_field` / `encrypted_pdf` / `invalid_encoding` | 参数非法 / 数字或枚举字段非法（含溢出、NaN）/ PDF 已加密需先解锁 / 编码名或内容无法处理 |
| 400 | `invalid_body` / `missing_targets` / `invalid_targets` / `invalid_parts` / `invalid_pages` / `invalid_time` / `invalid_doc` | JSON 体不是对象或无法解析 / 破坏性清理未显式给 targets / targets 含未知项 / PDF 页码或份数非法 / 媒体时间越界 / 空文档或文档无法解析 |
| 403 | `cross_origin_forbidden` | 跨站写请求（Origin/Referer 的 Host 与 Host 头不一致） |
| 404 | `not_found` / `file_not_found` | 路由或文件不存在（可能已被清理） |
| 409 | `model_busy` | 正在转写时切换模型 |
| 413 | `table_too_large` | 表格展开超过 500 万个数据单元格，或导出超过上限（CSV 32 MiB、JSON 128 MiB） |
| 413 | `file_too_large` | 同一请求的文件总量超过 500 MiB、multipart 封装后超过 501 MiB，或工具自己的单文件限制被触发 |
| 415 | `unsupported_media_type` | 不支持的请求体类型 |
| 422 | `pdf_too_many_pages` / `too_many_images` / `too_many_frames` / `fps_too_high` | PDF 页数、图片张数、截帧总帧数或抽帧频率超过上限 |
| 500 | `html_cleanup_failed` | 清洗 HTML 时读写失败。未发布文件，也不写入成功历史 |
| 500 | `*_failed` | 处理失败，`error` 含可操作原因 |
| 503 | `engine_missing` / `too_many_tasks` | 引擎缺失（提示安装） / 转写任务数已达上限（20） |
| 503 | `history_unavailable` / `history_backup_failed` | 历史暂时无法读取或加锁，或损坏文件无法备份。停止重建并保留原文件 |
| 504 | `ocr_timeout` / `timeout` | OCR 超过 tesseract 120s；ffmpeg 600s / pandoc 300s 超时（`timeout`，中文提示缩小输入） |

- 413 示例 `{"ok":false,"error":"每次提交的文件合计不能超过 500 MiB，含表单的请求不能超过 501 MiB。","code":"file_too_large"}`
- 413 文本类：`{ok:false,error:"文本文件超过 32 MB 上限，请拆分后再试。",code:"file_too_large"}`
- 404（路由不存在、文件不存在）一律返回 JSON 错误信封；页面只有 `/`，不会命中 404。

## 3. 通用文件服务

`GET /api/files/<category>/<path:name>`

- `category` ∈ `transcriptions|conversions|documents|media`
- 默认 `Content-Disposition: inline`；`?download=1` 时 attachment（`download_name=name`）。
- 用 `resolve()` 校验最终路径必须在 `output/<category>/` 内，防目录穿越（400/404）。
- MIME 用 `mimetypes.guess_type`；文本类补 `charset=utf-8`。
- `.html` 输出额外返回 `Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; sandbox` 与 `X-Content-Type-Options: nosniff`（pandoc/HTML 结果不允许执行脚本）。
- 404：`{ok:false,error:"文件不存在，可能已被清理。"}`

`DELETE /api/files/<category>/<path:name>`

- 删除单个输出文件，并同步清理 `output/.history.json` 中引用它的条目（文件被删空的条目整体移除）。
- 成功：`{ok:true,message:"已删除",data:{kind:"data",files:[…]}}`，`files` 为受影响历史条目或 `null`。
- 文件不存在 404；category 非白名单 / name 含路径分隔符 400 中文错误；删除失败仍返回明确中文错误。

兼容旧链接（保留，内部 302 或直接 send_file）：
- `/api/doc/download/<name>` → 在 documents/media/conversions 中查找同名文件
- `/api/ffmpeg/download/<name>` → conversions
- `/api/media/download/<name>` → media

## 3.5 输出存储管理（清理与统计）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/storage` | 输出/历史/上传占用统计与分类明细 |
| POST | `/api/storage/clean` | 按 target 清理，返回实际删除文件数与释放空间 |

`GET /api/storage` → `data.kind="fields"`：

```json
{
  "kind": "fields",
  "fields": [
    {"label": "输出文件", "value": "123 个"},
    {"label": "占用空间", "value": "12.3 MB"},
    {"label": "历史记录", "value": "45 条"},
    {"label": "临时上传", "value": "0 B"}
  ],
  "categories": [
    {"id": "documents", "label": "文档", "files": 12, "bytes": 123456, "human": "1.2 MB"},
    {"id": "conversions", "label": "格式转换", "files": 8, "bytes": 2000000, "human": "2.0 MB"},
    {"id": "transcriptions", "label": "语音转写", "files": 6, "bytes": 4000, "human": "4.0 KB"},
    {"id": "media", "label": "音视频", "files": 5, "bytes": 300000, "human": "300.0 KB"}
  ],
  "history": {"count": 45, "missing": 3},
  "uploads": {"files": 0, "bytes": 0, "human": "0 B"},
  "orphans": [{"id": "工作目录标识/partial.pdf", "name": "partial.pdf", "size_bytes": 500}],
  "total": {"files": 123, "bytes": 999999, "human": "12.3 MB"}
}
```

- `total` 统计四个输出分类中的成品，`uploads` 统计临时上传，`orphans` 列出已结束进程遗留的未完成输出。`history.missing` 计数历史引用中已缺失的文件。
- `human` 用 B/KB/MB/GB（1 位小数）。

清理成品时，先请求 `GET /api/storage`，向用户展示这次返回的数量和大小。确认后将同一响应里的 `data.preview_id` 原样放进请求。下面的占位符须换成本次预览的值。

```json
{"targets":["documents","media"],"preview_id":"<本次预览标识>"}
```

- `POST /api/storage/clean` 必须显式传非空 `targets` 数组。缺失、格式错误或目标未知返回 400。任一成品分类均需一次性 `preview_id`。预览在服务进程内最多保留 16 份，有效期 15 分钟。缺失、过期、重放或服务重启后返回 409 `preview_expired`，需要重新预览和确认。
- 只处理预览时存在且身份和变更时间均匹配的普通文件。新增文件不参与删除。已确认项若发生变化、消失、被共享或无法安全移除则跳过，计入 `data.skipped_outputs`。Windows 通过同一文件句柄核对身份并标记删除。

- `history` 清空历史记录。`uploads` 清理遗留上传，并保护仍在使用的工作目录。`orphans` 清理未完成输出。提交 `orphan_ids` 可限定为预览并确认的文件。
- 成品在发布后归入对应分类。历史滚动、历史清空和历史损坏均不会使成品成为清理候选。
- 成功：`{ok:true,message:"已清理",data:{kind:"fields",fields:[
    {"label":"删除文件","value":"12"},{"label":"释放空间","value":"3.4 MB"},{"label":"保留历史","value":"45 条"}]}}`
- `data.deleted_outputs` 列出本次成功清理的成品文件，每项包含 `category` 和 `name`。工作台用这个列表精准移除对应下载入口。
- 安全：category 白名单 + `resolve().relative_to()` 校验；绝不删除 `output/.history.json`，也不会删除 output 之外的任何文件（扫描时跳过历史/锁文件与符号链接）；操作写 `app.logger`。


## 4. 历史记录

存储：`output/.history.json`（`{"version":1,"items":[...]}`），最多保留 100 条，写入加锁，原子写（临时文件 + `os.replace`）。转写完成、文件类操作成功后都记录。

读取历史时，已缺失的输出在文件条目中标记 `available: false`，供界面隐藏对应下载入口。

读取失败（非 UTF-8 编码、JSON 损坏、顶层结构非法、OSError）一律先备份为 `output/.history.corrupt-<YYYYmmdd-HHMMSS>[-n].json` 并写 warning，再以空历史重建；绝不静默覆盖。单条脏数据只过滤该条，不拖垮整个历史。

```json
{
  "id": "20261018-062500-a1b2c3d4",
  "tool": "image-convert",
  "tool_name": "图片格式转换",
  "title": "photo.png → photo_a1b2c3d4.webp",
  "created_at": "2026-10-18T06:25:00+08:00",
  "files": [ { "name": "...", "url": "...", "inline_url": "...", "size_bytes": 86144, "mime": "image/webp", "kind": "image", "category": "documents" } ],
  "meta": [{ "label": "格式", "value": "WEBP" }],
  "preview_type": "image"
}
```

接口：

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/history?limit=30` | `data:{items:[…],total}`，按时间倒序 |
| DELETE | `/api/history` | 清空，`data:{cleared:n}` |
| DELETE | `/api/history/<id>` | 删除单条，不存在 404 |

每个工具请求需携带 `tool`（id）与 `tool_name`（中文名）字段（multipart 表单或 JSON），后端用于写历史；缺省时后端按端点映射中文名兜底。

## 5. 能力与页面

| 方法 | 路径 | 响应 `data` |
|---|---|---|
| GET | `/` | HTML（render_template） |
| PUT / POST | `/api/preferences/<key>` | JSON 请求体 `{"value": ...}`。PUT 覆盖，POST 仅补缺。支持 `theme`、`params.<tool>` 和 `favorites`。收藏值示例 `["pdf-merge","checksum"]`，按最近收藏在前排序，最多 64 个唯一标识，空数组表示已清空。 |
| GET | `/api/health` | `{status:"up",version:"2.4.1",uptime_seconds:12,pid:4321}`（`pid` 位于 `data` 内，供启动器 `--stop` 核对进程身份） |
| GET | `/api/capabilities` | 见下 |
| POST | `/api/reveal` | JSON `{url:"/api/files/documents/x.pdf?download=1"}` → 在系统文件管理器中选中该文件；仅允许 output 目录内路径；非 Windows/失败返回 `{ok:false,...}` |
| GET | `/api/history` | 见 §4 |
| GET | `/api/storage` | 见 §3.5 输出存储管理 |
| POST | `/api/storage/clean` | 见 §3.5 |
| DELETE | `/api/files/<category>/<name>` | 删除单个输出文件（见 §3） |

**正文保存**　`params.qrcode` 和 `params.markdown` 不参与普通参数迁移。用户勾选「记住正文」后才允许 PUT，例如 `{"value":{"remember_text":"1","text":"示例"}}`。请求总长不超过 192 KiB。保存成功返回 `data.revision`，再次写入或清除时在顶层带上相同的 `revision`。清除请求使用空对象作为 `value`。版本冲突返回 409 `draft_conflict`，需保留当前输入并刷新确认，避免其他窗口把已清除的正文写回。

`/api/capabilities`：

```json
{
  "engines": [
    {"id":"whisper","name":"Whisper","available":true,"version":"20240930","detail":"base","hint":""},
    {"id":"ffmpeg","name":"FFmpeg","available":true,"found":true,"subtitles":true,"version":"7.1","detail":"","hint":""},
    {"id":"ffprobe","name":"FFprobe","found":true,"available":true,"version":"7.1","detail":"","hint":""},
    {"id":"pandoc","found":true,"name":"Pandoc","available":true,"version":"3.1.11","detail":"","hint":""},
    {"id":"tesseract","found":true,"languages":["chi_sim","eng"],"name":"Tesseract","available":true,"version":"5.3.3","detail":"","hint":""}
  ],
  "whisper": {"package_available":true,"current_model":null,"models":[{"name":"base","cached":true,"size_mb":139}]},
  "app": {"version":"2.4.1","python":"3.14.4"}
}
```

- 默认缓存 60 秒，`GET /api/capabilities?refresh=1` 强制重新检测，包括可用 OCR 语言。外部程序返回 `path` 和 `source`，手选路径优先，自动查找时检查托管副本、bin、PATH、Windows 安装记录和常用目录，单次命令超时 3 秒。`found` 表示找到程序，版本检查通过才将 `available` 设为 true。
- FFmpeg 的 `subtitles` 表示是否有字幕滤镜，检测失败时为 null。Tesseract 的 `languages` 仅列出检测到的识别语言，缺少组件或未找到语言时为空数组。
- whisper 通过 `importlib.metadata.version("openai-whisper")` 探测（不 import torch）；**模型加载（数分钟）期间 `/api/capabilities` 仍必须 <1s 返回缓存快照**。
- **不得**因为某引擎缺失导致其它功能报错。

## 6. Whisper 与转写

### 组件与模型

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/components` | 返回 Windows 组件清单、已安装副本和旧版、程序候选路径、语言位置与当前选择。不会下载 |
| POST | `/api/components/select` | `{name,path,confirm:true}` 验证并保存程序或 tessdata 目录。空路径恢复自动查找，程序可设置为 `off` |
| POST | `/api/components/prepare-cleanup` | 检查任务占用。实际批量清理由桌面窗口确认、退出服务后执行，HTTP 接口不接受待删除路径 |
| GET | `/api/models` | 返回 `models`、`current`、`default`、`package_available`、`cache_directory`、`directory_locked`、`free_bytes`、`runtime`、`fast`、`fast_ready` 和最近一次安装任务 `job` |
| POST | `/api/model` | `{model}` 仅加载本地文件。未知模型返回 400，未安装或校验失败返回 409，运行库缺失返回 503 |
| POST | `/api/models/install` | `{name,source,confirm:true}`。来源为 `download` 或 `file`，后者还需字节数 `size`。202 返回任务。支持组件清单内的名称，配套 Core 另支持 `whisper-runtime` |
| POST | `/api/models/import/<id>?offset=0` | 顺序发送原始文件分块，每块最多 4 MiB，offset 为已发送字节数。最后一块后自动校验 |
| POST | `/api/models/cancel` | `{id}` 取消当前操作，下载临时文件可手动续传 |
| POST | `/api/models/remove` | `{name,confirm:true}` 移除有安装记录的模型或组件。旧版通过 `digest` 选择。添加 `partial:true` 仅清理登记的下载残留 |
| POST | `/api/models/migrate` | `{parent,confirm:true}` 复制到现有本地父目录下的 Toolbox-Whisper 后切换，保留原件 |

运行期间一次处理一个安装、导入或迁移任务。通过 GET 轮询 `job.status`、`done` 和 `total`，未知总大小时为 null。任务状态包括 downloading、importing、verifying、extracting、migrating、cancelling、cancelled、done、error。下载地址、文件名和预期 SHA-256 由后端固定，用户请求不提供地址。

- `GET /api/models?progress=1` 在安装、导入、迁移或取消进行中只返回 `data.job`，跳过组件目录扫描。任务结束或尚无任务时返回完整列表，尚无任务时 `job` 为 null。
- 组件目录异常时返回 `needs_repair=true` 和 `repair_message`。仅缺少登记文件时标记 `repairable=true`。对 Qwen、加速版和受管外部组件，可在确认后提交 `POST /api/models/remove`，传入 `{name,confirm:true,remnants:true}`。清理前再次检查，若目录已恢复或发生冲突则返回 409。原版 Whisper 运行库需通过桌面退出清理。

- 下载期间可读取当前文件的 `host`、`filename`、`file_index`（从 1 开始）和 `file_count`。多文件安装的 `done` 与 `total` 为合计字节数。请求持续一秒后提供本次传输的平均速度 `bytes_per_second`，不计续传前的字节。连续传输至少 15 秒且平均速度低于 64 KiB/s 时 `slow` 为 true。
- 首次传输持续至少 15 秒、平均速度低于 64 KiB/s、当前文件已知剩余至少 8 MiB 且服务器声明或已证明支持 Range 时，尝试 1 MiB 分段下载，最多四路并发。`parallel` 为 true 表示当前使用分段模式。`done` 只累计按序写入的连续前缀。额外的范围探测遇到 403、忽略范围或返回异常范围时沿用原连接。后续分段遇到 403、短读或范围错误时按现有重试预算切回单连接。原始下载或普通续传请求遇到 403 仍报告失败。最终仍逐文件校验。
- 退避期间状态仍为 `downloading`，`retry_in` 表示剩余秒数，`retry` 为即将进行的重试序号，`retry_limit` 为单文件上限。默认等待 1、3、6 秒。对可重试的 HTTP 错误会遵循更长的 `Retry-After`，超过 60 秒时停止自动重试并提示稍后手动尝试。此时或取消后保留可续传数据。
- 模型：`tiny/base/small/medium/large-v3/turbo`，大小表沿用旧 `MODEL_SIZES_MB`。
- `cached` 表示用户目录或应用内存在模型文件，首次加载前会核验官方 SHA-256。缺少 Whisper 运行库时，`package_available` 为 `false`，`/api/model` 返回 503。
- 进度估算沿用旧 `_MODEL_SPEED`（tiny 1.5 … large-v3 30）。

### 任务中心

`GET /api/tasks` 返回 `data.items`，按任务登记时间倒序排列，响应禁止缓存。每条摘要含 `task_id`、`tool`、`filename`、`params`、`status`、`stage`、`created_at`、`elapsed_seconds`、`progress`、`processed_seconds`、`duration_seconds`、`estimated_seconds` 和 `error`。不适用的字段可为 null。摘要不带文件内容和转写正文，结果由各工具的原有轮询接口提供。

任务类型包括 `transcribe`、`convert`、`video-gif` 和 `burn-subtitles`。重试复用原参数和用户选定的源文件，通过原提交接口创建新任务。已提交任务按 ID 恢复，查询失败不自动重新提交。组件安装与迁移继续使用独立接口。

2.8.1 将执行状态与文件可用性分开。成功任务保持 `status=done`，有文件时另返回 `result_state`，取值为 `available`、`partial`、`deleted`。查询详情只返回仍可用的成品，全部已删时返回 404 `file_not_found`。引用历史字幕的烧录任务提供 `subtitle_available`。重试上传新字幕时去掉旧的 `srt_name` 和 `srt_category`。

### 转写任务

原版 Whisper、加速版和 Qwen 都读取第一条音轨。导出前将时间戳映射到媒体播放时间，扣除容器起始时间，保留音轨延迟和中间断音。已编码的静音不再补偿，普通 WAV 沿用采样时间。字幕跨越断音处时保留完整语句并提示校订。无法核对媒体时间时保留原识别时间，结果、JSON 和历史中的 `warnings` 会说明原因。

2.8.0 的 `GET /api/models` 增加 `qwen` 数组与 `qwen_ready`。四个组件名为 `qwen-runtime`、`qwen-asr`、`qwen-align` 和 `qwen-cuda`。每项提供 `installed`、`compatible`、`directory`、`bytes`、`size`、`unpacked`、`partial_bytes` 和有序的 `pieces`，安装和导入沿用上述接口。离线导入的 offset 是所有部件拼接后的累计字节数。运行库和识别模型就绪后才返回 `qwen_ready=true`。对齐和 CUDA 分别检查。原版 `POST /api/model` 不用于加载 Qwen。

2.4.2 的 `GET /api/models` 增加 `fast` 和 `fast_ready`。运行库 `faster-runtime` 和模型 `faster-base` 分开走原有的安装、导入、取消与卸载接口。加速运行库的 `pieces` 按顺序列出主包和两个 PyPI wheel 的文件名、来源、长度和 SHA-256。离线导入时按顺序拼接三个原始文件的字节流，`size` 填总长度。所有文件通过独立校验后才会解包。加速模型只在实际转写时载入，不走原版预加载接口。

提交 `model=faster-base` 选择加速引擎。设备为 `cpu`（默认 INT8）或 `cuda`（FP16）。CUDA 进程失败会进入 `cpu_fallback` 阶段。成功结果和导出的 JSON 含 `engine`、`device`、`precision` 和 `fallback`。未安装时只提示安装，不自动访问网络。

`POST /api/transcribe`（multipart: `file`，可选 `language`、`model`、`device`、`segmentation`、`qwen_output`、`batch_index`）
→ `data:{"task_id":"…","duration_seconds":12.3,"estimated_seconds":37,"model":"base","filename":"a.mp3"}`

选择 `model=qwen-asr` 时，默认 `qwen_output=text`。指定 `subtitles` 时需额外安装对齐模型，强制使用 `pauses`。缺少对齐模型返回 409 `alignment_missing`。支持自动检测和 `zh/yue/en/fr/de/ja/ko/es/it/pt/ru`。阶段包括 `preparing` 与 `aligning`。结果和 JSON 包含 `engine`、`device`、`precision`、`fallback`、`qwen_output`、`warnings`，对齐成功时还有 `alignment_device`。对齐失败保留正文、给出提示并返回空 segments。纯文本或未通过检查时不生成 SRT。没有语音时仅输出 JSON。详见[运行说明](QWEN_DESKTOP.md)。

Whisper 的 `segmentation` 可为 `whole`（默认）或 `pauses`。其他值返回 400 和 `invalid_segmentation`。分段模式以 20 ms 为一帧，寻找至少 700 ms 的低能量间隔，保留至少 3 秒上下文。相邻停顿距离过近时优先选择更长的一处。切点通常取停顿中点，若中点到下一段声音前 200 ms 之间全为零，则向后移动切点。未发现合适停顿时仍整段处理。自动语言下 `language` 可能为按出现顺序去重的多种语言，如 `zh, en`。识别结果和导出 JSON 都带 `segmentation`，时间戳以原始录音起点为基准。两种模式对解码后全零的音频都返回空结果。时间戳缺失或完全重叠时，优先将文本并入同一识别片段的相邻字幕。无法定位时使用该段的完整正文和时间范围。发生此类修复时，结果及 JSON 附带 `timing_adjusted=true` 与 `warnings`。

`GET /api/transcribe/<task_id>`：

处理中（200）：
```json
{"ok":true,"data":{"status":"processing","stage":"loading_model","progress":0.0,"elapsed_seconds":2.1,"estimated_seconds":37,"model":"base","duration_seconds":12.3}}
```
- `stage` 包括 `queued`、`loading_model`、`transcribing`、`cpu_fallback` 和 `publishing`。分段处理有实际进度时 `measured=true`，按已处理的音频时间计算比例。整段推理未产生可测进度时比例为 0，前端仅显示阶段、耗时和估算。转写仅使用已安装的模型，缺少文件时提交返回 409。模型安装使用上方的独立任务。
- 完成后同接口返回：

```json
{"ok":true,"data":{"status":"done","result":{
  "kind":"transcript","text":"…","language":"zh",
  "segments":[{"start":0.0,"end":2.4,"text":"…"}],
  "model":"base","filename":"a.mp3","processing_time_seconds":18.4,
  "files":[{"name":"<id>.txt","url":"/api/files/transcriptions/<id>.txt?download=1", …},
           {"name":"<id>.srt", …}, {"name":"<id>.json", …}],
  "meta":[{"label":"语言","value":"zh"},{"label":"模型","value":"base"},{"label":"耗时","value":"18.4s"}]
}}}
```
- 出错（500）：`{ok:false,error:"转写失败：…",code:"transcribe_failed"}`
- `DELETE /api/transcribe/<task_id>` 请求取消并返回当前状态。处理中先进入 `cancelling`，停止并清理后 GET 返回 `cancelled`。进入 `publishing` 后保留成品。重复取消不会重启任务。失败原因可在任务保留期内重复查询。全部转写成品被删除后查询返回 404。
- 转写与媒体任务共用 20 个名额。完成的任务最多保留 1 小时，容量不足时优先回收最早结束的任务。全部名额都在使用时，新任务返回 503 `too_many_tasks`。未知或已回收的任务返回 404。
- 输出文件写入 `output/transcriptions/`：`<id>.txt`（带时间戳）、`<id>.srt`、`<id>.json`（完整结果，含 segments）。
- 转写未检出语音时，返回 `empty: true`，仅提供诊断 JSON。提示保留在结果界面，避免被当作字幕内容烧录。
- 完成后写历史（tool=`transcribe`, tool_name=`语音识别`, title=原文件名）。
- 多个转写任务可同时提交，模型加载与推理串行执行。模型正在使用时，切换请求返回 409 `model_busy`。

### 媒体转换前预检

2.9.0 新增单文件预检，需要 FFprobe。与正式转换共用参数校验、音轨选择、字幕兼容性、附件规则和尺寸计算。预检不会启动编码任务、写历史或发布结果。响应使用 `Cache-Control: no-store`。

| 操作 | 请求 |
| --- | --- |
| 首次读取 | `POST /api/ffmpeg/preflight`，multipart 的 `file` 和转换参数，目标 `format` 缺省为 `mp3` |
| 修改选项 | 同地址 POST JSON，传 `probe_id` 和当前完整参数，省略的字段恢复默认值。不会再次读取源文件的轨道 |
| 执行转换 | `POST /api/ffmpeg/convert` 或 `POST /api/ffmpeg/convert/jobs`，传 `probe_id` 代替 `file`，并传当前转换参数。同步和后台入口仍接受原有上传方式 |
| 放弃预检 | `DELETE /api/ffmpeg/preflight/<probe_id>`，可重复调用。文件被占用时 `data.pending=true`，ID 已不可用，后台会有限次重试删除 |

例如，首次读取后切换到精确裁剪并只保留第二条音轨，重新发送以下 JSON。检查 `data.blocking` 为空后，同一组参数可以发给后台转换接口。

```json
{
  "probe_id": "<首次预检返回的标识>",
  "format": "mp4",
  "audio_track": 2,
  "trim": "exact",
  "start": 1.25,
  "end": 4.75,
  "resolution": 720
}
```

| 响应字段 | 语义 |
| --- | --- |
| `probe_id`、`expires_in` | 进程内一次性引用和空闲有效期（秒）。每次读取有效引用会延长有效期。不要写入历史或持久保存 |
| `source` | 输入扩展名、容器、时长、起始时间、旋转和像素尺寸。`display_width`、`display_height` 考虑旋转方向 |
| `output` | 目标格式、编码、显示尺寸和以播放起点为零的选段时间。`duration_seconds` 是计划选段时长。`audio_duration_seconds` 是可计算时的单一音轨重合时长。快速裁剪 `exact=false`，关键帧可能早于计划起点 |
| `streams`、`audio` | 全部源流和其中的音轨子集。`index` 是源流下标，`number` 是同类轨道从 1 开始的序号。`offset_seconds` 相对容器播放起点。每项含 `action`、`output_codec`、`reason` 及可用的语言、标题、声道等信息 |
| `warnings`、`blocking` | 前者提示风险，后者列出必须修正的问题。可修正的参数问题保留 200 和同一份输入，正式提交时服务端再次校验，拒绝无效参数 |

`action` 为 `copy`、`transcode`、`omit` 或 `unknown`。未知数值使用 null。精确裁剪的字幕是否有内容、是否有重叠及复杂样式的实际转换效果留到执行阶段确认。自动提取按默认标志、声道数、源流顺序选择一条音轨，视频默认保留所有适用音轨。AVI 有延迟的音轨以 `leading_silence_ms` 表示需要补入的静音毫秒数。

同一服务最多保留 4 份预检副本，合计 1 GiB，空闲 600 秒释放。超过容量时优先淘汰最久未使用的副本。上传中的表单和已接管的运行任务另计。令牌失效、已使用、文件已变更或进程重启后返回 410 `preflight_expired`，不能用旧标识重复提交。混合提供 `file` 与 `probe_id` 返回 400。已接管的副本由任务负责清理，迟到的释放请求不会删除运行中的文件。旧 `/api/ffmpeg/tracks` 入口仍只返回音轨信息，读完即清理。

### 批量媒体预检

2.9.1 复用单文件接口。浏览器以队列管理 2–20 个文件，每个请求只发送一个文件。使用两种互不通用的标识。

| 目的 | 请求 | 服务端保留内容 |
| --- | --- | --- |
| 只生成报告 | `POST /api/ffmpeg/preflight`，multipart 中提供 `file`、`format` 和字符串 `summary_only=1` | 返回 `summary_id`，读取后释放源文件，仅在内存保留探测元数据和扩展名 |
| 改格式重算 | 同地址 POST JSON，例如 `{"summary_id":"<返回的摘要标识>","format":"wav"}` | 使用同一摘要，不进行第二次上传或探测 |
| 逐项确认并转换 | 每次用队首的原件发起普通单项预检，随后向 `/api/ffmpeg/convert/jobs` 提交 `probe_id`、`format`、`batch_index` | 当前源文件副本只交给一个任务。后续文件等待当前项结束 |
| 释放 | `DELETE /api/ffmpeg/preflight/<id>` | 同时支持两类标识，可重复调用 |

两类预检均返回 `review_reasons` 字符串数组，包含已有风险警告、未选音轨、字幕省略或转码可能改变样式等情况。先判断 `blocking`，有阻断时不可确认，只有提示时用户可以确认或跳过。单纯提取普通单音轨视频的声音不会因不输出画面而反复询问。

摘要池独立于可转码文件副本。每进程最多 64 份、序列化元数据合计 16 MiB，空闲 600 秒后失效。失效返回 410 `preflight_expired`。混用源文件与标识或混用两种标识返回 400 `ambiguous_source`。转换接口拒绝 `summary_id` 和 `summary_only`，返回 400 `summary_not_convertible`。摘要不能代替原件。

批量队列不持久化源文件、摘要标识或可转换的文件标识。刷新后未提交的文件要重选，已提交的任务沿用任务 ID。失败重试和跳过操作均保留原批次序号。

客户端会核对预检响应中的标识、输出格式、轨道和风险信息。预检答复不完整或与请求不符时不能放行。提交回执丢失、202 响应损坏或桌面桥返回 `desktop_unavailable` 时，任务可能已创建，队列暂停并提示核对任务中心。已有任务 ID 的项目若持续查询失败，点「继续查询」只会重新查询原任务，不会再次提交。

### 批量提交与音视频设置

单文件接口与原有任务查询地址保留。转换、校验、转写各自维护最多 20 项的标签页队列，逐个上传。校验使用 `POST /api/tools/checksum`，原有 `fields` 外新增精确整数 `size_bytes` 和 `digests.md5`、`digests.sha256`。浏览器导出的 JSON 清单将校验成功、失败、取消、未完成分别标为 `success`、`failed`、`skipped`、`incomplete`。刷新中断的同步校验没有任务 ID，需重新选择对应输入，已经取得的摘要保留。

批量转写与转码可传 `batch_index`（1 到 20 的十进制序号）。非法值返回 400 `invalid_batch_index`。服务端为成品生成 `download_name` 并存入输出收据，下载响应按校验后的建议名发送，例如 `02-会议.srt`。内部 `name` 和文件 URL 保持不变。转写工具栏与文件列表引用同一份 SRT，时间按总毫秒舍入后再换算时分秒。

`POST /api/transcribe/archive` 接收 JSON `{"items":[{"name":"recording.wav","files":["20261220-110000-1234abcd.srt"]}]}`。每项仅允许同一结果 ID 的 TXT、SRT、JSON 成品名。空文件列表和缺失文件写入说明，全部缺失返回 404，空间不足返回 507。ZIP 位于 transcriptions，按批次序号及源文件名分组。

`POST /api/ffmpeg/tracks` 接收单个 `file`，返回 `audio` 列表，按源文件顺序列出 codec、language 和 title。下列可选参数适用于同步和异步格式转换，使用高级设置时需要 FFprobe。

| 参数 | 值和限制 |
| --- | --- |
| `audio_track` | auto 或从 1 开始的音轨序号。视频输出默认保留全部音轨，音频输出默认由 FFmpeg 选择 |
| `trim` | none、exact 或 keyframe。后者仅限同容器 MP4、MKV、MOV 流复制，不与压缩同时启用 |
| `subtitle_policy` | 精确裁剪默认在字幕无法可靠处理时停止，返回 `subtitle_clip_unsupported`。用户明确勾选允许省略后传 `omit`，结果逐轨说明 |
| `start` / `end` | 秒，默认从 0 到片尾。越过片尾的终点会截断并提示 |
| `profile` | default、quality、balanced、compact、compatible。非默认预设要求 MP4、MKV 或 MOV 输出 |
| `resolution` | original、1080、720、480。保持宽高比，按方向限制尺寸，不放大 |

启用高级设置后，结果补充 `original_bytes`、`duration_seconds`、`requested_duration_seconds`、`duration_delta_seconds`，无法测量的时长值为 null。精确裁剪先求字幕与选段的交集，再按选段起点归零。单轨中间字幕上限 4 MiB。兼容预设选择原尺寸时保留画面，奇数边补至偶数。转码损失提示位于结果和历史条目的 `warnings` 数组。

### SRT 与 WebVTT 校订

`POST /api/media/subtitles/edit` 接收 multipart 字段 `file`（SRT 或 VTT，上限 4 MiB）和 `mode`。默认 `open`，可指定与字幕转换相同的 `encoding`。返回 `cues` 数组，每条包括 `start`、`end`、`suffix` 和 `text`，时间统一为 `HH:MM:SS,mmm`。只读解析不写历史。VTT 解析为 SRT 时间轴，`lossy` 标记可能损失的样式或定位。

`save` 接收编辑后的 UTF-8 SRT 文件及 `count` 条数，重新校验时间和条数。无效条目或数量不符返回 400 `invalid_srt`。成功后按新文件名发布至 `media`，返回 `kind=file`，在字幕工具历史中单独记录。重叠字幕保留原时序。批量音视频转换由客户端顺序调用原有单文件后台接口。

## 7. 工具接口

下表列出各工具的请求字段、输出目录和 `data` 内容。转写、格式转换、视频转 GIF 和字幕烧录可通过任务接口查询状态。同步接口直接返回成品。工具请求可通过 `tool` 和 `tool_name` 标记历史记录。

| 路径 | 字段 | 输出目录 | data 要点 |
|---|---|---|---|
| POST `/api/ffmpeg/preflight` | `file` 或 `probe_id`，可选 `format` 和高级参数 | 无成品 | 输入信息、预计输出、各轨道处理方式、提示和阻断项 |
| DELETE `/api/ffmpeg/preflight/<probe_id>` | – | 无成品 | 释放未接管的预检文件 |
| POST `/api/ffmpeg/convert` | `file` 或 `probe_id`，另加 `format` | conversions | 同步返回 file 和音频或视频预览 |
| POST `/api/ffmpeg/convert/jobs` | `file` 或 `probe_id`，另加 `format` | conversions | `202` 和 `{task_id}` |
| GET `/api/ffmpeg/convert/jobs/<task_id>` | – | – | 后台转换状态，完成时附带 `result` |
| DELETE `/api/ffmpeg/convert/jobs/<task_id>` | – | – | `{status}`，处理中可请求取消 |
| GET `/api/ffmpeg/formats` | – | – | `{audio:[…],video:[…]}` |
| POST `/api/doc/convert` | `file`, `format` | documents | file，可含资源 ZIP 或缺失资源警告 |
| GET `/api/doc/formats` | – | – | `{input_formats,output_formats}` |
| POST `/api/ocr` | `file`, `language` | documents | text + txt 文件 + meta（语言/耗时） |
| GET `/api/ocr/languages` | – | – | `{languages:[…]}` |
| POST `/api/pdf/merge` | `files[]` | documents | file；meta 页数/大小 |
| POST `/api/pdf/split` | `file`, `mode`(range/parts), `pages` | documents | files[]（每份含 pages meta） |
| POST `/api/pdf/pages/preview` | `file` | – | NDJSON，先返回 `{total}`，每页随后返回 `{page,jpeg}` |
| POST `/api/pdf/pages` | `file`, `pages` | documents | 另存后的 PDF 和页数 |
| POST `/api/pdf/extract-text` | `file`，可选 `ocr=off/missing`、`language` | documents | text、页码、警告和有文字时的 TXT 下载 |
| POST `/api/pdf/compress` | `file`，可选 `profile=lossless/balanced/small` | documents | file + meta 原始/压缩后/压缩比 |
| POST `/api/image/convert` | `file`, `format`, `quality` | documents | file + preview image |
| POST `/api/image/resize` | `file`, `percent` | documents | file + preview + meta 尺寸 |
| POST `/api/image/batch-archive` | JSON `{tool,files:[{name,source_name}]}` | documents | file(zip) + meta 图片数 |
| POST `/api/image/to-pdf` | `files[]`（表单名 `file`），可选 `paper=pixels/source/a4/letter` | documents | file + meta 张数和纸张尺寸设置 |
| POST `/api/text/convert-encoding` | `file`, `from`, `to` | documents | file + meta 编码 |
| POST `/api/text/csv-to-json` | `file`，可选 `delimiter`、`values`、`encoding` | documents | file + meta 行数/列数。自动识别有歧义时返回 `ambiguous_csv_encoding` |
| POST `/api/text/json-to-csv` | `file`，可选 `delimiter`、`values`、`encoding` | documents | file + meta 行数 |
| POST `/api/tools/qrcode` | JSON `{text,tool,tool_name}` | media | file + preview image |
| POST `/api/tools/checksum` | `file` | –（不落盘） | fields: MD5/SHA256/大小 + meta |
| POST `/api/tools/markdown-preview` | JSON `{text}` | – | html（不写历史） |
| POST `/api/media/audio-trim` | `file`, `start`, `duration` | media | file + 音频预览 + `duration_seconds` |
| POST `/api/media/video-to-gif` | `file`, `start`, `duration`, `fps`, `width` | media | file + GIF 预览 + `duration_seconds` |
| POST `/api/media/video-to-gif/jobs` | 同同步接口 | media | `202` 和 `{task_id}` |
| POST `/api/media/extract-frames` | `file`, `fps` | media | file(zip) + meta 帧数 |
| POST `/api/media/burn-subtitles` | 视频 `file` 和字幕 `srt`（SRT/ASS/SSA/VTT），或视频 `file` 加 `srt_category` 和 `srt_name`。可选 `offset_ms` | media | file + preview video |
| POST `/api/media/burn-subtitles/jobs` | 同同步接口 | media | `202` 和 `{task_id}` |
| GET `/api/media/jobs/<task_id>` | – | – | GIF 或烧录任务状态，完成时含 `result` |
| DELETE `/api/media/jobs/<task_id>` | – | – | `{status}`，处理中可请求取消 |
| POST `/api/media/subtitle-convert` | 重复的 `file`（ASS/SSA/SRT/VTT），可选 `encoding`、`font_size` 和 `srt_target` | media | files + 每个文件的 `text_preview` 和 `meta`，部分失败用 `warnings` 返回 |
| POST `/api/media/pitch-speed` | `file`, `speed`, `pitch` | media | file + preview audio |

后台格式转换、GIF 和烧录任务的 `status` 可为 `processing`、`cancelling`、`publishing`、`done`、`cancelled` 或 `error`。`stage` 标记准备、转换或保存阶段。`progress` 为 `0` 至 `1`，源时长未知时在处理阶段为 `null`，仍可读取 `processed_seconds` 和 `elapsed_seconds`。`result` 与同步接口的输出结构一致。取消请求进入 `cancelling` 后，后台会终止 FFmpeg 并清理临时文件，再返回 `cancelled`。进入 `publishing` 后会继续保存结果。任务状态保存在当前服务进程中，任务过期或成品已删除时返回 `404`。

音频裁剪和视频转 GIF 的 `duration_seconds` 是实测输出时长，无法测量时为 `null`。`requested_duration_seconds` 记录请求值。起点到达或超过源文件末尾时返回 `400 invalid_time`，选段延伸到源文件末尾以外时通过 `warnings` 提示截断。视频截帧按选定频率取不到画面时会尝试保留首帧。MKV 格式转换保留兼容附件，省略附件时通过 `warnings` 提示。

图片批量打包接收当前结果的 1 至 20 个成品名。`tool` 为 `image-convert` 或 `image-resize`，可选的 `source_name` 用来命名 ZIP 内的图片，扩展名取自成品。同名条目按请求顺序编号，成品缺失时返回 404。

PDF 页面管理的 `pages` 是 JSON 数组，例如 `[{"page":3,"rotation":90},{"page":1,"rotation":0}]`。页码从 1 开始，每页只能出现一次。`rotation` 是在原方向上顺时针增加的角度，可选 0、90、180 或 270，缺省为 0。未列出的页不会写入新 PDF。预览中的 `jpeg` 是 Base64 图像，单页无法渲染时为 `null`。

CSV 的 `delimiter` 可为 `comma`（默认）、`semicolon`、`tab` 或 `pipe`。`encoding` 可为 `utf-8`（默认）或 `utf-8-sig`。导入和导出都选择 `values=json` 时，单元格使用 JSON 值，空白单元格表示缺失字段，`null` 和 `""` 分别表示空值和空字符串。默认 `values=text` 适合普通表格，输出中的对象和数组仍用标准 JSON 表示。两种导出模式均保留高精度小数原文，包括嵌套值。导入选 `values=json` 时保留数字类型，继续拒绝非有限值和超出浮点上限的数字。

实现要求（必须修复的旧缺陷）：

1. **媒体/二维码文件下载**：旧版把 media 文件链接指向 `/api/doc/download/` 导致 404。新版统一 `/api/files/<category>/<name>`。
2. **PDF 拆分参数校验**：`pages` 非数字、越界、空结果 → 400 中文错误；`parts` 超过总页数时按总页数。
3. **图片 resize/convert**：输出扩展名与格式一致（`jpg`→JPEG、`tif/tiff` 正确保存），透明通道转 JPEG 时填白底而不是报错。
4. **text/convert-encoding** 优先识别带 BOM 的 UTF-8、UTF-16 和 UTF-32，其次尝试 UTF-8。GB18030、Shift-JIS 与 Big5 解码内容不同时返回 400 `ambiguous_encoding` 与简短对照，手动指定 `from` 后重试。无 BOM 的 UTF-16 请指定 `utf-16-le` 或 `utf-16-be`。原始字节同时符合不同编码时不能保证自动识别。
5. **extract-frames**：失败/异常时清理 `frames_*` 临时目录；zip 名唯一；限制 fps 0.1–30（>30 返回 422 `fps_too_high`），并按「时长 × fps > 1200」提前返回 422 `too_many_frames`，ffmpeg 侧 `-frames:v 1200` 兜底。
6. **字幕格式转换**支持每批 20 个文件、单个 4 MB。ASS/SSA 和 VTT 转为 SRT。SRT 默认转 ASS，`srt_target=vtt` 转 WebVTT。格式转换输出使用带 BOM 的 UTF-8，提供前 5 条预览，WebVTT 互转保留输入顺序。SRT 转 ASS 的 `font_size` 默认为 48，可选 16 至 120。编码可以自动识别或手选。
7. **字幕烧录**接受上传或已生成的 SRT、ASS、SSA 和 VTT。本地上传支持与字幕转换相同的 `encoding`，自动识别有歧义时请手选。VTT 先转为 SRT 再应用偏移。引用用 `srt_category`（`media` 或 `transcriptions`）和 `srt_name`（文件名），不套用本地编码选项。同一请求只能使用一个字幕来源。文件缺失返回 404 `file_not_found`。引用旧版静音转写生成的诊断字幕时返回 `422 no_speech_subtitle`。FFmpeg 在私有工作目录读取字幕副本。
8. **pitch-speed**：`atempo` 只接受 0.5–2.0，超出时用链式 atempo；pitch 用 asetrate/aresample 保持时长可预期。
9. **上传清理**：所有 `finally` 必须删除 `uploads/` 临时文件；文件名只取 basename，禁止 `..`。
10. **并发**：历史写、任务字典加锁；输出文件名统一 `<原stem>_<id>.<ext>`，sanitize 掉非法字符。
11. **超时**。FFmpeg、Pandoc、Tesseract 分别限制为 600、300、120 秒。超时返回 HTTP 504。
12. **PDF 压缩**在保留文档结构的基础上压缩页面内容流。结果未缩小时，返回内容与原文件相同的副本，并显示体积未缩小。

## 9. 启动入口

### 源码模式（本机开发与排障保底）

```bash
py app.py                        # 默认 http://127.0.0.1:5000
py app.py --port 5055 --no-browser
py app.py --server waitress      # 用 waitress 生产服务器（需 requirements-desktop.txt）
py app.py --data-dir D:\tb-data  # 指定数据目录（默认仓库根；打包版默认 %LOCALAPPDATA%\Toolbox）
```

- `app.py` 支持 `--host`（默认 `127.0.0.1`）、`--port`、`--debug`、`--no-browser`、`--server {flask,waitress}`、`--data-dir`；`TOOLBOX_NO_BROWSER=1` / `TOOLBOX_SERVER` / `TOOLBOX_DATA_DIR` 环境变量等效。
- 非 debug 模式用 `threaded=True`；启动后 1s 自动 `webbrowser.open`（仅 `__main__`）。
- 打印启动横幅：版本、地址、输出目录、引擎状态（不阻塞模型加载）。

### 桌面模式（`launcher.py`，与打包版一致）

```bash
py launcher.py                   # 默认端口 5000（被占则回退随机端口）+ waitress + 托盘 + 自动开浏览器（Edge --app）
py launcher.py --port 5099 --no-window --no-tray
```

- 解析数据目录（`--data-dir` / `TOOLBOX_DATA_DIR` / 打包版默认 `%LOCALAPPDATA%\Toolbox`），写 `runtime.json`（port/pid/url），单实例（已有运行实例则直接开浏览器）。
- 端口默认 `TOOLBOX_PORT` 或 5000，被占用时自动回退到随机可用端口；托盘菜单：打开界面 / 打开输出目录 / 退出；异常写 `logs/launcher.log`。
- 三种形态共用同一份代码，打包只改变数据目录与引擎查找路径（见 `docs/DISTRIBUTION.md`）。

## 10. 依赖

- `requirements.txt`（源码模式核心）：flask、pypdf、pdfplumber、pypdfium2、Pillow、markdown、openpyxl、qrcode[pil]。OCR 通过 Tesseract 可执行文件完成。Whisper 使用单独的依赖清单。
- `requirements-whisper.txt`（可选语音识别）：openai-whisper（需要 ffmpeg）。
- `requirements-desktop.txt`（桌面/打包）：waitress、pystray、Pillow。
- 打包版另需 Python 运行时（python-build-standalone）与引擎二进制（ffmpeg/ffprobe、pandoc、tesseract+tessdata），见 `docs/DISTRIBUTION.md`。

## 11. 验收自测（后端自查，交付前必须跑通）

```bash
py -m compileall -q toolbox app.py launcher.py
py tests/test_unit_hardening.py      # 单元：textio 上限/清洗、jobs TTL/容量、PDF 加密、存储清理/历史恢复、抽帧上限
py tests/test_api.py                 # 自动起 5099 端口，全量 API 冒烟（68 用例）
py tests/ui_check.py                 # Playwright UI 巡检 + 截图
powershell -NoProfile -ExecutionPolicy Bypass -File tests/run_all.ps1
```

- 任何 500 必须带中文错误信封，不允许 HTML 错误页。
- 引擎缺失场景必须 503 中文说明（用 PATH 屏蔽 ffmpeg/pandoc/tesseract 验证）。
- 存储管理：`GET /api/storage` 字段齐全；`POST /api/storage/clean` 只清理指定 target；`DELETE /api/files/<category>/<path:name>` 同步历史且防穿越。
