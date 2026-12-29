# 工具注册表规格（24 个工具）

> 前端 `static/js/registry.js` 的权威内容。后端字段名必须与此一致（multipart 表单字段）。
> 每个工具在请求里额外携带 `tool`（id）与 `tool_name`（中文名）用于历史记录。

## 0. 通用结构

```js
{
  id, group, name, desc,          // desc 30–45 字，卡片与工作台共用
  icon,                            // ui.js ICONS 中的名字
  keywords: "mp4 视频 转码 ffmpeg", // 命令面板搜索用
  accept: "image/*",               // input[accept]；无文件工具为 null
  acceptLabel: "PNG · JPG · WEBP · BMP · TIFF · GIF",
  upload: { field: "file", multiple: false },  // 无文件工具为 null
  endpoint, body: "multipart" | "json",
  engine: "FFmpeg",                // 规格条「引擎」
  outputHint: "output/documents/", // 输入面板底部的输出位置提示（可为 null）
  primary: "开始转换",              // 主按钮文案
  fields: [ … ],                   // 选项字段
  result: { preview: "auto", kind: "file" }, // 结果区渲染方式：preview=auto|none；kind=file|files
  extraSpecs: [{ label, value }],  // 可选：规格条附加项（目前仅 transcribe 用）
  custom: "transcribe" | null,     // 特殊流程
}
```

字段类型（`docs/DESIGN.md` §6）：`select` / `number` / `range` / `text` / `textarea` / `file` / `note`。
数值字段的 `value` 一律用字符串提交。

图标名（`ui.js` 必须实现）：`mic, shuffle, scissors, gauge, film, frames, captions, file-text, scan, merge, split, extract, compress, image, resize, image-pdf, encoding, table, braces, qr, shield, markdown`。

分组：`voice`(语音/ASR) · `media`(音视频/AV) · `document`(文档/DOC) · `image`(图片/IMG) · `text`(文本与工具/TXT)。

---

## 1. voice 语音

### `transcribe` 语音识别
- desc：用 Whisper 或 Qwen 在本机转写录音和视频，可导出文字和 SRT 字幕。
- 语音识别接受常见音视频文件。浏览器未识别类型时按已支持的扩展名筛选，包括 MKV、MOV 和 AVI。每个文件最多 500 MiB。
- engine `Whisper`；outputHint `output/transcriptions/`；primary `开始转写`；custom `transcribe`
- upload `{field:"file"}`；endpoint `/api/transcribe`；body multipart
- fields：
  - [Qwen 桌面转写](QWEN_DESKTOP.md)使用 `model=qwen-asr`，支持 `device=cpu|cuda`。纯文本模式 `qwen_output=text` 导出 TXT 和 JSON。字幕模式 `qwen_output=subtitles` 需对齐权重，通过时间轴检查再导出 SRT。Qwen 可手动选粤语 `yue`。
  - `model` 从 `/api/models` 获取。自动模式按可用性优先选择原版 Whisper、faster-whisper、Qwen。指定粤语时自动模式选 Qwen。手选模型即使缺件也会保留并提示打开「模型管理」，不会自动下载。
  - `language` 默认 `auto`，可手动选择 `zh/en/ja/ko/fr/de/es/it/pt/ru`。选项独立于 OCR 语言包，随工具参数保存。
  - `segmentation` 默认 `whole` 整段识别。选 `pauses` 按停顿分段时，自动模式按段检测语言，指定语言则全程沿用。适合句间换语，不能保证识别句中的外语词。时间戳保留原始停顿。
- 规格条显示输出格式 TXT、SRT 和 JSON。
- 返回语音识别页或刷新界面后，可以继续查看同一后台任务。多选最多 20 个文件后按批次设置顺序处理。可下载成功项 ZIP、逐项编辑或烧录。点击「留在后台，提交新任务」可继续排队。点击「取消转写」请求停止，进入保存阶段后仍会保留成品。检出语音时可复制正文，实际生成 SRT 时提供校订与烧录。未检出语音时显示提示，并提供诊断 JSON。

---

## 2. media 音视频

