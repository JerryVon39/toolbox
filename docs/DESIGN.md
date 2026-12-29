# 工具箱设计与前端契约

> 本文件是 UI 设计师与前端工程师的唯一视觉/结构契约。**颜色令牌、组件类名、DOM 结构、路由、交互规则以本文件为准**；可以在此基础上增强细节，但不得擅自改名或偏离方向。

## 2.8.0 语音界面补充

语音识别工作台共用模型选择器。模型管理与模型标签同一行，选择 Qwen 时显示输出与设备选项，并提供粤语。字幕模式固定使用按停顿分块，隐藏冲突的分段设置。结果标题、下载、校订和烧录按钮按实际产物显示，对齐失败时保留正文和提示。任务中心与批量列表分别显示识别、字幕对齐和 CPU 回退。模型选择和页面打开均不触发下载。

## 1. 产品定位

- 名称：**工具箱**（侧栏标识 `Toolbox`）
- 一句话：本机运行的媒体工作台。上传不上云，打开即用。
- 用户：需要在本地快速处理音视频/文档/图片/文本的中文用户（创作者、学生、办公用户）。他们懂基础操作，但不想研究 ffmpeg 参数。
- 页面单一职责：让用户**在 3 秒内找到工具、2 步内开始处理、结果永远可找回**。
- 界面语言：简体中文为主，英文只用于微标签（mono 小字）、引擎名、格式名。

## 2. 视觉方向

深蓝色侧栏承载分类与本机操作。浅色主题使用冷灰背景、白色面板和深色正文，深色主题使用深灰面板和浅色正文。信号橙标记主操作、收藏和活动导航。五类工具各有图标和辅助色，状态同时用文字说明。

### 2.1 颜色和交互

- 主题变量以 `static/css/tokens.css` 为准。浅色背景 `#F6F7FA`、面板 `#FFFFFF`、正文 `#182230`。深色背景 `#10141B`、面板 `#181F2A`、正文 `#F1EFEA`。
- 侧栏使用 `#172238`。工具卡片在 `catalog.css` 中通过 `--chip` 和 `--hue` 区分语音、音视频、文档、图片和文本。深色下常用卡片与面板色混合。
- 正文、小字和主要操作文字的对比度至少为 4.5:1。窄屏操作目标至少 44×44px。支持键盘焦点和减少动效偏好。

### 2.2 字体

```css
--font-ui: "Segoe UI Variable Text", "Segoe UI", "Microsoft YaHei UI", "PingFang SC", "Noto Sans SC", system-ui, sans-serif;
--font-display: "Segoe UI Variable Display", "Segoe UI", "Microsoft YaHei UI", "PingFang SC", system-ui, sans-serif;
--font-mono: "Cascadia Code", "Cascadia Mono", "JetBrains Mono", Consolas, "Microsoft YaHei UI", monospace;
```

- 不可从 CDN 加载字体（离线应用）。只用系统字体。
- 标题用 `--font-display`，`font-weight: 650`（回退 600），字距 -0.015em；中文标题字距 0。
- 正文 14px / 1.6；小字 12.5px；微标签 11px mono，`text-transform: uppercase`，`letter-spacing: .14em`，颜色 `--ink-3`。
- 数字、时间和大小使用等宽数字（`font-variant-numeric: tabular-nums`）。代码和哈希使用 `--font-mono`，文件名与工具规格使用界面字体。

字号阶：
```
--fs-display: clamp(30px, 3.4vw, 42px);
--fs-h1: 26px;
--fs-h2: 17px;
--fs-h3: 14.5px;
--fs-body: 14px;
--fs-sm: 12.5px;
--fs-micro: 11px;
```

### 2.3 布局骨架

- 桌面侧栏宽 222px，可独立滚动。顶部操作区高 76px。主区最大宽度 1216px，宽屏左右各留 48px。
- 工具网格在 1120px 及以下切换为两列，660px 及以下为单列。常用入口保留三个位置，窄屏隐藏插画。
- 860px 及以下使用抽屉导航，顶部操作区高 64px。首页可直接用下拉菜单切换分类。
- 工具工作台并排展示输入与结果。宽度不超过 1024px 时改为单列，结果面板随页面滚动。

