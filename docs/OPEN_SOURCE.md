# GitHub 发布准备

Toolbox 是面向 Windows 的本地多媒体和文档工具箱。源码运行使用 Flask 与原生 JavaScript，桌面发行版使用 WebView2 窗口。

## 更新公开源码

1. Toolbox 原创源码和文档采用 [MIT 许可证](../LICENSE)，版权署名为 JerryVon39。
2. 以 GitHub 仓库的 `main` 分支为基线，对照[更新记录](../CHANGELOG.md)检查待发布的源码差异。输出、上传、模型、测试夹具、日志和构建目录已由 `.gitignore` 排除。提交前核对候选文件清单，并确认随附截图及提交邮箱可以公开。
3. 保留 [第三方说明](../THIRD_PARTY_NOTICES.md) 和随源码分发的翻译许可。用干净副本按 [README](../README.md) 生成夹具并运行测试，再核对提交作者和提交者信息。

## Windows 二进制发行

优先使用 [公开发行构建脚本](DISTRIBUTION.md#github-公开发行候选包) 生成 Core 和 Whisper 两个版本的附件。Windows 安装包和便携包单独准备，不随源码提交。核对实际打包的 FFmpeg、FFprobe、Pandoc、Tesseract、Python、Python 依赖和 WebView2 文件，收集对应的版本、来源、再分发许可和附带声明。

当前本机使用的 FFmpeg 是启用了 GPL 和 version3 的构建。公开发布带该构建的安装包或 ZIP 前，需要准备与实际二进制对应的源码、构建配置及许可说明。发布时记录每个产物的 SHA-256，并从干净环境重新验证。参见 [FFmpeg 许可与分发说明](https://ffmpeg.org/legal.html) 和 [Windows 构建说明](DISTRIBUTION.md)。

GitHub 关于仓库许可证和历史敏感项的官方说明见 [选择仓库许可证](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/licensing-a-repository) 与 [清理历史中的敏感数据](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/removing-sensitive-data-from-a-repository)。
