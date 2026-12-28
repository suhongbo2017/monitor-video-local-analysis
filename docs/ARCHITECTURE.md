# 架构说明（监控视频分析 v2：本地视频 + GB28181 国标）

## 1. 总览

单进程 FastAPI 应用；HTTP 请求只做校验、短查询与任务提交，耗时任务进入线程池后台执行。
只保留两条视频来源：

1. 本地视频上传 / 受控本地路径导入 + 本地人形检测；
2. GB28181 国标：VPS 上 MiBeeNvr API 单路取流 → 临时录制 → BYE → 录制列表 → 下载 → 登记视频 → 删除 MiBeeNvr 上该录像并复核（VPS 不保存录像）→ 本地人形检测；
3. NVR 已保存录像：按通道 + 起止时间查询设备侧 `RecordInfo` → 单路回放/下载拉取 → 等待新录制落盘 → 下载 → 登记视频（`source_ref.origin=nvr_history`）→ 删除 MiBeeNvr 上该录像并复核 → 同一人形检测流水线；设备 0 帧/BYE/超时则停止拉取并返回明确错误与手动兜底。
4. 本地存储：`data/videos/` 源视频总量硬上限 1GB，超限淘汰最旧已完成分析视频；分析成功后立即删除源视频，保留 DB 结果、缩略图、抽帧与标注图；页面/API 展示占用。

```text
Browser (no CDN, vanilla JS)
        │  HTTP JSON / multipart / /media
        ▼
FastAPI (app/main.py)
  ├─ 静态页面 /media 安全文件服务
  ├─ 本地视频导入 ── VideoImporter (app/videos.py)
  │                     ├─ 路径安全 resolve_import_path/resolve_media_path (app/security.py)
  │                     ├─ ffmpeg 探测/缩略图 (app/media.py)
  │                     └─ SQLite videos 表 (app/db.py)
  ├─ 分析任务 ── VideoPipeline (app/pipeline.py) ── TaskManager (app/tasks.py, ThreadPoolExecutor)
  │        ├─ 抽帧：ffmpeg fps 滤镜 (app/media.py)
  │        ├─ 检测：YOLO11n ONNX + onnxruntime CPU (app/detector.py)
  │        ├─ 标注图：Pillow (app/detector.py)
  │        ├─ 结果：SQLite analyses / frames / detections
  │        └─ 存储：VideoStorage (app/storage.py) 上限淘汰 + 分析后删源视频
  └─ GB28181 国标 ── MiBeeNvrClient (app/mibeenvr.py，HTTP Basic + httpx)
             ├─ DELETE /api/recordings/{id} + GET 复核（app/remote_files.py SSH 复核/兜底删文件）
             ├─ GET  /api/gb28181/devices、/devices/{id}/channels
             ├─ GET/PUT /api/cameras/{camera_id}（读取/恢复 recording_enabled）
             ├─ POST /api/gb28181/channels/{id}/invite、/bye
             ├─ GET  /api/gb28181/channels/{id}/records?start=&end=（设备 RecordInfo 查询）
             ├─ POST|GET|DELETE /api/gb28181/channels/{id}/playback|download（单路历史拉取/状态/停止）
             ├─ GET  /api/recordings?camera_id=gb-<channel>&limit=N
             └─ GET  /api/recordings/{id}/download（流式写入 data/videos/gb_*.mp4）
                         │
                         ▼
             登记为 source=gb28181 视频 → 进入同一分析流水线
```

