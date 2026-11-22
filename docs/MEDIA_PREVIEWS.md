# 录入与媒体预览

侧栏或手机导航的“记录内容”位于“我的收藏”之前，直接地址为 `/capture`。文字、链接、截图和附件仍由同一表单提交。切换站内页面时草稿、附件和幂等键保留在内存；刷新、关闭页面或保存成功后清空，不写入浏览器持久化存储。保存中暂不能切换站内页面；保存响应丢失时，再次保存仍使用原幂等键。

收藏按原有时间顺序显示：桌面两列、手机单列。有成功封面时显示真实画面，文字与缺图内容保留标题和摘要。详情首先展示媒体，可切换图片、视频并使用原有证据片段定位时间；本地视频不自动播放，浏览器不支持编码时可打开或下载原件。平台只有字幕时显示本地封面和“打开原视频”，不加载平台 iframe。

## 生成与存储

- 保存时就建立独立预览待办，现有 Worker 按批派发，不等待正文、字幕或分析成功；旧资料按 `worker.dispatch_batch_size` 分批补齐。不调用 LLM，不受优惠时段限制，失败不影响原件、来源、分析与 Wiki。
- `record_previews` 为每个收藏版本保存状态和有序媒体元数据，关联输入来源及附件。主封面取第一个成功的候选，历史版本保留。
- 图片使用 Pillow 转为无 EXIF 的 JPEG。视频优先复用同附件的已有采样帧，否则 FFmpeg 抽取一帧。缩略图写入 `paths.data_dir/derived/previews/{记录ID}/v{版本}/`；原件不变，缩略图不是知识证据。
- YouTube / Bilibili 及现有支持短链接复用 yt-dlp 的 info 元数据，缺少时只取元数据，不为封面下载完整视频。公网封面经固定 IP、逐跳校验及限量下载，再验证位图与像素数量后转存本站。列表查询仅查数据库，不联网或抽帧。
- 抖音短链接与视频详情页会先安全解析，按视频 ID 关联现有资源；原始输入、每次收藏与历史引用保留。静态 HTML 提取 Open Graph、Twitter Card、JSON-LD；抖音还会读取匹配视频 ID 的页面 JSON 和播放器封面，不选头像或推荐列表图片。支持封面与原站入口不代表已读取或转写了抖音视频。
- 静态结果不足时，独立浏览器读取动态页面。正常内容页可生成标注为“网页快照”的图片；登录、验证码、错误页和抖音骨架屏不会冒充画面。所有浏览器 HTTP 请求仍通过固定公网 IP 的安全传输层，页面不能访问内网。封面获取失败时保留文字和具体原因。

`config.yaml` 的 `preview.thumbnail_width` 控制缩略图最长边（默认 640），`preview.jpeg_quality` 控制 JPEG 质量（默认 85）。图片像素限制复用 `processing.image_max_pixels`，封面下载上限复用 `web.web_max_bytes`，工具超时复用现有媒体、网页配置。修改后重启 API/Worker；已有缩略图不会自动批量重写，可按记录重新准备。

动态预览使用独立的 `preview.browser_enabled`、`browser_executable_path`、`browser_timeout_seconds`、`browser_concurrency`（默认一）。此开关与正文读取的 `web.browser_enabled` 分开。默认复用本机 Chrome/Edge，也可指定路径；没有本机浏览器时，准备脚本下载 Chromium。浏览器在 Worker 中短期启动，超时回收整棵进程树，不增加模型容器或常驻服务。

浏览器保留自身 HTTPS/TLS 与压缩传输，通过本次任务内部的随机回环出口连接已验证的公网 IP。该出口不改系统代理，不提供公开 API，并随任务结束关闭；`browser_max_transfer_bytes` 限制单连接总传输量，最终下载封面仍受网页字节和图片像素上限约束。重试改变图片内容后，缩略图 URL 会更新内容标识，浏览器不会继续复用旧图。

已有环境安装浏览器可选依赖及准备运行环境：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m pip install -c backend/constraints.txt -e './backend[dev,browser]'
.\.venv\Scripts\python.exe -m wiki_app.integrations.prepare_browser
```

## 接口与排错

- `GET /api/records`、`GET /api/records/{id}` 返回可空 `preview` 及 `preview_status`；详情另有 `previews`。`pending` 表示等待，`ready` 表示成功，`partial` 表示部分来源失败或本次失败后保留旧画面，`unavailable` 表示候选均无画面，`not_applicable` 表示纯文字等无需预览内容。逐来源返回展示类型、状态、错误类型及安全说明。
- `GET /api/records/{id}/previews/{version}/{input_id}` 只返回这个收藏版本已登记的本地 JPEG；不能指定任意路径或 URL。原件继续使用 `/api/files/{attachment_id}`，支持 Range 播放。
- `POST /api/records/{id}/previews/retry` 将当前非归档版本重新放入待办；原件与引用不变。
- 旧版本误报为空 `ready` 的链接记录通过内部生成修订号分批补齐一次；失败不会不断自动重试。再次重试期间保留已成功画面，不重新提交收藏或调用 LLM。

缺少预览表时，运行 `powershell -ExecutionPolicy Bypass -File .\scripts\prepare-model-settings.ps1` 后重启后端。开发期准备入口只幂等补齐当前结构，不新增逐版迁移。已有数据和模型卷保留。

封面未显示时先检查 Worker、`data/logs/worker.log`、FFmpeg 与原件路径。日志用 `record_id`、`input_id` 和错误类型定位失败；平台限制、网络错误、图片格式不支持、文件缺失都允许回退文字显示。需要重试时可使用详情按钮或上述接口。封面仅用于展示，不代表系统理解了画面内容。

如果提示 `fake_ip`，域名可能被 Clash/Mihomo 解析到 `198.18.0.0/15`。在本机持久化覆写中为抓取页面及必要 CDN 添加 Fake-IP 排除，确认解析为真实公网地址后重试；不要删除公网校验或放行 Fake-IP 网段。个人代理配置、订阅、密钥及备份不进入 Git。应用不代管代理规则，也不会自动修改全局网络设置。

2026-11-22 本机验收使用已有的两条抖音收藏，取得匹配视频 ID 的真实平台封面，完成列表、详情、刷新、新 API 进程重读及本站图片读取验证。普通公开网页快照也已实测。样本通过不代表所有抖音链接均可访问；删除、权限和站点限制仍会明确失败。封面成功也不表示原文、字幕或视频转写已经成功。