### `convert` 格式转换
- 音频 8 种、视频 6 种。单文件可预检、裁剪、提取音轨或压缩。多选时按同一格式逐个转换。
- **整批报告**。选 2–20 个文件，点「批量预检」。报告区分可转换、需确认、无法转换和检查失败，展开条目可查看各轨道与预计输出。「停止后续」会等当前文件读完，之后可继续检查。检查失败可单独重试。报告不创建转换任务、成品或历史。详见[操作示例](assets/batch-291-overview.png)。
- **选择范围**。报告默认选中可转换和需确认的项目，可以逐项取消或点「只选无风险项」。已知无法转换和检查失败的项目不可勾选。修改格式时会按现有摘要重算，调整顺序仍保留同一文件的选择，追加文件后点「继续预检」。关闭报告会恢复全部文件。报告只在当前工具页面保留。
- **逐项预检**。开始整批报告后自动勾选，也能跳过整批报告直接勾选。每项到队首时只读取一次源文件，使用同一份临时副本提交转换。低风险项自动执行，可能省略音轨、字幕、附件或有其他风险时等待「确认转换」或「跳过此项」。已知无法转换的项不能强行确认。[风险提示](assets/batch-291-confirm.png) · [窄屏报告](assets/batch-291-mobile.png)
- **恢复与空间**。报告不缓存原件，因此看过整批报告后开始转换会重新读取所选文件。大文件可直接勾选逐项预检。队列开始后固定本批输出格式。每次确认只对当前文件生效，副本过期时需重新预检。跳过、取消或预检失败的项不产生新成品。停止后续并继续、仅重试失败项或重选文件时，已完成项不重复提交。
- **连接中断**。预检超时、返回不完整或与所选格式不符时，请重新检查。若显示「查询中断」，点「继续查询」可查看原任务进度。若显示「提交状态未知」，请先到任务中心和历史记录核对是否已有成品，避免重复转换。
- 点「转换前预检」或「读取音轨」会用 FFprobe 读取当前文件。预检可选，选择文件本身不会启动上传。右侧显示原片与预计输出、片段区间，以及各条视频、音频、字幕、封面和附件。窄屏可点「查看预检」跳到详情，用「调整设置」回到输入区。
- **保留**表示复制原流，**转码**表示重新编码，**省略**表示该流不会写入目标容器，**待确认**表示元数据不足以判断实际结果。切换格式会重新计算，若有阻断项请先修正。缺 FFprobe 时仍可使用支持的基础转换。
- [双音轨 MKV 转 MP4](assets/preflight-overview.png)会提示不能写入的字体附件。[裁剪到不兼容格式](assets/preflight-blocked.png)时，改为支持字幕的容器，或明确勾选允许省略。预检不实际编码，不保证编码器一定可用，不能从元数据推断最终文件体积。
- [仅提取音频](assets/preflight-audio.png)时，「有效音频」显示所选音轨与选段重合的估计时长。例如选取 1.25–4.75 秒，音轨从 2 秒开始，选段长 3.5 秒，其中该音轨覆盖 2.75 秒。
- AVI 中已知的音轨起始延迟按选段补足静音，起点未知时会提示风险。部分格式的容器时长可能包含起始延迟或编码器填充，请同时核对有效音频和实际画面。
- 首次读取会保留本地临时副本。调整参数时不重复上传。取消预检、移除文件、切换工具会请求释放副本。已提交的任务独立完成或取消。过期后可以重新预检，也可以用已选文件直接转换。
- 接受常见音视频文件，支持从选择器或拖放区加入系统未识别类型的 MKV。提交后由媒体工具验证实际内容。每个文件最多 500 MiB。
- 使用 FFmpeg，结果位于 `output/conversions/`。单文件可展开裁剪、选轨与压缩。选择音频格式可提取指定音轨。快速裁剪按关键帧定位，精确模式重新编码。多选最多 20 个文件，按同一格式顺序转换。每项独立下载、记录历史。支持取消当前、停止后续、重选和只重试失败项。
- 精确裁剪按片段起点重排内嵌字幕，跨边界的字幕只保留片段以内的部分。无法可靠处理的轨道默认中止本次操作，明确勾选允许省略后才能跳过。单轨中间字幕上限 4 MiB。转码时丢弃的字幕、附件和可能损失的样式在批次和历史中标注。
- 选择兼容优先并保持原尺寸时，奇数宽或高会在右侧或底部补 1 像素黑边。已完成单文件后新选文件会替换当前输入。如需再次处理原文件，选择「追加到批次」。批次不使用单文件裁剪、压缩和选轨设置。
- fields：
  - `{type:"select", name:"format", label:"输出格式", value:"mp3", groups:[{label:"音频",options:[mp3 音频, wav 无损 WAV, ogg OGG, flac 无损 FLAC, m4a M4A (AAC), aac AAC, opus Opus, wma WMA]},{label:"视频",options:[mp4 MP4 (H.264), webm WebM, avi AVI, mkv MKV, mov MOV, wmv WMV]}]}`
