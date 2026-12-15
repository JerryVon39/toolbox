# 工具箱设计与前端契约

> 本文件是 UI 设计师与前端工程师的唯一视觉/结构契约。**颜色令牌、组件类名、DOM 结构、路由、交互规则以本文件为准**；可以在此基础上增强细节，但不得擅自改名或偏离方向。

## 1. 产品定位

- 名称：**工具箱**（英文副标 `LOCAL WORKBENCH`）
- 一句话：本机运行的媒体工作台。上传不上云，打开即用。
- 用户：需要在本地快速处理音视频/文档/图片/文本的中文用户（创作者、学生、办公用户）。他们懂基础操作，但不想研究 ffmpeg 参数。
- 页面单一职责：让用户**在 3 秒内找到工具、2 步内开始处理、结果永远可找回**。
- 界面语言：简体中文为主，英文只用于微标签（mono 小字）、引擎名、格式名。

## 2. 视觉方向：仪器台 (Instrument Bench)

不是通用 SaaS 面板，而像一台放在桌上的精密仪器：冷静的冷灰色台面、清晰的刻度与标签、一个只在关键处出现的信号色。功能性的东西（引擎状态、输入输出、规格）本身就是装饰。

**必须避免**的 AI 默认三件套：奶油色+衬线+陶土色；近黑+荧光绿；报纸式细线排版。我们走冷灰+深炭+**工具橙**的工业仪器路线，靠结构、微标签与状态灯建立识别度。

### 2.1 颜色令牌（CSS 变量，`:root` 为浅色，`[data-theme="dark"]` 覆盖）

浅色：

| 变量 | 值 | 用途 |
|---|---|---|
| `--bg` | `#ECEDEE` | 页面底色（冷灰） |
| `--surface` | `#FCFCFA` | 卡片/面板 |
| `--surface-2` | `#F3F3F0` | 次级面、hover 底 |
| `--surface-3` | `#E8E8E4` | 输入框/分段控件底 |
| `--ink` | `#16181A` | 主文字 |
| `--ink-2` | `#565B61` | 次要文字 |
| `--ink-3` | `#63696F` | 辅助文字/占位（对 surface 5.4:1、bg 4.7:1、surface-3 4.5:1，AA） |
| `--line` | `#D9DBDD` | 1px 分隔线/边框 |
| `--line-strong` | `#BFC3C7` | 控件边框 |
| `--accent` | `#C94A1D` | 信号橙：焦点、选中标记、图标高亮、进度（白字按钮 4.7:1） |
| `--accent-strong` | `#C2410C` | 主按钮底色/hover 基色（保证白字对比 5.2:1） |
| `--on-accent` | `#FFFFFF` | 橙底上的文字 |
| `--accent-soft` | `#FCEAE2` | 橙色浅底 |
| `--ok` | `#146C54` / `--ok-soft:#E3F2EC` | 成功、引擎在线 |
| `--warn` | `#8A5A00` / `--warn-soft:#FBF1DC` | 警告、需下载 |
| `--danger` | `#B42318` / `--danger-soft:#FDECEA` | 错误、引擎离线 |
| `--focus` | `rgba(201,74,29,.45)` | focus ring |
| `--shadow` | `0 1px 0 rgba(20,22,25,.03), 0 18px 40px -28px rgba(20,22,25,.35)` | 卡片悬浮 |
| `--grid-dot` | `rgba(22,24,26,.055)` | 点阵纹理 |

深色 `[data-theme="dark"]`：

| 变量 | 值 |
|---|---|
| `--bg` | `#111214` |
| `--surface` | `#191B1E` |
| `--surface-2` | `#202329` |
| `--surface-3` | `#2A2E34` |
| `--ink` | `#F1EFEA` |
| `--ink-2` | `#A6ABB2` |
| `--ink-3` | `#90969E`（最差 4.58:1） |
| `--line` | `#2B2F35` |
| `--line-strong` | `#3A3F46` |
| `--accent` | `#FF6B3A` |
| `--accent-strong` | `#FF6B3A`（深色主题主按钮为橙底深字，`--on-accent:#1A0C06`） |
| `--accent-soft` | `rgba(255,107,58,.12)` |
| `--ok` | `#3CCB9B`；`--ok-soft:rgba(60,203,155,.12)` |
| `--warn` | `#E0B154`；`--warn-soft:rgba(224,177,84,.12)` |
| `--danger` | `#FF7A6E`；`--danger-soft:rgba(255,122,110,.12)` |
| `--focus` | `rgba(255,107,58,.50)` |
| `--shadow` | `0 24px 48px -32px rgba(0,0,0,.8)` |
| `--grid-dot` | `rgba(241,239,234,.06)` |

