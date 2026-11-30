# 工具注册表规格（23 个工具）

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
- desc：上传音频或视频，用 Whisper 在本机转成带时间戳的文字与 SRT 字幕。
- icon `mic`；accept `audio/*,video/*,.mp3,.wav,.m4a,.ogg,.flac,.webm,.mp4,.wma,.aac,.opus,.aiff,.mka`；acceptLabel `MP3 · WAV · M4A · OGG · FLAC · MP4 · 最大 500 MB`
- engine `Whisper`；outputHint `output/transcriptions/`；primary `开始转写`；custom `transcribe`
- upload `{field:"file"}`；endpoint `/api/transcribe`；body multipart
- fields：
  - `{type:"select", name:"model", label:"模型", optionsSource:"models", value:"", note:"模型越大越准，速度越慢；首次使用未缓存模型需要下载。"}`
- 规格条额外：`语言 自动检测`。
- 结果：`kind=transcript`，展示正文、可折叠时间轴 segments、复制、三个下载（TXT/SRT/JSON）和历史。

---

## 2. media 音视频

### `convert` 格式转换
- desc：音视频互转。音频 8 种、视频 6 种格式，按需选择编码。
- icon `shuffle`；accept `audio/*,video/*`；acceptLabel `MP3 · WAV · FLAC · MP4 · MKV · MOV · WEBM · 最大 500 MB`
- engine `FFmpeg`；outputHint `output/conversions/`；primary `开始转换`；endpoint `/api/ffmpeg/convert`
- fields：
  - `{type:"select", name:"format", label:"输出格式", value:"mp3", groups:[{label:"音频",options:[mp3 音频, wav 无损 WAV, ogg OGG, flac 无损 FLAC, m4a M4A (AAC), aac AAC, opus Opus, wma WMA]},{label:"视频",options:[mp4 MP4 (H.264), webm WebM, avi AVI, mkv MKV, mov MOV, wmv WMV]}]}`
- 结果：file + 预览（音频播放器/视频播放器）。

### `audio-trim` 音频裁剪
- desc：按起始时间和时长截取音频片段，不重新编码，速度快。
- icon `scissors`；accept `audio/*`；acceptLabel `MP3 · WAV · FLAC · M4A · OGG · AAC`
- engine `FFmpeg`；outputHint `output/media/`；primary `裁剪音频`；endpoint `/api/media/audio-trim`
- fields：
  - `{type:"number", name:"start", label:"起始时间", value:"0", min:0, step:0.1, suffix:"秒"}`
  - `{type:"number", name:"duration", label:"截取时长", value:"30", min:0.1, step:0.1, suffix:"秒"}`
- 结果：file + 音频预览。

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
- 结果：file + 图片预览（GIF）。

### `extract-frames` 视频截帧
- desc：按固定帧率抽取视频画面，打包成 ZIP 下载。
- icon `frames`；accept `video/*`；acceptLabel `MP4 · WEBM · MOV · AVI · MKV`
- engine `FFmpeg`；outputHint `output/media/`；primary `截取画面`；endpoint `/api/media/extract-frames`
- fields：
  - `{type:"number", name:"fps", label:"抽帧频率", value:"1", min:0.1, max:30, step:0.1, suffix:"帧/秒"}`（>30 后端 422 `fps_too_high`；总帧数上限 1200）
- 结果：file(zip) + meta 帧数；无预览。

### `burn-subtitles` 字幕烧录
- desc：把 SRT 字幕直接渲染进视频画面，导出带字幕的 MP4。
- icon `captions`；accept `video/*`；acceptLabel `MP4 · MKV · MOV · WEBM`
- engine `FFmpeg`；outputHint `output/media/`；primary `烧录字幕`；endpoint `/api/media/burn-subtitles`
- upload：`{field:"file"}` 视频；字段里再挂一个第二文件：
  - `{type:"file", name:"srt", label:"SRT 字幕文件", accept:".srt", required:true, hint:"上传与视频时间轴对应的 SRT，或从字幕转换、语音识别的结果中选用。"}`
- 结果：file + 视频预览。字幕转换和语音识别的结果卡与历史记录支持将已生成的 SRT 直接用于烧录。

---

### `subtitle-convert` 字幕格式转换
- 批量将 ASS / SSA 转为 UTF-8 SRT，保留时间轴和文字，移除样式、位置和绘图特效。
- icon `captions`，accept `.ass,.ssa`，输出 `output/media/`，endpoint `/api/media/subtitle-convert`。
- upload `{field:"file", multiple:true, maxFiles:20, maxBytes:4194304}`。原文件编码默认自动，可选择 UTF-8、UTF-16 LE/BE、GB18030、Big5、Shift-JIS、Windows-1252。
- 结果为可逐个预览和下载的 SRT 文件。部分输入失败时，显示出错文件和跳过的字幕数量。