- 结果：file + 预览（音频播放器/视频播放器）。
- 可查看实际转换进度和耗时。源时长未知时显示已处理的媒体时间。服务持续运行时，在同一工作台切换工具或刷新后可继续查看已提交的任务。
- 「取消转换」会终止正在运行的转换并清理临时文件。进入保存阶段后会保留成品。
- 视频输出保留全部音轨。MKV、WebM、MP4 和 MOV 保留兼容的字幕轨。MKV 同时保留兼容附件，包括内嵌字幕字体。省略字幕轨或附件时，结果区会提示。
- 批量下载的文件名带有两位序号。历史记录仍使用内部唯一文件定位。任务中心会标明部分成品缺失，全部删除时可重选源文件。

### `audio-trim` 音频裁剪
- desc：按起始时间和时长截取音频片段，不重新编码，速度快。
- icon `scissors`；accept `audio/*`；acceptLabel `MP3 · WAV · FLAC · M4A · OGG · AAC`
- engine `FFmpeg`；outputHint `output/media/`；primary `裁剪音频`；endpoint `/api/media/audio-trim`
- fields：
  - `{type:"number", name:"start", label:"起始时间", value:"0", min:0, step:0.1, suffix:"秒"}`
  - `{type:"number", name:"duration", label:"截取时长", value:"30", min:0.1, step:0.1, suffix:"秒"}`
- 结果为音频文件和播放器。时长显示实测值，选段延伸到源文件末尾以外时提示截断。

### `pitch-speed` 变速变调
- desc：调整播放速度与音调，适合做加速、降速或变声。
- icon `gauge`；accept `audio/*`；acceptLabel `MP3 · WAV · FLAC · M4A · OGG · AAC`
- engine `FFmpeg`；outputHint `output/media/`；primary `应用变速`；endpoint `/api/media/pitch-speed`
- fields：
  - `{type:"range", name:"speed", label:"速度", min:0.5, max:2, step:0.1, value:"1", suffix:"×"}`
  - `{type:"range", name:"pitch", label:"音调", min:0.5, max:2, step:0.1, value:"1", suffix:"×"}`
- 结果：file + 音频预览。

### `video-gif` 视频转 GIF
- desc：截取视频片段生成 GIF 动图，可调起始、时长、帧率与宽度。
- icon `film`；accept `video/*`；acceptLabel `MP4 · WEBM · MOV · AVI · MKV`
- engine `FFmpeg`；outputHint `output/media/`；primary `生成 GIF`；endpoint `/api/media/video-to-gif`
- fields：
  - `{type:"number", name:"start", label:"起始时间", value:"0", min:0, step:0.1, suffix:"秒"}`
  - `{type:"number", name:"duration", label:"时长", value:"5", min:0.1, step:0.1, suffix:"秒"}`
  - `{type:"number", name:"fps", label:"帧率", value:"10", min:1, max:30, step:1, suffix:"fps"}`
  - `{type:"number", name:"width", label:"宽度", value:"320", min:80, max:1920, step:10, suffix:"px"}`
- 结果为 GIF 和预览，并显示实测动图时长。起始时间到达或超过视频末尾时可调小起始时间重试。
- 转换在后台运行，处理中可以取消。切换工具后可返回查看进度。

### `extract-frames` 视频截帧
- desc：按固定帧率抽取视频画面，打包成 ZIP 下载。
- icon `frames`；accept `video/*`；acceptLabel `MP4 · WEBM · MOV · AVI · MKV`
- engine `FFmpeg`；outputHint `output/media/`；primary `截取画面`；endpoint `/api/media/extract-frames`
- fields：
  - `{type:"number", name:"fps", label:"抽帧频率", value:"1", min:0.1, max:30, step:0.1, suffix:"帧/秒"}`（>30 后端 422 `fps_too_high`；总帧数上限 1200）
