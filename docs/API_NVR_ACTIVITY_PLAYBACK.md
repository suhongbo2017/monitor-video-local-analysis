# NVR 人形活动索引 / 活动片段播放 / 任意时间段下载 API 文档（定稿 v1）

> 文档导航：[README](../README.md) · [架构说明](ARCHITECTURE.md) · [API 文档](API_NVR_ACTIVITY_PLAYBACK.md) · [使用方式](USAGE.md) · [真实验证记录](VERIFICATION.md) · [已知限制与故障排查](TROUBLESHOOTING.md) · [变更记录](CHANGELOG.md)

> 适用版本：监控视频分析 v2（FastAPI + SQLite，服务默认 `http://127.0.0.1:8000`）。
>
> **流量边界**：所有视频流量只经本机 FastAPI 与 **VPS `47.116.199.150` 的 MiBeeNvr 国标平台**（SSH 自动隧道 `127.0.0.1:19090`），**不调用乐橙云**（本功能与现有运行路径均无乐橙云请求）。不要修改 VPS 配置、端口、auto-INVITE 或安全组。
>
> **存储策略（item 58）**：VPS 不留存录像（每次下载后立即调用 MiBeeNvr 删除录像并复核 404 + SSH 确认文件不存在）；本地 `data/videos/` 仍遵循 1GB 上限与用完即删；播放/下载临时文件位于 `data/playback/`、`data/downloads/`、`data/tmp/`，不进入仓库，完成后/TTL 自动清理。
>
> **串行限制**：同一时刻只允许 1 路 NVR 拉流/扫描/播放/下载/转码（实际不转码），共用全局串行锁，避免压垮 VPS（2C/1.6G）。

## 1. 限制常量与配置

| 配置项（.env） | 默认值 | 说明 |
| --- | --- | --- |
| `ACTIVITY_CHUNK_SEC` | `300` | 扫描分块时长（秒，2–600，默认 300）；单路 fetch 严格串行（单端口 30000 同时只允许 1 路），当前块 fetch 结束后后台 worker 下载/删除/复核/抽帧/检测/写库与下一块 fetch 重叠（不并发两个 fetch）；300 秒可降低每块固定开销与设备额外尾部推流占比 |
| `ACTIVITY_SCAN_MAX_HOURS` | `24` | 单次扫描最大时间范围（1–24 小时，**固定上限 24 小时**） |
| （固定）采样帧率 | `1.0 fps` | 人形活动扫描固定 1 秒 1 帧，不提供覆盖参数 |
| （固定）合并间隔 | `30 秒` | 相邻两次检出采样时间戳差 ≤30 秒合并为同一活动段 |
| `PLAYBACK_MAX_SEC` | `600` | 单次播放最长 10 分钟（5–600 秒）；活动片段超过时从开始时间截断并返回提示 |
| `PLAYBACK_TTL_SEC` | `300` | 播放临时文件闲置过期时间（1–86400 秒），过期由清理线程删除 |
| `DOWNLOAD_MAX_SEC` | `600` | 单次下载最长 10 分钟（5–600 秒）；超过直接 400 拒绝并给中文错误 |
| `DOWNLOAD_MAX_MB` | `200` | 单次播放/下载原始文件大小上限（1–2048 MB）；超过拒绝并清理 |
| `DOWNLOAD_TTL_SEC` | `600` | 下载临时文件过期时间（1–86400 秒）；完整下载响应完成后立即删除本地临时文件 |
| `CLEANUP_INTERVAL_SEC` | `30` | 过期临时文件清理线程间隔（1–3600 秒） |
| `MIBEENVR_HISTORY_TIMEOUT_SEC` | `0` | 单块回放/下载等待媒体/结束超时（0–3600 秒）：`0`（默认）按实际请求窗口动态计算 `窗口 + MARGIN`；`>0` 为显式固定超时（兼容旧配置，仍受 MAX 上限约束）；超时自动 `DELETE` 停止拉取并失败 |
| `MIBEENVR_HISTORY_TIMEOUT_MARGIN_SEC` | `30` | 动态超时余量（秒，0–600），覆盖设备回放启动/尾部多推（实测约 10–15 秒/块）与网络抖动 |
| `MIBEENVR_HISTORY_TIMEOUT_MAX_SEC` | `1800` | 动态/固定超时上限（秒，1–3600），避免异常会话无限等待 |
| `MIBEENVR_RECORDING_WAIT_SEC` | `30` | 拉取结束后等待新录制落盘的最长时间（沿用） |

固定语义：
- 采样：`1 fps`，说明：每块最多分析 `ceil(块时长 × 1) + 1` 帧。
- 合并：段开始 = 首次检出采样时间；段结束 = 最后一次检出采样时间 + 1 秒（不超过分块窗口结束）；相邻检出采样时间差 `≤30 秒` 合并为同一段（跨分块同样合并）。
- 统计字段：`max_persons`、`avg_persons`（按样本数加权）、`max_confidence`、`avg_confidence`（按样本数加权）、`samples`。
- 转码：**不转码**。播放与下载都原样返回 MiBeeNvr 拉取到的原始 MP4（通常是 H.265/HEVC）；浏览器无法解码 H.265 时前端提示并提供原文件下载入口。

## 2. 数据模型（SQLite `data/app.db`，随 `Database.initialize()` 自动建表）

### 2.1 `activity_segments`（人形活动片段，按通道+时间合并后存储）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | INTEGER PK | 片段 ID |
| `channel_id` | TEXT | GB28181 通道 ID（如 `34020000001310000001`） |
| `start_time` / `end_time` | TEXT | UTC RFC3339（`...Z`），`end_time = 最后检出 + 1s` |
| `duration_sec` | REAL | `end_time - start_time` 秒 |
| `max_persons` | INTEGER | 段内单帧最大人数 |
| `avg_persons` | REAL | 段内检出帧平均人数（按 samples 加权合并） |
| `max_confidence` | REAL | 段内最大置信度 |
| `avg_confidence` | REAL | 段内检出帧平均最大置信度 |
| `samples` | INTEGER | 段内检得人形的采样帧数 |
| `sample_fps` | REAL | 采样帧率（恒 `1.0`） |
| `model_name` | TEXT | 使用的人形检测模型名 |
| `source_task_id` | TEXT | 首次/最近生成该片段的任务 ID |
| `reused` | INTEGER(0/1) | 最近一次覆盖该片段的扫描是否直接复用已有覆盖缓存（未重新拉流） |
| `created_at` / `updated_at` | TEXT | UTC RFC3339 |

