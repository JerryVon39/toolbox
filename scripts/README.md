# scripts/ — 构建与工具脚本

仅开发/发布机器需要；最终用户直接用安装包或便携版即可（见 `docs/DISTRIBUTION.md`）。

| 脚本 | 用途 | 前置 |
| --- | --- | --- |
| `build-release.ps1` | 一键构建：先规范化脚本编码，再依次构建便携版与安装包 | Python 3.10+、网络（首次） |
| `build-portable.ps1` | 构建 Windows 便携版，内置 Python 和引擎，编译桌面入口，运行冒烟测试并压缩 | Python 3.10+、网络（首次） |
| `build-desktop.ps1` | 由便携版构建脚本调用，编译 `Toolbox.exe` 并复制 WebView2 SDK 和 Microsoft 安装引导程序 | Windows .NET Framework、网络（首次） |
| `build-installer.ps1` | 用 Inno Setup 把便携版目录编译成 `Toolbox-Setup-<版本>-x64.exe` | 先构建便携版；Inno Setup 6 |
| `install-inno.ps1` | 用户级静默安装 Inno Setup 6（无需管理员） | 网络 |
| `normalize-encodings.ps1` | 统一脚本编码：`.ps1/.iss` → UTF-8 BOM，`.bat/.cmd` → UTF-8 无 BOM，换行统一 CRLF | 无 |
| `verify_release.py` | 只读核对完整候选包、附件摘要、ZIP、暂存目录及源码 | Python 标准库 |
| `build_space.py` | 按磁盘合并空间预算，只读盘点 dist | Python 标准库 |
| `qwen_assets.py` | 独立试验权重的安装预览、续传、离线导入、校验与移除 | 项目开发环境及专用数据目录 |
| `qwen_trial.py` | 离线文本试验，支持按语音停顿切块、单独对齐诊断及[显式导出 SRT](../docs/QWEN_SUBTITLES.md) | [独立 Python 3.12 环境、权重和测试方法](../docs/ASR_TRIAL_270.md#独立环境与权重管理) |
| `make_icon.py` | 生成 `Toolbox.ico`（Pillow，仪器台风格橙底图标） | Pillow |

## 典型流程

```powershell
# 一次性：安装编译器
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/install-inno.ps1

# 构建 + 打包（推荐用一键脚本，会自动先修编码）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-release.ps1

# 也可以分开跑（跑之前先执行 normalize-encodings.ps1）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/normalize-encodings.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-portable.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-installer.ps1
```

产物在 `dist/`（已 gitignore）：

- `dist/Toolbox-Portable-<版本>-x64/` — 便携目录，可直接双击 `Toolbox.exe` 验证
- `dist/Toolbox-<版本>-portable-x64.zip` — 便携压缩包（`-SkipZip` 时无）
- `dist/Toolbox-Setup-<版本>-x64.exe` — 安装包
- `dist/build-report.json` — 版本、体积、引擎与冒烟结果

## 注意

- 脚本用 **Windows PowerShell 5.1 语法**编写（兼容 PS 5.1 与 7+）；编码规则：`.ps1/.iss` 必须 **UTF-8 with BOM**（否则 5.1 解析中文会出错），`.bat/.cmd` 必须 **UTF-8 无 BOM**（cmd.exe 会把 BOM 当命令内容）。
- 部分编辑器/AI 工具保存文件时会**丢掉 BOM**：改过 `.ps1/.iss/.cmd/.bat` 后先跑 `scripts/normalize-encodings.ps1`（`build-release.ps1` 已自动执行），否则会看到 "Missing opening '(' / 意外的标记 }" 之类假解析错误。
- 本机没有的引擎不会被打包；`-SkipEngines` 可跳过引擎复制，缺失引擎只导致对应工具不可用。
- 语音识别默认不打包（体积大），`-IncludeWhisper` 可选；详细见 `docs/DISTRIBUTION.md`。
- 运行时下载缓存位于 `dist/.cache/`，重复构建不会重复下载；`-PythonRuntimeArchive` 可指定本地 tar.gz。OCR 语言包缓存于 `dist/.cache/tessdata/`，只下载缺失语言。