- 结果为 ZIP 并显示帧数。按所选频率取不到画面时尝试保留首帧。

### `burn-subtitles` 字幕烧录
- 将 SRT、ASS、SSA 或 WebVTT 渲染进视频画面，导出 MP4。ASS 和 SSA 保留源样式，实际字形取决于系统可用字体。本地字幕有多种解读时选择「本地字幕编码」。引用工作台生成的字幕时自动读取。
- icon `captions`；accept `video/*`；acceptLabel `MP4 · MKV · MOV · WEBM`
- engine `FFmpeg`；outputHint `output/media/`；primary `烧录字幕`；endpoint `/api/media/burn-subtitles`
- upload：`{field:"file"}` 视频；字段里再挂一个第二文件：
  - `srt` 可上传 `.srt`、`.ass`、`.ssa` 或 `.vtt` 字幕。可填写字幕偏移量，正值延后，负值提前，单位为毫秒。
- 结果：file + 视频预览。输出保留全部音轨、顺序、MP4 支持的语言标签和已有的默认音轨。源文件未指定默认音轨时，MP4 将第一条音轨作为默认轨。无音轨的视频仍可烧录。
- 字幕转换和语音识别的结果卡及历史记录可将成品直接送到烧录工具。
- 烧录在后台运行，处理中可以取消。进入保存阶段后会保留成品。

---

### `subtitle-convert` 字幕格式转换
- 可从此页、本地 SRT 或 VTT、历史和转写结果打开校订面板。支持搜索、逐条调整时间和正文、合并下一条、光标拆分、撤销与本地媒体试听。另存创建新的 UTF-8 SRT 和历史记录，可直接烧录。未保存的草稿可在当前页面会话继续，刷新或退出后清除。
- 搜索后左侧选中项和右侧正文保持同步。中文输入法完成组词后更新匹配。没有匹配时编辑框不可用。修改命中词后保留当前条目并显示完整列表，避免下一次输入改到其他字幕。
- ASS / SSA 转为 UTF-8 SRT 时保留时间轴和文字。SRT 转 ASS 时可设置字号，保留多行文本及加粗、斜体、下划线和删除线。ASS 时间码精度为百分之一秒。
- 支持 SRT 与 WebVTT 双向转换，复杂定位与样式可能丢失。接受 `.ass`、`.ssa`、`.vtt` 和 `.srt`，输出在 `output/media/`。显示和下载沿用原文件名，替换扩展名。
- upload `{field:"file", multiple:true, maxFiles:20, maxBytes:4194304}`。原文件编码默认自动，可选择 UTF-8、UTF-16 LE/BE、GB18030、Big5、Shift-JIS、Windows-1252。
- 逐个下载或手动展开预览，也可直接送往字幕烧录。部分输入失败时，显示出错文件和跳过的字幕数量。

---

## 3. document 文档

### `doc-convert` 文档转换
- desc：DOCX、Markdown、HTML、EPUB、LaTeX 等文档互转，由 Pandoc 完成。
- icon `file-text`；accept `.docx,.md,.markdown,.html,.htm,.epub,.rst,.tex,.txt,.odt`；acceptLabel `DOCX · MD · HTML · EPUB · RST · LaTeX · TXT · ODT`
- engine `Pandoc`；outputHint `output/documents/`；primary `开始转换`；endpoint `/api/doc/convert`
- fields：
  - `{type:"select", name:"format", label:"输出格式", value:"docx", options:[docx DOCX (Word), md Markdown, html HTML, epub EPUB, rst reStructuredText, latex LaTeX, txt 纯文本, odt ODT]}`
- 含内嵌图片的 DOCX、ODT 或 EPUB 转 Markdown、reStructuredText 或 LaTeX 时，结果会把文档和相对路径引用的图片一起打包。解压后从包内打开文档即可读取图片。
- 单文件转换时，请将配图嵌入原文档。Markdown 转 DOCX 等需要嵌入资源的输出，会在结果中列出无法读取的图片或资源。