### 2.2 `activity_scan_chunks`（扫描分块与覆盖区间状态，用于进度/断点续扫/增量）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | INTEGER PK | 分块记录 ID |
| `task_id` | TEXT | 所属扫描任务 ID（`activity_scan`） |
| `channel_id` | TEXT | 通道 ID |
| `window_start` / `window_end` | TEXT | 分块窗口 UTC RFC3339 |
| `status` | TEXT | `pending` / `running` / `succeeded` / `failed` / `cancelled`；仅 `succeeded` 计入已覆盖区间 |
| `reused` | INTEGER(0/1) | `1` 表示该分块命中历史成功覆盖、复用缓存（不重新拉流） |
| `recordings_total` | INTEGER | 查询到的 NVR 录像段数（0 表示该分块无录像，也记为成功覆盖） |
| `frames_total` / `frames_with_person` | INTEGER | 该分块采样帧数 / 检出人形帧数 |
| `segments_count` | INTEGER | 该分块新检出（落库合并前）的活动段数量 |
| `sample_fps` | REAL | 固定 `1.0` |
| `error` | TEXT | 失败/取消原因（中文可读） |
| `created_at` / `updated_at` | TEXT | UTC RFC3339 |

覆盖与续扫规则：
- 创建扫描任务时，先取该通道已有 `succeeded` 分块覆盖区间（裁剪到请求范围并合并）；已覆盖部分生成 `reused=1` 的计划分块；未覆盖区间按 `chunk_sec` 切分生成 `pending` 分块。
- 待扫描区间会先调用一次 `records` 查询整段 NVR 录像索引并按录像段与分块窗口重叠关系复用，避免每个分块重复 `RecordInfo` 设备往返；预查询失败时自动回退逐块查询。
- 失败/取消/重启后，再次扫描同一范围：只重扫未覆盖（`failed`/`cancelled`/未计划）区间；`succeeded` 区间不重复拉流。
- 服务启动 `recover_interrupted_tasks()`：遗留 `running` 分块标记 `failed`（服务重启，扫描分块中断）、`pending` 分块标记 `cancelled`；成功分块保留。
- 同一时刻只允许 1 个 `queued/running` 的 `activity_scan` 任务；重复提交返回 `409`。

### 2.3 `temp_media`（临时播放/下载文件登记与清理）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | TEXT PK | `playback_id`（播放）或 `download_id`（下载） |
| `kind` | TEXT | `playback` / `download` |
| `task_id` | TEXT | 生成该文件的后台任务 ID |
| `channel_id` / `start_time` / `end_time` | TEXT | 通道与时间段 |
| `file_path` | TEXT | 相对 `data/` 的路径（`playback/<id>.mp4` / `downloads/<id>.mp4`） |
| `filename` | TEXT | 原文件下载文件名（如 `nvr_<channel>_<start>_<end>.mp4`） |
| `size_bytes` / `duration_sec` | NUMBER | 原始文件大小/时长 |
| `source_codec` | TEXT | 原始视频编码（如 `hevc` / `h264`） |
| `created_at` / `expires_at` | TEXT | 创建时间/过期时间（UTC RFC3339） |
| `deleted_at` / `delete_reason` | TEXT | 清理时间/原因（`ended` / `deleted` / `download_completed` / `expired` / `missing` / `task_failed` / `cancelled`） |

## 3. 接口契约

通用约定：
- 时间参数均为带时区 RFC3339（如 `2026-12-28T03:02:59Z` 或 `2026-12-28T11:02:59+08:00`）；后端统一转 UTC。
- 错误响应：`{"detail": "中文错误信息"}`。参数/校验错误 `400`；MiBeeNvr 未配置 `503`；MiBeeNvr 上游/网络错误 `502`；资源/临时文件不存在或已清理 `404`；已有扫描任务 `409`；上传/下载过大等由具体接口说明。
- 任务通用结构（同现有 `/api/tasks/{id}`）：`{id,type,status,progress,message,video_id,params,result,error,created_at,started_at,finished_at}`；`status` 新增 `cancelled`（扫描取消）。
- 任务类型新增：`activity_scan`（人形活动扫描）、`activity_playback`（活动片段播放拉取）、`nvr_download`（时间段下载）；`GET /api/tasks?type=` 已支持。

### 3.1 配置与限制

`GET /api/activity/config`（无需 MiBeeNvr 配置）

```json
{
  "activity": {
    "sample_fps": 1.0,
    "merge_gap_sec": 30.0,
    "chunk_sec": 300,
    "scan_max_hours": 24,
    "scan_max_sec": 86400,
    "playback_max_sec": 600,
    "playback_ttl_sec": 300,
    "download_max_sec": 600,
    "download_max_mb": 200,
    "download_max_bytes": 209715200,
    "download_ttl_sec": 600,
    "transcode": false,
    "traffic": "MiBeeNvr GB28181 (VPS 47.116.199.150, 本机隧道 127.0.0.1:19090)；不调用乐橙云"
  }
}
```

`GET /api/config` 同样包含顶层 `activity` 字段（值同上），以及原有 `gb28181`、`defaults` 等。

### 3.2 人形活动扫描

`POST /api/activity/scans`（`202`）

请求体：

```json
{
  "channel_id": "34020000001310000001",
  "start": "2026-12-28T03:02:59Z",
  "end": "2026-12-28T03:03:19Z"
}
```

- 扫描范围 ≤ `ACTIVITY_SCAN_MAX_HOURS`（最大 24 小时）；超出返回 `400`：
  `单次扫描时间范围不能超过 24 小时（当前 X 小时），请缩小时间范围后分多次扫描`。