---

## 3. document 文档

### `doc-convert` 文档转换
- desc：DOCX、Markdown、HTML、EPUB、LaTeX 等文档互转，由 Pandoc 完成。
- icon `file-text`；accept `.docx,.md,.markdown,.html,.htm,.epub,.rst,.tex,.txt,.odt`；acceptLabel `DOCX · MD · HTML · EPUB · RST · LaTeX · TXT · ODT`
- engine `Pandoc`；outputHint `output/documents/`；primary `开始转换`；endpoint `/api/doc/convert`
- fields：
  - `{type:"select", name:"format", label:"输出格式", value:"docx", options:[docx DOCX (Word), md Markdown, html HTML, epub EPUB, rst reStructuredText, latex LaTeX, txt 纯文本, odt ODT]}`
- 结果：file。

### `ocr` 图片转文字
- desc：识别图片中的文字，支持中英日韩，结果可直接复制或下载。
- icon `scan`；accept `image/png,image/jpeg,image/tiff,image/bmp,image/gif,image/webp`；acceptLabel `PNG · JPG · TIFF · BMP · GIF · WEBP`
- engine `Tesseract`；outputHint `output/documents/`；primary `开始识别`；endpoint `/api/ocr`
- fields：
  - `{type:"select", name:"language", label:"识别语言", value:"eng", options:[eng 英语, chi_sim 简体中文, chi_tra 繁体中文, jpn 日语, kor 韩语, eng+chi_sim 中英混合, eng+chi_tra 英繁混合, chi_sim+chi_tra 简繁混合]}`
- 结果：text + txt 文件 + meta。

### `pdf-merge` PDF 合并
- desc：把多个 PDF 按顺序合并成一个文件。
- icon `merge`；accept `.pdf`；acceptLabel `PDF · 可添加多个文件`
- engine `pypdf`；outputHint `output/documents/`；primary `合并 PDF`；endpoint `/api/pdf/merge`
- upload：`{field:"files", multiple:true}`；fields 无（多文件队列 UI）。
- 结果：file + meta 页数。

### `pdf-split` PDF 拆分
- desc：按页码范围或份数拆分 PDF，一次导出多个文件。
- icon `split`；accept `.pdf`；acceptLabel `PDF`
- engine `pypdf`；outputHint `output/documents/`；primary `拆分 PDF`；endpoint `/api/pdf/split`
- fields：
  - `{type:"select", name:"mode", label:"拆分方式", value:"range", options:[{value:"range",label:"按页码范围"},{value:"parts",label:"按份数"}]}`
  - `{type:"text", name:"pages", label:"页码 / 份数", value:"1-3", placeholder:"如 1-3,5 或 份数 3"}`
  - `{type:"note", text:"按页码范围时填 1-3,5；按份数时填数字，例如 3。"}`
- 结果：files[]（多个下载）。

### `pdf-extract` 提取文本
- desc：从 PDF 中提取全部文字，导出为 TXT 并可直接复制。
- icon `extract`；accept `.pdf`；acceptLabel `PDF`
- engine `pdfplumber`；outputHint `output/documents/`；primary `提取文本`；endpoint `/api/pdf/extract-text`
- fields：无。
- 结果：text + txt + meta 页数。

### `pdf-compress` PDF 压缩
- desc：压缩 PDF 内的内容流，减小体积后下载。
- icon `compress`；accept `.pdf`；acceptLabel `PDF`
- engine `pypdf`；outputHint `output/documents/`；primary `压缩 PDF`；endpoint `/api/pdf/compress`
- fields：无；note `压缩效果取决于 PDF 内部结构，扫描件通常变化不大。`
- 结果：file + meta 原始大小/压缩后/压缩比。

---

## 4. image 图片

### `image-convert` 图片格式转换
- desc：在 PNG、JPEG、WebP 等格式之间转换，可控制压缩质量。
- icon `image`；accept `image/*`；acceptLabel `PNG · JPG · WEBP · BMP · TIFF · GIF`
- engine `Pillow`；outputHint `output/documents/`；primary `转换图片`；endpoint `/api/image/convert`
- fields：
  - `{type:"select", name:"format", label:"输出格式", value:"webp", options:[png PNG, jpg JPEG, webp WebP, bmp BMP, tiff TIFF, gif GIF]}`
  - `{type:"range", name:"quality", label:"质量", min:10, max:100, step:5, value:"85", suffix:"%"}`
