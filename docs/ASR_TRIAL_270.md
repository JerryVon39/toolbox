# 2.7.0 语音复测与 2.8.0 引擎选型

2026-12-20 · Windows x64 · [逐条数值](../tests/asr-270.csv) · [前期评估](QWEN3_ASR_EVALUATION.md)

**[新版字幕时间轴已通过专项验收](QWEN_SUBTITLES.md)。** Qwen3-ASR 0.6B 继续作为独立试验，默认输出纯文本，带对齐权重时可显式导出 SRT，暂不随 Core 发行。 本次小样中，吴语、粤语和自然混语的识别错误明显减少。代价是长录音耗时增加，模型下载和运行时也会占用更多空间。以下保留最初的模型原始时间诊断，与新版约束解码结果分开记录。

## CPU 对照

每种配置运行两轮。数值为两轮总编辑错误数除以总参考单位数，百分比越低越好。普通话、粤语和吴语按字，英语按词，混语按汉字和英文词。插入过多时错误率可超过 100%。同一批录音重复两次不增加独立样本数量。

| 语料 | 样本数 | Whisper base | faster-whisper base | Qwen 0.6B |
| --- | ---: | ---: | ---: | ---: |
| 普通话 | 12 | 19.13% | 16.81% | 5.22% |
| 粤语 | 12 | 26.12% | 23.88% | 4.23% |
| 英语 | 6 | 10.57% | 8.94% | 4.07% |
| 吴语 | 12 | 108.70% | 91.70% | 33.20% |
| 自然中英混语 | 12 | 48.67% | 40.96% | 24.47% |
| 拼接换语 | 4 | 51.81% | 51.30% | 43.52% |
| 普通话叠加噪声 | 3 | 46.30% | 44.44% | 24.69% |
| 普通话振幅降至 1/32 | 3 | 19.75% | 16.05% | 14.81% |
| 254 秒拼接普通话 | 1 | 23.77% | 20.87% | 9.28% |

254 秒样本的两轮平均推理耗时依次为 22.45、17.32 和 126.96 秒。进程峰值工作集取各自全部短样本与拼接评测中的最大值，约为 870、668、4,410 MiB。噪声为固定随机种子 92、标准差 0.008 的高斯噪声。数字静音、纯噪声和 220/277/330 Hz 合成和弦各 6 秒，两轮三个引擎均无可计分字词。全零直接跳过推理。合成和弦不能代表真实背景音乐。