- 固定 1fps、不接收采样率/阈值覆盖；模型/阈值沿用 `.env` 默认配置。
- 已有 `queued/running` 扫描任务时返回 `409`。

响应：

```json
{
  "task": {"id": "…", "type": "activity_scan", "status": "queued", "progress": 0, "…": "…"},
  "task_id": "…",
  "status": "queued",
  "params": {
    "channel_id": "34020000001310000001",
    "start": "2026-12-28T03:02:59Z",
    "end": "2026-12-28T03:03:19Z",
    "chunk_sec": 60,
    "sample_fps": 1.0,
    "confidence_threshold": 0.35,
    "iou_threshold": 0.45,
    "input_size": 640
  }
}
```

`GET /api/activity/scans/{task_id}`（扫描任务状态/进度/分块/覆盖范围，供轮询）

```json
{
  "task": {"id": "…", "type": "activity_scan", "status": "running", "progress": 41, "message": "…", "error": null, "…": "…"},
  "chunks": [
    {
      "id": 1, "task_id": "…", "channel_id": "34020000001310000001",
      "window_start": "2026-12-28T03:02:59Z", "window_end": "2026-12-28T03:03:59Z",
      "status": "succeeded", "reused": false,
      "recordings_total": 1, "frames_total": 60, "frames_with_person": 13,
      "segments_count": 1, "sample_fps": 1.0, "error": null,
      "created_at": "…", "updated_at": "…"
    }
  ],
  "coverage": {
    "covered_seconds": 20.0, "total_seconds": 20.0, "covered_percent": 100.0,
    "intervals": [{"start": "2026-12-28T03:02:59Z", "end": "2026-12-28T03:03:19Z"}]
  },
  "progress": 41, "message": "…", "error": null
}
```

`GET /api/activity/scans?limit=20`：最近扫描任务列表 `{items: [任务…]}`（按创建倒序）。

`POST /api/activity/scans/{task_id}/cancel`（`200`）

```json
{"task_id": "…", "status": "running", "cancel_requested": true, "message": "已请求取消，将在当前分块/拉取安全停止后结束"}
```

- 取消在当前分块拉取轮询/分块边界生效：停止上游拉取（BYE/停止拉取）、删除已下载临时文件、清理本次已下载的 VPS 录像；当前与未开始分块标记 `cancelled`（`error="用户取消"`），已完成分块与已发现的片段保留；任务最终 `status="cancelled"`、`error="用户取消扫描"`、`result.cancelled=true`。
- 任务已结束返回 `cancel_requested: false`。

扫描任务成功 `result` 关键字段：

```json
{
  "channel_id": "34020000001310000001",
  "channel_name": "成品仓2",
  "camera_id": "gb-34020000001310000001",
  "start": "2026-12-28T03:02:59Z",
  "end": "2026-12-28T03:03:19Z",
  "sample_fps": 1.0, "merge_gap_sec": 30.0,
  "confidence_threshold": 0.35, "chunk_sec": 60,
  "chunks_total": 1, "chunks_reused": 0, "chunks_scanned": 1,
  "reused": false,
  "recordings_total": 1, "frames_total": 20, "frames_with_person": 13,
  "segments_found": 1,
  "segments": [ /* 结构同 3.3 活动片段 */ ],
  "coverage": {"covered_seconds": 20.0, "total_seconds": 20.0, "covered_percent": 100.0, "intervals": []},
  "cancelled": false, "progress": 99,
  "message": "扫描完成：新扫描 1 块、复用 0 块，发现 1 个活动片段"
}
```

全命中缓存时：`chunks_scanned=0, reused=true`，`message` 为“全部 N 个分块命中已有扫描覆盖（复用缓存，未重新拉流）…”，不访问 VPS，`segments[].reused=true`。

### 3.3 查询活动时间段

`GET /api/activity/segments`

查询参数（三选一）：
- `channel_id`（必填）+ `start` & `end`（RFC3339，最多 31 天）；
- `channel_id` + `date=YYYY-MM-DD`（单日，配合 `tz_offset`，默认 `+08:00`）；
- `channel_id` + `start_date` & `end_date`（含首尾的自然日多天，配合 `tz_offset`）；
- 若只传 `channel_id`：默认最近 24 小时。

响应：

```json
{
  "channel_id": "34020000001310000001",
  "start": "2026-12-28T03:02:59Z",
  "end": "2026-12-28T03:03:19Z",
  "count": 1,
  "segments": [
    {
      "id": 12,
      "channel_id": "34020000001310000001",
      "start_time": "2026-12-28T03:02:59Z",
      "end_time": "2026-12-28T03:03:19Z",
      "duration_sec": 20.0,
      "max_persons": 2,
      "avg_persons": 1.3,
      "max_confidence": 0.91,
      "avg_confidence": 0.76,
      "samples": 13,
      "sample_fps": 1.0,
      "model_name": "YOLO11n ONNX (COCO, person)",
      "source_task_id": "…",
      "reused": false,
      "created_at": "…",
      "updated_at": "…"
    }
  ],
  "coverage": {
    "covered_seconds": 20.0, "total_seconds": 20.0, "covered_percent": 100.0,
    "intervals": [{"start": "2026-12-28T03:02:59Z", "end": "2026-12-28T03:03:19Z"}]
  }
}
```

### 3.4 活动片段浏览器播放（原样 H.265，不转码）

`POST /api/activity/play`（`202`）

```json
{
  "channel_id": "34020000001310000001",
  "start": "2026-12-28T03:02:59Z",
  "end": "2026-12-28T03:03:19Z"
}
```

