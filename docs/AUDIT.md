# 工具箱 2.0 · 审计报告与推进计划

> 状态：**暂停待决策**（2026-10-24）
> 审计基线：`fef88c3`（工作区干净，本次只读审计**未修改任何产品代码**）
> 方法：三路只读并行审计（后端 / 前端 / 产品）+ Lead 逐条复核
> 相关文档：[API.md](API.md) · [TOOLS.md](TOOLS.md) · [DESIGN.md](DESIGN.md)

---

## 目录

1. [执行摘要](#1-执行摘要)
2. [项目现状](#2-项目现状)
3. [审计方法与范围](#3-审计方法与范围)
4. [P0：无](#4-p0无)
5. [P1 问题清单（11 条）](#5-p1-问题清单11-条)
6. [P2 问题清单（按主题）](#6-p2-问题清单按主题)
7. [可维护性改进点](#7-可维护性改进点)
8. [产品缺口与能力路线](#8-产品缺口与能力路线)
9. [推荐推进计划](#9-推荐推进计划)
10. [每轮验收标准与约束](#10-每轮验收标准与约束)
11. [待决策事项与恢复方式](#11-待决策事项与恢复方式)
12. [附录](#12-附录)

---

## 1. 执行摘要

**总体结论：基础扎实，没有 P0 级问题；短板集中在「边界与长任务」和「使用闭环」两类。**

- **架构**：`app.py`（CLI 入口）→ `toolbox/` 包（9 个蓝图 + 服务层）→ `static/js`（原生 ES Modules，注册表驱动）。22 个工具全部由 `registry.js` 一份数据驱动，前后端契约清晰。
- **测试**：全量回归真实可跑且全绿——夹具 11/11、API 56 PASS / 0 FAIL、UI 67 PASS / 0 FAIL。
- **安全**：无命令注入（全部 `list` argv、无 `shell=True`）、无路径穿越（`resolve()` + `relative_to()` 双校验）、无 ZIP 解压逻辑。
- **主要风险**：11 条 P1（超时不传、全局锁内做分钟级操作、加密 PDF 死代码、任务表不回收、大文件全量入内存、历史可能被覆盖清空、中文输入法 Enter 误发送、移动端隐藏菜单仍可聚焦、长任务无取消、微标签对比度不达标）。
- **产品感受**：工具数量已够（22 个），真正缺的是*日常用起来顺不顺*——输出文件管理、批量、任务进度与取消、参数记忆、结果留存。
- **建议**：按 [第 9 节](#9-推荐推进计划) **路线 A** 分三轮推进：先止血（P1 + 安全类 P2），再补使用闭环（输出管理 / 任务化 / 批量），最后加新工具（视频压缩 / 剪辑+音轨 / PDF 页面管理 / 字幕互转）。

---

## 2. 项目现状

### 2.1 架构与代码规模

| 层 | 位置 | 规模（行） | 说明 |
|---|---|---|---|
| 入口 | `app.py` | 小 | CLI：`--host/--port/--debug/--no-browser` |
| 后端 | `toolbox/`（`__init__`/config/capabilities/storage/whisper_service/jobs/subprocess_utils/helpers + `blueprints/` 9 个） | 3,554 | 统一响应信封 + 中文错误；Whisper 惰性加载 |
| 前端 | `static/js/`（registry/api/ui/main/home/workspace/history/palette/assistant） | 4,212 | 原生 ES Modules；hash 路由；无构建步骤 |
| 样式 | `static/css/`（tokens/layout/components，`style.css` 仅汇总 import） | 3,837 | 「仪器台」设计系统；浅/深色令牌；无外网资源 |
| 测试 | `tests/`（夹具 + API 冒烟 + Playwright UI 巡检 + `run_all.ps1`） | 3,168 | 纯 stdlib + Playwright；自动 5099 起停 |

### 2.2 本机环境

| 组件 | 版本 / 状态 |
|---|---|
| Python | 3.14.4 |
| Node.js | v26.1.0 |
| FFmpeg | 8.1.2（essentials build） |
| Pandoc | 3.10 |
| Tesseract | 5.5.0.20241111（`chi_sim`、`eng`、`osd`） |
| Whisper 模型缓存 | `tiny.pt` 72MB、`base.pt` 139MB、`large-v3-turbo.pt` 1.5GB、`large-v3.pt` 2.9GB（共约 4.7GB） |
| Playwright | chromium 已安装（UI 巡检用） |

### 2.3 最近一次全量回归（2026-10-24 05:54–05:55）

| 项 | 结果 | 证据 |
|---|---|---|
| 夹具生成 | 11/11 | `tests/fixtures/` |
| API 冒烟 | **56 PASS / 0 FAIL / 0 SKIP**（11.7s） | `tests/.artifacts/api-results.json` |
| UI 巡检 | **67 PASS / 0 FAIL / 0 SKIP**（24.6s） | `tests/.artifacts/ui-results.json` |
| 截图 | 34 张（`screenshots/qa/`，含浅色/深色/移动端/命令面板/助手/结果态） | `screenshots/qa/*.png` |
| 退出码 | 0 | `tests/run_all.ps1` |

### 2.4 数据目录现状

- `output/`：503 个文件、约 7.1MB（documents 309 / media 106 / transcriptions 66 / conversions 13），只增不减，目前只能手动清理。
- `uploads/`：空（上传后自动清理，正常）。
- `output/.history.json`：约 2KB（本次测试产生的少量记录）；设计上限 100 条。
- `models/`：空；实际模型缓存在 `~/.cache/whisper/`。
- git：`master`，HEAD `fef88c3`，工作区干净。

---

## 3. 审计方法与范围

- **后端审计**：`toolbox/` 全部模块 + `app.py` + 测试夹具；重点检查 6 类：路径穿越、命令注入、子进程 / 超时、并发与锁、资源释放、错误信封一致性。另用 `pypdf 6.14.2` 实测了加密 PDF 的真实行为。
- **前端审计**：`static/js` 全部模块、`static/css` 三个样式表、`templates/index.html`、`docs/DESIGN.md` / `TOOLS.md` 契约；重点检查路由/状态清理、焦点与 a11y、响应式、安全（`innerHTML`）、Console 错误。
- **产品审计**：对照"本机多媒体工具箱"的日常使用场景，按批量、进度、结果管理、分发四个维度评估缺口，并与现有代码能力（端点、工作台、ffmpeg/pypdf 能力）比对给出成本。
- **Lead 复核**：以下结论已直接对照代码确认（非转述）：
  - `toolbox/config.py:108` 的 `TIMEOUT_TESSERACT = 120` 全项目零引用（grep 确认）；
  - `toolbox/blueprints/pdf.py:44-52` 的 400 分支只调 `reader.decrypt("")`、不检查返回值；
  - `toolbox/capabilities.py:171-191` 在 `_cache_lock` 内执行探测与 `current_model()`；
  - `toolbox/jobs.py:8` 任务表无时间戳、无过期清理；
  - `static/js/assistant.js:169-174`、`static/js/palette.js:206` 的 Enter 处理无 `isComposing` 守卫；
  - `static/js/workspace.js:1300` 的 `prose.innerHTML = data.html` 直插；
  - `toolbox/storage.py:262-268 / 306-311` 的 `_read()` 吞掉 `OSError` 后 `append` 整体重写；
  - `toolbox/blueprints/text_tools.py:105,173,228` 的 `upload.read()` 整文件读入；
  - `toolbox/blueprints/images.py:228-233` 全部图片转 RGB 常驻后一次性写 PDF。

> 行号均对应审计基线 `fef88c3`；后续改动后请以代码为准。

---

## 4. P0：无

未发现安全 / 数据丢失 / 崩溃级问题。已核对确认安全：

- **命令注入**：所有子进程均为 list 参数且无 `shell=True`（`toolbox/subprocess_utils.py:21-29`、`assistant.py:69`、`pages.py:140`）；ffmpeg / pandoc 的可变参数只来自 `config` 白名单与 `parse_int / parse_float` 限界值。
- **路径穿越**：`clean_basename` 去目录（`toolbox/helpers.py:127-131`）+ `resolve()/relative_to()` 双校验（`toolbox/storage.py:158-167`、`pages.py:112-128`），`..`、`%2e%2e`、反斜杠均被拦。
- **ZIP**：无解压逻辑（`media.py:293` 仅写 ZIP），不存在解压炸弹；上传目录清理正确。

---

## 5. P1 问题清单（11 条）

> 判定标准：P1 = 挂起 / 泄漏 / 违反契约 / 用户可感知的功能缺陷。每条均给出位置、现象、原因与建议修法。

### 5.1 后端（6 条）

#### B1 · OCR 调用没有超时，Tesseract 卡死时线程永久挂起

- **位置**：`toolbox/blueprints/documents.py:189`；`toolbox/config.py:108`（`TIMEOUT_TESSERACT = 120` 零引用）
- **现象**：OCR 偶发卡死时请求线程永不返回，只能重启应用；违反 [API.md](API.md) 的超时契约。
- **原因**：`pytesseract.image_to_string(image, lang=language)` 未传 `timeout`；配置里的超时常量从未被使用。
- **修法**：传 `timeout=config.TIMEOUT_TESSERACT`，捕获 `RuntimeError`（pytesseract 超时异常）转为中文 500 信封「OCR 处理超时，请缩短页面或稍后重试」。
- **成本**：S（约 5 行 + 1 条测试）。

#### B2 · 引擎探测在全局锁内做分钟级操作，`/api/capabilities` 可长时间阻塞

- **位置**：`toolbox/capabilities.py:171-191`；`toolbox/whisper_service.py:97-120`
- **现象**：首次加载 `large-v3` 时，首页引擎状态灯 / 其它接口会一起卡住数分钟。
- **原因**：`probe()` 持有 `_cache_lock` 期间执行 5 个引擎探测并调用 `current_model()`；而 `ensure_model()` 在 `_state_lock` 内执行 `whisper.load_model()`，`current_model()` 等待该锁 → 所有 capabilities 请求排队。
- **修法**：探测改到锁外执行，锁内只做原子换缓存；`current_model()` 改为读独立快照（单独锁保护的 `_current_name`，不碰模型加载锁）；`_refresh_live_fields()` 不放进 `_cache_lock`。
- **成本**：M（并发逻辑，需补"加载中探测不阻塞"的测试）。

#### B3 · 加密 PDF 的 400 分支是死代码，实际返回 500

- **位置**：`toolbox/blueprints/pdf.py:44-52`
- **现象**：merge / split / compress 传入加密 PDF 时返回 500「服务器内部错误」，而不是「请先解除密码保护」的 400。
- **原因**：只调用 `reader.decrypt("")` 而不看返回值。pypdf 6.14.2 实测返回 `PasswordType.NOT_DECRYPTED`（不抛异常），随后访问 `reader.pages` 抛 `FileNotDecryptedError`，被 `@tool_route` 兜成 500。
- **修法**：`if reader.is_encrypted and not reader.decrypt(""): raise ToolError("该 PDF 已加密…", "encrypted_pdf", 400)`；同时 `except FileNotDecryptedError` 兜底。
- **成本**：S（约 3 行 + 1 条测试）。

#### B4 · 转写任务表无过期回收，内存只增不减

- **位置**：`toolbox/jobs.py:8`；`toolbox/blueprints/transcribe.py:201,205`
- **现象**：关闭标签页 / 前端停止轮询后，任务（含完整 `segments` 结果）永久驻留内存；长时间使用会积累。
- **原因**：任务只在轮询命中终态时删除，没有任何 TTL / 容量上限。
- **修法**：任务加 `created_at / finished_at`；`get()` 时清扫超过 30 分钟的任务；或用上限 LRU（如 50 条）。可选：后台定时线程（不引入依赖）。
- **成本**：S（约 20 行 + 1 条测试）。

#### B5 · 500MB 上限下整文件读入内存，大文件可 OOM

- **位置**：`toolbox/blueprints/text_tools.py:105,173,228`；连带 `images.py:228-233`、`pdf.py:105-111`
- **现象**：大 CSV / JSON / 多图 PDF 峰值内存可达数 GB，进程被系统杀掉且没有中文信封。
- **原因**：`data = upload.read()` 全量读入后 `rows = [dict(r) for r in reader]`、`json.loads`；图片与 PDF 页对象一次性常驻。
- **修法**：给文本 / JSON / CSV 三件套设独立上限（如 32MB，超出返回 413 中文说明）；CSV 改为逐行流式、JSON 用流式解析（不新增第三方依赖可先限长）；图片 / PDF 改为逐页处理、即时释放；`Image.open` 用 `with`。
- **成本**：M。

#### B6 · 历史读取失败被当成空历史，`append` 随即整体重写（数据丢失）

- **位置**：`toolbox/storage.py:262-268`（`_read`）、`:306-311`（`append`）
- **现象**：`output/.history.json` 短暂被占用 / 权限异常时，下一次写历史会把已存的最多 100 条全部覆盖为空。
- **原因**：`_read()` 把任何 `OSError` 都 `return []`，`append` 基于空列表重写文件。
- **修法**：`_read()` 区分 `FileNotFoundError`（真·空历史）与其他 `OSError`（抛异常，放弃本次写入并记日志）；写前保留 `.history.json.bak`；补一条"读失败不覆盖"的单测。
- **成本**：S。

### 5.2 前端（5 条）

#### F1 · 中文输入法组词时按 Enter 直接发送半句话

- **位置**：`static/js/assistant.js:169-174`
- **现象**：AI 助手输入框里用拼音/五笔选词按 Enter，会立刻发送未完成的半句，并吞掉候选词。
- **原因**：`keydown` 只判断 `event.key === "Enter"`，没有检查输入法组合状态。
- **修法**：处理前加 `if (event.isComposing || event.keyCode === 229) return;`。
- **成本**：S（1 行 + 手工验证 IME）。

#### F2 · 同一个 IME 缺陷出现在命令面板（Ctrl/Cmd+K）

- **位置**：`static/js/palette.js:192-212`（Enter 分支在 `:206`）
- **现象**：中文搜索时按 Enter 选词会直接跳转工具。
- **修法**：与 F1 相同的守卫。
- **成本**：S。

#### F3 · 移动端侧栏关闭后仍可聚焦，且位于 `aria-hidden` 容器内

- **位置**：`static/css/layout.css:1201-1217`；`static/js/main.js:247,266`
- **现象**：手机端抽屉关闭只做了 `translateX(-101%)`，22 个链接仍在 Tab 序；父级同时标记 `aria-hidden="true"`，键盘 / 读屏用户会进入隐藏菜单（axe `aria-hidden-focus`）。
- **修法**：关闭态加 `visibility: hidden`（过渡结束后生效）或对侧栏设 `inert`；`main.js` 切换时同步 `sidebar.inert = !open`。
- **成本**：S。

#### F4 · 上传 / 转写等长任务没有取消入口

- **位置**：`static/js/workspace.js:1517-1522`
- **现象**：大视频上传或 Whisper 转写只能切路由 / 刷新页面才能中断；与"本机工具"体验不符。
- **修法**：运行栏加「取消」按钮，调用 `ws.abort.abort()`（XHR），收尾复用现有 cleanup（abort / interval / `URL.revokeObjectURL` 已有统一清理点）；转写轮询同时停止。
- **成本**：S（前端）+ 0（后端无需改）。

#### F5 · 微标签颜色对比度不达 WCAG AA

- **位置**：`static/css/tokens.css:19`（`--ink-3: #8A9097`），用于 `components.css:809,924,2286` 等处 9–11.5px 微标签
- **数据**：对 `--surface #FCFCFA` ≈ **3.1:1**，对 `--bg #ECEDEE` ≈ 2.75:1，均低于 AA 小字要求 4.5:1。
- **修法**：`--ink-3` 加深到 ≈ `#6B7178`（对 surface ≈ 5.0:1），或把信息性微标签改用 `--ink-2`、`--ink-3` 仅保留装饰用途。
- **成本**：S（1 个令牌 + 检查使用点）。

---

## 6. P2 问题清单（按主题）

> 判定标准：P2 = 降级 / 边界 / 健壮性问题，不影响主流程但应排期。建议与 P1 同批处理"安全类 + 数据类"。

### 6.1 安全

| # | 问题 | 位置 | 修法 |
|---|---|---|---|
| S1 | Markdown / 文档 HTML 未消毒即 `innerHTML` 插入（同源可执行脚本，可调 `/api/reveal`、`/api/claude/chat`）；pandoc `--standalone` HTML 也以 `text/html` 同源 inline 提供 | `toolbox/blueprints/text_tools.py:410`、`static/js/workspace.js:1300`、`toolbox/blueprints/documents.py:99-100`、`toolbox/storage.py:169-178` | 前端用 `DOMParser` 白名单清洗（移除 `script/on*/javascript:`）；后端 markdown 输出消毒（`nh3`/`bleach` 或自写白名单）；pandoc 预览改 sandbox iframe |
| S2 | 无 Origin / CSRF 校验，任意网页可对 `127.0.0.1:5000` 发 `multipart/form-data` POST | `toolbox/blueprints/assistant.py:62`、`toolbox/blueprints/pages.py:135` | 校验 `Origin/Referer` 或要求自定义头（如 `X-Requested-With`），不在允许列表则 403 |
| S3 | Claude prompt 整段走 argv（Windows 命令行 32K 上限 → `WinError 206`）；CLI 非 0 退出仍返回 200 | `toolbox/blueprints/assistant.py:62-75`、`:84-87` | 改 `input=prompt` 走 stdin；限长（如 16KB）；非 0 退出映射 502/500 中文错误 |

### 6.2 数据与一致性

| # | 问题 | 位置 | 修法 |
|---|---|---|---|
| D1 | 子进程 / 写入失败后输出文件残留在 `output/<category>/` 且不进历史 | `toolbox/blueprints/convert.py:99-107`、`media.py:70-85`、`pdf.py:388-390` | `except` 分支 `storage.remove_quietly(out_path)` |
| D2 | Pillow 图片 / PDF reader 句柄在异常路径不关闭 | `toolbox/blueprints/images.py:120,173,231-233`、`pdf.py:42` | `with Image.open(...)` / `try-finally: reader.close()` |
| D3 | PDF 拆分 `mode=parts` 用 `int(float(...))` 静默截断（`"3.9"→3`、`"1e2"→100`），而 range 模式同输入报 400 | `toolbox/blueprints/pdf.py:226` | 改用 `helpers.parse_int`，非法输入统一 400 |
| D4 | 缺少 ffprobe 被误报为「文件损坏 400」 | `toolbox/blueprints/transcribe.py:84,133-141` | 先 `capabilities.require_engine("ffmpeg")` 返回 503 中文说明 |

### 6.3 性能与资源

| # | 问题 | 位置 | 修法 |
|---|---|---|---|
| P1 | 截帧无帧数 / 时长上限（2 小时视频可产出约 43 万张 JPEG，先写 `uploads/` 再打包） | `toolbox/blueprints/media.py:272-280` | 加 `-frames:v` 或 `-t` 上限；结合时长估算提示 |
| P2 | `/api/doc/formats` 每次请求起 2 个 pandoc 进程 | `toolbox/blueprints/documents.py:49-62` | 复用 capabilities 式 60s 缓存 |

### 6.4 前端功能与状态

| # | 问题 | 位置 | 修法 |
|---|---|---|---|
| U1 | 畸形 hash（如 `#/tool/%`）令 `decodeURIComponent` 抛 `URIError`，`renderRoute` 在 clear 前中断，页面停在上一个视图 | `static/js/main.js:172-182` | `try/catch` 归入 unknown 路由并 toast |
| U2 | 路由切换只关命令面板 / 移动侧栏，不关历史抽屉；浏览器前进/后退后抽屉压在新页面上 | `static/js/main.js:191-202` | `renderRoute` 内 `closeHistory()` |
| U3 | 历史只渲染 `slice(0, 30)`，又把这个截断数组写回缓存，导致清空确认条数与实际（≤100）不符 | `static/js/history.js:264,178,288` | 缓存完整列表、渲染时切片；确认文案用真实总数 |
| U4 | 已在目标工具页时点「再次使用 / 记录名」只设相同 hash，无 `hashchange`，抽屉关了但页面无反馈 | `static/js/history.js:148-159,193-198` | hash 相同时聚焦工作台并 toast |
| U5 | 清空历史用 `window.confirm` 原生阻塞对话框 | `static/js/history.js:287-296` | 改为抽屉内确认条（两段式按钮） |
| U6 | 三套滚动锁类（`no-scroll` / `is-locked` / `overlay-open`）重复且部分未使用 | `static/js/ui.js:670`、`static/css/tokens.css:180-182` | 保留一种，删除其余 |

### 6.5 可访问性与响应式

| # | 问题 | 位置 | 修法 |
|---|---|---|---|
| A1 | 主按钮 `--on-accent #FFF` on `#EF5B2B` ≈ 3.39:1，12–13px 文字不达 AA | `static/css/tokens.css:22-24` | 加深橙底或改深炭字（对比 ≥ 4.5:1） |
| A2 | 聊天输入框只有 placeholder，无可访问名 | `templates/index.html:142` | 补 `aria-label="向 AI 助手提问"` |
| A3 | `role="listbox"` 内混入分组标签、选项是 `button[role=option]` | `templates/index.html:158`、`static/js/palette.js:150-166` | 分组用 `role="group"` 移出 listbox，或改整体结构 |
| A4 | 请求返回时助手抽屉已关，仍 `els.input.focus()`，焦点被拉进 `aria-hidden` 层 | `static/js/assistant.js:155-160` | `finally` 中判断抽屉是否仍打开再聚焦 |
| A5 | `.icon-btn` 34×34，移动端触控目标 < 44px | `static/css/components.css:138-145` | `@media (max-width: 560px)` 放大到 44px |
| A6 | 抽屉 392/412px、命令面板 `52vh + 74vh + 12vh`，软键盘弹起后高度可能不足（待实测） | `static/css/layout.css:1074,1107`、`static/css/components.css:1902-1908` | 改用 `dvh` 并允许列表收缩 |

### 6.6 代码质量与文档漂移

- `ui.js:111-143` 有 10 个未被引用的 SVG 图标（command / external / cpu / play / arrow-up / arrow-down / chevron-down / text-extract / plus / clock）→ 删除。
- `registry.js:658,665` 的 `inputSpecLabel` / `sizeLimitLabel` 无引用，`workspace.js:156-163` 另写一套规格文案 → 合并，避免文案漂移。
- `registry.js` 每工具的 `result` 字段未被读取，`docs/TOOLS.md:8-23` 也未收录 → 删字段或补文档。
- `docs/DESIGN.md:368` 说 endpoint 可为 `"custom:transcribe"`，实际用 `endpoint` + `custom` 两个字段；`DESIGN.md:376` 的 `value` 写数字而 `TOOLS.md:26` 要求字符串 → 统一文档。
- `main.js:407-420` 的 `window.__toolbox` 在生产暴露内部 API → 仅 dev 注入；`main.js:361-367` 中 `if (hasOverlay()) return;` 之后的 `if (navHandle)` 是死分支 → 删除。

### 6.7 UX 机会（低成本）

1. **Ctrl/Cmd+Enter 提交**：字段不是 `<form>`，Enter 不触发运行（`workspace.js:185-199`）。
2. **参数记忆**：每次回到工具都重置为 registry 默认值（`workspace.js:1420-1428`）→ 每工具记 localStorage。
3. **结果留存**：切路由即清空结果（`workspace.js:1517-1531`）→ 保留最后结果卡或深链历史条目。
4. **批量入口**：目前仅 PDF 合并、图片转 PDF 支持多文件，其余单文件重复劳动。
5. **历史分页**：只显示 30 条、无"加载更多"。

---

## 7. 可维护性改进点

| # | 重复模式 | 位置 | 建议 |
|---|---|---|---|
| M1 | 五处「file_entry → meta → result_data → record_history → finally 清理」样板 | `convert.py:90-127`、`documents.py:93-129`、`images.py:118-149`、`media.py:65-101`、`pdf.py:373-416` | 抽取 `@file_tool` 装饰器，可省约 300 行 |
| M2 | 三个 `_probe_*` 只差名字与文案 | `capabilities.py:83-110` | 循环化 |
| M3 | ffprobe 封装重复：`subprocess_utils.py:71-89` 与 `:92-106`；`documents.py:30-46` 又复刻 capabilities 探测写法 | 同左 | 收敛到 `subprocess_utils` + capabilities |
| M4 | PDF writer 逐页拷贝三处近似 | `pdf.py:103-111`、`:256-262`、`:378-384` | 抽 `_copy_pages(writer, reader, pages)` |
| M5 | 文本转换 CS↔JSON 结构镜像；`helpers.py:84-92` 与 `:95-103` 近乎复制 | `text_tools.py:167-216` 与 `:222-283`、`helpers.py` | 合并公共骨架 |

> 可维护性改进不改变行为，建议并入第 1 轮（改 P1 时顺手做）或单列一轮，必须全量回归。

---

## 8. 产品缺口与能力路线

### 8.1 用户可感知的体验差距

- 处理完只能从结果卡手动下载 / 去文件夹找；**输出目录只增不减**（当前 503 个文件）。
- 多文件重复任务只能一个个做（除 2 个工具外）。
- 长任务（ffmpeg 转换、视频合成）**无进度、无取消**；转写有进度但也不能取消。
- 参数不记忆、切路由结果清空、历史只有 30 条。

### 8.2 候选能力（14 项）

| 优先级 | 能力 | 成本 | 复用点 / 说明 |
|---|---|---|---|
| ★★★ | **输出管理**（统计、删除、一键清理、孤儿文件） | M | 补齐 `GET /api/storage`、`DELETE /api/files/<category>/<name>`、`POST /api/storage/clean`；顺带解决历史死链 |
| ★★★ | **批量队列 v1** | M | 前端顺序队列复用现有端点；注意 500MB/req、600s 超时、Whisper 单例 409 |
| ★★★ | **ffmpeg 任务化 + 进度 + 取消** | M | 复用 `jobs.py` 模式与转写轮询；stderr 进度正则 |
| ★★☆ | **PDF 页面管理**（旋转 / 删页 / 重排 / 加密） | S | pypdf 已具备；复用 pdf-split 工作台 |
| ★★☆ | **视频剪辑 + 提取音轨** | S | 复用 `media.py` 的 ffmpeg 模板 |
| ★★☆ | **视频压缩 / 转码预设** | M | 参数校验 + 进度；与大文件 OOM 问题相关 |
| ★★☆ | **字幕格式互转**（srt / vtt / ass / txt） | S | 文本解析，无新依赖 |
| ★★☆ | **图片批量压缩 / 改尺寸** | S | Pillow 已有；与批量队列协同 |
| ★☆☆ | **哈希批量校验** | S | `text_tools` 已有单文件 |
| ★☆☆ | **转写结果编辑器**（改文本、合并段落再导出） | M | segments 已返回；`workspace.js:1217` 目前只读预览；**不做**波形编辑 |
| ★☆☆ | **a11y 加固** | S | 见 6.5 |
| ★☆☆ | **CI（GitHub Actions）** | M | 跑 `test_api.py` + `ui_check.py` + compileall |
| ★☆☆ | **便携分发** | L | 见 8.4 |
| — | **i18n** | L | 暂缓（中文用户为主，收益低） |

### 8.3 不建议做

背景音消除（依赖模型与算力）、Office→PDF（已有 Pandoc 文档转换覆盖大部分）、字幕翻译（需云服务）、实时录音转写（与"文件工具"定位冲突）。

### 8.4 分发注意（若将来做便携版）

- **不要 onefile 打包**：whisper + torch 体积 1–2GB，且 `config.py:9` 用 `__file__` 推导 `BASE_DIR` 在 frozen 下失效；Whisper 模型缓存固定在 `~/.cache/whisper`（`config.py:46`）。
- 推荐：Nuitka standalone（或便携 Python 目录）+ 数据目录改 `%LOCALAPPDATA%\Toolbox\` + `waitress` 生产服务器 + 单实例锁。

### 8.5 产品审计给出的三 Sprint 路线

| Sprint | 主题 | 内容 |
|---|---|---|
| S1 | **可批可停可清** | 输出管理、ffmpeg 任务化（进度/取消）、批量队列 v1、PDF 页面管理 |
| S2 | **新工具** | 视频压缩、视频剪辑 + 提取音轨、图片批量压缩、字幕格式互转 |
| S3 | **打磨** | 转写结果编辑器、便携分发、a11y / CI |

---

## 9. 推荐推进计划

### 路线 A（推荐）：止血 → 闭环 → 新工具

**第 1 轮 · 修复 P1 + 安全类 P2**（不新增工具）

- 后端：B1 OCR 超时、B2 探测锁、B3 加密 PDF、B4 任务回收、B5 大文件边界、B6 历史安全；S1 markdown XSS 后端侧、S2 Origin 校验、S3 Claude stdin / 限长 / 错误码；D1 半成品清理、D2 句柄、D3 split 截断、D4 ffprobe 503、P2 doc/formats 缓存。
- 前端：F1/F2 IME、F3 移动侧栏、F4 取消、F5 对比度；S1 前端消毒；U1/U2/U3/U4/U5 状态类；A2–A5 a11y；6.6 死代码清理。
- 预计改动 14–18 个文件、300–450 行；新增 API/UI 用例各 8–12 条。

**第 2 轮 · 使用闭环**

- 输出管理三端点 + 历史死链清理 + 首页/侧栏入口。
- ffmpeg 任务化：`POST /api/ffmpeg/...` 立即返回 `task_id`，轮询 `progress/stage`，支持取消（API.md 新增契约）。
- 批量队列 v1（前端顺序队列 + 失败项重试）。
- 参数记忆（localStorage）、切路由保留结果、Ctrl/Cmd+Enter、历史分页。

**第 3 轮 · 新工具**

- 视频压缩 → 视频剪辑 + 提取音轨 → PDF 页面管理 → 字幕格式互转 → 图片批量压缩。
- 每个工具：`registry.js` 注册 + 后端蓝图/路由 + `config.py` 白名单 + `docs/TOOLS.md` / `docs/API.md` 同步 + 夹具与用例。

### 备选路线

| 路线 | 内容 | 适合场景 |
|---|---|---|
| B · 功能优先 | 直接做第 3 轮新工具，P1 下轮补 | 更想先看到新功能 |
| C · 只修 P1 快赢 | 1 轮修完 11 条 P1 + 回归后暂停 | 时间有限、只想先止血 |
| D · 只做产品 Sprint 1 | 输出管理 + 任务化 + 批量 + PDF 页面管理 | 优先日常使用闭环 |

---

## 10. 每轮验收标准与约束

**每轮结束必须全部通过：**

```powershell
py -m compileall -q toolbox app.py
py tests/test_api.py            # 自动 5099 起停；全 PASS，新增用例覆盖本轮改动
py tests/ui_check.py            # 67 条基线 + 新增；console error = 0
```

- 后端改动 ≥ 跑 `test_api.py`；前端 / CSS 改动 ≥ 跑 `ui_check.py`，并人工检查浅色 / 深色 / 移动端截图（`screenshots/qa/`）。
- 涉及契约 → 同步 `docs/API.md`、`docs/TOOLS.md`、`docs/DESIGN.md` 与 `tests/REPORT.md`。
- 新增工具 → `registry.js` 注册项 + `config.TOOL_NAMES` / `ENDPOINT_TOOLS` + 文本限制 + 文档 + 用例，缺一不可。
- **硬约束**：不引入新重依赖（whisper/torch 保持惰性加载）；不占用 5000 端口做测试（用 5099）；保持统一响应信封与中文错误文案；保持"缺失引擎只降级不崩溃"。

**风险提示**

- B2 并发锁与 B5 大文件改造涉及主流程，需先写回归再改。
- XSS 消毒可能改变 markdown/文档预览的视觉输出，需截图对比。
- 任务化改造 API 契约（转写已有先例可循），注意前端轮询与取消的竞态。

---

## 11. 待决策事项与恢复方式

**已暂停，等待选择方向：**

1. 路线 A（推荐）：止血 → 闭环 → 新工具（三轮）。
2. 路线 B：先加新功能。
3. 路线 C：只修 P1 快赢后暂停。
4. 路线 D：只做产品 Sprint 1。
5. 其他：用户指定具体修改点。

**恢复方式**：直接回复所选路线（如"按路线 A 开始"），我会建共享任务并开始第 1 轮；也可指定单个 P1 条目先修。

**当前状态**：本次仅产出本审计文档，未修改任何产品代码、未运行破坏性操作，git 工作区干净（HEAD `fef88c3`）。

---

## 12. 附录

### 12.1 复跑测试

```powershell
# 一次性夹具
py tests/make_fixtures.py

# 一键：夹具 → API → UI（自动在 5099 起停，不碰 5000）
powershell -NoProfile -ExecutionPolicy Bypass -File tests/run_all.ps1

# 分别跑（复用已启动服务）
py tests/test_api.py --base http://127.0.0.1:5099
py tests/ui_check.py --base http://127.0.0.1:5099

# 结果产物
tests/.artifacts/api-results.json
tests/.artifacts/ui-results.json
screenshots/qa/*.png
```

### 12.2 审计基线

- commit `fef88c3`（`docs: add UI preview screenshots and final acceptance polish`）
- 行号基于该提交；后续改动后以代码为准。

### 12.3 待验证事项（审计未确证，不计入问题）

- `toolbox/blueprints/pages.py:140` 的 `["explorer", "/select,", path]` 拆成独立 argv 后是否真的在资源管理器中选中文件（需真机点验）。
- 多实例并发写历史时 `msvcrt.locking` 与 `os.replace` 的丢更新概率（未压测）。
- Whisper 首次下载失败 / 断网路径（本机已缓存模型，未覆盖）。
- 若换 Python < 3.12.4：`assistant.py:69` 把用户消息当参数传给 `claude.cmd` 会命中 BatBadBut（CVE-2024-24576）；当前 3.14.4 已含修复。
- 移动端命令面板在软键盘弹出后的真实可用高度（需真机实测）。
- `Ctrl+J` 是否被 Chrome/Edge Windows 占用为助手快捷键（未实测）。

### 12.4 口径说明

- **P0**：安全 / 数据丢失 / 崩溃级，必须立即修。
- **P1**：挂起 / 泄漏 / 违反契约 / 用户可感知缺陷。
- **P2**：降级 / 边界 / 健壮性问题，可排期。
- 行号格式 `文件:起始行` 或 `文件:起始行-结束行`，均指审计基线。