### 2.4 主要元素

1. **引擎管理**。顶部显示满足默认组件要求的工具数和总数。点击后可查看 Whisper、FFmpeg、FFprobe、Pandoc 和 Tesseract 状态、语言包、模型缓存、字幕滤镜和安装入口。重新检测后同步刷新卡片和工作台。
2. **工具分类**。首页、工具页和历史列表通过 `data-group` 共用分类色。浅色和深色分别定义 `--chip` 与 `--hue`，同时保留图标和文字。
3. **规格与操作**。标题下方列出支持的输入、处理引擎和文件上限。输入栏说明可选文件数量，选取后显示实际数量。结果栏提供历史记录入口。
4. **收藏**。星标按钮与工具链接并列，可独立聚焦和操作。

### 2.5 动效

- 统一缓动 `cubic-bezier(.2,.7,.3,1)`，时长 140–200ms。
- 视图切换：淡入 + 上移 6px，180ms（仅首屏渲染时）。
- 工具卡悬停或获得键盘焦点时强调分类色边框。仅在支持悬停且未要求减少动效时上移 2px。
- 结果面板出现：上移 8px 淡入 180ms。
- 主按钮 busy：内联 spinner + 文案「处理中」；再叠加 `progress-rail` 顶部不确定进度条。
- 全局 `@media (prefers-reduced-motion: reduce)` 关闭所有非必要动画。

### 2.6 图标

- 全部使用内联 SVG 线性图标（stroke 1.6、圆角端点、24×24 视框、`currentColor`），**界面框架里禁止 emoji**。
- 图标名见 `static/js/ui.js` 的 `ICONS`（由前端工程师定义，至少包含：`mic, shuffle, scissors, gauge, film, frames, captions, file-text, scan, merge, split, extract, compress, image, resize, image-pdf, encoding, table, braces, qr, shield, markdown, search, history, sun, moon, folder, download, upload, copy, x, check, alert, info, play, menu, command, trash, external, file, clock, cpu, refresh, audio, list, plus`）。
- 工具卡/导航图标 18px；按钮内 16px；空态 28px。

## 3. 信息架构与路由

Hash 路由（刷新可恢复）：

| 路由 | 视图 | 说明 |
|---|---|---|
| `#/` | 首页 | 常用工具、全部工具、最近记录 |
| `#/group/<id>` | 分类 | `favorites` 或下表的五个分类 ID |
| `#/tool/<id>` | 工具工作台 | 见下方工具清单 id |
| `#/history` | 历史记录 | 首页打开历史抽屉 |

格式转换单选时显示可展开的「裁剪、音轨与视频压缩」。多选转换、校验和转写时显示各自的批次面板，按序号区分重名输入，未收到提交确认时先核对任务中心。摘要使用等宽字体，窄屏可换行。字幕校订在刷新和退出前提示未保存更改。

覆盖层：
- **任务中心**。顶栏列表图标显示进行中数量。任务列表按时间倒序，使用文件名、工具、阶段、已用时间和对应操作区分并发任务。进度不可测时显示不定进度。
- **字幕校订**。桌面采用字幕索引和编辑区两栏，窄屏改为上下布局。用上下方向键选择条目，时间输入采用等宽字体。重叠提示保留用户选择，非法时间阻止另存。
- **命令面板**（`Ctrl/Cmd+K` 或点击命令面板按钮）：模糊搜索工具名/关键字/格式，↑↓ 选择，Enter 跳转，Esc 关闭。分组标题显示组名。
- **历史抽屉**。从顶栏、结果栏或最近记录进入。按本地日期分组，每页展示 30 条，可按工具名、标题或文件名搜索最近 100 条。搜索覆盖尚未展开的页，筛选期间禁用清空历史。批量结果可逐个下载或删除文件。删除记录保留输出文件。
- **Toast**：右下角，最多 3 条，成功 4s 自动消失，错误 7s 且可手动关闭。