- 运行时数据都在 `data/`（SQLite + 视频/帧/标注/缩略图/导入目录），模型在 `.cache/models/`；均不提交 Git。
- 配置只从 `.env` 与进程环境变量读取（`app/config.py`）；不存在硬编码凭据。
- 所有对外错误信息与任务错误经 `app/redact.py` 脱敏（URL、Bearer、Authorization 头、MiBeeNvr 密码）。
- 默认不自动 INVITE、不自动拉流；一次只操作单路，录完立即 BYE，并在 `finally` 恢复摄像头 `recording_enabled` 原值（通常 `false`）并校验（安全 live-only）。
- VPS 不保留录像：下载并登记成功后调用 `DELETE /api/recordings/{id}`，复核记录 404，并通过 SSH 确认 VPS 录像文件不存在（必要/API 不可用时 SSH `rm -f` 兜底再复核）；失败写入任务 `errors[]` 与日志。

## 2. 模块职责

| 模块 | 职责 |
| --- | --- |
| `app/config.py` | `Settings`：解析 `.env`/环境变量/overrides，路径与范围校验，`gb28181_configured` / `missing_gb28181_env()`；用户名与密码不参与 `repr` |
| `app/mibeenvr.py` | MiBeeNvr HTTP 客户端：Basic Auth、超时/错误映射、响应归一化、ID 校验、录制文件流式下载、删除录像并复核（API/SSH 兜底）、NVR 历史录像索引/回放下载开始/状态/停止；异常不含凭据 |
| `app/remote_files.py` | 通过本机 SSH（沿用隧道 host/user/ssh 二进制）校验/兜底删除 VPS 录像文件；仅允许 `MIBEENVR_REMOTE_STORAGE_DIR` 下视频扩展名文件 |
| `app/storage.py` | 本地 `data/videos/` 占用统计、1GB 硬上限淘汰、分析成功后删除源视频（保留结果/缩略图/帧/标注图） |
| `app/main.py` | `create_app()` 工厂、lifespan 启动恢复/存储上限检查/关闭客户端、全部 API 路由（含 `/api/storage`）、响应序列化（`file_available/file_url`）、错误映射、媒体/静态文件 |
| `app/pipeline.py` | 分析选项归一化、`run_analysis`、`run_gb_capture`（临时录制门 + INVITE + 定时 + BYE + 恢复开关并校验 + 落盘轮询 + 下载导入 + VPS 删除复核 + 分析）、`run_gb_import`（已有录制下载导入 + VPS 删除复核）、`run_gb_history`（NVR 历史录像查询结果拉取 + 状态轮询/超时清理 + 落盘下载 + VPS 删除复核 + 分析） |
| `app/db.py` | SQLite schema 与数据访问：videos（含 `file_deleted_at/file_deleted_reason`）、tasks、analyses、frames、detections；WAL + 每操作独立连接；启动恢复中断任务；存储淘汰候选查询 |
| `app/videos.py` | 上传/本地导入副本管理、容量预留与超限淘汰、托管文件登记、元数据与缩略图、失败清理（GB 下载复用登记能力） |
| `app/media.py` | 定位 ffmpeg（`FFMPEG_BINARY` > `imageio-ffmpeg` > PATH）；`ffmpeg -i` 探测时长/分辨率/旋转；缩略图；按 fps 抽帧；中文错误 |
| `app/detector.py` | 模型状态/下载校验、letterbox 预处理、ONNX Runtime CPU 推理、person 解码/NMS、坐标反变换、绘制标注图、检测器缓存 |
| `app/tasks.py` | 线程池提交、未捕获异常兜底写回任务失败、优雅关闭、错误脱敏 |
| `app/redact.py` | URL / Bearer / Authorization 头 / 密钥替换与 stderr 尾部提取 |
| `app/security.py` | 上传文件名净化、扩展名白名单、本地导入根目录约束、`/media` 路径解析与目录穿越/符号链接越界防护 |
| `app/timeutil.py` | `utc_now()` 统一 UTC ISO 时间 |
| `app/static/` | 中文单页界面（无外部 CDN）：本地导入、GB28181 单路取流/录制、NVR 已保存录像查询/拉取、视频列表、检测结果、任务状态 |
| `scripts/download_model.py` | 独立下载/校验 YOLO11n ONNX 模型 |
| `tests/` | pytest：配置、MiBeeNvr 客户端 Mock HTTP、GB 录制/导入/NVR 历史录像全流程与失败分支、本地导入/分析、检测器后处理、路径安全、真实 Chrome 前端 smoke |

