# Toolbox 2.5.1 更新前审查

2026-12-20 · Windows x64 · `codex/toolbox-2.5.1` · 基线 `c4fbdda`（合并 2.5.0）

**复核结果**　七项审查问题均已处理，详见 [2.5.1 候选包验收](../tests/REPORT.md#17-toolbox-251-候选包验收)。下文保留修复前的触发条件与原始数据。当前候选包已完成本地验收，尚未对外发布。

初次审查包含 19 个已修改文件和当时未跟踪的 `toolbox/speech_segments.py`。复核时该模块已纳入 Git 索引，测试使用包含所有本地修复的临时索引检出目录。未创建提交。

## 发布前处理

### 1. 确保两种语音引擎都能导入分段模块

[原版 Whisper](../toolbox/whisper_service.py#L257) 和 [加速工作进程](../toolbox/fast_worker.py#L39) 都需要 [speech_segments.py](../toolbox/speech_segments.py)。本机便携目录包含该文件，但审查时 Git 未跟踪它。若仅提交已跟踪文件的改动，新检出环境的语音测试会在导入时失败，整段转写也会受影响。

- [x] 将新模块与调用方一起纳入版本控制。在干净检出目录运行单元测试，并在便携包中检查该文件及两个引擎的实际转写。单独的运行库探测在导入分段模块前就会返回。

### 2. 修正 Windows PowerShell 5.1 的构建误报

[build-release.ps1 第 32 行](../scripts/build-release.ps1#L32) 显式调用 Windows PowerShell。[便携构建第 512 行](../scripts/build-portable.ps1#L512) 等待后读取退出码。本机 5.1.26100.10248 中，后端按时结束并返回 `ok=true`，但进程对象的 `ExitCode` 为空，构建随即报错。PowerShell 7.7 直接调用便携构建通过。

- [x] 在 `Start-Process -PassThru` 后、等待前读取并保留进程句柄。隔离副本增加 `$null = $process.Handle` 后得到退出码 0，5.1 下重新构建、后端冒烟和源码一致性检查全部通过。保留超时和非零退出码判断，补测失败分支。

### 3. 避免分段识别导出的 TXT 和 SRT 静默漏词

[分段合并](../toolbox/speech_segments.py#L94) 先收集每段正文，再裁剪时间并丢弃非正时长的字幕。[导出函数](../toolbox/blueprints/transcribe.py#L304) 只要有任意有效字幕，就完全从这些字幕生成 TXT 和 SRT。

复现使用 4 秒有声、1 秒全零、4 秒有声的模拟输入，实际切点为 4.80 秒。模拟引擎输出首段正文 `first tail`，其中 `tail` 的时间为 4.80 至 5.10 秒，第二段为 `next`。JSON 正文保留全部三个词，TXT 和 SRT 只剩 `first` 与 `next`。该用例证明了边界处理缺口，未测量真实录音中的发生频率。

- [x] 保留被裁掉的非空文本，优先合并到同段相邻字幕。无法可靠定位时保留完整正文并明确提示时间轴不完整。覆盖整段无时间戳、部分越界、完全重叠和跨语言换段，检查内容、单调性和时长边界。

### 4. HTML 清洗读写失败时停止发布

[文档转换](../toolbox/blueprints/documents.py#L111) 在读取和回写 HTML 时吞掉 `OSError`，[后续发布](../toolbox/blueprints/documents.py#L245) 只检查文件存在且非空。用普通 Markdown 经 Pandoc 转 HTML，分别模拟读取失败和回写失败，两次接口均返回 HTTP 200 并发布 4,138 字节的原文件。[应用内文件响应](../toolbox/storage.py#L330) 仍设置了 CSP，但下载到本地的文件不会携带响应头。

- [x] 清洗失败应返回明确错误，清理暂存文件，避免发布结果或写入成功历史。对正常 HTML、资源内嵌、读取失败与写入失败各加一条回归。

### 5. 分段下载探测失败时保护原有传输

[范围探测](../toolbox/model_manager.py#L275) 对 400 和 416 返回单连接，403 则进入[不可重试错误分支](../toolbox/model_manager.py#L255)。在模拟服务器允许普通下载、拒绝额外范围请求的情况下，原连接尚可读取，但下载中断。缩小阈值后，同一个 18 字节样本在探测返回 400 或 416 时完整下载并通过校验，403 时只保留 2 字节，返回 `download_failed`。

- [x] 明确区分原始请求失败和可选的分段探测失败。对仅拒绝额外范围请求的情况验证既有响应的处理，保留原始请求的授权错误、限流等待、取消和最终校验。分别测试首次探测和并发阶段的拒绝。

## 修复前的回归结果与维护项

| 检查 | 本轮结果 |
| --- | --- |
| Python 编译、Git 空白检查 | 通过 |
| JS 语法 | 16 个模块以 UTF-8 传入 Node 均通过。原版 5.1 一键脚本退出码为 1，原因见下文 |
| 单元测试 | 生成夹具后发现 165 项，164 通过，1 项因 Windows 符号链接权限跳过 |
| API | 96 通过，1 跳过。纯音调没有语音字幕，跳过对应烧录 |
| 浏览器 | Playwright 125 通过，0 跳过 |
| 补充语音 | 原版 Whisper base CPU，15.48 秒合成英语，按停顿识别出两段，生成的 SRT 经 API 交接烧录成功 |
| Windows 桌面 | 复用本机 2.5.0 Core 的 Python 3.12 运行时构建 2.5.1 测试目录。正常启动无 TCP 监听，8 MiB 无调试端口上传、32 MiB 上传校验、偏好与历史保留、PDF 缩略图和下载、ASS 交接烧录、视频定位和后台转码通过 |

**测试入口有两处差异。** [一键脚本](../tests/run_all.ps1#L58) 通过管道向 Node 发送脚本，Windows PowerShell 5.1 默认编码把 [palette.js](../static/js/palette.js#L184) 中的中文替换为问号，使正则解析失败。在脚本作用域设置 `$OutputEncoding = [System.Text.UTF8Encoding]::new($false)` 后 16 项通过。另一个问题是[本地脚本](../tests/run_all.ps1#L68) 和 [README](../README.md#L138) 只选取 146 项单元测试，遗漏 9 项组件测试和 10 项加速语音及分段测试。[CI](../.github/workflows/regression.yml#L48) 已使用完整发现命令。

- [x] 对齐本地和 CI，先生成夹具，再运行 `py -m unittest discover -s tests -p "test_*.py"`。保留独立服务与临时数据目录。同步更新[验收报告顶部索引](../tests/REPORT.md#L3)。
- [x] [JSON 数值解析](../toolbox/blueprints/text_tools.py#L250) 保留解析器验证的小数原文。原样本 `1234567890.123456789012345678` 在普通和 JSON 两种模式导出时保持精度，嵌套对象和指数形式已验证往返。

## 后续更新的改动范围

| 工作 | 主要入口 | 验收重点 |
| --- | --- | --- |
| 工具和界面 | [注册表](../static/js/registry.js)、[工作台](../static/js/workspace.js)、[蓝图](../toolbox/blueprints/) | 24 项工具，8 个业务蓝图，61 条以 `/api/` 开头的路由规则。同步表单字段、错误提示、结果预览和历史 |
| 后台任务与文件 | [任务表](../toolbox/jobs.py)、[媒体任务](../toolbox/media_tasks.py)、[存储](../toolbox/storage.py)、[归属记录](../toolbox/ownership.py) | 取消和发布的先后顺序、失败清理、历史与成品独立保留、旧缓存保护 |
| 桌面与分发 | [桌面入口](../desktop/Toolbox.cs)、[管道服务](../toolbox/desktop_server.py)、[公开包构建](../scripts/build_public.py)、[安装器](../installer/toolbox.iss) | 源码、便携目录、公开附件和安装升级分开验收。打包版本号与附件清单保持一致 |

**发布后检查**　核对 GitHub 上 v2.5.1 的 7 个文件和本地清单，验证公开下载、应用内安装与断点续传。详见[改进清单](IMPROVEMENT_CHECKLIST.md#L3)。
