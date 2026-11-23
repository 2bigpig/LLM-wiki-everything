# 视频读取与结构化结果

## 当前实现

本地与链接音视频统一使用音轨：FFprobe检查本地媒体，受控yt-dlp优先下载音频，FFmpeg解码、Silero VAD分段、SenseVoice INT8 CPU转写，保留段级时间范围；不再对视频采样帧做正文OCR。图片与DOCX嵌图仍走PaddleOCR，视频封面抽帧独立保留。

网页和社媒按内容组成分路，作者配文、音轨、图文图片分别保存状态；需要登录时连接已授权的现有Edge。只有标题、封面或无语音时不生成视频总结。实际平台可用性仍需逐条验收，不能从封面成功推定转写成功。完整流程与重试见 [统一内容读取](CONTENT_PROCESSING.md)。

## 主流视频理解方式

原生视频接口接收视频文件或受支持的视频地址，由厂商处理视频采样和编码；部分模型同时处理音轨，不能据“支持视频”推定所有模型都具备音频理解。另一种常用实现是按时间或场景抽取关键帧、附时间戳，交给视觉语言模型，再与 ASR/字幕融合。长视频一般按片段处理后综合，避免上下文、传输和费用超限。

对本项目，后续可沿用 ASR 提供语音证据，增设有界关键帧的多模态理解分支，输出带时间范围与证据来源的事件，再交给现有分析、关联和 Wiki。OCR 可作为字幕、PPT、界面文字的辅助，不能替代视觉理解。多模态分支尚未实现，本轮不下载新的视觉模型。

参考：[Gemini 官方视频理解](https://ai.google.dev/gemini-api/docs/video-understanding)、[Qwen3-VL 官方仓库](https://github.com/QwenLM/Qwen3-VL)及其视频理解示例。

## 结构化 JSON 到哪里

所有读取来源统一为 `Source` 证据片段，包含 `text`、`method`、`locator`、来源 ID；定位可包含页码、bbox、视频起止时间等。不同输入可能失败或仅部分可读，此时保存状态与原因，不虚构正文。

LLM 各阶段均有 Pydantic 结构定义：

- `AnalysisDraft`：`kind`、`summary`、`topics`、`topic_evidence`、`points`、`observations`。
- `RelationsDraft`：`relations`，每项包含关联对象、类型、解释、两侧来源 ID 与逐字引文。
- `WikiDrafts`：`pages` 和 `reason`，页面内按 `sections` 保存标题、内容、来源 ID。
- `InsightDraft`：`explanation` 和 `evidence`。

厂商支持的 JSON/结构化输出能力由协议适配器启用，返回后统一经过 Pydantic 校验；来源 ID、逐字引文及版本有效性还要通过业务校验。合法 JSON 不代表内容必然真实。字段校验或引用校验失败会阻止结果保存并保留已发生用量。

`GET /api/records/{id}` 将原始输入、来源状态、文字片段、分析、关联、Wiki 入口等组合成 JSON 响应。数据库按业务表及 JSON 字段持久化；不会自动为每条收藏另写一个汇总 `.json` 文件。Wiki 章节中的正文仍然是文本，展示或导出时可以是 Markdown。