## 3. 数据表（SQLite `data/app.db`）

启用 `PRAGMA foreign_keys=ON`、WAL、30 秒 busy timeout；每个操作独立连接，适配后台线程并发读写。

| 表 | 关键字段 | 说明 |
| --- | --- | --- |
| `videos` | `id`, `original_name`, `stored_path`（相对 data）, `source`（`upload`/`local_path`/`gb28181`）, `source_ref`（JSON）, `size_bytes`, `duration_sec`, `width`, `height`, `thumbnail_path`, `status`（`imported`/`analyzing`/`analyzed`/`failed`）, `imported_at`, `file_deleted_at`, `file_deleted_reason` | 视频元数据与托管文件位置；`source_ref` 本地导入保存相对路径，GB28181 保存 device_id/channel_id/channel_name/recording_id/录制的 started_at/ended_at/duration/file_size；NVR 历史录像额外带 `origin=nvr_history`/`fetch_mode`/`fetch_start`/`fetch_end`/`fetch_clamped`/`frames_seen`，不保存任何账号密码；源视频删除后保留记录并标记 `file_deleted_at/reason`（`analysis_completed`/`storage_limit`） |
| `tasks` | `id`（UUID hex）, `type`（`analysis`/`gb28181_capture`/`gb28181_import`/`gb28181_history`）, `status`（`queued`/`running`/`succeeded`/`failed`）, `progress` 0–100, `message`, `video_id`, `params_json`, `result_json`, `error`, 时间戳 | 后台任务状态与参数/结果；GB 任务 `result` 含 `channel_id/channel_name/device_id/camera_id/duration_sec/recordings_found/videos[]/errors[]`，历史任务含 `mode/requested_start/requested_end/fetch_start/fetch_end/fetch_clamped/frames_seen`，不含凭据 |
| `analyses` | `id`, `video_id`, `task_id`, `status`, `frame_fps`, `confidence_threshold`, `iou_threshold`, `input_size`, `max_frames`, `model_name`, `frames_total`, `frames_with_person`, `total_detections`, `max_persons`, `first_seen_sec`, `last_seen_sec`, `max_persons_sec`, `avg_inference_ms`, `total_elapsed_ms`, `error`, 时间戳 | 每次分析的配置与摘要；一个视频可多次分析，最新者用于详情/结果页 |
| `frames` | `id`, `analysis_id`, `video_id`, `frame_index`, `timestamp_sec`, `image_path`, `annotated_path`, `width`, `height`, `person_count`, `inference_ms` | 抽帧记录、原帧/标注图相对路径；`frame_index` 从 0 开始，时间 = `frame_index / frame_fps` |
| `detections` | `id`, `frame_id`, `analysis_id`, `video_id`, `class_id`（恒 0）, `class_name`（`person`）, `confidence`, `x1`, `y1`, `x2`, `y2`, `timestamp_sec` | 检测框（原图像素坐标） |

外键：`tasks.video_id → videos.id`（SET NULL）、`analyses/frames/detections → videos/analyses/frames`（CASCADE）。索引覆盖 `analyses(video_id,id)`、`frames(analysis_id,frame_index)`、`detections(analysis_id,frame_id)`、`tasks(type,created_at)`。

每次分析成功后，在**单一事务**内写入全部 `frames`、`detections` 并把 `analyses` 更新为 `succeeded`；分析失败则清空该次帧目录、标记 `analyses.failed` 与 `videos.failed`，不保留半成品帧数据。

## 4. 文件与路径安全

