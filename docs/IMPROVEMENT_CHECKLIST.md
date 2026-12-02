# Toolbox 改进清单

审查基线为本地 2.2.2 源码，包含字幕烧录保留音轨和图片批处理。用临时数据目录、合成文件和独立浏览器会话核对关键行为。此前隔离回归的基线为单元测试 105 项通过、1 项跳过，API 88 项通过，界面 109 项通过。

## P1 · 已修复并验证

- [x] **修正 Windows 下 JSON 转 CSV 的多余空行**。直接写入 CSV 生成器的换行。用含中文、逗号、引号和字段内换行的样本验证行数和字段内容。 [导出实现](../toolbox/blueprints/text_tools.py#L255)
- [x] **保留手机照片的显示方向**。转换、缩放、图片转 PDF 和 OCR 共用 EXIF 方向处理。用竖拍 JPEG 样本核对了生成图片的尺寸、像素方向和 PDF 中的图像方向。 [图片处理](../toolbox/blueprints/images.py)
- [x] **保留 TIFF 全部页面**。多页 TIFF 的转换与缩放保留页序，图片合 PDF 和 OCR 逐页处理。选择单页输出格式时提示改用 TIFF 或图片转 PDF。已用不同尺寸、颜色和文字的两页扫描样本验证。 [图片处理](../toolbox/blueprints/images.py) · [OCR](../toolbox/blueprints/documents.py#L248)
- [x] **保留 PDF 合并和拆分结构**。已核对书签和页内链接指向的页码、表单字段值和同名附件。导出部分页面时，文档级附件通过结果提示引导从原 PDF 访问。 [PDF 合并](../toolbox/blueprints/pdf.py#L157) · [PDF 拆分](../toolbox/blueprints/pdf.py#L319)
- [x] **保留兼容的视频字幕轨**。用 FFprobe 核对 MKV、WebM、MP4 和 MOV 中双字幕轨的顺序、语言、默认轨，并逐轨验证字幕正文。AVI 和 WMV 省略字幕时显示结果提示。 [转码轨道选择](../toolbox/blueprints/convert.py#L57)
- [x] **隐藏已删除文件的下载入口**。单删和批量清理后同步更新工作台与历史，同时保留批次中尚在的文件。已验证切换工具后也不会重新显示失效链接。 [工作台结果](../static/js/workspace.js#L43) · [存储清理](../toolbox/storage.py#L939)

修复后的隔离回归通过 90 项 API 测试、111 项界面测试和 105 项单元测试，另有 1 项单元测试跳过。

## P2 · 改善日常工作流

- [x] **切换工具时保留图片队列**。同一标签页可恢复已选图片、顺序、失败原因和已完成结果。处理时离开会暂停后续提交。测试覆盖切换回来、单个失败项重试和主动重置。 [图片队列](../static/js/workspace.js)
- [x] **给图片批量结果添加 ZIP 下载和排序按钮**。ZIP 只包含当前成功项，按原文件名保存，同名自动编号。上移和下移按钮支持键盘和触屏，拖拽排序也可继续使用。测试覆盖同名文件、部分失败、键盘焦点和触屏点击。 [打包接口](../toolbox/blueprints/images.py#L407) · [队列排序](../static/js/workspace.js#L584)
- [x] **给音视频格式转换增加真实进度和后台取消**。后台上报实际处理进度，支持终止 FFmpeg 并清理半成品。进入保存阶段后会保留结果。回归覆盖加工中取消、保存阶段取消、同一工作台切换工具和刷新后恢复任务。 [工具说明](TOOLS.md#convert-格式转换) · [转换实现](../toolbox/blueprints/convert.py)
- [x] **增加 PDF 页面管理**。缩略图、重排、旋转和删页可在同一工作台操作，结果另存为新文件。回归覆盖输出页序、方向、有效书签、页内链接、附件和原文件。 [PDF 页面管理](TOOLS.md#pdf-pages-pdf-页面管理)
- [x] **提供明确的 CSV 导入和导出选项**。支持四种分隔符、UTF-8 BOM 和 JSON 单元格模式。回归覆盖中文、嵌套值、空值、空字符串和缺失字段往返。 [CSV 工具](TOOLS.md#csv-to-json-csv-转-json)
- [x] **让源码回归在 GitHub 和本地虚拟环境中直接运行**。修复 Windows 虚拟环境启动器和实际服务进程的 PID 差异，在全新源码副本和独立 Python 3.12 环境通过回归。Windows 工作流包含单元、API 和界面测试，覆盖图片批处理。 [工作流](../.github/workflows/regression.yml) · [GitHub Actions](https://github.com/JerryVon39/toolbox/actions)

## P3 · 后续专题

- [x] **完善首次启动和离线准备**。在未安装 WebView2 且没有网卡的 Windows 10 Enterprise LTSC 2021（19044）上，已验证安装版自动补装、便携版确认后补装。两者均从包内安装 WebView2 158.0.4370.45，打开独立工作台并离线生成二维码。语音识别显示模型缓存、空间和实际下载进度，断网代理下已用隔离缓存真实转写。 [安装与运行说明](DISTRIBUTION.md#14-离线电脑)
- [x] **扩展字幕编辑与烧录**。支持直接烧录 ASS/SSA、整体调整时间轴及 SRT 转带基础样式的 ASS。保留原文件名，结果可直接送往烧录，预览按需展开。已核对输出帧的时间和音轨。 [字幕工具](TOOLS.md#burn-subtitles-字幕烧录)
- [x] **无端口桌面模式**。桌面版通过 Windows 命名管道运行，正常启动已核对无 TCP 监听。实际 WebView2 已验证 128 MiB 文件的 SHA-256、旧数据读取、PDF 预览下载、视频定位及后台转码轮询。 [桌面窗口与本地通信](DISTRIBUTION.md#5-桌面窗口与本地通信)
