# 架构说明（乐橙视频分析 v1）

## 1. 总览

单进程 FastAPI 应用；HTTP 请求只做校验、短查询与任务提交，长任务进入线程池后台执行。

```text
Browser (no CDN, vanilla JS)
        │  HTTP JSON / multipart / /media
        ▼
FastAPI (app/main.py)
  ├─ 静态页面 /media 安全文件服务
  ├─ 视频导入 ── VideoImporter (app/videos.py)
  │                 ├─ 路径安全 resolve_import_path/resolve_media_path (app/security.py)
  │                 ├─ ffmpeg 探测/缩略图 (app/media.py)
  │                 └─ SQLite videos 表 (app/db.py)
  ├─ 分析/拉取任务 submit ── VideoPipeline (app/pipeline.py) ── TaskManager (app/tasks.py, ThreadPoolExecutor)
  │        │                                                     └─ SQLite tasks 表（进度/结果/错误）
  │        ├─ 抽帧：ffmpeg fps 滤镜 (app/media.py)
  │        ├─ 检测：YOLO11n ONNX + onnxruntime CPU (app/detector.py)
  │        ├─ 标注图：Pillow (app/detector.py)
  │        └─ 结果：SQLite analyses / frames / detections
  └─ 乐橙云 ── ImouClient (app/imou.py)
             ├─ 签名、Token 缓存/刷新、HTTPX
             └─ device.detail.page / queryCloudRecords / getCloudRecords /
                createDeviceFlvLive / createDeviceRecordHls
                     │
                     ▼
              ffmpeg 拉流 → MKV → 登记为 cloud_record 视频 → 进入同一分析流水线
```

- 运行时生成的数据都在 `data/`（SQLite + 视频/帧/标注/缩略图/导入目录），模型在 `.cache/models/`；两者均不提交 Git。
- 配置只从 `.env` 与进程环境变量读取（`app/config.py`），不存在硬编码凭据。
- 所有对外错误信息与任务错误经 `app/redact.py` 脱敏（URL、`At_` token、`appSecret`）。

## 2. 模块职责

| 模块 | 职责 |
| --- | --- |
| `app/config.py` | `Settings`：解析 `.env`/环境变量/overrides，路径归一化、范围校验、`imou_configured`/`missing_imou_env()` |
| `app/timeutil.py` | UTC 时间戳、云录像 naive 本地时间解析/格式化、时间范围校验、24h 分段 |
| `app/security.py` | 上传文件名净化、扩展名白名单、本地导入根目录约束、`/media` 路径解析与目录穿越/符号链接越界防护 |
| `app/db.py` | SQLite schema 与数据访问：视频、任务、分析、帧、检测、云录像缓存；WAL + 每操作独立连接；启动恢复中断任务 |
| `app/media.py` | 定位 ffmpeg（`FFMPEG_BINARY` > `imageio-ffmpeg` > PATH）；`ffmpeg -i` 探测时长/分辨率/旋转；缩略图；按 fps 抽帧；拉取回放流并封装 MKV；所有失败为可读中文错误 |
| `app/videos.py` | 上传/本地导入副本管理、托管文件登记、元数据与缩略图、失败清理 |
| `app/imou.py` | 标准签名、`ImouClient`（Token 缓存/刷新、设备分页、云录像正/倒序分页、FLV/HLS 回放地址与回退、错误码映射与脱敏） |
| `app/detector.py` | 模型状态/下载校验、letterbox 预处理、ONNX Runtime CPU 推理、person 解码/NMS、坐标反变换、绘制标注图、检测器缓存 |
| `app/pipeline.py` | 分析选项/云拉取参数归一化、`run_analysis`、`run_cloud_pull`、拆段与结果汇总 |
| `app/tasks.py` | 线程池提交、未捕获异常兜底写回任务失败、优雅关闭 |
| `app/main.py` | `create_app()` 工厂、lifespan 启动恢复、全部 API 路由、响应序列化、错误映射、媒体/静态文件 |
| `app/static/` | 中文单页界面（无外部 CDN），通过 `fetch` 调用本地 API |
| `scripts/download_model.py` | 独立下载/校验 YOLO11n ONNX 模型 |
| `tests/` | pytest：签名向量、Mock HTTP 云 API、路径安全、SQLite/导入、检测器后处理、流水线（假检测器/假云客户端）、接口测试 |