- 上传：先校验/净化基础文件名与扩展名，流式写 `data/tmp/upload_*.part`（超过 `MAX_UPLOAD_MB` 立即中止 413），再移动/复制到 `data/videos/<uuid><ext>` 并探测元数据；失败时清理临时/目标文件与缩略图。
- 本地路径导入：`resolve_import_path(raw, IMPORT_ALLOWED_ROOTS)` 只返回已存在、扩展名合法、位于允许根目录内的文件；拒绝 `..`、绝对路径越界、目录、同前缀兄弟目录、以及解析后指向根目录外的符号链接。导入采用复制，不移动用户原文件。
- GB28181 下载：`download_recording` 流式写 `data/videos/gb_<uuid>.mp4.part`，成功后原子替换，失败清理临时文件；登记失败由导入器清理托管文件。
- `/media/{rel_path}`：`resolve_media_path` 只允许 `videos/`、`frames/`、`annotated/`、`thumbnails/` 前缀；拒绝绝对路径、盘符、`:`（ADS）、空段、`.`/`..`、NUL、反斜杠归一化后的越界以及解析后跑出 `data/` 的符号链接。不存在/非法统一 404。
- 数据库只保存相对 `data/` 的路径；HTML 中所有动态内容由前端 `esc()` 转义。
- 网页无外部 CDN/字体/脚本，仅加载 `/static/*` 本地资源。

## 5. API 摘要

| 方法 | 路径 | 关键参数 / 说明 |
| --- | --- | --- |
| GET | `/` | 中文 Web 页面 |
| GET | `/api/health` | `status`（`ok`/`degraded`）、`database.ok`、`ffmpeg`、`model`、`storage`、`gb28181.configured/missing/base_url/message`（无用户名密码） |
| GET | `/api/config` | 默认分析参数、允许的模型输入尺寸、导入根目录、模型状态、本地视频存储上限、`gb28181` 状态与默认录制/等待时长（无凭据） |
| GET | `/api/storage` | 当前本地视频存储：`used_bytes/limit_bytes/limit_mb/remaining_bytes/usage_percent/over_limit/video_files` |
| POST | `/api/videos/upload` | multipart `file`；表单可选 `auto_analyze`；返回 201 `{video, task}` |
| POST | `/api/videos/import-local` | JSON `{path, auto_analyze}`；返回 201 `{video, task}` |
| GET | `/api/videos` | `limit`(1–200，默认 50)、`offset`；返回列表（含 `latest_analysis` 摘要）与 `total` |
| GET | `/api/videos/{video_id}` | 视频详情、`latest_analysis`、`latest_task` |
| POST | `/api/videos/{video_id}/analyze` | JSON：`frame_fps` / `frame_interval_seconds`（二选一）、`confidence_threshold`、`iou_threshold`、`max_frames`、`input_size`；返回 202 `{task, task_id, status}`；未知视频 404、参数非法 400 |
| GET | `/api/videos/{video_id}/results` | `analysis_id`（可选，默认最新）、`only_with_person`；返回 `{video, analysis, frames[], counts}`；尚未分析 404 |
| GET | `/api/videos/{video_id}/export` | `format=json|csv`、`analysis_id`、`only_with_person`；附件下载 |
| GET | `/api/tasks` | `limit`、`type=analysis|gb28181_capture|gb28181_import|gb28181_history` |
| GET | `/api/tasks/{task_id}` | 任务状态/进度/消息/结果/错误 |
| GET | `/api/gb28181/status` | 恒 200：`{configured, base_url, default_record_seconds, max_record_seconds, recording_wait_sec, timeout_sec, history_timeout_sec, history_max_fetch_sec, missing[], message}`；**绝不返回用户名/密码** |
| GET | `/api/gb28181/channels` | 读取 MiBeeNvr 设备与通道：`{configured, devices[], channels[], count}`；未配置 503、上游错误 502 |
| POST | `/api/gb28181/channels/{channel_id}/invite` | 手动单路 INVITE：`{status, device_id, channel_id}`；上游错误 502 |
| POST | `/api/gb28181/channels/{channel_id}/bye` | 手动 BYE：`{status, channel_id}`；上游错误 502 |
| GET | `/api/gb28181/channels/{channel_id}/recordings` | `limit`(1–100，默认 20)；返回该通道录制列表（不含服务器文件路径） |
| GET | `/api/gb28181/channels/{channel_id}/records` | `start`/`end` 为带时区 RFC3339（跨度 ≤7 天）；返回设备侧录像索引 `{channel_id, channel_name, start, end, count, records[{name,start_time,end_time,duration_sec}]}`；无录像 200/count=0 |
| POST | `/api/gb28181/channels/{channel_id}/records/fetch` | JSON `{start, end, mode=playback|download, auto_analyze=true, ...分析选项}`；返回 202 任务 `gb28181_history`；后端按 `MIBEENVR_HISTORY_MAX_FETCH_SEC` 截断窗口，单路拉取/状态轮询/超时停止/等待落盘/下载/导入/分析 |
| POST | `/api/gb28181/channels/{channel_id}/capture` | JSON `{duration_sec?, auto_analyze=true, ...分析选项}`；返回 202 任务 `gb28181_capture`；后台完成录制 → BYE → 下载 → 导入 → 分析 |
| POST | `/api/gb28181/channels/{channel_id}/recordings/{recording_id}/import` | JSON `{auto_analyze=true, ...分析选项}`；返回 202 任务 `gb28181_import`；下载已有录制片段并导入/分析 |
| GET | `/media/{rel_path}` | 受控媒体文件服务（安全解析，见第 4 节） |