- 请求跨度 >24 小时 → `400`；结束时间不晚于开始时间 → `400`。
- 超过 `PLAYBACK_MAX_SEC`（默认 600 秒 / 10 分钟）时：从 `start` 截断为 600 秒，响应 `clamped: true` 且 `notice` 给出中文提示（例如 `所选片段时长 1800 秒超过单次播放上限 600 秒（10 分钟），仅拉取开始起 600 秒`）。
- 视频原样拉取（MiBeeNvr 单路 playback 拉取 → 下载原始录制片段 → 立即删除 VPS 本次录像并复核）；不做 H.264 转码。若一次拉取产生多个片段，用 `ffmpeg -c copy` 合并（不转码）。

响应：

```json
{
  "task": {"id": "…", "type": "activity_playback", "status": "queued", "…": "…"},
  "task_id": "…",
  "status": "queued",
  "playback_sec": 20.0,
  "clamped": false,
  "notice": null,
  "params": {
    "channel_id": "…", "requested_start": "…", "requested_end": "…",
    "start": "…", "end": "…", "duration_sec": 20.0,
    "clamped": false, "playback_max_sec": 600, "notice": null
  }
}
```

轮询 `GET /api/tasks/{task_id}`，成功 `result`：

```json
{
  "playback_id": "…",
  "channel_id": "34020000001310000001",
  "channel_name": "成品仓2",
  "camera_id": "gb-34020000001310000001",
  "requested_start": "…", "requested_end": "…",
  "start": "…", "end": "…",
  "duration_sec": 20.0, "width": 1920, "height": 1080,
  "video_codec": "hevc",
  "size_bytes": 1234567,
  "filename": "nvr_34020000001310000001_20261228T030259Z_20261228T030319Z.mp4",
  "clamped": false, "notice": null,
  "transcoded": false,
  "file_url": "/api/activity/play/{playback_id}/file",
  "download_url": "/api/activity/play/{playback_id}/download",
  "delete_url": "/api/activity/play/{playback_id}",
  "expires_at": "2026-12-28T08:00:00Z",
  "ttl_sec": 300,
  "frames_seen": 40,
  "recordings_found": 1,
  "recordings": [{"recording_id": "…", "vps_deleted": true}],
  "vps_deleted": true,
  "warnings": []
}
```

播放/下载文件接口：
- `GET /api/activity/play/{playback_id}/file`：`200`/`206`（支持 `Range`，`Accept-Ranges: bytes`），`Content-Type: video/mp4`，`Content-Disposition: inline`，返回原始文件字节。文件不存在/已清理/已过期 → `404`（`播放文件已清理…` / `文件已过期并自动清理，请重新拉取`）。
- `GET /api/activity/play/{playback_id}/download`：同文件附件下载（`Content-Disposition: attachment`），保留到 TTL/显式 DELETE。
- `DELETE /api/activity/play/{playback_id}`：播放结束/关闭回调，删除临时文件并标记 `delete_reason=ended`；返回 `{id, kind:"playback", deleted, file_removed, already_deleted, delete_reason, deleted_at}`；未知 ID → `404`；已删除幂等 `already_deleted=true`。

浏览器播放建议（小美接入）：
1. 点击活动段 → `POST /api/activity/play` → 轮询 `GET /api/tasks/{task_id}`；
2. 成功后 `<video controls src={result.file_url}>`（建议 `preload="metadata"`、`playsinline`）；
3. 监听 `video` 的 `error` 事件：若 `video.error.code` 为 3/4（DECODE/SRC_NOT_SUPPORTED，常见于浏览器不支持 H.265/HEVC），显示明确中文提示，并提供 `result.download_url` 的“下载该文件（原始 MP4，不转码）”按钮；
4. 监听 `ended`、页面关闭/切换片段时调用 `DELETE result.delete_url`；服务端 TTL 清理线程兜底（`PLAYBACK_TTL_SEC`，默认 300 秒）。不得假设服务端会转码为 H.264。

### 3.5 任意时间段下载

`POST /api/gb28181/channels/{channel_id}/download`（`202`）

```json
{"start": "2026-12-28T03:02:59Z", "end": "2026-12-28T03:03:19Z"}
```

- 校验通道 ID、RFC3339、`end > start`；`duration > DOWNLOAD_MAX_SEC` → `400`：
  `下载时长 X 秒超过单次上限 600 秒（10 分钟），请缩短时间段后重试`。
- 后台任务先查询设备侧 `records` 确认该时间段有 NVR 录像（无录像则任务失败：`所选时间段内 NVR 没有已保存录像（请确认通道与起止时间，或先使用“查询 NVR 录像”查看可用录像范围）`），再经 MiBeeNvr 单路 playback 拉取原始 MP4；原始文件大小超过 `DOWNLOAD_MAX_MB` → 拒绝并清理 VPS 本次录像；超过 10 分钟不截断而是拒绝。
- 不转码；返回原始 MP4 文件。

响应：

```json
{
  "task": {"id": "…", "type": "nvr_download", "status": "queued", "…": "…"},
  "task_id": "…",
  "status": "queued",
  "max_download_sec": 600,
  "max_download_mb": 200,
  "params": {"channel_id": "…", "start": "…", "end": "…", "duration_sec": 20.0, "download_max_sec": 600, "download_max_mb": 200}
}
```

成功 `result`：

```json
{
  "download_id": "…",
  "channel_id": "34020000001310000001",
  "channel_name": "成品仓2",
  "camera_id": "gb-34020000001310000001",
  "start": "…", "end": "…",
  "requested_duration_sec": 20.0, "duration_sec": 20.0,
  "width": 1920, "height": 1080, "video_codec": "hevc",
  "size_bytes": 1234567,
  "filename": "nvr_34020000001310000001_20261228T030259Z_20261228T030319Z.mp4",
  "nvr_records": 1,
  "transcoded": false,
  "download_url": "/api/gb28181/downloads/{download_id}/file",
  "delete_url": "/api/gb28181/downloads/{download_id}",
  "expires_at": "2026-12-28T08:10:00Z",
  "ttl_sec": 600,
  "frames_seen": 40,
  "recordings_found": 1,
  "recordings": [{"recording_id": "…", "vps_deleted": true}],
  "vps_deleted": true,
  "warnings": []
}
```