硬性规则：
- 对比度：正文/小字 ≥4.5:1，微标签 `--ink-3` 也必须 ≥4.5:1（浅色/深色两套各自满足）；白字橙底按钮 ≥4.5:1。`tests/ui_check.py` 有对比度断言兜底，改令牌必须同步跑。
- 移动端可点击目标 ≥44×44px（icon-btn、工具帮助、命令面板条目等；桌面保持密度，用媒体查询放大）。
- 橙色只用于：主按钮、当前导航标记、focus ring、进度、关键图标高亮、少量强调文字。**不要**大面积橙色铺底。
- 卡片背景必须是 `--surface`，禁止纯白 `#fff`。
- 深色主题下主按钮文字用 `--on-accent`（深色），不要死白。
- 所有颜色必须走变量，禁止在组件里写死色值（`color-mix()`/`rgba` 基于变量可以）。

### 2.2 字体

```css
--font-ui: "Segoe UI Variable Text", "Segoe UI", "Microsoft YaHei UI", "PingFang SC", "Noto Sans SC", system-ui, sans-serif;
--font-display: "Segoe UI Variable Display", "Segoe UI", "Microsoft YaHei UI", "PingFang SC", system-ui, sans-serif;
--font-mono: "Cascadia Code", "Cascadia Mono", "JetBrains Mono", Consolas, "Microsoft YaHei UI", monospace;
```

- 不可从 CDN 加载字体（离线应用）。只用系统字体。
- 标题用 `--font-display`，`font-weight: 650`（回退 600），字距 -0.015em；中文标题字距 0。
- 正文 14px / 1.6；小字 12.5px；微标签 11px mono，`text-transform: uppercase`，`letter-spacing: .14em`，颜色 `--ink-3`。
- 数字、时间、大小、哈希、文件名规格一律用 `--font-mono`（`font-variant-numeric: tabular-nums`）。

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

```
┌───────────────┬───────────────────────────────────────────────────────────┐
│ 工具箱         │  工具箱 / 语音识别        [历史] [主题]          │  ← topbar 56px
│ LOCAL WORKBENCH│                                                           │
│ ┌───────────┐ │  ┌ tool-head ───────────────────────────────────────────┐  │
│ │ ⌕ 搜索工具 │ │  │ ASR / 语音识别                                       │  │
│ └───────────┘ │  │ 语音识别                                             │  │
│ 语音           │  │ 把音频转成文字，带时间戳与字幕。                        │  │
│  语音识别      │  │ 输入 MP3·WAV·M4A… | 引擎 Whisper | 上限 500MB          │  │
│ 音视频         │  └───────────────────────────────────────────────────────┘  │
│  格式转换      │  ┌── 输入 INPUT ──────────┐  ┌── 结果 RESULT ────────────┐  │
│  音频裁剪      │  │ dropzone               │  │ 空态 / 预览 / 下载 / 文本   │  │
│  …            │  │ 选项字段                │  │                           │  │
│               │  │ [开始]                 │  │                           │  │
│ 引擎           │  └────────────────────────┘  └───────────────────────────┘  │
│ ● FFmpeg 7.1  │                                                           │
│ ● Pandoc      │  ┌ 最近记录（可选，最多 4 条）────────────────────────────┐  │
│ ○ Tesseract   │  └───────────────────────────────────────────────────────┘  │
└───────────────┴───────────────────────────────────────────────────────────┘
```

- 应用外壳：`grid-template-columns: var(--sidebar-w) minmax(0,1fr)`，`--sidebar-w: 244px`；sidebar 固定、独立滚动；main 区滚动。
- 内容容器：`max-width: 1200px; margin-inline: auto; padding: 26px 34px 64px;`
- 工作台两列：`grid-template-columns: minmax(0, 1.12fr) minmax(0, .88fr); gap: 18px;`（≥ 1100px）。右列 `position: sticky; top: 76px; align-self: start;`。窄屏单列。
- 首页：hero + 系统状态条 + 分组工具网格 + 最近记录（有数据时置顶）。
- 断点：`1280px`（内容收紧）、`1024px`（两列变单列、右栏不再 sticky）、`860px`（侧栏变抽屉，topbar 出现菜单按钮）、`560px`（移动端留白 16px，hero 缩小）。

### 2.4 标志性元素（签名）

1. **引擎状态轨（engine rail）**：侧栏底部/首页系统条中的 4 个引擎（Whisper、FFmpeg、Pandoc、Tesseract）。LED 圆点 + mono 名称 + 状态。在线绿点、缺失红点、探测中脉冲灰点。这是真实数据（`/api/capabilities`），也是记忆点。
2. **规格条（spec strip）**：工具标题下方一行 mono 微标签：`输入 MP3 · WAV · M4A` `引擎 WHISPER` `上限 500 MB`。用数据讲产品。
3. **面板标签**：每个面板右上角 mono 小标签 `INPUT` / `RESULT` / `RECENT`，像仪器通道编号。
4. 允许在 hero 区域用极淡点阵纹理（`--grid-dot`，24px 网格），其余区域保持干净。