通用错误约定：参数/路径/导入问题 400；未配置 MiBeeNvr 503；MiBeeNvr 上游/网络/鉴权错误 502；资源不存在 404；上传超限 413；任务执行失败记录在任务 `status=failed` 与 `error`，不阻塞 HTTP 请求。

## 6. GB28181 单路录制流程（`gb28181_capture`）

1. 读取通道（设备列表 → 设备通道列表），得到 `camera_id = CameraID`（缺省 `gb-<channel_id>`）；
2. 预读该 camera 现有录制 ID 集合与 `recording_enabled`；
3. 若尚未开启，`PUT /api/cameras/{camera_id}` `{"recording_enabled": true}`；
4. `POST /api/gb28181/channels/{channel_id}/invite`；
5. 按 `duration_sec`（默认 `MIBEENVR_RECORD_SECONDS=30`）等待并更新任务进度；
6. `finally` 中始终执行 `POST .../bye`，随后恢复 `recording_enabled` 原值（通常 `false`）并 GET 校验（即使开启开关的 PUT 报错也可能已生效）；
7. 轮询 `GET /api/recordings?camera_id=...` 直到出现新录制 ID 且 `file_size > 0`（最长 `MIBEENVR_RECORDING_WAIT_SEC`）；
8. 逐个 `GET /api/recordings/{id}/download` 流式下载到 `data/videos/gb_*.mp4`，登记为 `source=gb28181`；
9. 立即删除 MiBeeNvr 上该录像：`DELETE /api/recordings/{id}` → `GET /api/recordings/{id}` 复核 404 → SSH 复核 VPS 文件不存在（残留/API 不可用时 SSH `rm -f` 兜底并复核）；失败写入任务 `errors[]`（`stage=vps_delete`）与日志，不静默成功；
10. 按需调用同一 `_execute_analysis` 抽帧/人形检测，写入 analyses/frames/detections；分析成功后删除本地源视频（保留结果/缩略图/帧/标注图）；
11. 任务结果返回视频 ID、分析 ID、检测摘要、`vps_deleted/vps_delete_error` 与错误列表；失败分支保留中文可读错误，不泄露凭据。

手动兜底：MiBeeNvr API 不可用时，可从 MiBeeNvr 下载录像文件，再通过本应用“导入本地视频”上传并分析；录制列表也可用 `GET .../recordings` 查询并调用 `import` 单独下载导入。