文件接口与清理：
- `GET /api/gb28181/downloads/{download_id}/file`：`Content-Disposition: attachment; filename="<filename>"`、`Content-Type: video/mp4`，支持 `Range`。**非 Range 的完整 GET** 在响应发送完成后自动删除本地临时文件并标记 `delete_reason=download_completed`；带 `Range` 的请求不立即删除（保留至 TTL/显式 DELETE 以支持续传）。文件不存在/已清理 → `404`。
- `DELETE /api/gb28181/downloads/{download_id}`：取消/主动清理，删除本地临时文件并标记 `delete_reason=cancelled`。
- 服务端清理线程每 `CLEANUP_INTERVAL_SEC` 删除过期记录与文件（`delete_reason=expired`）；取消/失败/闲置均由 TTL 兜底；服务启动时也会执行一次清理并清理遗留 `data/tmp/{activity_,play_,down_,nvr_}*` 临时目录。
- VPS 侧：每个录制片段下载完成后立即调用 MiBeeNvr 删除并校验 404 + SSH 确认文件不存在；删除失败时任务失败并清理本地临时文件，不静默成功。

## 4. 流程与状态说明

### 4.1 活动扫描任务流程
1. 归一化：`channel_id` + `start/end`（≤24h），固定 `1fps`。
2. 覆盖计算：读取该通道 `succeeded` 分块 → 合并覆盖区间 → 已覆盖区间记 `reused` 分块；未覆盖区间按 `chunk_sec` 切 `pending` 分块（写入 `activity_scan_chunks`）。
3. 若全部命中缓存：直接成功，不访问 VPS，将区间内已有片段 `reused=1`。
4. 分块流水线（单路 fetch 串行 + 单后处理 worker 与下一块 fetch 重叠）：
   - 待扫描范围开始前一次查询 `records`（预查询失败回退逐块查询）；分块与录像无重叠 → 分块成功（0 帧/0 段，计入已覆盖）；
   - **阶段 1（持 `pipeline.operation_lock` / 唯一单路 fetch）**：单路 playback 拉取窗口（超时动态按 `窗口 + MARGIN`，受 MAX 上限约束）→ 等待新录制落盘 → 登记该分块新录制归属；结束即释放单路锁供下一块开始 fetch（不并发两个 fetch、不并行多通道）；
   - **阶段 2（单一后台 worker，不持 fetch 锁，与下一块 fetch 并行）**：下载原始片段 → 每片段**立即调用 MiBeeNvr API 删除 VPS 录像并复核 404** → 单块多片段的 VPS 文件 SSH 复核合并为一次批量调用（残留时批量兜底删除并复核）→ 原始片段 1fps 抽帧 → 本地人形检测 → 合并段并写库（跨分块 ≤30 秒间隔也合并）；
   - **覆盖写入时机**：只有后处理（抽帧/检测/合并写库）全部完成后才把该分块标记 `succeeded` 并计入覆盖/续扫缓存；`running`/已 fetch 未处理后处理的崩溃或取消不会被当成已覆盖；
   - **资源/队列约束**：`Semaphore(2)` 限制最多 2 个已 fetch 未完成后处理的分块（1 个 worker 处理 + 1 个当前 fetch）；后台 worker 顺序处理保证活动段合并顺序稳定、无重复写入；单个临时目录 `data/tmp/activity_<task8>_<chunk>` 独立归属，分块结束（成功/失败/取消）立即删除；不写入 `data/videos/`，不产生 video 记录；
   - **结果可观测**：任务 `result.pipeline = {overlap:true, fetch_concurrency:1, post_workers:1}`、`result.wall_sec`、`result.chunk_timings[]`（每块 `fetch_sec/download_sec/delete_sec/ssh_verify_sec/post_sec` 与相对时间线 `fetch_start/fetch_end/download_start/download_end/post_start/post_end`，可用于验证 fetch 与下载/后处理重叠）；
   - 用户播放/下载请求仍通过 `operation_lock` 与单路 fetch 互斥排队；后台 worker 仅执行 HTTP 下载/删除/本地后处理，不占用 30000 拉流端口。
5. 任务成功/失败/取消写 `tasks`、`result`、`error`；分块状态实时写库，支持轮询与断点续扫。
6. 失败：失败分块 `failed` 记录中文错误；后续分块 `cancelled`（`前序分块失败，扫描中止`）；任务 `failed`。后台后处理失败会中止当前 fetch 并清理该 fetch 新建的 VPS 录像；产物下载/删除阶段失败会清理本次全部待下载/已下载录像并批量 SSH 复核、删除本地临时文件。已入队但未处理的分块在取消/中止时也会清理其 VPS 录像并标记 `cancelled`。
7. 取消：`cancel_requested` 在拉取轮询、下载/抽帧/检测帧循环中生效；停止活动拉取（DELETE→BYE）、清理本次新建/未处理 VPS 录像并批量复核、删除后台队列与本地临时文件；已完成分块保留用于续扫，当前/未完成分块 `cancelled`；任务 `cancelled`。

### 4.2 播放任务流程
1. `POST /api/activity/play` → 校验/截断 → `activity_playback` 任务（`queued`）。
2. 持全局 NVR 操作锁：读取通道 → 单路 playback 拉取 → 下载原始片段 → 删除 VPS 录像并复核（失败则任务失败）。
3. `ffmpeg` 仅探测元数据/编码（`probe_video` / `probe_video_codec`），**不转码**；必要时多片段 `-c copy` 合并。原文件移动到 `data/playback/<playback_id>.mp4`，登记 `temp_media`（TTL=`PLAYBACK_TTL_SEC`）。
4. 返回 `file_url`/`download_url`/`delete_url`；浏览器播放/下载；播放结束/关闭 → DELETE；闲置超时 → 清理线程/TTL 删除。