使用 `Ctrl/Cmd+K` 打开全局搜索，`Esc` 关闭最上层浮层，工具页使用 `Ctrl+Enter` 提交。

## 4. 工具清单（24 个）

工具定义写在 `static/js/registry.js`，字段 schema 见 §6。分组与顺序：

| 组 id | 组名 | 工具 id（顺序） |
|---|---|---|
| `voice` | 语音 | `transcribe` 语音识别 |
| `media` | 音视频 | `convert` 格式转换 · `audio-trim` 音频裁剪 · `pitch-speed` 变速变调 · `video-gif` 视频转 GIF · `extract-frames` 视频截帧 · `burn-subtitles` 字幕烧录 · `subtitle-convert` 字幕格式转换 |
| `document` | 文档 | `doc-convert` 文档转换 · `ocr` 图片转文字 · `pdf-merge` PDF 合并 · `pdf-split` PDF 拆分 · `pdf-pages` PDF 页面管理 · `pdf-extract` 提取文本 · `pdf-compress` PDF 压缩 |
| `image` | 图片 | `image-convert` 图片格式转换 · `image-resize` 图片缩放 · `image-to-pdf` 图片转 PDF |
| `text` | 文本与工具 | `text-encoding` 编码转换 · `csv-to-json` CSV 转 JSON · `json-to-csv` JSON 转 CSV · `qrcode` 二维码 · `checksum` 文件校验 · `markdown` Markdown 预览 |

每个工具的中文名、描述、accept、字段、接口见 `docs/TOOLS.md`。

## 5. 页面结构

### 5.1 首页 `#/`

- 搜索框即时匹配当前分类中的工具名称、标识、描述、关键词和引擎。输入检索词后隐藏常用区。无结果时提供清除筛选操作。
- 默认收藏 PDF 合并、图片格式转换和文件校验。新收藏排在最前，首页显示前三项。没有收藏时隐藏常用区，在「我的收藏」提供返回全部工具的入口。
- `favorites` 以有序 ID 数组存入本机偏好，与浏览器 `toolbox.favorites` 同步。空数组是用户选择，未知 ID 不参与渲染。
- 引擎检测完成前禁用「仅看可用」。检测成功后，全部工具优先显示可用项，其他卡片列明缺件原因。工作台还会结合实际文件和参数复查。
- 工具网格下方保留最多四条最近记录。

### 5.2 工具工作台 `#/tool/<id>`

2.9.1 在「格式转换」多选后提供「批量预检」和「转换前逐项预检，遇到风险暂停确认」。报告按顺序显示四类计数和可勾选条目，状态同时提供文字说明。选择只跟随对应文件，重名时也保持独立。队列中的黄色提示允许明确确认，红色阻断只允许跳过或取消。确认区显示原序号、文件名和原因，可展开轨道明细。

2.9.0 在格式转换页选中单个文件后显示「转换前预检」。点击后复用结果栏，以文字和颜色标记各轨道的保留、转码、省略或待确认状态。参数更新期间停用提交，旧响应不能改写当前选择。阻断提示要求调整设置，普通警告不妨碍继续。窄屏用「查看预检」和「调整设置」在两个区域之间移动。关闭预检后仍可使用原文件直接转换。

2.8.1 的多文件、长任务与 PDF 页面管理将执行和取消操作放在输入面板顶部，滚动时保留主操作，键盘焦点要避开固定栏。选中文件后缩小拖放区。每个文件的限制只在规格条显示。需要一次提交多个文件时另显示合计大小与超出量。Markdown 的预览和正文不一致时，用「预览已过期」提示用户重新渲染。

固定结构由 `workspace.js` 生成：