## 7. NVR 已保存录像流程（`gb28181_history`）

1. `GET /api/gb28181/channels/{id}/records?start=&end=` 校验 RFC3339/时区/范围（≤7 天）并调用 MiBeeNvr 设备侧 RecordInfo 查询（只读），归一化 `name/start_time/end_time/duration_sec`（不回传设备侧 `file_path`）。
2. `POST /api/gb28181/channels/{id}/records/fetch` 校验参数、`mode`（playback/download），按 `MIBEENVR_HISTORY_MAX_FETCH_SEC` 从 start 截断窗口；创建 `gb28181_history` 后台任务。
3. 后台任务读取通道/摄像头，记录拉取前录制 ID 基线；`POST /api/gb28181/channels/{id}/playback|download` 启动单路拉取。
4. 按 `MIBEENVR_POLL_INTERVAL_SEC` 轮询 `GET .../playback|download` 的 `active/frames`，最长 `MIBEENVR_HISTORY_TIMEOUT_SEC`；超时/状态异常仍在活动时 `DELETE .../playback|download` 清理；0 帧结束或超时立即失败并返回中文错误 + 手动兜底提示（提示从 MiBeeNvr/客户端导出后本地导入）。
5. 观测到帧且会话结束后，等待新录制 ID 落盘（`MIBEENVR_RECORDING_WAIT_SEC`）；未发现新可下载片段则失败。
6. 复用 `_process_gb_recordings` 下载、登记（`source=gb28181`，`source_ref.origin=nvr_history`）、删除 VPS 上对应录像并复核、按需调用 `_execute_analysis`（成功后删除本地源视频）；结果写入任务 `result`。
7. 当前 VPS 实测：设备侧 playback/download 在 30 秒内 0 帧后被 MiBeeNvr 回收/BYE，无新录制；因此真实拉取走失败分支并展示手动兜底，设备恢复后同一流程自动成功。

## 8. 存储策略与保留/删除边界

### 8.1 VPS（MiBeeNvr）不保存录像
- 下载并成功登记后调用 `DELETE /api/recordings/{id}`；再 `GET /api/recordings/{id}` 必须 404。
- 使用删除前 `GET /api/recordings/{id}` 返回的 `file_path`/`merge_path`，通过 SSH `test -e` 复核文件不存在；若文件仍在或 API 返回 405/501，使用 SSH `rm -f` 兜底删除并再次复核。SSH 路径必须位于 `MIBEENVR_REMOTE_STORAGE_DIR` 且为视频扩展名，禁止触碰目录/YAML/DB/密钥。
- 任一步失败抛出可读错误，任务 `errors[]` 记录 `stage=vps_delete`，视频条目记录 `vps_deleted=false/vps_delete_error`，任务消息显示失败项并写日志；下载/登记失败时不删除 VPS 原录像。
- 实时录制 `finally` 恢复 `recording_enabled` 原值并校验；录制开关开启请求异常时也恢复。

### 8.2 本地保留与删除
- `data/videos/` 所有文件总大小受 `VIDEO_STORAGE_MAX_MB`（默认 1024 MB）硬限制。
- 超限：按 `imported_at, id` 升序选择 `status=analyzed`、有成功分析且无 `queued/running` 任务的视频，删除其源文件并标记 `file_deleted_at=.../file_deleted_reason=storage_limit`，每次删除后重新统计直到不超限；无可淘汰空间时拒绝新导入/下载登记（400）。
- 分析成功：立即删除源文件并标记 `file_deleted_reason=analysis_completed`；DB `videos/analyses/frames/detections`、缩略图、抽帧原图、标注图均保留，结果页/导出不依赖源视频。
- 分析失败：保留源视频便于重试；未自动分析视频保留源视频。
- 对外序列化 `file_available`（源文件存在且未标记删除）与 `file_url`（不可用时为 null）；`/api/storage` 与页面小字展示占用。