### 4.3 下载任务流程
1. `POST /api/gb28181/channels/{id}/download` → 时长/参数校验（>10 分钟 400）→ `nvr_download` 任务。
2. 持全局 NVR 操作锁：读取通道 → 查询 `records` 校验范围（无录像失败）→ 单路 playback 拉取 → 下载原始片段（大小上限保护，超限拒绝并删除 VPS 本次录像）→ 删除 VPS 录像并复核。
3. 不转码，原文件移动到 `data/downloads/<download_id>.mp4`，登记 `temp_media`（TTL=`DOWNLOAD_TTL_SEC`）。
4. 返回 `download_url`；前端跳转/触发下载；完整 GET 完成后立即删除本地临时文件；Range/取消/失败走 TTL 或 DELETE。

## 5. 存储策略与清理边界

- `data/videos/`：本功能不写入任何文件、不新增 `videos` 记录；`/api/storage` 的 1GB 上限统计不受影响；现有本地导入/分析/GB28181 录制/NVR 历史拉取行为保持不变。
- `data/playback/`、`data/downloads/`：仅存放本次临时原始文件，受 `temp_media` 管理；清理后文件删除、记录标记 `deleted_at/delete_reason`（保留审计信息，不再可访问）。
- `data/tmp/`：`activity_*`、`play_*`、`down_*`、`nvr_*` 为任务临时目录，任务结束即删，异常遗留由启动/定时清理（超过 TTL/3600 秒）。
- VPS：每次新拉取产生的录制片段在本地下载成功后立即删除并复核（API 404 + SSH 文件不存在）；超限/下载失败也会尝试删除本次拉取产生的 VPS 录像；失败不静默。
- `.gitignore` 已忽略 `data/`，临时文件/截图不进入仓库。

## 6. 错误与排障

| 现象/HTTP | 含义与处理 |
| --- | --- |
| `400 单次扫描时间范围不能超过 24 小时…` | 缩小扫描范围，分多次扫描（已完成分块会复用） |
| `400 下载时长 X 秒超过单次上限 600 秒（10 分钟）…` | 缩短下载起止时间；超过 10 分钟不会截断下载 |
| `409 已有扫描任务正在进行（…）…` | 等待当前扫描完成或调用 cancel 接口后再提交 |
| `503 未配置 MiBeeNvr 接口…` | 在 `.env` 配置 `MIBEENVR_*` 并确认 SSH 隧道/服务重启 |
| `502 连接 MiBeeNvr 超时/启动 NVR 录像回放失败…` | 检查 SSH 隧道 `127.0.0.1:19090`、MiBeeNvr 状态、设备在线；稍后重试（已成功分块会复用） |
| 扫描任务失败 `等待 X 秒后仍为 0 帧…` | 该时间窗无媒体/设备未推流/被 MiBeeNvr 回收；确认 `records` 查询范围后重试 |
| 播放 `0 帧` 或 `未在 MiBeeNvr 录制列表中发现新的可下载片段` | 同现有 NVR 历史拉取排障：确认通道在线、时间窗口在 `records` 返回范围内、VPS MiBeeNvr 回放/下载正常 |
| 浏览器视频无法播放（`error.code=3/4`） | H.265/HEVC 浏览器不支持；点击“下载该文件（原始 MP4，不转码）”用 VLC/PotPlayer 等本地播放器打开（服务端不转码） |
| 播放文件 404 `已清理/已过期` | TTL 到期或已 DELETE；重新点击活动段拉取 |
| 下载任务失败 `所选时间段内 NVR 没有已保存录像` | 先用 `GET /api/gb28181/channels/{id}/records?start=&end=` 查看可用录像范围 |
| 下载失败 `超过大小上限（X MB）` | 缩短时间段或调高 `DOWNLOAD_MAX_MB`（不超过 2048） |
| 下载失败 `删除 MiBeeNvr 服务端录像失败` | VPS 录像删除/复核失败（任务不静默）；检查 MiBeeNvr API/SSH，确认 VPS 无残留后重试 |

## 7. 最小页面 DOM 约定（当前实现，供 UI 重做参考）

独立区块 `#activityCard`（与现有 `#gbCard`/`#videosCard` 不耦合）：
- 通道/时间：`#actChannel`、`#actStart`、`#actEnd`、`#actUseLastHour`
- 扫描/进度/取消：`#actScan`、`#actScanCancel`、`#actScanStatus`、`#actProgressWrap`、`#actProgressBar`、`#actProgressText`、`#actLoadSegments`
- 活动段列表：`#actSegmentsWrap`、`#actSegmentsBody`（每行按钮 `data-act="play"` / `data-act="download-seg"`，`data-index` 对应 `state.actSegments`）
- 播放器：`#actPlayerWrap`、`#actPlayerInfo`、`<video id="actPlayer" controls preload="metadata" playsinline>`、`#actPlayerError`、`#actPlayerDownloadLink`、`#actPlayerClose`
- 下载：`#actDownloadWrap`、`#actDlStart`、`#actDlEnd`、`#actDlLimits`、`#actDlBtn`、`#actDlStatus`、`#actDlLink`
- 无乐橙说明：`#actTrafficNote`、`#actBanner`
- 样式前缀：`.activity-player`、`#activityCard` 范围；无外部 CDN。

## 8. item 65 性能实测与多路并行评估（2026-12-29）

