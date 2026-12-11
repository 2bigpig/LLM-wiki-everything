# everything

个人知识库：React 19 + TypeScript + Bencho、FastAPI、PostgreSQL + pgvector、LangGraph、Procrastinate。产品范围见 [PRODUCT_REQUIREMENTS.md](PRODUCT_REQUIREMENTS.md)。 界面视觉与可访问性约定见 [UI 设计说明](docs/UI_DESIGN.md)。

## 启动：业务后端本地运行

FastAPI 和 Worker 是两个 Windows 本地 Python 进程，前端使用本地 Vite。Docker 只运行 PostgreSQL + pgvector、OCR、ASR、BGE-M3。

第一次在项目根目录准备环境和基础服务：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\setup-local.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\start-services.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\start-backend.ps1 -Service migrate
powershell -ExecutionPolicy Bypass -File .\scripts\prepare-model-settings.ps1
```

准备脚本只在缺少 `.env` 时复制 `.env.example`，依赖安装到 `.venv`，便携 FFmpeg 解压到 `data/tools/ffmpeg`，只加入启动进程的 PATH。仅处理文字时可用 `-SkipFFmpeg` 跳过下载。

使用一条命令启动本地 API 和 Worker：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\start-backend.ps1
```

默认不启用热重载。需要时添加 `-Reload`，仅重载 API；修改 Worker 代码后统一停止并重新启动。

启动器检查配置的 API 端口（默认 8000）、数据库连接及必要表，API 健康检查通过后启动 Worker。控制台日志标注 `[API]`、`[Worker]`，按 Ctrl+C 统一停止，最多等待 25 秒后回收本次进程树。任一进程意外退出都会停止整组并报错，不自动重启，也不影响其他终端启动的服务。Docker 和前端不会随之停止。

排错时仍可在不同终端单独启动：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\start-backend.ps1 -Service api -Reload
powershell -ExecutionPolicy Bypass -File .\scripts\start-backend.ps1 -Service worker
```

另开终端启动前端：

```powershell
npm --prefix frontend ci
npm --prefix frontend run dev
```

默认访问 **http://127.0.0.1:18173**，API 文档为 **http://127.0.0.1:8000/docs**。API 热重载只监视 `backend/src`；Worker 修改代码后需手动重启。启动脚本固定工作目录，避免 `.env`、资料目录和迁移路径随终端位置改变。

部署参数统一修改根目录 `config.yaml`。LLM 连接、模型、密钥及阶段选择在**设置页**管理，运行配置存 PostgreSQL；模型密钥经 Fernet 加密，主密钥留在 `.env`。

首次准备后直接打开“设置与用量”，选择厂商、填写厂商 API Key 和模型 ID，点击“测试并启用”。所有整理阶段统一使用默认模型，多连接和模型参数在“高级设置”中。Embedding 固定使用 BGE-M3，OCR 固定使用 PaddleOCR，用户无需更换或配置。开发阶段取消临时访问口令，用户登录与 RBAC 下一步统一实现。页面修改对新任务生效，无需重启；已有任务按修订恢复。未配置 LLM 仍可保存和读取资料，配置后可继续处理。

“LLM 执行时间”可按每日优惠时段统一安排分析、关联、Wiki 和深层回顾。支持跨午夜与时区，结束时默认完成本批，也可选择等待下次时段；默认不开启调度。保存与本地模型处理照常进行，手动测试即时执行，具体折扣以厂商规则为准。

支持 OpenAI、Claude、Gemini、DeepSeek 专用适配、Azure，以及 GLM 等国内厂商兼容连接。模型列表可读取或手动填写。测试可能产生费用；默认每日一亿 Tokens，支持日周月年累计、超额站内警报和当天追加审批，未知用量保守预留。Embedding 固定使用项目内置 BGE-M3（1024 维），页面和接口不提供模型替换。详细升级与排错见 [模型管理](docs/MODEL_MANAGEMENT.md)。

已有旧 `.env` 时，环境准备脚本会先校验并迁移普通参数，保留 `.env.backup.*` 备份；也可单独运行：

```powershell
.\.venv\Scripts\python.exe -m wiki_app.configuration migrate-env
.\.venv\Scripts\python.exe -m wiki_app.configuration check
```

`.env` 接受 `POSTGRES_PASSWORD`、`MODEL_CREDENTIAL_KEY`，以及仅供旧配置导入的 `LLM_API_KEY`；旧 `API_TOKEN` 仅为兼容保留，不参与鉴权。旧普通环境变量不再覆盖 YAML，检测到后会提示迁移。配置说明与重启规则见 [docs/CONFIGURATION.md](docs/CONFIGURATION.md)。

## 数据库与模型服务

Windows GPU 容器使用已告知的 Docker Desktop WSL2 后端，无需在 Ubuntu 中另装 Python 或模型。

- PostgreSQL + pgvector：`127.0.0.1:55432`。当前复用本机已有的 PostgreSQL 16.14 镜像。
- OCR：`http://127.0.0.1:8101`，PaddleOCR 3.7.0 / PaddleX 3.7.2 / Paddle GPU 3.2.2，配套使用 `PP-OCRv6_small_det` 与 `PP-OCRv6_small_rec`。这是基础文字识别，不包含双栏阅读顺序恢复；单独升级与回退见 [配置说明](docs/CONFIGURATION.md#ocr-单服务升级与回退)。
- ASR：`http://127.0.0.1:8102`，sherpa-onnx 2.0.3 / SenseVoiceSmall INT8 / Silero VAD / FFmpeg，CPU 4线程。
- BGE-M3：`http://127.0.0.1:8103`，独立 CPU 容器，生成 1024 维向量。本地后端不需要安装 Torch 或 sentence-transformers。
- OCR 通过 PostgreSQL 会话锁使用单卡；ASR 在独立 CPU 槽位串行运行，不等待 GPU。每次任务完成后模型子进程退出并释放资源。