```html
<section class="tool-view" data-tool="image-convert" data-group="image">
  <header class="tool-head">
    <span class="tool-symbol" aria-hidden="true">svg</span>
    <div class="tool-intro">
      <div class="tool-title-row">
        <h1 class="tool-title">图片格式转换</h1>
        <a class="eyebrow" href="#/group/image">图片</a>
        <button class="icon-btn tool-help" …>?</button>
      </div>
      <p class="tool-desc">批量转换 PNG、JPEG、WebP 等图片格式，可控制压缩质量。</p>
    </div>
    <div class="tool-specs">
      <span class="spec"><span class="spec-k">输入</span><span class="spec-v">PNG · JPG · WEBP · BMP · TIFF · GIF</span></span>
      <span class="spec"><span class="spec-k">引擎</span><span class="spec-v">Pillow</span></span>
      <span class="spec"><span class="spec-k">每个文件</span><span class="spec-v">≤ 500 MiB</span></span>
    </div>
  </header>

  <div class="workbench">
    <section class="panel panel-input">
      <header class="panel-head">
        <h2 class="panel-title">输入与设置</h2>
        <span class="panel-tag">支持多选</span>
      </header>
      <div class="panel-body">
        <div class="dropzone" data-dropzone tabindex="0" role="button" aria-label="选择文件">
          <input class="dropzone-input" type="file" hidden>
          <div class="dropzone-idle">
            <span class="dropzone-icon">svg</span>
            <p class="dropzone-title">拖入文件，或点击选择</p>
            <p class="dropzone-hint">PNG · JPG · WEBP · BMP · TIFF · GIF</p>
          </div>
          <div class="dropzone-filled" hidden>
            <span class="file-chip-icon">svg / thumb</span>
            <div class="file-chip-meta">
              <span class="file-chip-name">photo.png</span>
              <span class="file-chip-sub">1.2 MB · PNG</span>
            </div>
            <button class="file-chip-remove icon-btn" …>x</button>
          </div>
        </div>
        <!-- mode:"multi" 时追加 -->
        <p class="dropzone-note" hidden>还可继续添加文件，或拖拽排序</p>

        <div class="fields">…字段…</div>

        <div class="run-bar">
          <button class="btn btn-primary" data-run>开始转换 <svg arrow-right></button>
          <span class="run-hint">保存到 output/documents/ <kbd>Ctrl + Enter</kbd></span>
        </div>
        <p class="status-line" data-status hidden></p>
      </div>
    </section>

    <section class="panel panel-result">
      <header class="panel-head">
        <h2 class="panel-title">处理结果</h2>
        <button class="panel-tag section-link">历史记录</button>
      </header>
      <div class="panel-body" data-result>
        <!-- 空态 -->
        <div class="empty">
          <span class="empty-icon">svg</span>
          <p class="empty-title">等待处理</p>
          <p class="empty-text">选择文件并运行工具，即可在这里查看结果。</p>
        </div>
      </div>
    </section>
  </div>

  <section class="tool-recent">…该工具最近 3 条历史（有则显示）…</section>
</section>
```

字段结构（`fields` 由 registry 驱动）：

```html
<div class="fields">
  <div class="field">
    <label class="field-label" for="…">输出格式</label>
    <select class="control" id="…">…</select>
  </div>
  <div class="field field-range">
    <div class="field-head"><label class="field-label">质量</label><output class="field-value">85</output></div>
    <input class="range" type="range" min="10" max="100" value="85">
  </div>
  <div class="field field-grid-2">…两个并排…</div>
  <div class="field field-file">  <!-- 第二文件输入（字幕） -->
    <label class="field-label">SRT 字幕文件</label>
    <button class="file-slot" data-file-slot>选择 .srt 文件</button>
  </div>
  <p class="field-note">…说明…</p>
</div>
```

结果面板状态：

1. **空态** `.empty`（上面）。
2. **处理中** `.result-busy`：spinner + 阶段文案 + `.progress`（转写用确定进度）
3. **成功** `.result-card`：