### 2.5 动效

- 统一缓动 `cubic-bezier(.2,.7,.3,1)`，时长 140–200ms。
- 视图切换：淡入 + 上移 6px，180ms（仅首屏渲染时）。
- 工具卡 hover：边框变 `--accent`、上移 1px、图标变橙；不做缩放抖动。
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
| `#/` | 首页 | Hero + 搜索 + 系统状态 + 全部工具（按组）+ 最近记录 |
| `#/tool/<id>` | 工具工作台 | 见下方工具清单 id |
| `#/history` | 历史页（可选） | 也可只做抽屉；若做页面需复用 history 组件 |
| `#/system` | 系统状态页（可选，低优先） | 引擎详情 |

覆盖层：
- **命令面板**（`Ctrl/Cmd+K` 或点击搜索）：模糊搜索工具名/关键字/格式，↑↓ 选择，Enter 跳转，Esc 关闭。分组标题显示组名。
- **历史抽屉**（topbar 时钟按钮）：最近 30 条服务端历史，含文件下载、再次使用该工具、清空历史。
- **Toast**：右下角，最多 3 条，成功 4s 自动消失，错误 7s 且可手动关闭。

快捷键汇总：`Ctrl/Cmd+K` 搜索、`Esc` 关闭最上层浮层、`[` 折叠/展开侧栏（可选）。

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

```
<section class="home">
  <header class="home-hero">
    <p class="eyebrow">LOCAL WORKBENCH · 本机运行</p>
    <h1 class="home-title">本机媒体工作台</h1>
    <p class="home-lede">24 个工具，音频、视频、文档、图片、文本。文件不出这台电脑。</p>
    <button class="home-search" id="homeSearch">⌕ 搜索工具、格式、功能… <kbd>Ctrl K</kbd></button>
    <div class="system-strip" id="systemStrip">（JS 渲染 4 个引擎 + 版本）</div>
  </header>
  <section class="home-recent" id="homeRecent" hidden>…最近记录 4 条…</section>
  <section class="home-tools" id="homeTools">
    每组：<div class="group-head"><span class="group-name">音视频</span><span class="group-count">7 个工具</span></div>
          <div class="tool-grid">…工具卡…</div>
  </section>
</section>
```

工具卡结构（`<a>`）：

```html
<a class="tool-card" href="#/tool/image-convert" data-tool="image-convert">
  <span class="tool-card-icon"><svg…></span>
  <span class="tool-card-body">
    <span class="tool-card-name">图片格式转换</span>
    <span class="tool-card-desc">PNG / JPEG / WebP / BMP / TIFF / GIF</span>
  </span>
  <span class="tool-card-go">↗</span>
</a>
```

（`tool-card-go` 用 SVG `arrow-right`，hover 时变橙。）

### 5.2 工具工作台 `#/tool/<id>`

固定结构由 `workspace.js` 生成：