公共 YAML 已配置本地服务端口，地址由统一加载器派生：

```yaml
services:
  ocr_port: 8101
  asr_port: 8102
  embedding_port: 8103
paths:
  data_dir: data
models:
  embeddings_enabled: true
  embedding_model: BAAI/bge-m3
```

以上是字段位置示例，请修改现有 YAML 中的对应分组，不要用片段覆盖完整配置。本地后端把资料写入 `paths.data_dir`，OCR/ASR 通过只读 bind mount 访问同一目录。两边只传相对 `storage_key`，避免 Windows/Linux 绝对路径差异。相对路径以配置文件目录为准；改变目录后重新运行服务脚本更新容器挂载，并重启后端。

BGE 第一次编码时加载模型，`/healthz` 的 `model_loaded=false` 仅表示尚未加载。停用语义检索可设置 `models.embeddings_enabled: false`，关键词检索仍可使用。新处理资料会建立向量，旧记录可重新分析补齐；内置向量模型由项目维护，不提供用户替换入口。

模型缓存保存在命名卷 `llm-wiki_ocr-models`、`llm-wiki_asr-models`、`llm-wiki_embeddings`。单独预下载/检查模型：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\prepare-models.ps1 -SkipBuild -IncludeEmbeddings
```

没有镜像时去掉 `-SkipBuild`。SenseVoice 与 Silero VAD 由同一准备入口下载、校验 SHA-256 并加载，固定修订和解码参数在 `config.yaml`。运行中的转写不联网下载。原 medium 缓存继续保留在 ASR 卷中，详见[ASR说明](docs/ASR.md)。

2026-11-19 的 RTX 4060 8GB 样本验证：OCR 正确识别两行中英文并返回位置框；Whisper medium 中文转写及时间戳通过；BGE-M3 离线 CPU 生成 1024 维向量通过。基础样本不代表个人长视频、复杂文档的质量和性能已全面验收。

2026-11-23 升级 PP-OCRv6 small：原 OCR 模型卷下载并加载检测/识别权重，确认 `gpu:0`；通过正式推理接口正确识别中英文两行，返回位置框、置信度和 v6 模型标识，单张样本端到端约 5.2 秒（含子进程及模型加载）。推理结束后显存回到任务前水平。此结果仅验证基础样本，不代表复杂双栏质量或持续吞吐横评。

## 已实现的使用流程

1. 侧栏“记录内容”进入独立 `/capture` 页面，同一个输入框提交文字、多个链接、截图及附件；标题、备注和用途折叠选填。站内切页保留内存草稿，刷新后不保留。默认每次最多 10 个自动读取链接、10 个附件，支持取消个别链接读取。
2. 保存原件与持久化待办，后台自动读取和分段分析。
3. 依据候选旧资料判断具体联系，保存两侧逐字证据；无充分依据时允许没有联系。
4. 自动创建或更新带引用的 Wiki，展示更新历史。
5. 编辑个人 Wiki 笔记、查看历史、恢复版本、导出 Markdown。
6. 再次主动收藏保留独立时间和备注，通过内容资源连接时间线；失败来源可单独重试。
7. 在“知识图谱”探索收藏、资源、主题与 Wiki；选择节点查看媒体封面及收藏时间线，选择连线核对关联依据。操作与排错见[图谱说明](docs/GRAPH_EXPLORER.md)。在“发现与回顾”查看每日最多三条有依据的旧资料。
8. 收藏以媒体卡片展示，详情首先预览图片或视频。封面由 Worker 独立异步生成，抖音和普通网页也可提取封面；正常内容页可用标注为“网页快照”的截图兜底。旧资料分批补齐，失败显示原因并支持重试。平台显示本站图片和原站入口，本地视频支持播放与引用时间定位。使用与排错见 [录入与媒体预览](docs/MEDIA_PREVIEWS.md)。

统一输入、图谱、回顾的使用、升级、API 与排错见 [docs/CAPTURE_DISCOVERY.md](docs/CAPTURE_DISCOVERY.md)。已有安装需要停止原 API/Worker、备份后执行 `start-backend.ps1 -Service migrate`，再重启；更新源码不会自动升级运行中的旧进程或数据库。

支持的本地素材扩展名：TXT、Markdown、PDF、DOCX、PNG、JPEG、WebP、MP3、WAV、M4A、FLAC、OGG、MP4、WebM、MKV、MOV。浏览器能否直接播放取决于原文件编码；原件始终可获取。

读取范围会明确显示：

- 网页与社媒：发现主内容中的正文/作者配文、音视频及图片，分别读取；不采集评论、推荐或递归外链。
- 图片：OCR 文字与位置框；不宣称理解了非文字画面。
- PDF：文字提取，扫描页回退 OCR；首版单次最多 200 页。
- DOCX：段落、表格与嵌入图片OCR；重复嵌图只识别一次并保留各位置，不分析公式和批注。
- 音频：语音转写与原始时间位置；首版不自动确认说话人身份。
- 视频：统一音轨转写，保留原媒体时间戳；暂不分析视频画面。封面抽帧仍独立保留。
- 平台视频/音频链接：yt-dlp优先获取音频，不能独立获取时下载必要媒体，再由SenseVoice转写。明确提供的字幕作为独立辅助来源。部分读取失败可单独重试，失败时可上传本地素材。

“重新分析”复用已读取的证据；“重新读取原件”创建新的来源版本。旧引用保留并标记是否过期。归档属于可恢复操作，不执行永久删除。

OCR 识别图片与文档中的文字；视频本轮仅转写声音，未接入多模态画面理解。各 LLM 阶段输出经校验的结构化 JSON，详情接口组合返回，Wiki 正文仍为文本。现状及后续可选方案见 [视频读取与结构化结果](docs/VIDEO_UNDERSTANDING.md)。

在收藏详情或图谱中可编辑原文。标题和私人备注的修改直接保存。正文、参与读取的链接、整理说明或用途变化后，点击「更新知识」，Worker 会复用未变来源，整理新增或修改的证据并修订受影响的 Wiki。

## 动态网页与登录态

打开 Ego Lite，完成首次设置并登录需要读取的站点，再到“设置与用量 → 已登录网页读取”点击“检查 Ego Lite 连接”。验证码需手动处理，受影响部分可单独重试。公开静态网页和上传文件无需连接。

Ego Lite 保持运行时，后台复用该应用的登录态。封面与网页快照使用独立预览浏览器，缺少预览依赖时运行 `scripts/setup-local.ps1`。完整流程、JSON状态、限制与排错见 [统一内容读取](docs/CONTENT_PROCESSING.md)。

## 日志与排错

本地日志默认为 `data/logs/api.log` 和 `data/logs/worker.log`，每份最多约 5MB，保留三份历史。在 YAML 的 `paths.log_dir`、`logging` 分组修改目录、级别和轮转参数。

```powershell
Get-Content data/logs/worker.log -Encoding UTF8 -Tail 80 -Wait
powershell -ExecutionPolicy Bypass -File .\scripts\start-services.ps1 logs --follow ocr asr bge
```

- 响应头 `X-Request-ID` 对应 API 日志的 `request_id`，不记录鉴权头、查询参数或用户正文。
- 页面任务 ID 对应 Worker 的 `run_id`；`stage` 指明 extract/analyze/relate/wiki，方便定位最后执行阶段。
- OCR/ASR客户端与容器使用相同 `request_id`，记录文件键、等待推理槽位、耗时和子进程退出信息；ASR日志另含解码/VAD时间。
- “共享文件不存在”：核对 YAML 的 `paths.data_dir` 和容器挂载，不能传 Windows 绝对路径作为 `storage_key`。
- 连接失败：先运行 `powershell -ExecutionPolicy Bypass -File .\scripts\start-services.ps1 ps`，再检查对应服务的 `/healthz`。
- 修改 YAML 后重启后端和前端；涉及模型参数时用 `start-services.ps1 up --force-recreate ocr asr bge` 重新创建模型容器。涉及端口、挂载时重新运行默认服务脚本。只修改推理源码时同样可使用 force-recreate。
- 数据库主版本不能直接切换后复用旧卷；`.env` 的 `POSTGRES_PASSWORD` 需与数据库初始化密码一致，修改文件不会自动修改库内密码。

## 可选 Neo4j 图谱

PostgreSQL 中的收藏、Wiki、关系和证据用于重建 Neo4j 投影。当前开发配置启用 `neo4j.enabled: true`、`projection_mode: active` 和 `read_mode: neo4j`。准备开发库结构后，在 `.env` 设置 `NEO4J_PASSWORD`，再启动容器并回填图谱。

```powershell
.\scripts\start-services.ps1 up neo4j
.\.venv\Scripts\python.exe -m wiki_app.neo4j_sync
```

重启 API 和 Worker 加载配置。Worker 启动时会核对投影，空图或旧格式会自动重建。收藏、关系、主题和 Wiki 变更会触发同步。连续失败的投影事件进入冷却，到期后自动重试。

- `read_mode: shadow` 返回 PostgreSQL 结果，同时在 API 日志记录 Neo4j 对照、耗时和回退原因。
- `read_mode: neo4j` 用 Neo4j 展开默认概览和收藏聚焦的一跳邻居，响应头 `X-Graph-Backend` 显示实际来源。`/api/graph` 的文本、日期及归档筛选、多跳、其他类型聚焦和节点详情走 PostgreSQL。
- 正式搜索 `GET /api/search?q=...` 保留混合检索的首个命中，再沿引用该片段的收藏关联查找其他资料中的当前证据。一跳只找到一份外部资料、且返回上限至少为 3 时，再查二跳。零份时没有可延伸的路径，两份及以上时停止。每份关联资料优先显示一条证据，最多提升四份资料；其余位置保持混合检索顺序。
- 可选参数 `graph_max_hops=0/1/2` 分别用于原搜索、最多一跳及按需二跳，默认值为 2。`limit` 受配置的 API 上限约束。`search_graph.hops` 表示执行的最深查询，结果项的 `graph_hops` 表示该证据的来源跳数。投影过期、查询超出预算或 Neo4j 断连时，接口返回原搜索顺序和提示。编号精确查询沿用原匹配规则。
- 投影出现缺边或属性格式错误时，API 会回退并记录原因。可用 `neo4j_sync` 从 PostgreSQL 强制重建。
- 要切回 PostgreSQL，将 `read_mode` 改为 `postgres` 并重启 API。
- 用独立测试实例的 `TEST_NEO4J_URI`、`TEST_NEO4J_PASSWORD` 和 `TEST_DATABASE_URL` 运行 `backend/tests/test_graph_neo4j_live.py`。该测试会重建测试实例的 Wiki 投影。

## 本地验证

验证命令：

```powershell
.\.venv\Scripts\python.exe -m pytest backend/tests -q
.\.venv\Scripts\python.exe -m ruff check backend
cd frontend
npm run build
npm run test:config
npm run test:e2e
```

业务测试默认使用独立 SQLite 内存库，并注入离线模型替身。可选 PostgreSQL 集成测试使用 `TEST_DATABASE_URL`，创建随机测试 schema，并只清理该 schema；目标数据库需要 pgvector 和建表权限。

浏览器测试会启动独立测试 API、自动处理线程与 Vite，测试模型只存在于 `backend/tests/serve_app.py`。测试数据写入 `data/browser-tests/`；测试拒绝复用已占用端口，默认需要 8000/18173 空闲，也可通过独立临时 YAML 调整。Windows 启动器验收另外使用独立临时端口和数据库。Windows 自动使用 Program Files 下的 Chrome，其他环境可先运行 `npx playwright install chromium`；也可设置 `PLAYWRIGHT_EXECUTABLE_PATH`。

测试关注：重复提交、断点恢复、无密钥保存、预算预留、无效引用拒绝、关联纠正保留、Wiki 人工编辑保护、版本冲突、历史恢复、旧引用追溯、文件清理和公网访问边界。离线模型测试不代表真实模型的整理质量已通过验收。

方案 C 验收：101 项后端、8 项桌面/手机浏览器通过，构建与静态检查通过。覆盖旧数据迁移、跨年与幂等收藏、部分失败和来源重试、证据去重、图谱容量、时区/冷却/暂停、原生 PostgreSQL 并发及 Windows 启停。详情见 [功能与验收说明](docs/CAPTURE_DISCOVERY.md)。离线模型通过不等同于真实云模型质量验收。

## 数据与目录

普通参数集中到 YAML；方案 C 增加 `capture`、`graph`、`review` 配置与 0002 数据库迁移。原 PostgreSQL 和模型缓存卷继续复用，密钥仅留在 `.env`。

项目采用模块化单体后端：API 和 Worker 共享业务模块与数据库，以两个进程承担交互和后台任务。模型在独立容器中运行，通过 HTTP 调用。

```text
llm_wiki_everything/
├─ backend/                         # Python 后端
│  ├─ src/wiki_app/
│  │  ├─ modules/
│  │  │  ├─ capture/                # 统一识别、资源、逐来源读取与主题证据
│  │  │  ├─ graph/                  # 有界图谱与时间线查询
│  │  │  ├─ review/                 # 每日回顾、用户偏好与可选解释
│  │  │  ├─ library/                # 原始记录、附件、归档和重新处理
│  │  │  ├─ knowledge/              # Wiki、版本、引用和内容联系
│  │  │  ├─ processing/             # LangGraph 自动整理流程
│  │  │  └─ search/                 # 关键词、向量检索及结果融合
│  │  ├─ integrations/              # 网页、媒体、LLM、文件存储和资源锁
│  │  ├─ main.py                    # HTTP API 入口
│  │  ├─ worker.py                  # 持久化任务消费者
│  │  ├─ launcher.py                # API/Worker 统一启动与停止
│  │  ├─ windows_job.py             # Windows 子进程树清理
│  │  ├─ models.py                  # 数据库表结构定义，不存放实际数据
│  │  ├─ schemas.py                 # API 输入和模型输出校验
│  │  ├─ config.py、db.py            # 环境配置、数据库连接和事务
│  │  └─ migrate.py                 # 业务表、队列及检查点初始化
│  ├─ migrations/                   # Alembic 迁移和 SQL，属于源码
│  ├─ tests/                        # 后端、数据库、队列和启动器测试
│  ├─ pyproject.toml                # Python 依赖和工具配置
│  └─ constraints.txt               # 已验证的依赖版本约束
├─ frontend/
│  ├─ src/features/                 # 收藏、图谱、回顾、Wiki、搜索、任务和设置页面
│  ├─ src/components/               # 共享界面组件
│  ├─ src/api.ts                    # API 类型与请求封装
│  ├─ tests/                        # 桌面和移动端浏览器测试
│  └─ package-lock.json             # 前端依赖锁文件，需要提交
├─ deploy/                          # 模型服务、Dockerfile 与下载脚本
├─ scripts/                         # 本地环境、后端启动和模型准备脚本
├─ docs/                            # 公共架构文档
├─ .github/                         # GitHub Actions CI
├─ data/                            # 本机资料、日志、工具和测试产物，不提交
├─ .venv/                           # 本地 Python 环境，不提交
├─ .env                             # 本机密钥，不提交
├─ .env.example                     # 可公开的配置模板
├─ config.yaml                      # 公共参数唯一入口，不含密钥
├─ compose.yaml、compose.gpu.yaml    # 数据库和模型服务编排
└─ README.md、LICENSE               # 项目说明和 MIT 许可证
```

实际业务记录、向量、任务队列和检查点保存在 Docker 卷 `llm-wiki_postgres`；模型权重分别保存在 `llm-wiki_ocr-models`、`llm-wiki_asr-models`、`llm-wiki_embeddings`，不进入 Git。`models.py` 和迁移 SQL 定义数据库结构，需要随源码提交。

`data/` 会保存上传原件、衍生文件、日志、便携工具及测试截图。前后端工作目录下产生的运行数据也会被忽略；源码中的 `src/data` 不会因为目录名而被排除。个人代理配置和协作过程记录留在本机。

前端使用本地 Vite；`deploy/` 维护当前 OCR、ASR 与 BGE 模型服务。模型下载与加载验证统一使用 `scripts/prepare-models.ps1`。

Docker 的 PostgreSQL 卷保存业务数据与执行状态，本地 `paths.data_dir` 保存原件和衍生文件。备份时两者需要一起保存；模型缓存可重新下载。日常停止用 `start-services.ps1 stop`，保留数据卷。不要使用带 `-v` 的 Compose down 命令。

## 开源许可

本项目代码采用 [MIT License](LICENSE)，版权署名为 2026 2bigpig。第三方依赖、FFmpeg 和各模型权重遵循各自的许可证；本仓库提供接入与下载配置，不包含这些模型权重或便携工具二进制文件。

## 首版边界

尚未实现聊天问答、说话人分离、视觉模型画面理解、浏览器扩展、手机分享入口、收藏批量导入和多用户。AI 正文通过来源与版本核对，人工补充在独立“个人笔记”中编辑；首版不提供任意改写 AI 正文后的自动合并。

这版提供可运行的核心流程与推理接入代码。平台读取成功率、真实转写与 OCR 效果、模型引用质量和 4060 性能，需要用个人真实素材进一步验收。

## 回收站与 Wiki 复核

把收藏移入回收站后，相关引用立即退出图谱。Wiki 当前正文保留仍有完整来源的章节。其他章节可在版本历史中查看。普通删除可在 Wiki 手动复核剩余来源。确认来源有误时，勾选「来源内容有误」会安排后台复核。

恢复收藏时，如果原引用全部重新有效且该页仍处于撤下状态，系统会恢复生成正文，保留当前个人笔记。需要永久删除时，在「内容 → 回收站」单独确认。永久删除会清理这次收藏的原件、转写、向量和专属附件。Wiki 历史版本及个人笔记仍可查阅。

## 模型能力与恢复

在「设置与用量」的模型配置里可以查看输入、输出和上下文窗口。已知型号使用厂商信息或附带的 Models.dev 目录，自定义部署可手动填写实际限制。

整理时每个模型请求都会校验结构和证据。已确认的格式错误最多自动纠正一次。截断时，分析会拆小分组，Wiki 会尝试精简稿。回执未知时，先核对厂商用量，再决定是否重新分析。待处理请求继续遵守 LLM 时段和每日额度。

升级已有开发库后，可通过启动脚本的 `-Service migrate` 补齐所需结构。