```html
<div class="result-card">
  <div class="result-head">
    <span class="result-badge is-ok">完成</span>
    <span class="result-title">photo.png → photo_….webp</span>
    <span class="result-time">1.2s</span>
  </div>
  <div class="result-preview"> <!-- image/audio/video/pdf 按 kind 渲染 -->
    <img src="…" alt="预览"> | <video controls src="…"></video> | <audio controls src="…"></audio>
  </div>
  <ul class="result-meta"> <li class="chip">格式 WEBP</li> <li class="chip">大小 84.2 KB</li> </ul>
  <div class="result-files">
    <div class="file-row"><span class="file-row-icon">svg</span><span class="file-row-name">xxx.webp</span>
      <a class="btn btn-secondary btn-sm" href="…?download=1" download>下载</a></div>
  </div>
  <div class="result-actions">
    <button class="btn btn-ghost btn-sm" data-copy>复制路径</button>
    <button class="btn btn-ghost btn-sm" data-reveal>在文件夹中显示</button>
  </div>
</div>
```

文本类结果（OCR、提取文本、转写）用 `.result-text`（等宽？正文用 UI 字体，保留换行）+ `.result-toolbar`（复制/下载）。转写额外显示 `.segments` 列表（时间戳 + 文本，带滚动）。Markdown 用 `.prose`。校验结果用 `.field-rows`（`.field-row` + 复制按钮）。

错误：`.result-card.is-error` 头部红色 `失败` + `.result-error` 文案（说清楚哪一步失败、怎么修），并保留输入内容可重试。

### 模型管理

- 侧栏和语音识别工作台均提供入口，使用原生模态对话框。显示运行库、模型大小、临时文件、当前目录与剩余空间。
- 下载、本地导入、卸载和迁移需单独确认。关闭安装进度窗口后，重新打开可查看当前任务，完成后刷新转写页和引擎概览。
- 选择未安装模型时保留已选录音并禁用转写按钮。安装完成后由用户开始转写。

### 5.3 存储管理面板（`#/` 任意页可打开）

- 入口三处：侧栏底部「存储管理」按钮、历史抽屉 footer「管理存储」、命令面板「存储管理 / 清理输出」。
- 形态：居中 overlay/modal（复用 `.scrim` + dialog 机制），`role="dialog" aria-modal="true"`，Esc 关闭、焦点圈定、关闭归还触发按钮。
- 结构：标题「存储管理 · 本机文件」+ 4 个 stat 磁贴（输出文件 / 占用空间 / 历史记录 / 临时上传）→ 分类明细表（文档 / 音视频 / 转写 / 媒体：文件数、大小、行内「清理」）→ 底部操作（清理临时上传 / 清理孤儿文件 / 清空历史 / 清理全部输出：危险红色 `btn-danger`）。
- 数据来自 `GET /api/storage`（见 docs/API.md §3.5），操作走 `POST /api/storage/clean`；危险操作一律 `confirmDialog`，文案含将删除数量与大小；成功后 toast「已清理 · 释放 X」并刷新面板与历史计数。
- 历史抽屉与结果区的每个文件行提供删除按钮（trash），走 `DELETE /api/files/<category>/<name>`，删除后同步移除行并关闭对应预览。
- 空态：「还没有输出文件」+ 一句下一步邀请；失败态内联错误 + 「重试」。
- 移动端（≤375px）单列布局，不横向溢出；深色主题逐项检查。

## 6. 工具注册表 schema（`static/js/registry.js`）

```js
export const GROUPS = [
  { id: "voice", name: "语音", code: "ASR", icon: "mic" },
  { id: "media", name: "音视频", code: "AV", icon: "film" },
  { id: "document", name: "文档", code: "DOC", icon: "file-text" },
  { id: "image", name: "图片", code: "IMG", icon: "image" },
  { id: "text", name: "文本与工具", code: "TXT", icon: "braces" },
];

export const TOOLS = [
  {
    id: "image-convert",
    group: "image",
    name: "图片格式转换",
    desc: "在 PNG、JPEG、WebP 之间转换，可控制压缩质量。", // 卡片和工作台共用
    icon: "image",
    accept: "image/*",
    acceptLabel: "PNG · JPG · WEBP · BMP · TIFF · GIF",
    upload: { field: "file", multiple: false },     // FormData 字段名
    endpoint: "/api/image/convert",                  // 或 "custom:transcribe" 由 run 钩子处理
    body: "multipart",                               // multipart | json
    engine: "Pillow",
    outputHint: "output/documents/",
    primary: "开始转换",                              // 主按钮文案（动词开头）
    fields: [
      { type: "select", name: "format", label: "输出格式", value: "webp",
        options: [{ value: "png", label: "PNG" }, …] },
      { type: "range", name: "quality", label: "质量", min: 10, max: 100, step: 5, value: 85, suffix: "%" },
    ],
    result: { preview: "auto", kind: "file" },       // 由响应 data 决定
  },
  // …
];
```

