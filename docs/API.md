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
- `create_app()` 内 `app.config["MAX_CONTENT_LENGTH"] = config.MAX_CONTENT_LENGTH`（500 MB），并注册 400/404/405/413/415/422/500 JSON 错误处理；写请求跨站 Origin/Referer 校验失败 403。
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
| 413 | `file_too_large` | 超过 500 MB 上传上限，或文本/CSV/JSON 超过 `TEXT_FILE_LIMIT`（32 MB） |
| 415 | `unsupported_media_type` | 不支持的请求体类型 |
| 422 | `pdf_too_many_pages` / `too_many_images` / `too_many_frames` / `fps_too_high` | PDF 页数、图片张数、截帧总帧数或抽帧频率超过上限 |
| 500 | `*_failed` | 处理失败，`error` 含可操作原因 |
| 503 | `engine_missing` / `too_many_tasks` | 引擎缺失（提示安装） / 转写任务数已达上限（20） |
| 503 | `history_unavailable` / `history_backup_failed` | 历史暂时无法读取或加锁，或损坏文件无法备份。停止重建并保留原文件 |
| 504 | `ocr_timeout` / `timeout` | OCR 超过 tesseract 120s；ffmpeg 600s / pandoc 300s 超时（`timeout`，中文提示缩小输入） |

- 413：`{ok:false,error:"文件超过 500 MB 上限，请压缩或截取后再试。",code:"file_too_large"}`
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

`POST /api/storage/clean` body `{"targets":["documents","media","transcriptions","conversions","uploads","history","orphans"]}`；**必须显式传 targets**（缺失/空体/畸形体 → 400 `missing_targets` / `invalid_body`，绝不隐式按「全部」清理），未知 target → 400 `invalid_targets`。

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

- 下载期间可读取当前文件的 `host`、`filename`、`file_index`（从 1 开始）和 `file_count`。多文件安装的 `done` 与 `total` 为合计字节数。请求持续一秒后提供本次传输的平均速度 `bytes_per_second`，不计续传前的字节。连续传输至少 15 秒且平均速度低于 64 KiB/s 时 `slow` 为 true。
- 退避期间状态仍为 `downloading`，`retry_in` 表示剩余秒数，`retry` 为即将进行的重试序号，`retry_limit` 为单文件上限。默认等待 1、3、6 秒。对可重试的 HTTP 错误会遵循更长的 `Retry-After`，超过 60 秒时停止自动重试并提示稍后手动尝试。此时或取消后保留可续传数据。
- 模型：`tiny/base/small/medium/large-v3/turbo`，大小表沿用旧 `MODEL_SIZES_MB`。
- `cached` 表示用户目录或应用内存在模型文件，首次加载前会核验官方 SHA-256。缺少 Whisper 运行库时，`package_available` 为 `false`，`/api/model` 返回 503。
- 进度估算沿用旧 `_MODEL_SPEED`（tiny 1.5 … large-v3 30）。

### 转写任务

2.4.2 的 `GET /api/models` 增加 `fast` 和 `fast_ready`。运行库 `faster-runtime` 和模型 `faster-base` 分开走原有的安装、导入、取消与卸载接口。加速运行库的 `pieces` 按顺序列出主包和两个 PyPI wheel 的文件名、来源、长度和 SHA-256。离线导入时按顺序拼接三个原始文件的字节流，`size` 填总长度。所有文件通过独立校验后才会解包。加速模型只在实际转写时载入，不走原版预加载接口。

提交 `model=faster-base` 选择加速引擎。设备为 `cpu`（默认 INT8）或 `cuda`（FP16）。CUDA 进程失败会进入 `cpu_fallback` 阶段。成功结果和导出的 JSON 含 `engine`、`device`、`precision` 和 `fallback`。未安装时只提示安装，不自动访问网络。

`POST /api/transcribe`（multipart: `file`，可选 `language`、`model`、`device`）
→ `data:{"task_id":"…","duration_seconds":12.3,"estimated_seconds":37,"model":"base","filename":"a.mp3"}`

`GET /api/transcribe/<task_id>`：

处理中（200）：
```json
{"ok":true,"data":{"status":"processing","stage":"loading_model","progress":0.0,"elapsed_seconds":2.1,"estimated_seconds":37,"model":"base","duration_seconds":12.3}}
```
- `stage` 为 `loading_model` 或 `transcribing`。转写仅使用已安装的模型，缺少文件时提交返回 409。模型安装使用上方的独立任务。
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
- 转写与媒体任务共用 20 个名额。完成的任务最多保留 1 小时，容量不足时优先回收最早结束的任务。全部名额都在使用时，新任务返回 503 `too_many_tasks`。未知或已回收的任务返回 404。
- 输出文件写入 `output/transcriptions/`：`<id>.txt`（带时间戳）、`<id>.srt`、`<id>.json`（完整结果，含 segments）。
- 转写未检出语音时，返回 `empty: true`，仅提供诊断 JSON。提示保留在结果界面，避免被当作字幕内容烧录。
- 完成后写历史（tool=`transcribe`, tool_name=`语音识别`, title=原文件名）。
- 多个转写任务可同时提交，模型加载与推理串行执行。模型正在使用时，切换请求返回 409 `model_busy`。

## 7. 工具接口

下表列出各工具的请求字段、输出目录和 `data` 内容。转写、格式转换、视频转 GIF 和字幕烧录可通过任务接口查询状态。同步接口直接返回成品。工具请求可通过 `tool` 和 `tool_name` 标记历史记录。