### 8.1 超时截断修复与大分块
- 旧任务 `6d7d368e`（60 块 × 60s）每块 VPS 日志 `fetch started`→`BYE sent` 约 45.08s，与本地固定 `MIBEENVR_HISTORY_TIMEOUT_SEC=45` 一致，每块仅 44 帧（缺少末尾约 16s）；不是 MiBeeNvr 硬限制（站端：无媒体 30s 回收、流结束后静默约 12–15s 判定结束、stall_watchdog 90s）。
- 默认动态超时：`MIBEENVR_HISTORY_TIMEOUT_SEC=0` → `min(窗口 + MARGIN(30s), MAX(1800s))`；显式 `>0` 保持固定超时兼容。所有回放/下载/扫描/历史拉取结果返回 `timeout_sec`。
- 默认 `ACTIVITY_CHUNK_SEC=300`（2–600 可配，扫描≤24h 不变）；扫描前一次 `records` 预查询整段索引；单块多片段 API 立即删除 + 一次 SSH 批量复核。保留缓存复用/断点续扫/进度/取消/合并。
- 真实短扫描（通道 `34020000001310000001`）：
  - 60s 块（03:05:00–03:06:00Z，task `21d08388`）：`frames_total=60`、人形 6、覆盖 100%；耗时分解：预查询+POST 0.4s、fetch 75.7s、落盘等待 0.1s、2 片段下载+API 删除 18.1s、批 SSH 复核+抽帧/检测/写库约 9.5s，总 104s。
  - 300s 块（03:00:00–03:05:00Z，task `8e793e7d`）：`frames_total=296`（≈300，无截断）、人形 144、活动段 03:01:17–03:04:56（219s，最大 2 人）、覆盖 100%；耗时分解：预查询+POST 0.6s、fetch 315.1s（VPS 4501 帧）、落盘等待 0.04s、10 片段下载+API 删除 92.1s、批 SSH 复核+抽帧/检测/写库 28s，总 437s。
  - 推算单路 1h 完整扫描（C 实施前串行基线）：300s 块约 87 分钟；60s 块约 104 分钟（旧 45s 截断 65 分钟但每 60s 漏约 16s）。约 2s/分钟为抽帧+检测，非瓶颈；瓶颈为设备实时取流（约 1x，每块+约 15s MiBeeNvr 尾部）与 SSH 隧道下载（约 0.41–0.46 MB/s）。C 流水线重叠实施后同口径约 65 分钟，见 8.4。

### 8.2 Playback 与 Download 对照（同一 3 分钟窗口 03:00:00–03:03:00Z，1280×720 H.265，有人）
| 指标 | Playback | Download |
| --- | --- | --- |
| POST 返回 | 0.097s | 0.123s |
| fetch 墙钟（POST→active=false） | 195.42s（+15.4s 尾部，2701 帧） | 195.50s（2701 帧） |
| 新录制片段/字节 | 6 段 / 23,171,367 字节 | 6 段 / 23,171,367 字节（逐段相同） |
| 本地合并/解码 | 177.88s（ffmpeg Duration）/ 2701 帧可解码（rc=0，5 条边界 DTS 提示），1041.47 kbps | 相同 |
| 下载+删除 | 56.59s（约 0.41 MB/s） | 56.90s |
| 总墙钟（POST→本地合并文件就绪） | 252.40s（0.705× 实时；fetch 段 0.91×） | 252.84s（0.704×；fetch 段 0.91×） |
| VPS MiBeeNvr 资源 | CPU 4.15s / 4.2min；RSS 72–76MB；memory.peak 261MB 未变 | CPU 4.18s；RSS 72MB |

结论：该 DH-NVR808-64-HDS2 的 `s=Download` 不产生超实时速度，耗时/字节/帧数与 Playback 一致；活动扫描本来就是每块先下载到本地再抽帧/检测，瓶颈在取流阶段，不在本地检测；不建议扫描改用 download 模式。

### 8.3 多路并行评估（未改 VPS 配置/端口/安全组）
- MiBeeNvr 源码（`D:/PI/mibee-nvr-fix/src/gb28181-go`）：`PortManager` 每个 INVITE 会话独占一个端口（无 SO_REUSEPORT/同端口多路复用，各会话独立 TCP 监听与 SSRC），`playbacks`/`playbackSessions` 按 channelID 管理；同通道新拉取会 `StopPlayback` 替换旧拉取，不能同通道并发；不同通道并发受端口池数量限制。
- 当前配置实测：CH1 playback 启动后立即启动 CH2 playback → CH2 返回 HTTP 502 `failed to allocate port: gb28181: no available RTP ports`，日志 `GB28181 playback start failed`；`ss` 仅见端口 30000 单条来自 `120.196.153.210` 的连接；CH1 不受影响。同通道第二次 playback 被接受并替换首个（BYE/session stopped 第一路后新建第二路）。清理后 `recordings total=0`、无 mp4、30000 无连接、`recording_enabled=false`。
- 设备：Dahua DH-NVR808-64-HDS2（64 路/8 盘位）；同系列公开规格（808-16-HDS2、808-64-HDS3/I）标注最大 16 路同时回放、解码 16×1080P/32×720P（64-HDS2 精确 datasheet 未取到，按同系列推断；GB28181 并发会话需端口放开后实测）。实测单路 720p H.265 码率约 1.04 Mbps；N 路需 N×1.04 Mbps 设备上行 + VPS→本机同量级下行（隧道单流约 0.41 MB/s≈3.3 Mbps）。
- 容量：VPS 2C/1.6G（约 600MB 可用；MiBeeNvr `MemoryMax=400M`、`GOMEMLIMIT=256MiB`、单流 RSS 约 70–76MB、峰值 261MB、磁盘 22GB 空闲）；2–3 路 CPU/内存余量可接受，5 路需监控 400M 上限与临时磁盘（每路 5min 块约 42MB），10 路风险高、不建议。本机 6 核，10 路 ×1fps×约 35ms≈0.35 核理论推理（另加 ffmpeg/下载），CPU 非首要瓶颈；共享 SSH 隧道带宽与 VPS 内存/公网带宽/设备并发能力是限制。
- 需老板批准的改动（**item 66 结论：老板决定暂不做实时/辅码流/扩端口，优先单路提速**，以下均未执行）：① VPS `gb28181.port_range` 扩为 `30000-(30000+N-1)` 并低峰重启 mibee-nvr（`media_transport=tcp-passive`、`auto-INVITE=0`、`stall_watchdog=90s` 不变）；② 阿里云安全组入站放行 TCP `30000-(30000+N-1)`（建议限制源 IP `120.196.153.210/32`）；③ 本机应用全局 `operation_lock` 改为可配置 N 并发信号量 + 按通道锁并补测试；④ 放开后做 2–3 路真实并发验证再决定是否扩到 5 路。
- 建议：先 2 路，观察后最多 3 路（对应 TCP 30000-30001 / 30000-30002）；仅并行不同通道。单通道 1h 扫描约 87 分钟；并行只让 N 个通道在约 87–100 分钟内同时完成，不会把单通道 1h 变成 1h/N；同通道分块并行不可行（MiBeeNvr 单通道仅保留一个 fetch）。

