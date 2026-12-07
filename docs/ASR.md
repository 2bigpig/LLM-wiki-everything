# 本地语音转写

默认采用 sherpa-onnx 2.0.3 + SenseVoiceSmall INT8 + Silero VAD + FFmpeg，CPU推理，不安装PyTorch/CUDA。OCR与BGE保持原技术栈；页面只允许用户配置LLM。

## 读取链路与定位

上传音视频或受支持平台的媒体地址 → 下载到本地 → FFmpeg解码16kHz单声道 → Silero VAD → SenseVoice → 现有分析、关联、Wiki。标题、封面和辅助字幕不冒充音轨转写，不理解视频画面。

默认ASR 4线程、VAD 1线程，语言自动识别、ITN开启。VAD阈值0.5，最短语音0.25秒、静音间隔0.5秒，最长语音段30秒，前后余量0.15/0.35秒。实测Silero可能返回超长连续语音，所以适配器再次执行30秒硬拆；相邻余量按间隙中点分界，避免重复读取。

接口保持 `segments[{text,start,end,speaker}]`、`language`、`model`；新增 `timestamp_kind=padded_vad_segment` 明确是段级范围，不是字级对齐，也不区分说话人。静音正常返回空段，损坏、无音轨、超限返回读取失败。现有来源、引用、收藏与历史转写不自动重写。

连续讲话在硬分段附近仍可能断词。正式处理重要资料时应结合原音频核对；需要精确字幕时另行评估对齐工具，不把段级定位当作逐字时间。

## 准备与启动

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\prepare-models.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\start-services.ps1 up --no-deps --force-recreate asr
```

只重建ASR可执行 `start-services.ps1 build asr`，再通过统一配置入口预下载并加载：

```powershell
.\.venv\Scripts\python.exe -m wiki_app.configuration compose run --rm --no-deps asr python -m wiki_app.model_cache asr
```

模型URL、固定修订与SHA-256、线程、语言和VAD参数在根目录 `config.yaml` 的 `models`；缓存位置由 `paths.asr_cache_dir` 控制，默认 `/models/sensevoice`，使用原 `llm-wiki_asr-models` 卷。准备命令支持续传并校验完整SHA，按内容哈希保存不同修订；正式推理只读本地权重，不联网下载。更换权重后先运行准备命令；修改参数后重新创建ASR容器。

ASR服务使用单个串行CPU槽位，避免长音频并发放大内存；不等待OCR的GPU锁、不依赖数据库。任务结束后模型子进程退出；容器内超时清理整个任务进程组，包括FFmpeg。健康检查只表示服务就绪，需实际转写检查权重和音频格式。

## 本机对照与排错

Ryzen 5 5600 / RTX4060 8GB，Docker实际4vCPU/7.76GiB内存：A方案对15.5/29.6分钟音轨分别28.98/53.65秒；GPU FP32 FunASR对照为18.93/35.29秒。A进程RSS采样峰值约702MiB，初始化约2.12秒。短样本热态3次取中位数，长样本各一次，不含下载/构建/初始化。数据仅针对这两套完整配置，长音频没有人工参考稿，不作为准确率排名。

最终对照报告、完整转写、时间戳和采样在被忽略的 `data/asr-benchmark/results/`，不进入Git；试验模型、临时音频和中间结果可清理，报告核听入口复用保留的业务原件。当前ASR只使用 `/models/sensevoice`；旧Whisper/HF缓存和日期回退镜像不是运行依赖。回退需要恢复匹配代码和配置、重新构建并准备旧权重，单独更换镜像不够；不要删除当前模型卷。

- 缺少权重或哈希失败：重新执行准备命令，已有完整缓存保留。
- 无有效语音：查看原媒体是否有可听见的语言；配乐、静音不能据此总结视频。
- 转写失败：按请求ID查看ASR日志，检查音轨格式、缓存与CPU内存；无需排查显卡。
- 修改参数：重新创建ASR容器；界面/业务代码更新后重启本地API/Worker。

运行库与模型分别遵循各自许可证：参见 [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx)、[SenseVoice](https://github.com/FunAudioLLM/SenseVoice)、[Silero VAD](https://github.com/snakers4/silero-vad)。