字段类型：`select`（options）、`number`（min/max/step/value/suffix）、`range`（min/max/step/value/suffix）、`text`（placeholder/value/maxlength）、`textarea`（placeholder/value/rows）、`file`（第二文件，`accept`，上传字段名 `name`）、`note`（纯文案）。所有字段的 `name` 即提交字段名。

特殊行为：
- `endpoint: "custom:transcribe"`：先上传，再轮询 `/api/transcribe/<task_id>`；进度用 `data.progress`，阶段用 `data.stage`；完成后渲染 `data.result`。
- `body: "json"`：无文件工具（qrcode、markdown），提交 `{...fields, tool}`。
- 若工具要求文件：未选文件时主按钮 disabled。
- 上传进度用 XHR `upload.onprogress` 显示在按钮/状态行（大文件感知）。

## 7. 组件类名契约（JS 生成 / CSS 必须覆盖）

以下类名是**硬契约**，JS 与 CSS 双方都按此实现（可新增修饰类，不可改名）：

- 外壳使用 `.app`、`.sidebar`、`.brand`、`.side-nav`、`.nav-item[aria-current]`、`.side-foot`。
- 顶栏使用 `.topbar`、`.crumb`、`.catalog-search`、`.topbar-actions`、`.home-engines`。
- 首页使用 `.home`、`.featured`、`.quick-grid`、`.shortcut`、`.home-tools`、`.tool-grid`、`.tile`、`.tool-card`、`.pin`、`.home-recent`。
- 工具页：`.tool-view` `.tool-head` `.tool-title-row` `.tool-title` `.tool-desc` `.tool-specs` `.spec` `.spec-k` `.spec-v` `.workbench` `.panel` `.panel-input` `.panel-result` `.panel-head` `.panel-title` `.panel-tag` `.panel-body`
- 拖放：`.dropzone`（`.is-dragover` `.is-filled` `.is-disabled`）`.dropzone-input` `.dropzone-idle` `.dropzone-icon` `.dropzone-title` `.dropzone-hint` `.dropzone-filled` `.file-chip-icon` `.file-chip-thumb` `.file-chip-meta` `.file-chip-name` `.file-chip-sub` `.file-chip-remove` `.dropzone-note` `.file-queue` `.file-queue-item` `.file-queue-name` `.file-queue-size` `.file-queue-remove`
- 字段：`.fields` `.field` `.field-head` `.field-label` `.field-value` `.field-note` `.field-row` `.field-rows` `.field-key` `.field-val` `.control` `.range` `.file-slot` `.segmented` `.segmented-btn`（`.is-active`）`.switch` `.switch-track`
- 运行：`.run-bar` `.run-hint` `.status-line`（`.is-error` `.is-ok` `.is-busy`）`.btn` `.btn-primary` `.btn-secondary` `.btn-ghost` `.btn-danger` `.btn-sm` `.btn-block` `.is-busy` `.spinner`
- 结果：`.result-busy` `.result-card`（`.is-error` `.is-text`）`.result-head` `.result-badge` `.result-title` `.result-time` `.result-preview` `.result-meta` `.chip` `.result-files` `.file-row` `.file-row-icon` `.file-row-name` `.file-row-size` `.result-actions` `.result-text` `.result-toolbar` `.segments` `.segment` `.segment-time` `.segment-text` `.prose` `.empty` `.empty-icon` `.empty-title` `.empty-text`
- 历史：`.drawer` `.drawer-panel` `.drawer-head` `.drawer-title` `.history-search` `.drawer-body` `.drawer-foot` `.history-day` `.history-list` `.history-item` `.history-item-icon` `.history-item-main` `.history-item-name` `.history-item-meta` `.history-item-actions` `.history-empty`
- 命令面板：`.palette` `.palette-box` `.palette-search` `.palette-input` `.palette-list` `.palette-group-label` `.palette-item`（`.is-active`）`.palette-item-icon` `.palette-item-name` `.palette-item-hint` `.palette-empty` `.palette-foot` `.kbd`
- 反馈：`.toasts` `.toast`（`.is-ok` `.is-error` `.is-info`）`.toast-icon` `.toast-msg` `.toast-close`
- 通用：`.scrim` `.sr-only` `.mono` `.muted` `.hidden`（`display:none!important`）