**真实器乐和重叠发言补测。** 使用 [librosa 的 Vibe Ace 示例](https://librosa.org/doc/latest/recordings.html)前 10 秒，只输入器乐时，原版和加速版每轮都输出 5 个可计分的字符，Qwen 两轮都为 0。该项没有参考正文，不能用百分比。将器乐以 0.12 倍振幅混入前三条普通话，三者字错率分别为 16.05%、16.05%、14.81%。另在前三条普通话进度 75% 处叠加对应英语，两路振幅各乘 0.65，混合错误率分别为 58.50%、55.10%、46.94%。合成重叠的参考顺序固定为先中文后英语，未评价说话人分离。未据单次器乐片段启用自动过滤。

**补测 turbo。** 同一 CPU 取各组前 3 条，直接对照相同子集上的 Qwen。样本较少，单个短语足以影响排序。

| 子集 | Whisper turbo | Qwen 0.6B |
| --- | ---: | ---: |
| 普通话 | 2.47% | 14.81% |
| 粤语 | 4.81% | 4.81% |
| 英语 | 8.22% | 5.48% |
| 自然中英混语 | 34.09% | 29.55% |
| 拼接换语 | 53.06% | 46.94% |
| 吴语 | 95.83% | 13.89% |

## 分段和上下文

| 数据 | 整段 | 按停顿 | 按停顿并传入上段末尾 50 字符 |
| --- | ---: | ---: | ---: |
| 原版 base · 拼接 | 51.81% | 34.20% | 41.97% |
| 加速 base · 拼接 | 51.30% | 32.64% | 32.64% |
| Qwen · 拼接 | 43.52% | 32.64% | 32.64% |
| 原版 base · 自然混语 | 48.67% | 43.09% | 48.94% |
| 加速 base · 自然混语 | 40.96% | 40.96% | 40.96% |
| Qwen · 自然混语 | 24.47% | 24.47% | 24.47% |

上表分段使用 [2.7.0 的能量阈值与停顿选择](../toolbox/speech_segments.py)。另以 Silero VAD 做对照，选取至少 350 毫秒的停顿中点，距上一切点及音频终点均至少 1.5 秒，保留全部采样。每段自动选择语言，传入上一段末尾最多 50 个字符。这项短句试验在所有合格停顿处切分，和下文长会议只在接近时长上限时切分的策略不同。

| 语音活动检测与上下文，两轮合计 | Whisper base | 加速 base | Qwen 0.6B |
| --- | ---: | ---: | ---: |
| 拼接换语，每轮 193 个参考单位 | 20.73% | 17.62% | 9.33% |
| 自然混语，每轮 188 个参考单位 | 46.81% | 40.96% | 24.47% |

4 条拼接样本每轮产生 14 个切点，三个引擎均有改善。12 条自然混语每轮均未产生切点，实际没有传入上下文。原版在自然组的两轮编辑次数分别为 82 与 94，不能把与整段识别的差异归功于分段。加速版普通话锁定中文与自动语言的编辑数均为 116。暂不调整默认识别方式。

## 真实会议与时间轴

使用 [AMI ES2004c](https://groups.inf.ed.ac.uk/ami/download/) 四人英语会议的[耳麦混音](https://huggingface.co/datasets/diarizers-community/ami)及 1.6.2 人工标注。全长 2,334.37 秒，手动英语，按停顿识别。使用与本地候选包相同的应用代码，通过隔离测试客户端提交。加速后端使用独立 3.12 运行环境，模拟回退时屏蔽设备。峰值为每 0.4 秒采样的进程树工作集之和，可能重复计算共享内存。

| 引擎 | 推理及处理 | 采样峰值 | 字幕数 | 词错率 | 对齐覆盖 | 起点绝对偏移中位数 / P90 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 原版 CPU | 306.2 秒 | 960 MiB | 537 | 26.23% | 348/537 | 0.35 / 1.14 秒 |
| 加速 CPU | 147.5 秒 | 582 MiB | 461 | 25.61% | 302/461 | 0.345 / 1.05 秒 |
| 加速 CUDA FP16 | 66.3 秒 | 972 MiB | 482 | 25.54% | 306/482 | 0.365 / 1.05 秒 |
| GPU 不可用后回退 CPU | 202.6 秒 | 583 MiB | 460 | 25.55% | 303/460 | 0.35 / 1.06 秒 |

按人工起点合并各讲话人的 7,084 个参考词。只对起点及其后一个词在完整词序列中连续匹配的字幕计算偏移。各轮均无重叠、非正时长或越界，完整正文与分段文字一致。其他计算负载随时间变化，不能把两轮 CPU 的耗时差全部归因于回退。加速 GPU 和屏蔽设备后的回退分别计分。

**显存采样。** RTX 5060 Laptop，驱动 621.14，CUDA 12.8 运行库，CTranslate2 4.8.1。使用 `nvidia-smi` 每半秒采样一次，覆盖导入和转写，共 149 个点。开始可用 6,462 MiB，期间出现其他 GPU 负载，整卡用量峰值 7,257 MiB，最低可用 643 MiB，57 次读数低于 1 GiB。该总量不能作为 Toolbox 自身占用。返回结果确认 CUDA FP16 和未回退，编辑次数为 1,809。此轮覆盖运行中显存紧张。另用有上限的内存池验证模型加载阶段分配失败后的恢复，其他型号 GPU 仍待实测。

**第二批候选包的首句耗时。** 在 Core 的 Python 3.12 下导入配套加速运行库与模型，使用 13.12 秒英语 WAV、手动英语、整段模式。对实际 fast_worker 的 WhisperModel 构造与分段迭代计时。每次新建进程，从测试脚本执行起计入加载依赖的时间，未计创建进程和导入安装包。首句指迭代器首次返回非空片段的时间，完整响应仍等到全部片段生成。共四次，每次均返回 4 段。

| 顺序 | 设备与精度 | 模型构造秒数 | 首句秒数 | 总秒数 |
| --- | --- | ---: | ---: | ---: |
| 1 | CUDA FP16 | 0.649 | 3.201 | 3.214 |
| 2 | CPU INT8 | 0.546 | 1.779 | 1.798 |
| 3 | CUDA FP16 | 0.560 | 2.072 | 2.086 |
| 4 | CPU INT8 | 0.517 | 1.744 | 1.765 |

### 加速版 Whisper 的 CUDA 分配失败

[专项脚本](../tests/cuda_pool_check.py)使用第二批 Core 的 Python 3.12、正式加速运行库、两个配套 wheel 和 base 模型。仅在首个 CUDA 子进程内选择 CTranslate2 的 [cuda_malloc_async 分配器](https://opennmt.net/CTranslate2/environment_variables.html)，通过 CUDA 12.8 的 [内存池上限](https://docs.nvidia.com/cuda/archive/12.8.1/cuda-runtime-api/structcudaMemPoolProps.html) 把测试池限制在 8 MiB。脚本不修改驱动设置，不申请整卡剩余显存。下面的 CUDA 目录应是含 `cudart64_12.dll` 的单个绝对路径。两个 wheel 来自同批次组件清单，录音使用有英语人声的 WAV。

```powershell
$root = Resolve-Path dist/release-2.7.0-r2
$core = Join-Path $root 'Core/Toolbox-Portable-2.7.0-x64'
$env:TOOLBOX_CUDA_DIR = (Resolve-Path 'CUDA运行库目录').Path
& "$core/runtime/python.exe" -I -B tests/cuda_pool_check.py $core "$root/assets" '配套wheel目录' '英语样本.wav'
& "$core/runtime/python.exe" -I -B tests/cuda_pool_check.py $core "$root/assets" '配套wheel目录' '英语样本.wav' --during-inference --retry-gpu
```

2026-12-20，RTX 5060 Laptop。13.12 秒人声分别在模型构造前和模型加载成功后切换到限额池。第一次在模型构造时，第二次在音频编码时，CTranslate2 均报告 CUDA 内存不足。两次都只回退一次，CPU INT8 各输出 4 条字幕。去掉测试限制后的下一次 GPU 任务也输出 4 条字幕。脚本检查实际异常来源、设备、执行顺序、回退次数和非空识别结果。只限制本次测试进程的 CUDA 异步分配池，未耗尽整张显卡。结果适用于所测的模型加载与音频编码阶段，其他 GPU 型号仍待验。

## 材料与复算

- 普通话、粤语、英语沿用 [FLEURS](https://huggingface.co/datasets/google/fleurs) 测试样本及之前的规范化方式。拼接换语使用前四条普通话和对应英语，中间与末尾各加 0.5 秒静音。长录音使用 12 条普通话循环两遍，每条后加 0.5 秒静音。
- 自然混语使用 [CAiRE ASCEND](https://huggingface.co/datasets/CAiRE/ASCEND) 测试集前 12 条至少 3 秒、同时含汉字和连续两个英文字母的样本。吴语使用 [ASLP-lab WenetSpeech-Wu-Bench](https://huggingface.co/datasets/ASLP-lab/WenetSpeech-Wu-Bench) 的 ASR 文件，按编号前缀 2192、2233、2240 分组，各取按编号排序后标注长度 12 至 28 的前四条。编号仅用于抽样，不作为说话人或方言标签。
- Windows CPU，5 个推理线程。加速版 INT8，原版 FP32，Qwen BF16。模型版本为 openai-whisper 20250625、faster-whisper 1.2.1、qwen-asr 0.0.6。音频转为 16 kHz 单声道，使用 OpenCC 繁转简及 NFKC，保留数字原貌。除 locked 行外使用自动语言。CSV 中 `repeat` 和 `k` 从 0 起，`g` 表示样本组，`mode` 表示整段、停顿、文本提示或语言锁定。按 engine、g、mode 汇总 `sum(err)/sum(units)`。first 是首个完整片段返回秒数，整段模式等于完整推理时间，不代表首个 token。sec 含文本规范化及计分。peak 为当时进程累计峰值 MiB。另有 `vad_context` 代表独立语音活动检测与文字上下文，耗时从选好切点后算起。评测总计 798 条，不含原始录音和识别正文。

## 离线纯文本试验

在与 Toolbox 隔离的 Python 环境中安装 qwen-asr、psutil、soundfile 和 scipy，分别准备本地 [ASR 权重](https://huggingface.co/Qwen/Qwen3-ASR-0.6B/tree/5eb144179a02acc5e5ba31e748d22b0cf3e303b0)和[可选对齐权重](https://huggingface.co/Qwen/Qwen3-ForcedAligner-0.6B/tree/c7cbfc2048c462b0d63a45797104fc9db3ad62b7)。下例中的目录按实际位置替换，输出目录必须尚未存在。

```powershell
python scripts/qwen_trial.py sample.wav ASR-0.6B .trial-data/results --language English --device cuda
python scripts/qwen_trial.py sample.wav ForcedAligner-0.6B .trial-data/diagnostics --reference .trial-data/results/transcript.json --language English
```

[试验脚本](../scripts/qwen_trial.py)在独立子进程中校验权重、禁用联网和遥测。默认超时 600 秒，指定 CUDA 但设备不可用或空闲显存不足 5 GiB 时选择 CPU。该阈值仅用于试验，不是最低硬件要求。运行库和两套权重由试验者分别管理，未写入正式组件目录。

实测 13.12 秒英语，CUDA 请求选择了 CPU，生成 TXT 和不带时间轴的 JSON。另行对齐的 31 个词中 2 个没有正时长，不能作为成品字幕。对齐只生成诊断统计。默认按 120 秒切块，`--chunk-seconds` 支持 1 到 300 秒，分块结果保留文本与语言，未生成字幕时间轴。对齐前核对输入 PCM 摘要，避免误用其他音频。另取上述 AMI 会议前 330 秒，按每段 110 秒做串行 CPU 转写与对齐。推理 83.27 秒，对齐 26.09 秒，未计模型加载。543 个词中有 43 个没有正时长，最长词跨度 24.88 秒。未发现跨片越界或相邻重叠。这个结果不满足自动字幕要求。后续仍需扩展音乐与重叠人声样本，测试低显存运行中失败恢复、不同 GPU 和公开分发条件。

### 独立环境与权重管理

用 Python 3.12.12 在空目录新建 CPU 环境。[依赖表](../scripts/requirements-qwen-trial.txt)固定 9 个直接依赖，未锁定传递依赖。实测共 99 个包，`uv pip check` 通过，环境文件共约 1.25 GiB。ASR 与对齐模型各含 8 个指定文件，分别为 1,880,560,703 和 1,840,013,484 字节。联网安装时另需临时下载空间。[识别模型卡](https://huggingface.co/Qwen/Qwen3-ASR-0.6B/blob/main/README.md)和[对齐模型卡](https://huggingface.co/Qwen/Qwen3-ForcedAligner-0.6B/blob/main/README.md)均标记 Apache-2.0。该标记不涵盖完整运行环境的再分发审查。

以下是互相独立的试验步骤。用已有项目开发环境运行权重管理脚本，单独用新环境运行推理。下面是一套从头运行的示例。请在仓库外保存录音及源权重，命令中的样例输入需替换成实际路径。仓库根目录下的 `.trial-data` 和 `.trial-env` 已加入忽略清单。试验输出目录不得与日常数据目录混用。

```powershell
uv venv --python 3.12 .trial-env
$trial = ".trial-env/Scripts/python.exe"
uv pip install --python $trial -r scripts/requirements-qwen-trial.txt
uv pip check --python $trial

python scripts/qwen_assets.py install asr --root .trial-data
python scripts/qwen_assets.py install asr --root .trial-data --source ASR-0.6B --confirm
python scripts/qwen_assets.py verify asr --root .trial-data
& $trial -I -B scripts/qwen_trial.py sample.wav .trial-data/components/qwen-asr-5eb144179a02 .trial-data/results --language English --vad --chunk-seconds 28 --timeout 3300

python scripts/qwen_assets.py install align --root .trial-data --source ForcedAligner-0.6B --confirm
& $trial -I -B scripts/qwen_trial.py sample.wav .trial-data/components/qwen-align-c7cbfc2048c4 .trial-data/diagnostics --reference .trial-data/results/transcript.json --diagnostic-words --timeout 3300
python scripts/qwen_assets.py remove align --root .trial-data
python scripts/qwen_assets.py remove asr --root .trial-data
```

安装与移除默认只预览。安装时省略 `--source` 且指定 `--confirm` 才从固定版本下载。两种权重各自完成了离线导入、逐文件校验和移除，原件保留。实测在识别权重剩余 2 MiB 时续传，服务器返回 206，后续三个文件返回 200，完整校验通过。移除须另加 `--confirm`，若有新增、替换或改动的文件则停止。环境由试验者单独管理。独立环境用 13.12 秒人声、10 秒分块复测，显存不足时选用 CPU，输出两块正文。另行对齐得到 31 词，仍有 2 个非正时长。模拟驱动异常和 CUDA 子进程失败时回退一次，超时和取消不重试。已在 PyTorch 单进程限额下实测分配失败恢复，详见下文。整卡显存耗尽未测。

### 按语音停顿切块与人工时间标注对照

`--vad` 使用本地 Silero VAD，以 350 毫秒为最短静音，在接近块上限时优先选择停顿中点，保留所有采样。JSON 的 `sample_edges` 只标记计算边界。诊断保留原始词时间需显式传入 `--diagnostic-words`。计分环境另装 RapidFuzz 4.0.1，使用 AMI 的人工标注压缩包执行下列命令。

```powershell
python tests/qwen_timing_check.py .trial-data/results/transcript.json .trial-data/diagnostics/alignment.json ami_public_manual_1.6.2.zip --meeting ES2004c
```

| 英语录音，28 秒块上限 | 前 330 秒 | 完整 2,334.368 秒 |
| --- | ---: | ---: |
| 分块 / 首块秒数 | 13 / 3.22 | 96 / 7.06 |
| 转写 / 对齐秒数，不含加载 | 58.99 / 18.73 | 632.81 / 163.05 |
| 转写 / 对齐峰值工作集 MiB | 2,509 / 2,388 | 3,166 / 2,818 |
| 非正时长 / 原始词数 | 45 / 545 | 404 / 6,156 |
| 编辑次数 / 人工参考词数 | 83 / 589 | 1,373 / 7,084 |
| 匹配起点数 / 诊断字幕数 | 61 / 79 | 589 / 805 |
| 匹配起点绝对偏差中位数 / P90 秒 | 0.048 / 0.418 | 0.034 / 0.266 |
| 不足 400 毫秒的字幕数 | 6 | 58 |

整场转写和对齐分别加载 10.81、8.49 秒。词错率 19.38%，仍需用更多会议复核。原始词时间没有重叠、越界或跨块，最长跨度 9.92 秒。分组时把非正时长、跨度超过 2.5 秒等不可靠的词附到相邻正文，共处理 406 个异常时间点。按停顿、标点、6 秒及 76 字符上限分句，没有整块丢失。匹配法只评价起始词和紧接的下一个词能连续对齐的起点，无法评价其余 216 条。

在隔离目录临时生成 SRT，805 条按原序回读并核对文字。FFmpeg 在每秒 2 帧的黑底上渲染 4,669 帧，其中 3,255 帧有可见字幕。该检查验证渲染链路，不能证明每句都可读。例如 52.32 到 52.48 秒容纳了 58 个字符。**旧版直接分组未通过。** 当前可通过 `--subtitles` 另行生成经校验的字幕。

### GPU 联合处理和显存分配失败复测

在独立 Python 3.12 环境中使用缓存的 PyTorch 2.11.0+cu128，保留 CPU 对照的模型、音频与 13 个分块边界。运行前核验两套模型的完整清单，禁用联网，联合试验使用 BF16 和 SDPA。CLI 的默认 CPU 环境与 Core 均未增加 CUDA 依赖。

| 同一 330 秒英语会议 | CPU 先转写后对齐 | GPU 联合转写与对齐 |
| --- | ---: | ---: |
| 加载时间 | 8.75 + 8.42 秒 | 12.98 秒 |
| 处理时间 | 58.99 + 18.73 秒 | 35.22 秒 |
| 非正时长 / 总词数 | 45 / 545 | 49 / 547 |
| 最长词跨度 | 9.92 秒 | 9.92 秒 |
| 编辑数 / 参考词数 | 83 / 589 | 81 / 589 |
| 匹配起点 / 诊断字幕 | 61 / 79 | 62 / 79 |
| 起点绝对偏差中位数 / P90 | 0.048 / 0.418 秒 | 0.048 / 0.440 秒 |
| 不足 400 毫秒 | 6 | 4 |

GPU 联合推理的 PyTorch 峰值分配为 3,475.5 MiB，进程峰值工作集为 2,831.8 MiB。两种设置都没有跨块或重叠。联合推理耗时更短，异常词时长仍然存在，保留作原始模型输出对照。

另用 `torch.cuda.set_per_process_memory_fraction` 将单个测试子进程的分配上限限制在 128 MiB。加载识别模型时实际申请 1.17 GiB，PyTorch 抛出 `OutOfMemoryError`。试验程序返回约定的退出码 35，上级进程仅重试一次。新 CPU 进程生成 185 个字符，推理用时 2.875 秒。下一次独立 CUDA 联合处理成功。此项只验证 Qwen 试验程序的分配失败与释放。CTranslate2 使用上文的独立内存池测试。

另在完整会议 CPU 对齐阶段设置 27 秒超时。完成 96 块中的前两块后，子进程被停止，未自动重试。已核对原转写 JSON 的 SHA-256 无变化，结果目录未发布，临时文件和对应工作进程没有残留。