## 3. 数据表（SQLite `data/app.db`）

启用 `PRAGMA foreign_keys=ON`、WAL、30 秒 busy timeout；每个操作独立连接，适配后台线程并发读写。

| 表 | 关键字段 | 说明 |
| --- | --- | --- |
| `videos` | `id`, `original_name`, `stored_path`（相对 data）, `source`（`upload`/`local_path`/`cloud_record`）, `source_ref`（JSON）, `size_bytes`, `duration_sec`, `width`, `height`, `thumbnail_path`, `status`（`imported`/`analyzing`/`analyzed`/`failed`）, `imported_at` | 视频元数据与托管文件位置；`source_ref` 保存本地导入相对路径或云录像设备/通道/recordId/回放协议/时间段 |
| `tasks` | `id`（UUID hex）, `type`（`analysis`/`cloud_pull`）, `status`（`queued`/`running`/`succeeded`/`failed`）, `progress` 0–100, `message`, `video_id`, `params_json`, `result_json`, `error`, 时间戳 | 后台任务状态与参数/结果 |
| `analyses` | `id`, `video_id`, `task_id`, `status`, `frame_fps`, `confidence_threshold`, `iou_threshold`, `input_size`, `max_frames`, `model_name`, `frames_total`, `frames_with_person`, `total_detections`, `max_persons`, `first_seen_sec`, `last_seen_sec`, `max_persons_sec`, `avg_inference_ms`, `total_elapsed_ms`, `error`, 时间戳 | 每次分析的配置与摘要；一个视频可多次分析，最新者用于详情/结果页 |
| `frames` | `id`, `analysis_id`, `video_id`, `frame_index`, `timestamp_sec`, `image_path`, `annotated_path`, `width`, `height`, `person_count`, `inference_ms` | 抽帧记录、原帧/标注图相对路径；`frame_index` 从 0 开始，时间 = `frame_index / frame_fps` |
| `detections` | `id`, `frame_id`, `analysis_id`, `video_id`, `class_id`（恒 0）, `class_name`（`person`）, `confidence`, `x1`, `y1`, `x2`, `y2`, `timestamp_sec` | 检测框（原图像素坐标） |
| `cloud_records` | `device_id`, `channel_id`, `record_id`, `begin_time`, `end_time`, `size`, `thumb_url`, `encrypt_mode`, `record_region_id`, `type`, `raw_json`, `fetched_at`；唯一键 `(device_id, channel_id, record_id)` | 查询到的云录像片段缓存（重复查询 upsert） |

外键：`tasks.video_id → videos.id`（SET NULL）、`analyses/frames/detections → videos/analyses/frames`（CASCADE）。索引覆盖 `analyses(video_id,id)`、`frames(analysis_id,frame_index)`、`detections(analysis_id,frame_id)`、`cloud_records(device_id,channel_id,begin_time)`、`tasks(type,created_at)`。

每次分析成功后，在**单一事务**内写入全部 `frames`、`detections` 并把 `analyses` 更新为 `succeeded`；分析失败则清空该次帧目录、标记 `analyses.failed` 与 `videos.failed`，不保留半成品帧数据。

## 4. 文件与路径安全