| 路径 | 字段 | 输出目录 | data 要点 |
|---|---|---|---|
| POST `/api/ffmpeg/convert` | `file`, `format` | conversions | 同步返回 file 和音频或视频预览 |
| POST `/api/ffmpeg/convert/jobs` | `file`, `format` | conversions | `202` 和 `{task_id}` |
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
| POST `/api/media/burn-subtitles` | 视频 `file` 和字幕 `srt`（SRT/ASS/SSA），或视频 `file` 加 `srt_category` 和 `srt_name`。可选 `offset_ms` | media | file + preview video |
| POST `/api/media/burn-subtitles/jobs` | 同同步接口 | media | `202` 和 `{task_id}` |
| GET `/api/media/jobs/<task_id>` | – | – | GIF 或烧录任务状态，完成时含 `result` |
| DELETE `/api/media/jobs/<task_id>` | – | – | `{status}`，处理中可请求取消 |
| POST `/api/media/subtitle-convert` | 重复的 `file`（ASS/SSA/SRT），可选 `encoding` 和 `font_size` | media | files + 每个文件的 `text_preview` 和 `meta`，部分失败用 `warnings` 返回 |
| POST `/api/media/pitch-speed` | `file`, `speed`, `pitch` | media | file + preview audio |

后台格式转换、GIF 和烧录任务的 `status` 可为 `processing`、`cancelling`、`publishing`、`done`、`cancelled` 或 `error`。`stage` 标记准备、转换或保存阶段。`progress` 为 `0` 至 `1`，源时长未知时在处理阶段为 `null`，仍可读取 `processed_seconds` 和 `elapsed_seconds`。`result` 与同步接口的输出结构一致。取消请求进入 `cancelling` 后，后台会终止 FFmpeg 并清理临时文件，再返回 `cancelled`。进入 `publishing` 后会继续保存结果。任务状态保存在当前服务进程中，任务过期或成品已删除时返回 `404`。

音频裁剪和视频转 GIF 的 `duration_seconds` 是实测输出时长，无法测量时为 `null`。`requested_duration_seconds` 记录请求值。起点到达或超过源文件末尾时返回 `400 invalid_time`，选段延伸到源文件末尾以外时通过 `warnings` 提示截断。视频截帧按选定频率取不到画面时会尝试保留首帧。MKV 格式转换保留兼容附件，省略附件时通过 `warnings` 提示。

图片批量打包接收当前结果的 1 至 20 个成品名。`tool` 为 `image-convert` 或 `image-resize`，可选的 `source_name` 用来命名 ZIP 内的图片，扩展名取自成品。同名条目按请求顺序编号，成品缺失时返回 404。

PDF 页面管理的 `pages` 是 JSON 数组，例如 `[{"page":3,"rotation":90},{"page":1,"rotation":0}]`。页码从 1 开始，每页只能出现一次。`rotation` 是在原方向上顺时针增加的角度，可选 0、90、180 或 270，缺省为 0。未列出的页不会写入新 PDF。预览中的 `jpeg` 是 Base64 图像，单页无法渲染时为 `null`。

CSV 的 `delimiter` 可为 `comma`（默认）、`semicolon`、`tab` 或 `pipe`。`encoding` 可为 `utf-8`（默认）或 `utf-8-sig`。导入和导出都选择 `values=json` 时，单元格使用 JSON 值，空白单元格表示缺失字段，`null` 和 `""` 分别表示空值和空字符串。默认 `values=text` 适合普通表格，输出中的对象和数组仍用标准 JSON 表示。

实现要求（必须修复的旧缺陷）：

1. **媒体/二维码文件下载**：旧版把 media 文件链接指向 `/api/doc/download/` 导致 404。新版统一 `/api/files/<category>/<name>`。
2. **PDF 拆分参数校验**：`pages` 非数字、越界、空结果 → 400 中文错误；`parts` 超过总页数时按总页数。
3. **图片 resize/convert**：输出扩展名与格式一致（`jpg`→JPEG、`tif/tiff` 正确保存），透明通道转 JPEG 时填白底而不是报错。
4. **text/encoding**：未知编码名 → 400；无法解码 → 400 明确提示；输出文件名安全（去路径分隔符）。
5. **extract-frames**：失败/异常时清理 `frames_*` 临时目录；zip 名唯一；限制 fps 0.1–30（>30 返回 422 `fps_too_high`），并按「时长 × fps > 1200」提前返回 422 `too_many_frames`，ffmpeg 侧 `-frames:v 1200` 兜底。
6. **字幕格式转换**支持每批 20 个文件、单个 4 MB。ASS/SSA 转为 SRT，SRT 转为 ASS，输出均使用带 BOM 的 UTF-8，按起始时间排序并提供前 5 条预览。SRT 转 ASS 的 `font_size` 默认为 48，可选 16 至 120。编码可以自动识别或手选。
7. **字幕烧录**接受上传或已生成的 SRT、ASS 和 SSA。引用用 `srt_category`（`media` 或 `transcriptions`）和 `srt_name`（文件名）。同一请求只能使用一个字幕来源。文件缺失返回 404 `file_not_found`。引用旧版静音转写生成的诊断字幕时返回 `422 no_speech_subtitle`。FFmpeg 在私有工作目录读取字幕副本。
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