## 8. 文案规范

- 中文、动词开头、说清楚结果。主按钮 = 动作（「开始转换」「合并 PDF」「复制文本」），完成后 toast 用过去式（「已转换」「已复制」）。
- 不用「点击此处」「提交」这类空词；错误文案必须说明**发生了什么 + 怎么办**，例：「无法读取该音频：文件可能已损坏。请换一个文件重试。」（错误不道歉、不模糊）。
- 空态是邀请：一句话说明这里会出现什么，以及下一步做什么。
- 面板操作与状态使用中文短句，格式、引擎名称与快捷键保留原文。
- 数字带单位：`84.2 KB`、`1.2s`、`3 页`、`85%`。文件大小用 KB/MB（1024 进制）。

## 9. 可访问性与细节

- 对比度：正文/小字 ≥4.5:1；微标签 `--ink-3` 浅色/深色均 ≥4.5:1；白字橙底按钮 ≥4.5:1（见 §2.1）。`tests/ui_check.py` 有对比度断言，令牌改动必须跑。
- 所有可交互元素 `:focus-visible` 必须可见（2px `--accent` + 2px offset，或 `box-shadow: 0 0 0 3px var(--focus)`）。
- 移动端可点击目标 ≥44×44px（icon-btn、工具帮助、命令面板条目等；桌面保持密度，用媒体查询放大）。
- 拖放区可键盘操作（Enter/Space 打开文件选择），`role="button"`。
- toast 容器 `aria-live="polite"`；错误用 `role="alert"`。
- 抽屉/命令面板/存储面板打开时：`Esc` 关闭、焦点困在层内、关闭后焦点归还触发按钮、`aria-hidden`/`inert` 同步；路由切换时关闭浮层。
- 输入法安全：文本输入框的 Enter/方向键处理必须忽略 `event.isComposing`（中文组词中不触发发送/选择）。
- 主题：`data-theme="light|dark"` 存 `localStorage("toolbox.theme")`，默认跟随系统 `prefers-color-scheme`；页面 `<head>` 内联脚本先设好避免闪白。
- 移动端 topbar 出现菜单按钮；侧栏改为左侧抽屉 + `.scrim`。
- 图片预览 `loading="lazy"`；音频/视频加 `preload="metadata"`。
- 不引入任何前端框架、构建工具、外网资源。原生 ES Modules（`<script type="module">`），目标浏览器 Chrome/Edge 110+。

## 10. 文件所有权（避免互相覆盖）

| 路径 | 负责人 |
|---|---|
| `docs/DESIGN.md`、`docs/API.md`、`docs/TOOLS.md`、`templates/index.html`、`README.md`、`run.bat`、`.gitignore`、`CLAUDE.md` | Lead |
| `toolbox/`（后端包）、`app.py`、`requirements.txt` | backend 工程师 |
| `static/css/`（`tokens.css` `layout.css` `components.css`，可在 `style.css` 汇总 `@import`） | UI 设计师 |
| `static/js/`（`main.js` `router.js` `registry.js` `api.js` `ui.js` `home.js` `workspace.js` `history.js` `palette.js`） | 前端工程师 |
| `tests/`、`screenshots/` | QA 工程师 |

现有 `static/js/app.js`、`static/css/style.css` 将被替换；保留 git baseline 可回溯。