- 上传：先校验/净化基础文件名与扩展名，流式写 `data/tmp/upload_*.part`（超过 `MAX_UPLOAD_MB` 立即中止 413），再移动/复制到 `data/videos/<uuid><ext>` 并探测元数据；失败时清理临时/目标文件与缩略图。
- 本地路径导入：`resolve_import_path(raw, IMPORT_ALLOWED_ROOTS)` 只返回已存在、扩展名合法、位于允许根目录内的文件；拒绝 `..`、绝对路径越界、目录、同前缀兄弟目录、以及解析后指向根目录外的符号链接。导入采用复制，不移动用户原文件。
- `/media/{rel_path}`：`resolve_media_path` 只允许 `videos/`、`frames/`、`annotated/`、`thumbnails/` 前缀；拒绝绝对路径、盘符、`:`（ADS）、空段、`.`/`..`、NUL、反斜杠归一化后的越界以及解析后跑出 `data/` 的符号链接。不存在/非法统一 404。
- 数据库只保存相对 `data/` 的路径；HTML 中所有动态内容由前端 `esc()` 转义。
- 网页无外部 CDN/字体/脚本，仅加载 `/static/*` 本地资源。

## 5. API 摘要

| 方法 | 路径 | 关键参数 / 说明 |
| --- | --- | --- |
| GET | `/` | 中文 Web 页面 |
| GET | `/api/health` | `status`（`ok`/`degraded`）、`database.ok`、`ffmpeg`、`model`（存在/大小/路径/URL/期望哈希）、`imou.configured/missing/message` |
| GET | `/api/config` | 默认分析参数、允许的模型输入尺寸、导入根目录（相对项目根显示）、模型/乐橙状态 |
| POST | `/api/videos/upload` | multipart `file`；表单可选 `auto_analyze`；返回 201 `{video, task}` |
| POST | `/api/videos/import-local` | JSON `{path, auto_analyze}`；返回 201 `{video, task}` |
| GET | `/api/videos` | `limit`(1–200，默认 50)、`offset`；返回列表（含 `latest_analysis` 摘要）与 `total` |
| GET | `/api/videos/{video_id}` | 视频详情、`latest_analysis`、`latest_task` |
| POST | `/api/videos/{video_id}/analyze` | JSON：`frame_fps` / `frame_interval_seconds`（二选一）、`confidence_threshold`、`iou_threshold`、`max_frames`、`input_size`；返回 202 `{task, task_id, status}`；未知视频 404、参数非法 400 |
| GET | `/api/videos/{video_id}/results` | `analysis_id`（可选，默认最新）、`only_with_person`；返回 `{video, analysis, frames[], counts}`；尚未分析 404 |
| GET | `/api/videos/{video_id}/export` | `format=json|csv`、`analysis_id`、`only_with_person`；附件下载 |
| GET | `/api/tasks` | `limit`、`type=analysis|cloud_pull` |
| GET | `/api/tasks/{task_id}` | 任务状态/进度/消息/结果/错误 |
| GET | `/api/cloud/status` | 恒 200：`{configured, missing[], api_base, message}` |
| GET | `/api/cloud/devices` | `source`（`bind`/`share`/`bindAndShare`，默认后者）、`page_size`（1–50）、`fetch_all`（默认 true，最多 10 页）；未配置 503，业务错误 502 |
| GET | `/api/cloud/records` | `device_id`、`channel_id`、`begin_time`、`end_time`、`method`（默认 `queryCloudRecords`）、`page_size`（1–100）；未配置 503；时间范围 ≤ `CLOUD_MAX_QUERY_DAYS`；结果 upsert 到 `cloud_records` |
| POST | `/api/cloud/pull` | JSON `{device_id, channel_id, begin_time, end_time, method, max_records, analyze, ...分析选项}`；返回 202 任务；后台拆段查询/生成回放/下载/登记/分析 |
| POST | `/api/cloud/playback-url` | JSON `{device_id, channel_id, begin_time, end_time, allow_hls_fallback}`；24h 自动拆段，返回 `segments[]`（含临时 URL） |
| GET | `/media/{rel_path}` | 受控媒体文件服务（安全解析，见第 4 节） |

通用错误约定：参数/路径/导入问题 400；未配置乐橙凭据 503；乐橙业务/网络/回放错误 502；资源不存在 404；上传超限 413；任务执行失败记录在任务 `status=failed` 与 `error`，不阻塞 HTTP 请求。

## 6. 乐橙云 API 对接

### 6.1 请求与签名