### `ocr` 图片转文字
- desc：识别图片中的文字，支持中英日韩，结果可直接复制或下载。
- icon `scan`；accept `image/png,image/jpeg,image/tiff,image/bmp,image/gif,image/webp`；acceptLabel `PNG · JPG · TIFF · BMP · GIF · WEBP`
- engine `Tesseract`；outputHint `output/documents/`；primary `开始识别`；endpoint `/api/ocr`
- fields：
  - `{type:"select", name:"language", label:"识别语言", value:"eng", options:[eng 英语, chi_sim 简体中文, chi_tra 繁体中文, jpn 日语, kor 韩语, eng+chi_sim 中英混合, eng+chi_tra 英繁混合, chi_sim+chi_tra 简繁混合]}`
- 结果：text + txt 文件 + meta。
- 多页 TIFF 按页识别并保持原顺序。手机照片按 EXIF 方向调整后再识别。

### `pdf-merge` PDF 合并
- desc：把多个 PDF 按顺序合并成一个文件。
- icon `merge`；accept `.pdf`；acceptLabel `PDF · 可添加多个文件`
- engine `pypdf`；outputHint `output/documents/`；primary `合并 PDF`；endpoint `/api/pdf/merge`
- upload：`{field:"files", multiple:true}`；fields 无（多文件队列 UI）。
- 合并顺序以队列为准。支持拖拽和使用「上移」「下移」按钮排序。
- 结果为带页数的 PDF。合并保留书签、页内链接、表单与附件。同名表单字段按来源加前缀，同名附件保留并加编号。

### `pdf-split` PDF 拆分
- desc：按页码范围或份数拆分 PDF，一次导出多个文件。
- icon `split`；accept `.pdf`；acceptLabel `PDF`
- engine `pypdf`；outputHint `output/documents/`；primary `拆分 PDF`；endpoint `/api/pdf/split`
- fields：
  - `{type:"select", name:"mode", label:"拆分方式", value:"range", options:[{value:"range",label:"按页码范围"},{value:"parts",label:"按份数"}]}`
  - `{type:"text", name:"pages", label:"页码 / 份数", value:"1-3", placeholder:"如 1-3,5 或 份数 3"}`
  - `{type:"note", text:"按页码范围时填 1-3,5；按份数时填数字，例如 3。"}`
- 结果为多个独立下载。片段保留范围内的书签、页内链接与表单。完整范围保留文档级附件，导出片段时结果区会提示从原 PDF 访问附件。
- 超过 500 页的源 PDF 可按范围分批导出，每次累计导出不超过 500 页。按份数拆分时，每个结果最多 500 页。

### `pdf-pages` PDF 页面管理

- 选择单个 PDF 后逐页生成缩略图。通过页面按钮前移、后移、顺时针旋转 90 度或移除，至少保留一页。
- 「恢复原始页面」会重置页序、角度和移除操作。「另存 PDF」会生成新文件。
- 同一窗口切换工具后仍可恢复编辑内容和当前分组。「放弃草稿」会清空所选文件和编辑内容。
- 保留指向导出页面的书签和页内链接，以及文档附件和自定义页标签。

### `pdf-extract` 提取文本
- desc：从 PDF 中提取全部文字，导出为 TXT 并可直接复制。
- icon `extract`；accept `.pdf`；acceptLabel `PDF`
- engine `pdfplumber`；outputHint `output/documents/`；primary `提取文本`；endpoint `/api/pdf/extract-text`
- 可以选择对没有文字层的页面使用 OCR，并指定识别语言。原有文字层按原页序提取。
- 结果显示没有文字的页码。有文字时可复制和下载 TXT。

### `pdf-compress` PDF 压缩
- desc：压缩 PDF 内的内容流，减小体积后下载。
- icon `compress`；accept `.pdf`；acceptLabel `PDF`
- engine `pypdf`；outputHint `output/documents/`；primary `压缩 PDF`；endpoint `/api/pdf/compress`
- 默认使用无损档位。均衡和更小档位可降低适合处理的扫描图像体积，可能影响清晰度。
- 结果显示原始大小、输出大小和压缩比。试压无法节省空间时保留原文件内容。

---

## 4. image 图片