```html
<section class="tool-view" data-tool="image-convert">
  <header class="tool-head">
    <p class="eyebrow"><span class="eyebrow-code">IMG</span> 图片 / IMAGE</p>
    <div class="tool-title-row">
      <h1 class="tool-title">图片格式转换</h1>
      <button class="icon-btn tool-help" …>?</button>
    </div>
    <p class="tool-desc">在 PNG、JPEG、WebP 等格式之间转换，可控制压缩质量。</p>
    <div class="tool-specs">
      <span class="spec"><span class="spec-k">输入</span><span class="spec-v">PNG · JPG · WEBP · BMP · TIFF · GIF</span></span>
      <span class="spec"><span class="spec-k">引擎</span><span class="spec-v">Pillow</span></span>
      <span class="spec"><span class="spec-k">上限</span><span class="spec-v">500 MB</span></span>
    </div>
  </header>

  <div class="workbench">
    <section class="panel panel-input">
      <header class="panel-head">
        <h2 class="panel-title">输入</h2>
        <span class="panel-tag">INPUT</span>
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
          <span class="run-hint">输出到 output/documents/</span>
        </div>
        <p class="status-line" data-status hidden></p>
      </div>
    </section>

    <section class="panel panel-result">
      <header class="panel-head">
        <h2 class="panel-title">结果</h2>
        <span class="panel-tag">RESULT</span>
      </header>
      <div class="panel-body" data-result>
        <!-- 空态 -->
        <div class="empty">
          <span class="empty-icon">svg</span>
          <p class="empty-title">还没有结果</p>
          <p class="empty-text">选择文件并开始处理，结果会显示在这里，可在「历史」中找回。</p>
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

- 外壳：`.app` `.sidebar` `.brand` `.brand-mark` `.brand-name` `.brand-sub` `.search-trigger` `.side-nav` `.nav-group` `.nav-group-head` `.nav-group-name` `.nav-group-count` `.nav-item`（`.is-active`）`.nav-item-icon` `.nav-item-label` `.side-foot` `.engine-rail` `.engine`（`.is-on` `.is-off` `.is-probing`）`.engine-dot` `.engine-name` `.engine-version` `.side-actions`
- Topbar：`.app-main` `.topbar` `.crumb` `.crumb-sep` `.topbar-actions` `.icon-btn`（`.is-active`）`.progress-rail` `.progress-rail-bar` `.view`
- 首页：`.home` `.home-hero` `.eyebrow` `.eyebrow-code` `.home-title` `.home-lede` `.home-search` `.home-search-icon` `.home-search-kbd` `.system-strip` `.system-item` `.home-section` `.home-recent` `.home-tools` `.group-head` `.group-name` `.group-count` `.tool-grid` `.tool-card` `.tool-card-icon` `.tool-card-body` `.tool-card-name` `.tool-card-desc` `.tool-card-go`
- 工具页：`.tool-view` `.tool-head` `.tool-title-row` `.tool-title` `.tool-desc` `.tool-specs` `.spec` `.spec-k` `.spec-v` `.workbench` `.panel` `.panel-input` `.panel-result` `.panel-head` `.panel-title` `.panel-tag` `.panel-body`
- 拖放：`.dropzone`（`.is-dragover` `.is-filled` `.is-disabled`）`.dropzone-input` `.dropzone-idle` `.dropzone-icon` `.dropzone-title` `.dropzone-hint` `.dropzone-filled` `.file-chip-icon` `.file-chip-thumb` `.file-chip-meta` `.file-chip-name` `.file-chip-sub` `.file-chip-remove` `.dropzone-note` `.file-queue` `.file-queue-item` `.file-queue-name` `.file-queue-size` `.file-queue-remove`
- 字段：`.fields` `.field` `.field-head` `.field-label` `.field-value` `.field-note` `.field-row` `.field-rows` `.field-key` `.field-val` `.control` `.range` `.file-slot` `.segmented` `.segmented-btn`（`.is-active`）`.switch` `.switch-track`
- 运行：`.run-bar` `.run-hint` `.status-line`（`.is-error` `.is-ok` `.is-busy`）`.btn` `.btn-primary` `.btn-secondary` `.btn-ghost` `.btn-danger` `.btn-sm` `.btn-block` `.is-busy` `.spinner`
- 结果：`.result-busy` `.result-card`（`.is-error` `.is-text`）`.result-head` `.result-badge` `.result-title` `.result-time` `.result-preview` `.result-meta` `.chip` `.result-files` `.file-row` `.file-row-icon` `.file-row-name` `.file-row-size` `.result-actions` `.result-text` `.result-toolbar` `.segments` `.segment` `.segment-time` `.segment-text` `.prose` `.empty` `.empty-icon` `.empty-title` `.empty-text`
- 历史：`.drawer` `.drawer-panel` `.drawer-head` `.drawer-title` `.drawer-body` `.drawer-foot` `.history-list` `.history-item` `.history-item-icon` `.history-item-main` `.history-item-name` `.history-item-meta` `.history-item-actions` `.history-empty`
- 命令面板：`.palette` `.palette-box` `.palette-search` `.palette-input` `.palette-list` `.palette-group-label` `.palette-item`（`.is-active`）`.palette-item-icon` `.palette-item-name` `.palette-item-hint` `.palette-empty` `.palette-foot` `.kbd`
- 反馈：`.toasts` `.toast`（`.is-ok` `.is-error` `.is-info`）`.toast-icon` `.toast-msg` `.toast-close`
- 通用：`.scrim` `.sr-only` `.mono` `.muted` `.hidden`（`display:none!important`）

## 8. 文案规范

- 中文、动词开头、说清楚结果。主按钮 = 动作（「开始转换」「合并 PDF」「复制文本」），完成后 toast 用过去式（「已转换」「已复制」）。
- 不用「点击此处」「提交」这类空词；错误文案必须说明**发生了什么 + 怎么办**，例：「无法读取该音频：文件可能已损坏。请换一个文件重试。」（错误不道歉、不模糊）。
- 空态是邀请：一句话说明这里会出现什么，以及下一步做什么。
- 微标签用英文 mono（`INPUT` `RESULT` `ASR` `LOCAL`），正文不要中英混杂。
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