- 结果：file + 图片预览。

### `image-resize` 图片缩放
- desc：按百分比缩放图片尺寸，保持宽高比。
- icon `resize`；accept `image/*`；acceptLabel `PNG · JPG · WEBP · BMP · TIFF · GIF`
- engine `Pillow`；outputHint `output/documents/`；primary `缩放图片`；endpoint `/api/image/resize`
- fields：
  - `{type:"range", name:"percent", label:"缩放比例", min:10, max:200, step:5, value:"50", suffix:"%"}`
- 结果：file + 图片预览 + meta 原尺寸→新尺寸。

### `image-to-pdf` 图片转 PDF
- desc：把多张图片按顺序合成一个 PDF，自动转为 RGB。
- icon `image-pdf`；accept `image/*`；acceptLabel `PNG · JPG · WEBP · BMP · TIFF · GIF`
- engine `Pillow`；outputHint `output/documents/`；primary `生成 PDF`；endpoint `/api/image/to-pdf`
- upload：`{field:"file", multiple:true}`（字段名仍是 `file`，可重复 append）——注意后端用 `request.files.getlist("file")`。
- fields：无。
- 结果：file + meta 张数。

---

## 5. text 文本与工具

### `text-encoding` 编码转换
- desc：在 UTF-8、GBK、Shift-JIS 之间转换文本文件编码。
- icon `encoding`；accept `.txt,.csv,.md,.json,.html,.htm,.xml`；acceptLabel `TXT · CSV · MD · JSON · HTML · XML`
- engine `Python`；outputHint `output/documents/`；primary `转换编码`；endpoint `/api/text/convert-encoding`
- fields：
  - `{type:"select", name:"from", label:"原始编码", value:"auto", options:[auto 自动检测, utf-8 UTF-8, gbk GBK, shift-jis Shift-JIS, latin-1 Latin-1]}`
  - `{type:"select", name:"to", label:"目标编码", value:"utf-8", options:[utf-8 UTF-8, gbk GBK, shift-jis Shift-JIS]}`
- 结果：file + meta 编码。

### `csv-to-json` CSV 转 JSON
- desc：把 CSV 表格转换成 JSON 数组，自动识别常见编码。
- icon `table`；accept `.csv`；acceptLabel `CSV`
- engine `Python`；outputHint `output/documents/`；primary `转换为 JSON`；endpoint `/api/text/csv-to-json`
- fields：无。
- 结果：file + meta 行数/列数。

### `json-to-csv` JSON 转 CSV
- desc：把 JSON 对象数组转换成 CSV 表格。
- icon `braces`；accept `.json`；acceptLabel `JSON（对象数组）`
- engine `Python`；outputHint `output/documents/`；primary `转换为 CSV`；endpoint `/api/text/json-to-csv`
- fields：无。
- 结果：file + meta 行数。

### `qrcode` 二维码
- desc：把文字或链接生成二维码 PNG，可直接下载。
- icon `qr`；accept null；acceptLabel `无需文件`；upload null
- engine `qrcode`；outputHint `output/media/`；primary `生成二维码`；endpoint `/api/tools/qrcode`；body json
- fields：
  - `{type:"textarea", name:"text", label:"内容", value:"", rows:3, placeholder:"输入网址、文本或联系方式…", required:true}`
- 结果：file + 图片预览。

### `checksum` 文件校验
- desc：计算文件的 MD5 与 SHA256，用于校验完整性。
- icon `shield`；`accept: null` 表示**不限制文件类型**（input 不设 accept 过滤），`upload:{field:"file"}` 仍然必填；acceptLabel `任意文件`
- engine `hashlib`；outputHint null；primary `计算校验和`；endpoint `/api/tools/checksum`
- fields：无。
- 结果：fields（文件名/大小/MD5/SHA256，可复制）。

### `markdown` Markdown 预览
- desc：输入 Markdown，实时预览渲染后的 HTML。
- icon `markdown`；accept null；acceptLabel `无需文件`；upload null
- engine `Python-Markdown`；outputHint null；primary `渲染预览`；endpoint `/api/tools/markdown-preview`；body json
- fields：
  - `{type:"textarea", name:"text", label:"Markdown", value:"# 标题\n\n在左侧输入 Markdown，右侧即可看到渲染结果。", rows:8, required:true}`
- 结果：html（`.prose` 渲染）。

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