### `image-convert` 图片格式转换
- desc：批量转换 PNG、JPEG、WebP 等图片格式，可控制压缩质量。
- icon `image`；accept `image/*`；acceptLabel `PNG · JPG · WEBP · BMP · TIFF · GIF`
- engine `Pillow`；outputHint `output/documents/`；primary `转换图片`；endpoint `/api/image/convert`
- fields：
  - `{type:"select", name:"format", label:"输出格式", value:"webp", options:[png PNG, jpg JPEG, webp WebP, bmp BMP, tiff TIFF, gif GIF]}`
  - `{type:"range", name:"quality", label:"质量", min:10, max:100, step:5, value:"85", suffix:"%"}`
- 每批最多处理 20 张。拖拽或用「上移」「下移」按钮调整顺序，再用同一组参数逐张处理。成功项移出队列，失败项显示原因并可单独重试。
- 同一标签页切换工具时保留队列和已完成结果。若处理正在进行，切换会暂停提交后续文件，当前文件可能继续处理并写入历史。刷新页面会清空待处理队列。
- 单张结果保留图片预览。批量成功项可逐张下载，也可用「下载 ZIP」一键打包。同名成品会在 ZIP 中自动加编号，ZIP 保存在输出目录并出现在历史中。
- GIF、APNG 和动图 WebP 可输出为保留动画的兼容格式。有独立封面的 APNG 使用 PNG 输出可保留封面。
- 手机照片会按 EXIF 方向处理。多页 TIFF 可保存为完整 TIFF，也可通过「图片转 PDF」导出全部页面。
- 转换和缩放会保留目标格式支持的色彩配置和打印分辨率。

### `image-resize` 图片缩放
- desc：按百分比批量缩放图片，保持宽高比。
- icon `resize`；accept `image/*`；acceptLabel `PNG · JPG · WEBP · BMP · TIFF · GIF`
- engine `Pillow`；outputHint `output/documents/`；primary `缩放图片`；endpoint `/api/image/resize`
- fields：
  - `{type:"range", name:"percent", label:"缩放比例", min:10, max:200, step:5, value:"50", suffix:"%"}`
- 队列上限、排序、跨工具保留、失败重试和 ZIP 下载与图片格式转换相同。单张结果保留预览和尺寸信息。GIF、APNG 和动图 WebP 缩放保留动画。
- 手机照片保留显示方向，多页 TIFF 逐页按比例缩放。

### `image-to-pdf` 图片转 PDF
- desc：把多张图片按顺序合成一个 PDF，自动转为 RGB。
- icon `image-pdf`；accept `image/*`；acceptLabel `PNG · JPG · WEBP · BMP · TIFF · GIF`
- engine `Pillow`；outputHint `output/documents/`；primary `生成 PDF`；endpoint `/api/image/to-pdf`
- upload：`{field:"file", multiple:true}`（字段名仍是 `file`，可重复 append）——注意后端用 `request.files.getlist("file")`。
- 支持拖拽、键盘和触屏排序。纸张可按像素生成（150 DPI）、按原图打印尺寸，或统一适应 A4、Letter。
- 结果：file + meta 张数。

---

## 5. text 文本与工具

### `text-encoding` 编码转换
- desc：在 UTF-8、GBK、Shift-JIS 之间转换文本文件编码。
- icon `encoding`；accept `.txt,.csv,.md,.json,.html,.htm,.xml`；acceptLabel `TXT · CSV · MD · JSON · HTML · XML`
- engine `Python`；outputHint `output/documents/`；primary `转换编码`；endpoint `/api/text/convert-encoding`
- fields：
  - 原始编码 `from` 默认自动检测。可手选 UTF-8、带 BOM 的 UTF-16、无 BOM 的 UTF-16 LE / BE、GBK、GB18030、Big5、Shift-JIS 或 Latin-1。不同旧编码均能解读时先核对原文片段，再手动选择。无 BOM 的文件可能无法可靠识别。
  - `{type:"select", name:"to", label:"目标编码", value:"utf-8", options:[utf-8 UTF-8, gbk GBK, shift-jis Shift-JIS]}`
- 结果：file + meta 编码。

### `csv-to-json` CSV 转 JSON

CSV 与 JSON 双向转换最多处理 500 万个数据单元格，按展开后的列数计算，包含缺失字段。单个字段可超过 131,072 个字符。输入文件和导出的 CSV 上限均为 32 MiB。CSV 转 JSON 时每行会重复列名，输出上限为 128 MiB。若要将结果重新导入，请分批控制在 32 MiB 以内。