- 基础 URL：`IMOU_API_BASE`，默认 `https://openapi.lechange.cn/openapi`；`POST {base}/{method}`（`device.detail.page` 使用官方当前路径 `v2/device.detail.page`，即 `https://openapi.lechange.cn/openapi/v2/device.detail.page`）。
- 请求体：

  ```json
  {"system": {"ver": "1.0", "appId": "...", "sign": "...", "time": 1706511734, "nonce": "uuid"},
   "id": "uuid", "params": {"token": "At_...", "...": "..."}}
  ```

- `password = lowercase hex SHA-256(appSecret)`；
  `source = "time:{time},nonce:{nonce},appSecret:{appSecret}"`；
  `sign = Base64(HMAC-SHA256(source, key=password))`。
- `accessToken` 接口不带 `token`，`params={}`；响应 `result.data.accessToken` 与 `expireTime`（剩余秒数，封顶 3 天）。
- 响应：`result.code == "0"` 成功，数据在 `result.data`；`result.code` 非 0 映射为 `ImouApiError`。
- 单测固定标准向量：`time=1706511734`、`nonce=f5a1ae2d-c09c-4d39-a744-83a5c2c653c2`、`appSecret=test123456789test123456789` → `sign=xjhCQBoJ9hRDsCjyDcHjtDNzRZ3ZJezcawsfWeiaoxU=`。

### 6.2 Token 生命周期

- `threading.Lock` 保护缓存（`_token`、`_token_expires_at`）；命中条件：`now < expires_at - refresh_margin`。
- 到期前 margin 秒内自动重新获取。
- 业务请求返回 `TK1002`：以 `stale_token` 调用 `get_token(force_refresh=True)`；若其他线程已刷新则复用新 token，否则请求 `accessToken`；随后只重试原请求一次。重试仍失败则向上抛出。
- `accessToken` 接口自身失败不缓存、不重试。token 不写日志、不落盘。

### 6.3 设备与云录像分页

- `device.detail.page`：`page`（≥1）、`pageSize`（1–50）、`source`；`fetch_all` 循环直到某页不足 `pageSize` 或达到 10 页；仅保留设备名称/型号/状态/通道等展示字段。
- `queryCloudRecords`（正序）：
  - 每页 `queryRange="1-N"`，N≤100；`beginTime` 初始为请求开始时间，`endTime` 固定为请求结束时间。
  - 返回满页时取本批最大 `endTime` 作为下一页 `beginTime`。
  - 停止：返回条数 < N / 空、最大 `endTime` ≥ 查询结束时间、或 `max_end <= cursor`（不前进）。`OP1019` 视为空结果。
- `getCloudRecords`（倒序）：
  - 每页 `count=N`（1–100）；`endTime` 初始为请求结束时间，`beginTime` 固定为请求开始时间。
  - 返回满页时下一页 `endTime = min(beginTime) - 1 秒`（避免边界重复并保证前进）。
  - 停止：返回条数 < N / 空、下一页 `endTime` 不再早于当前游标或越过开始时间。
- 结果按 `recordId` 去重（缺 `recordId` 时按时间/大小/缩略图生成稳定 `auto-...` 标识），最终统一按开始时间升序返回；超过 `CLOUD_QUERY_MAX_PAGES` 抛 `PAGINATION_LIMIT`。

### 6.4 回放地址与拆段

- `createDeviceFlvLive`：`{deviceId, channelId, type:"playback", recordType:"cloudRecord", beginTime, endTime}`；跨度必须 ≤24 小时，可跨自然日；优先 `flvHD`，否则 `flv`。
- `createDeviceRecordHls`：`{deviceId, channelId, recordType:"cloudRecord", beginTime, endTime}`；起止必须在同一自然日；作为 FLV 失败且同一天时的回退；跨日 FLV 失败直接返回带原因的错误。
- 返回的 URL 只接受 `http/https` 且有 host；不合法视为 `INVALID_RESPONSE`。
- 拉取前 `split_time_range_24h(begin, end)` 把请求区间拆为连续 ≤24h 段；对单条超过 24h 的云录像也按段拆回放/下载/分析（每任务最多 12 个分段）。查询阶段同样按 ≤24h 分段后去重合并，避免单次查询过宽。