### 8.4 方案 C：下载/分析流水线重叠（已实施，2026-12-29）

**实现**
- 阶段 1（持 `pipeline.operation_lock`）：`pipeline.fetch_nvr_window_records` 只做单路 playback 启动/轮询/等待新录制落盘并登记归属；结束即释放锁，下一块可立即开始唯一单路 fetch（`fetch_concurrency=1`，不并发两个 fetch）。
- 阶段 2（单一后台 worker，不持 fetch 锁）：`pipeline.download_nvr_recordings` 逐片段下载→`DELETE /api/recordings/{id}`+404 复核→整块批量 SSH 复核；随后 `concat_original_files`→1fps 抽帧→本地人形检测→`merge_activity_segment` 跨块合并写库→`activity_scan_chunks.status=succeeded`。`Semaphore(2)` 限制最多 2 个已 fetch 未完成后处理的分块；worker 顺序处理，写库顺序稳定无重复段。
- 覆盖/恢复语义：仅后处理完成后才标记 `succeeded`；`running`/已 fetch 未处理遇到取消、失败、进程重启（`recover_interrupted_tasks`：running→failed、pending→cancelled）均不计覆盖，下次扫描重扫。取消在 fetch 轮询、下载片段边界、抽帧/检测帧循环生效；失败/取消/超时会清理活动会话、本次新建/未下载的 VPS 录像（API 删除 + 批量 SSH 复核）、已下载本地临时文件与后台队列，临时目录 `data/tmp/activity_<task8>_<chunk>` 结束即删。
- `result` 新增：`pipeline={overlap:true,fetch_concurrency:1,post_workers:1}`、`wall_sec`、`chunk_timings[]`（每块 `fetch_sec/fetch_timeout_sec/fetch_frames_seen/download_sec/delete_sec/ssh_verify_sec/post_sec` 及相对时间线 `fetch_start/fetch_end/download_start/download_end/post_start/post_end`）。

**真实短测（默认配置：chunk=300s、timeout=0/margin=30/max=1800；通道 `34020000001310000001`，窗口 `2026-12-28T03:06:00Z~03:13:00Z`，420s）**
- 任务 `5784fd473a164257ab95b20d0eb59f4e`：`succeeded`，`wall_sec=502.469s`（1.196× 实时），覆盖 420/420s=100%，两块 succeeded；`frames_total=416`（297+119，99.0%，无截断），`frames_with_person=204`；3 段：58s/max2/0.9181、102s/max3/0.9005、59s/max2/0.9102。

| 块 | 窗口 | fetch（timeout） | 下载/API删除/SSH复核 | 后处理 | 帧/人形 |
| --- | --- | --- | --- | --- | --- |
| 1 | 03:06–03:11 | 315.469s（330s） | 91.546s / 1.217s / 1.750s（10 片段 38,603,271B） | 24.500s（410.328→434.828s） | 297/154 |
| 2 | 03:11–03:13 | 135.875s（150s） | 36.047s / 0.594s / 1.437s（4 片段 15,524,988B） | 12.828s（489.594→502.422s） | 119/50 |

- 重叠：块 2 fetch 于 `t=315.469s`（块 1 下载开始同一时刻）启动至 `t=451.344s`；块 1 下载+删除+SSH复核+后处理 119.36s 完全被块 2 fetch 隐藏。顺序总和 616.265s vs 实际 502.469s，节省 113.8s（18.5%）。
- 1h 推算：12×300s 块 `12×315.5≈3786s` + 最后一块下载/后处理约 120s + 准备约 2s ≈ **65.2 分钟（≈1.09× 实时）**；60s 块约 60×75.5+28 ≈ 76 分钟。不可低于 60min 物理下限（设备 1× 实时 + MiBeeNvr 约 15s/块结束尾部）；多通道并行仍需另行批准扩端口/安全组。
- 清理确认：任务后 VPS `recordings total=0`、无 mp4、30000 无连接、`recording_enabled=false`、`mibee-nvr.yaml` SHA-256 前后一致（未改端口/transport/auto-invite/NVR 配置）；本地 `data/tmp` 无残留、`/api/storage` 82,534,606B/1GB（7.7%）不变；8000 常驻 health=ok；无乐橙请求。
- 自动化测试：`tests/test_activity_api.py` 新增流水线重叠/锁释放、后处理中断不覆盖+续扫、超时 0 帧清理、多片段下载失败/取消清理 VPS 与本地临时文件；历史全量 `99 passed, 3 skipped`（2026-12-29 时点；最新全量测试数见 `docs/VERIFICATION.md` 6.13）。

### 8.5 大华直连通道全量映射与 1 小时直连扫描（2026-12-31，item 72）

- 映射 API：`GET /api/dahua/mappings`（当前映射/未映射、NVR 通道名与编号、重名与未匹配警告）、`POST /api/dahua/mappings/auto`（保留已有映射 + 按 NVR 通道名顺序对齐批量补齐，写 `.env` 并热加载）、`PUT /api/dahua/mappings`（手动编辑保存，拒绝重复通道号）。按名称匹配支持重名通道顺序对齐与 GBK/UTF-8 乱码还原；无法唯一匹配保持未映射并报告。
- 活动扫描 `source=auto`：显式 `dahua_channel` 优先；未指定 `nvr_id` 时按配置顺序查找映射了该 `channel_id` 的 NVR；直连分支每块记录 `fetch_sec/download_sec/remux_sec/extract_sec/detect_sec/merge_sec/post_sec`。
- 真实 1 小时直连扫描（通道 `34020000001310000001` 成品仓2 → NVR 通道 0，窗口 `2026-12-30T13:00:00Z ~ 14:00:00Z`，12 块 × 300s）实测结果、清理与合规证据见 `docs/VERIFICATION.md` 6.13；全程不经过 VPS 媒体端口、不产生 VPS 录像。