- desc：把 CSV 表格转换成 JSON 数组，支持自动识别或指定原始编码。
- icon `table`；accept `.csv`；acceptLabel `CSV`
- engine `Python`；outputHint `output/documents/`；primary `转换为 JSON`；endpoint `/api/text/csv-to-json`
- 分隔符支持逗号、分号、Tab 和竖线。选择「JSON 值」可还原布尔值、数组、对象、`null` 等类型，普通表格模式按文本读取数值。
- 自动识别优先处理 UTF-8 和带 BOM 的 Unicode 文件。遇到可解读为不同内容的旧编码时，需手动选择原始编码。CSV 有未闭合的引号时，会提示出错位置。
- 结果：file + meta 行数/列数。

### `json-to-csv` JSON 转 CSV
- desc：把 JSON 对象数组转换成 CSV 表格。
- icon `braces`；accept `.json`；acceptLabel `JSON（对象数组）`
- engine `Python`；outputHint `output/documents/`；primary `转换为 CSV`；endpoint `/api/text/json-to-csv`
- 可选择分隔符和输出编码。需要用 Excel 打开时可选择 UTF-8 BOM。
- 普通表格中的嵌套对象和数组以 JSON 文本写入。导入和导出都用「JSON 值」模式可区分空字符串、`null` 和缺失字段。高精度小数在 CSV 导出与 JSON 值往返时保留原有数字。
- 结果：file + meta 行数。

### `qrcode` 二维码
- 二维码和 Markdown 的输入默认只在当前页面会话中保留，切换工具后可以继续。勾选「记住正文」才会保存到本机，写入完成或失败时都有提示。旧稿可手动恢复或清除。清除已存正文不影响已生成的二维码图片。
- desc：把文字或链接生成二维码 PNG，可直接下载。
- icon `qr`；accept null；acceptLabel `无需文件`；upload null
- engine `qrcode`；outputHint `output/media/`；primary `生成二维码`；endpoint `/api/tools/qrcode`；body json
- fields：
  - `{type:"textarea", name:"text", label:"内容", value:"", rows:3, placeholder:"输入网址、文本或联系方式…", required:true}`
- 结果：file + 图片预览。

### `checksum` 文件校验
- 刷新后保留已完成的摘要，当前中断项和未上传项可分别重选。导出的清单用 `incomplete` 表示尚未完成，取消项为 `skipped`，已成功的文件不会再次上传。
- desc：单文件校验或最多 20 项顺序校验。支持失败重试、摘要复制和 UTF-8 JSON 清单导出。
- icon `shield`；`accept: null` 表示**不限制文件类型**（input 不设 accept 过滤），`upload:{field:"file"}` 仍然必填；acceptLabel `任意文件`
- engine `hashlib`；outputHint null；primary `计算校验和`；endpoint `/api/tools/checksum`
- fields：无。
- 结果：fields（文件名/大小/MD5/SHA256，可复制）。

### `markdown` Markdown 预览
- 输入 Markdown 后点「渲染预览」或按 Ctrl+Enter。更改文字后需要重新渲染。
- icon `markdown`；accept null；acceptLabel `无需文件`；upload null
- engine `Python-Markdown`；outputHint null；primary `渲染预览`；endpoint `/api/tools/markdown-preview`；body json
- fields：
  - `{type:"textarea", name:"text", label:"Markdown", value:"# 标题\n\n在左侧输入 Markdown，右侧即可看到渲染结果。", rows:8, required:true}`
- 修改正文后显示「预览已过期」。请求期间继续编辑不会让过时响应覆盖新的正文。结果使用经过清洗的 HTML。

---

## 6. 资源/预览映射

| 输出扩展名 | preview.type | files[].kind |
|---|---|---|
| png jpg jpeg webp gif bmp tiff | image | image |
| mp3 wav flac ogg m4a aac opus wma | audio | audio |
| mp4 webm mkv mov avi wmv | video | video |
| pdf | pdf | document |
| docx odt epub rst md html tex | document（无预览） | document |
| txt csv json srt | text（可作为文本预览） | text |
| zip | archive（无预览） | archive |

前端对 `preview.type === "pdf"` 可用 `<iframe>` 或图标卡片（本地浏览器 PDF 预览可用 iframe），二选一由前端工程师决定，优先 iframe（高度 380px）。