### 6.5 拉取与分析流水线

```text
POST /api/cloud/pull
  → 校验凭据/参数（区间 ≤ CLOUD_MAX_QUERY_DAYS，max_records ≤ CLOUD_PULL_MAX_RECORDS）
  → tasks(cloud_pull, queued) → worker
      1. 区间拆 ≤24h；逐段 query_cloud_records → 去重入库 cloud_records
      2. 无录像 → 任务失败（可读提示）
      3. 取前 max_records 条；每条按 ≤24h 拆回放段
      4. 每段：create_playback_url（FLV→同日 HLS 回退）
             → ffmpeg 拉流到 data/videos/cloud_<uuid>.mkv（copy，失败转码）
             → 探测元数据/缩略图/登记 videos(source=cloud_record, source_ref=...)
             → analyze=true 时调用 _execute_analysis（同一 runner）
      5. 汇总 result：{records_found, records_selected, videos[], errors[], ...}
         有成功视频 → succeeded（部分失败写入 errors）；全部失败 → failed
```

- 任务进度 `progress` 0–100、`message` 中文阶段；`tasks.result` 保存视频 ID、分析 ID、摘要、分段与协议等（不保存回放 URL/token）。
- `analysis` 任务的 `result` 为 `{analysis_id, video_id, summary}`；`summary` 字段与 `analyses` 表一致。
- 单视频分析流程：加载/下载模型 → 建 `analyses(running)` → ffmpeg 抽帧到 `data/frames/<vid>/analysis_<id>/` → 逐帧预处理/CPU 推理/NMS → 对有人形的帧生成标注图到 `data/annotated/...` → 单事务写入 frames/detections 和摘要 → 更新视频为 `analyzed`。任一步失败清理本次帧/标注目录，记录 `failed` 与可读错误。
- 启动恢复：`db.recover_interrupted_tasks()` 把遗留 `queued/running` 任务、`running` 分析标为失败，把 `analyzing` 视频标为失败。

## 7. 人形检测（YOLO11n ONNX，CPU）

- 模型：Ultralytics 官方发布 `yolo11n.onnx`（约 10.4 MB，SHA-256 `634279b4...c0c053b`），输入 `[batch,3,H,W]`（空间动态），输出 `[batch,84,anchors]`。
- 预处理：RGB → 等比缩放（LANCZOS）→ 灰边（114）填充为 `S×S`（S ∈ {320,416,512,640}，默认 640）→ `/255` → NCHW float32。
- 推理：`onnxruntime.InferenceSession(..., providers=["CPUExecutionProvider"])`，线程数 `ORT_INTRA_OP_THREADS`（默认 4）；单帧仅测 `session.run` 耗时作为 `inference_ms`。
- 后处理 `postprocess_person`：
  - 兼容 `[84/85,N]` 与 `[N,84/85]`；84 通道取 person 分数（索引 4）；85 通道取 `objectness × person_score`；非 person 类别忽略。
  - 置信度阈值过滤（默认 0.35）→ cxcywh 转 xyxy → 减去 letterbox pad、按缩放比例反变换到原图 → 裁剪到图像范围 → 丢弃极小/无效框 → IoU NMS（默认 0.45）→ 默认最多 100 框。
  - 输出 `{class_id:0, class_name:"person", confidence, x1,y1,x2,y2}`，置信度降序。
- 标注图：Pillow 绘制红框与 `person 0.xx` 标签，宽度超过 `FRAME_MAX_WIDTH` 时同比例缩放图片与检测框后保存 JPEG（85）。
- 模型下载：`DetectorManager` 首次加载发现缺失且 `AUTO_DOWNLOAD_MODEL=true` 时下载到 `MODEL_PATH`（临时 `.part` → 校验大小/哈希 → 原子替换），失败抛可读 `ModelError`；`scripts/download_model.py` 提供独立下载入口（支持 `--force`、自定义 `--url/--dest/--sha256`）。
- 测试通过 fake session 覆盖固定输入、动态输入 320、输出布局、NMS、阈值与异常；真实模型端到端实测见 README 第 6.2 节。

## 8. 测试设计

| 文件 | 覆盖 |
| --- | --- |
| `tests/test_imou_sign.py` | 官方签名向量、`system` 字段、密钥不进入请求体、payload 结构 |
| `tests/test_imou_client.py` | MockTransport：Token 缓存/到期刷新/`TK1002` 重试一次/失败不缓存/未配置不发请求；设备分页；`queryCloudRecords` 与 `getCloudRecords` 分页与停止规则、`PAGINATION_LIMIT`、`OP1019`；参数校验；FLV/HLS 回放、跨日不回退、回退失败、错误脱敏、HTTP/超时/非 JSON |
| `tests/test_path_safety.py` | 导入根目录、穿越/越界/前缀兄弟目录/符号链接、文件名校验；`/media` 路径与 HTTP 穿越拒绝 |
| `tests/test_db_import.py` | SQLite CRUD/恢复；真实 ffmpeg 生成视频 → 本地导入与上传 API、元数据/缩略图/文件清理、越界/损坏/空文件/413、导出前置错误 |
| `tests/test_detector.py` | letterbox、输出布局、阈值/NMS/坐标反变换/裁剪、YOLOv5 85 通道、标注图缩放、fake session 固定/动态输入与错误 |
| `tests/test_pipeline.py` | 选项归一化与幂等；假检测器分析全链路（任务、DB、帧/标注文件、结果、only_with_person、JSON/CSV 导出、非法参数、404）；分析失败记录与清理；假云客户端拉取（28h 查询拆段、26h 录像拆 2 段回放、下载→登记→分析、去重、DB 缓存、无录像失败、错误脱敏） |
| `tests/test_api_cloud.py` | 未配置凭据：健康/配置/页面静态资源、云接口 503；MockTransport 配置后：设备/录像/回放端点、HLS 回退、错误映射 502、跨日不回退、范围校验、Token 复用 |

所有测试均不访问真实乐橙云端；不依赖外部网络（真实 ffmpeg 由 `imageio-ffmpeg` 本地提供）。云拉取下载在测试中用 monkeypatch 替换为复制本地测试视频。

## 9. 安全与运行约束

- 默认只监听 `127.0.0.1`，无登录鉴权，定位本机单用户工具。
- 凭据仅来自 `.env`/环境变量；不写入数据库、日志、任务结果、错误消息、文档或测试固定数据。错误/任务消息统一经过 URL、`At_` token、`appSecret` 脱敏。
- 临时回放签名 URL 只在 `/api/cloud/playback-url` 响应中存在（调用者显式请求），不写入任务结果或日志；ffmpeg 异常 stderr 也会脱敏。
- `/media` 受控文件服务、导入根目录白名单、扩展名白名单、大小上限、SQL 全部参数化查询。
- `.gitignore` 排除 `.venv/`、`.env`、`data/`、`.cache/`、模型权重与日志。

## 10. 已知架构限制

- 单进程内存 `ThreadPoolExecutor`（默认 2 worker）；任务状态可恢复为“失败”，但不会自动重跑；多 uvicorn worker 不共享内存 token 缓存与任务队列。
- 全量结果写入 SQLite（帧/检测逐条 INSERT 在单事务 executemany）；分析前先把帧落盘再推理，长视频受 `MAX_FRAMES` 限制。
- 只实现人形单类检测；无跟踪、跨帧计数、行为识别、实时流、云端 AI、用户加密录像解密、视频/帧删除与磁盘配额。
- 云接口以官方文档（2026-12 版）为准；字段差异容错有限（缺 `deviceList`/`records` 按空处理，缺有效时间的记录会报 `INVALID_RESPONSE`）。真实云端联调仍需实际凭据验证。
