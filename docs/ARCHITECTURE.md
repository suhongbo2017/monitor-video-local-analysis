# 架构说明（监控视频分析 v2.1：本地视频 + GB28181 国标 + 大华 NetSDK 局域网直连）

> 文档导航：[README](../README.md) · [架构说明](ARCHITECTURE.md) · [API 文档](API_NVR_ACTIVITY_PLAYBACK.md) · [使用方式](USAGE.md) · [真实验证记录](VERIFICATION.md) · [已知限制与故障排查](TROUBLESHOOTING.md) · [变更记录](CHANGELOG.md)

## 1. 总览

单进程 FastAPI 应用；HTTP 请求只做校验、短查询与任务提交，耗时任务进入线程池后台执行。
视频来源与读取通道（2026-12-29 起新增局域网大华 NetSDK 直连）：

1. 本地视频上传 / 受控本地路径导入 + 本地人形检测；
2. **大华 NetSDK 局域网直连（优先快速回放）**：`dhnetsdk.dll`（官方 General NetSDK ABI / C# Demo）→ `CLIENT_InitEx` → `CLIENT_LoginEx2` → `CLIENT_SetDeviceMode(RECORD_STREAM_TYPE)` → `CLIENT_QueryRecordFile` 查询 → `CLIENT_DownloadByTimeEx` 直连下载 `.dav` → `CLIENT_StopDownload` → ffmpeg `dhav` 无损转封装 MP4（`-c:v copy`）→ 登记 `source=dahua_netsdk` → 同一人形检测流水线；不经过 VPS/SSH/GB28181 实时回放；
3. GB28181 国标（无局域网直连时的回退路径）：VPS 上 MiBeeNvr API 单路取流 → 临时录制 → BYE → 录制列表 → 下载 → 登记视频 → 删除 MiBeeNvr 上该录像并复核（VPS 不保存录像）→ 本地人形检测；
4. NVR 已保存录像：按通道 + 起止时间查询设备侧 `RecordInfo` → 单路回放/下载拉取 → 等待新录制落盘 → 下载 → 登记视频（`source_ref.origin=nvr_history`）→ 删除 MiBeeNvr 上该录像并复核 → 同一人形检测流水线；设备 0 帧/BYE/超时则停止拉取并返回明确错误与手动兜底。
5. 本地存储：`data/videos/` 源视频总量硬上限 1GB，超限淘汰最旧已完成分析视频；分析成功后立即删除源视频，保留 DB 结果、缩略图、抽帧与标注图；页面/API 展示占用。
6. 人形活动索引（按需扫描）：按通道+起止时间分块；`source=dahua` 或 `auto`（凭据+SDK就绪+通道可映射）时走大华直连分支（每块 `query → download → remux → 1fps 检测`，不占 VPS）；否则保持原国标分支：单路 fetch 严格串行经 MiBeeNvr 回放拉取 NVR 已保存录像（单端口 30000 同一时刻只允许一路），分块流水线重叠（当前块 fetch 结束后释放单路锁，后台 worker 下载/删除 VPS/SSH 复核/拼接/抽帧/检测/写库与下一块 fetch 并行）；固定 1 fps 采样，相邻检出间隔 ≤30 秒合并为活动段，结果/分块覆盖写 SQLite；分块复用缓存、增量与断点续扫/取消；单次扫描范围 ≤24 小时。
7. 活动片段播放：按活动段起止时间经 MiBeeNvr 原样拉取原始 MP4（H.265 不转码）到 `data/playback/`，提供 inline `<video>` 文件（支持 Range）与原始文件下载；浏览器不支持 H.265 时页面提示并引导下载原文件；播完/关闭 DELETE + TTL 清理。
8. 任意时间段下载：按通道+任意起止时间（单次 ≤10 分钟、默认大小上限 200 MB）原样拉取原始 MP4 到 `data/downloads/` 并提供附件下载；完整下载响应完成后立即清理本地临时文件，失败/取消/闲置由 TTL 清理；所有新拉取产生的 VPS 录像下载后立即删除并复核。
9. **流量边界**：局域网 NVR 优先经本机 `dhnetsdk.dll` 直连；其余 GB28181 流量只走本机 FastAPI 与 VPS `47.116.199.150` 的 MiBeeNvr 国标平台（SSH 隧道 `127.0.0.1:19090`）；**不调用乐橙云**，不得修改 VPS 配置/端口/auto-INVITE/安全组。GB28181 路径与活动播放/下载共用全局串行操作锁；大华直连使用独立 `dahua_lock` 串行下载，不占用 VPS 单路端口。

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
  ├─ 人形活动 / 播放 / 下载 ── ActivityService (app/activity.py)
  │        ├─ 扫描：分块覆盖计划（activity_scan_chunks）→ 阶段 1 单路 fetch（pipeline.fetch_nvr_window_records，持 operation_lock）→ 阶段 2 后台 worker 下载/删除/SSH复核/拼接/抽帧/检测/写库（pipeline.download_nvr_recordings + activity worker，不持 fetch 锁，与下一块 fetch 重叠）
  │        │        → 1fps 抽帧 + 本地人形检测 → 活动段合并（activity_segments，≤30s 间隔）
  │        ├─ 播放：原样拉取原始 MP4 → data/playback/<id>.mp4（temp_media，不转码）
  │        ├─ 下载：时间段校验/原始 MP4 → data/downloads/<id>.mp4（temp_media，不转码）
  │        └─ 清理：DELETE 回调 + 清理线程 TTL（播放/下载/遗留 tmp 目录）+ 启动清理
  ├─ 大华局域网直连 ── DahuaNetSdkClient (app/dahua_netsdk.py，ctypes → dhnetsdk.dll)
  │        ├─ GET /api/dahua/status /channels /records、POST /api/dahua/download（任务 dahua_download）
  │        ├─ CLIENT_QueryRecordFile → CLIENT_DownloadByTimeEx（.dav，进度/超时/大小上限/取消）→ CLIENT_StopDownload
  │        ├─ remux_dav_to_mp4（app/media.py：ffmpeg -c:v copy，不转码）→ VideoImporter(source=dahua_netsdk)
  │        └─ 活动扫描 source=dahua/auto：每块 query → download → remux → 1 fps 抽帧/检测/合并（ActivityService._execute_scan_dahua）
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

- 运行时数据都在 `data/`（SQLite + 视频/帧/标注/缩略图/导入目录），模型在 `.cache/models/`，大华 SDK 解压在 `.cache/dahua_sdk/sdk/`（`libs/` + `Demos/PlayBackAndDownloadDemo/`）；均不提交 Git。
- 配置只从 `.env` 与进程环境变量读取（`app/config.py`）；不存在硬编码凭据。
- 所有对外错误信息与任务错误经 `app/redact.py` 脱敏（URL、Bearer、Authorization 头、MiBeeNvr / 大华 NVR 密码）。
- 默认不自动 INVITE、不自动拉流；一次只操作单路，录完立即 BYE，并在 `finally` 恢复摄像头 `recording_enabled` 原值（通常 `false`）并校验（安全 live-only）。
- VPS 不保留录像：下载并登记成功后调用 `DELETE /api/recordings/{id}`，复核记录 404，并通过 SSH 确认 VPS 录像文件不存在（必要/API 不可用时 SSH `rm -f` 兜底再复核）；失败写入任务 `errors[]` 与日志。

## 2. 模块职责

| 模块 | 职责 |
| --- | --- |
| `app/config.py` | `Settings`：解析 `.env`/环境变量/overrides，路径与范围校验；`APP_HOST/APP_PORT` 与 `AUTH_SESSION_TTL_HOURS`；大华单台旧 `DAHUA_NVR_*`（合成 id=`default`）与多台 `DAHUA_NVR_<ID>_*`（`DahuaNvrConfig` 列表，各自 `HOST/PORT/USERNAME/PASSWORD/NAME/CHANNEL_MAP/TZ_OFFSET/STREAM_TYPE`）共存；`dahua_nvr_secrets` 汇总全部 NVR 密码供脱敏；用户名与密码不参与 `repr` |
| `app/auth.py` | 单管理员认证：`AuthManager`（PBKDF2-HMAC-SHA256 210,000 次 + 16 字节随机盐写入 `data/auth.json`、随机 `version_id`；进程内会话表 + TTL；改密/重置/重启使旧会话失效；登录失败 5 次/5 分钟限速；`access_status` 计算 `initialized/authenticated/login_required/setup_required/can_setup/access_granted/locked_reason/lan_mode/loopback`）；`AuthError` |
| `app/network.py` | 局域网访问辅助：`is_loopback_host` / `is_lan_bind`（`0.0.0.0`、`::`、指定局域网 IP/主机名视为 LAN 监听）、`local_ipv4_addresses`、`server_urls`、`access_config_payload`（当前生效/已保存 `.env`、访问地址、`restart_required`、`env_override`）与 `save_access_mode`（复用行级 `.env` 原子写入更新 `APP_HOST`） |
| `app/dahua_netsdk.py` | 大华设备网络 SDK ctypes 封装：官方结构体（NET_TIME/NET_RECORDFILE_INFO/NET_DEVICEINFO_Ex/NET_SNAP_PARAMS/NET_IN_SNAP_PIC_TO_FILE_PARAM/NET_OUT_SNAP_PIC_TO_FILE_PARAM）、`DahuaSdkLibrary`（dhnetsdk.dll 加载/CLIENT_InitEx/绑定）、`DahuaNetSdkClient`（单台 NVR：登录、通道计数与通道名称：`CLIENT_GetNewDevConfig("ChannelTitle", -1)` JSON / 回退 `CLIENT_QueryChannelName`、`CLIENT_QueryRecordFile`、`CLIENT_DownloadByTimeEx` 回调进度/超时/大小/取消、`CLIENT_StopDownload`、`CLIENT_SnapPictureToFile` 单次登录顺序截取全部通道一帧 JPEG（离线通道 1.5s 超时跳过、回调逐通道结果）、独立通道映射/时区/码流）、`DahuaNetSdkPool`（多台 NVR 按 `nvr_id` 路由、单台免 `nvr_id` 兼容、聚合状态 `nvrs[]`、`reconfigure()` 热加载保留注入 SDK）、错误码中文化；凭据只从 settings 读取且不进错误 |
| `app/dahua_preview.py` | 通道画面预览：`DahuaPreviewService` 全局单任务/单录像机限制、后台线程顺序截取全部通道（`data/dahua_previews/<nvr_id>/ch_NNNN.jpg` 每通道最新一张 + `latest.json` 清单）、逐通道进度/失败原因/耗时、清理未成功通道旧图、任务状态查询（内存任务 + 磁盘最新清单）、图片路径校验；错误经脱敏且不返回凭据 |
| `app/dahua_config_store.py` | 大华 NVR 配置持久化：`GET/PUT /api/dahua/config` 使用的校验/载荷构造、`.env` 行级更新器（保留其它配置与注释、重复键清理、JSON 双引号转义、同目录临时文件 `os.replace` 原子写入、线程锁）；密码只写不读，已有密码留空保持，新增必须填写；生成新 `Settings`（`dahua_nvrs` 与 legacy 字段同步）供热加载；`save_dahua_channel_map` 只更新指定 NVR 的 `CHANNEL_MAP` 键（`GET /api/dahua/mappings`、`POST /api/dahua/mappings/auto`、`PUT /api/dahua/mappings`） |
| `app/mibeenvr.py` | MiBeeNvr HTTP 客户端：Basic Auth、超时/错误映射、响应归一化、ID 校验、录制文件流式下载、删除录像并复核（API/SSH 兜底）、NVR 历史录像索引/回放下载开始/状态/停止；异常不含凭据 |
| `app/remote_files.py` | 通过本机 SSH（沿用隧道 host/user/ssh 二进制）校验/兜底删除 VPS 录像文件；仅允许 `MIBEENVR_REMOTE_STORAGE_DIR` 下视频扩展名文件 |
| `app/storage.py` | 本地 `data/videos/` 占用统计、1GB 硬上限淘汰、分析成功后删除源视频（保留结果/缩略图/帧/标注图）；`delete_video_completely` 删除视频归属源文件/缩略图/抽帧/标注图与 DB 记录（路径越界/非归属路径跳过，文件删除失败保持 DB 不变） |
| `app/main.py` | `create_app()` 工厂（可注入 `dahua_client`）、lifespan 启动恢复/存储上限检查/关闭客户端、HTTP 中间件（认证/Origin 校验/安全响应头/缓存头）、全部 API 路由（含 `/api/auth/*`、`/api/network/config`、`/api/storage`、`/api/dahua/*`）、响应序列化（`file_available/file_url`）、错误映射（未配置/缺 SDK 503、上游 502）、媒体/静态文件 |
| `app/pipeline.py` | 分析选项归一化、`run_analysis`、`run_gb_capture`（临时录制门 + INVITE + 定时 + BYE + 恢复开关并校验 + 落盘轮询 + 下载导入 + VPS 删除复核 + 分析）、`run_gb_import`（已有录制下载导入 + VPS 删除复核）、`run_gb_history`（NVR 历史录像查询结果拉取 + 状态轮询/超时清理 + 落盘下载 + VPS 删除复核 + 分析）、`submit_dahua_download` / `run_dahua_download_task` / `_execute_dahua_download`（大华 SDK 直连下载 .dav → remux_dav_to_mp4 → 登记 `source=dahua_netsdk` → 可选分析；独立 `dahua_lock`）、`normalize_dahua_download_options` / `normalize_dahua_query_options`；`operation_lock` 全局串行锁；`resolve_gb_channel` / `fetch_nvr_window`（扫描/播放/下载共用单路窗口拉取：回放/下载、等待落盘、原始下载、立即删 VPS 录像并复核、取消/失败清理，不转码） |
| `app/activity.py` | 人形活动索引（固定 1fps、≤30s 合并、分块覆盖/复用/断点续扫/取消、扫描任务；`_resolve_scan_source` 解析 auto/mibeenvr/dahua；直连分支 `_execute_scan_dahua` 每块 SDK 查询/下载/remux/检测/合并，不占 VPS 单路；原国标流水线重叠：单路 fetch 串行 + 单一后处理 worker 与下一块 fetch 并行、信号量限制最多 2 个已 fetch 未完成分块、取消/失败/超时清理队列与临时文件）、活动片段播放（原样 MP4 不转码、Range 文件服务、DELETE 清理）、任意时间段下载（≤10min、时长/大小上限、完整下载后清理）、`temp_media` 生命周期与 TTL 清理线程 |
| `app/db.py` | SQLite schema 与数据访问：videos（含 `file_deleted_at/file_deleted_reason`）、tasks、analyses、frames、detections、activity_segments、activity_scan_chunks、temp_media；WAL + 每操作独立连接；启动恢复中断任务（含扫描分块）；存储淘汰候选查询；`rename_video`（仅 original_name）、`list_active_video_tasks`/`has_running_analysis`（删除 409 策略）、`delete_video_records`（单事务删除视频/分析/帧/检测/任务） |
| `app/videos.py` | 上传/本地导入副本管理、容量预留与超限淘汰、托管文件登记、元数据与缩略图、失败清理（GB 下载复用登记能力） |
| `app/media.py` | 定位 ffmpeg（`FFMPEG_BINARY` > `imageio-ffmpeg` > PATH）；`ffmpeg -i` 探测时长/分辨率/旋转；缩略图；按 fps 抽帧；`remux_dav_to_mp4`（`dhav` 解复用 + 裸流回退，`-c:v copy` 无损封装 MP4）；中文错误 |
| `app/detector.py` | 模型状态/下载校验、letterbox 预处理、ONNX Runtime CPU 推理、person 解码/NMS、坐标反变换、绘制标注图、检测器缓存 |
| `app/tasks.py` | 线程池提交、未捕获异常兜底写回任务失败、优雅关闭、错误脱敏 |
| `app/redact.py` | URL / Bearer / Authorization 头 / 密钥替换与 stderr 尾部提取 |
| `app/security.py` | 上传文件名净化、扩展名白名单、本地导入根目录约束、`/media` 路径解析与目录穿越/符号链接越界防护 |
| `app/timeutil.py` | `utc_now()` 统一 UTC ISO 时间 |
| `app/static/` | 方案 B「现代视频运营中台」单页（无构建链、无外部 CDN）：默认顶部 8 模块（概览 / 导入检测 / 视频库 / 检测结果 / 大华直连 / 预览 / 配置 / 任务；`UI_HIDDEN_VIEWS` 可恢复国标录制/NVR 录像/活动回放）、全局状态条、视频卡片网格 + 详情抽屉（搜索/筛选/排序/重命名/删除真实接口）、检测结果筛选/分页/帧详情抽屉、大华直连状态/录像机选择/通道/录像查询与快速下载、通道预览页（录像机/码流选择、全部通道一帧截取进度与卡片网格、通道名/映射 ID/时间、失败原因、点击放大灯箱）、配置页（大华 NVR 新增/编辑/移除、密码不回显、保存写入 `.env` 并热加载）、任务中心自动轮询；`__ASSET_VERSION__` 缓存破坏 |
| `scripts/download_model.py` | 独立下载/校验 YOLO11n ONNX 模型 |
| `scripts/install_dahua_sdk.py` | 解压官方 Win64 NetSDK 包（仅 `libs/` 与 `Demos/PlayBackAndDownloadDemo/`）到 `.cache/dahua_sdk/sdk/`，校验 DLL；支持 `--zip`（zip/7z）/`--url`/`--force` |
| `install.cmd` / `scripts/install.ps1` / `scripts/check_env.py` | 一键安装：venv、依赖、`.env` 初始化、访问方式（默认 LAN，`-LocalOnly` 本机）与防火墙规则尝试（Private+LocalSubnet TCP 端口，非管理员给出命令）、YOLO 模型、自动发现/安装大华 SDK、启动服务和打开浏览器；`-Check` 诊断环境；不覆盖已有 `.env`、不写入凭据 |
| `scripts/start.ps1` / `scripts/server_daemon.py` | 常驻守护：健康检查、单实例、WMI 脱离会话、异常重启、日志轮转；状态/启动输出本机与局域网访问地址；`-InstallAutostart` 管理员下注册 SYSTEM 开机计划任务 `ImouVideoServer`（AtStartup），否则回退 HKCU Run；守护启动时移除继承 `APP_HOST` 并设置 `APP_PORT`，确保 `.env` 监听配置生效 |
| `scripts/configure_lan.py` / `scripts/reset_admin_password.py` | 查看/保存 `.env` 的 `APP_HOST`（忽略父进程 APP_HOST/PORT 干扰）；交互或 `--password-stdin` 重置管理员密码（只写哈希、不输出密码，旧会话立即失效） |
| `tests/` | pytest：配置与模块可见性（默认隐藏 gb/nvr/activity、恢复/校验、`auto` 隧道）、MiBeeNvr 客户端 Mock HTTP、GB 录制/导入/NVR 历史录像全流程与失败分支、大华 NetSDK ctypes 封装（struct 大小/时间/通道映射/fake DLL 查询下载/抓图/真实 DLL 加载与登录失败/错误脱敏）、大华直连接口/多 NVR/活动扫描直连、通道预览（截取进度/失败通道/图片与清单/并发 409）、配置页写 `.env` 与热加载、本地导入/分析、检测器后处理、路径安全、真实 Chrome 前端 smoke（默认 8 模块，可恢复 11 模块） |

## 3. 数据表（SQLite `data/app.db`）

启用 `PRAGMA foreign_keys=ON`、WAL、30 秒 busy timeout；每个操作独立连接，适配后台线程并发读写。

| 表 | 关键字段 | 说明 |
| --- | --- | --- |
| `videos` | `id`, `original_name`, `stored_path`（相对 data）, `source`（`upload`/`local_path`/`gb28181`）, `source_ref`（JSON）, `size_bytes`, `duration_sec`, `width`, `height`, `thumbnail_path`, `status`（`imported`/`analyzing`/`analyzed`/`failed`）, `imported_at`, `file_deleted_at`, `file_deleted_reason` | 视频元数据与托管文件位置；`source_ref` 本地导入保存相对路径，GB28181 保存 device_id/channel_id/channel_name/recording_id/录制的 started_at/ended_at/duration/file_size；NVR 历史录像额外带 `origin=nvr_history`/`fetch_mode`/`fetch_start`/`fetch_end`/`fetch_clamped`/`frames_seen`，不保存任何账号密码；源视频删除后保留记录并标记 `file_deleted_at/reason`（`analysis_completed`/`storage_limit`） |
| `tasks` | `id`（UUID hex）, `type`（`analysis`/`gb28181_capture`/`gb28181_import`/`gb28181_history`）, `status`（`queued`/`running`/`succeeded`/`failed`）, `progress` 0–100, `message`, `video_id`, `params_json`, `result_json`, `error`, 时间戳 | 后台任务状态与参数/结果；GB 任务 `result` 含 `channel_id/channel_name/device_id/camera_id/duration_sec/recordings_found/videos[]/errors[]`，历史任务含 `mode/requested_start/requested_end/fetch_start/fetch_end/fetch_clamped/frames_seen`，不含凭据 |
| `analyses` | `id`, `video_id`, `task_id`, `status`, `frame_fps`, `confidence_threshold`, `iou_threshold`, `input_size`, `max_frames`, `model_name`, `frames_total`, `frames_with_person`, `total_detections`, `max_persons`, `first_seen_sec`, `last_seen_sec`, `max_persons_sec`, `avg_inference_ms`, `total_elapsed_ms`, `error`, 时间戳 | 每次分析的配置与摘要；一个视频可多次分析，最新者用于详情/结果页 |
| `frames` | `id`, `analysis_id`, `video_id`, `frame_index`, `timestamp_sec`, `image_path`, `annotated_path`, `width`, `height`, `person_count`, `inference_ms` | 抽帧记录、原帧/标注图相对路径；`frame_index` 从 0 开始，时间 = `frame_index / frame_fps` |
| `detections` | `id`, `frame_id`, `analysis_id`, `video_id`, `class_id`（恒 0）, `class_name`（`person`）, `confidence`, `x1`, `y1`, `x2`, `y2`, `timestamp_sec` | 检测框（原图像素坐标） |
| `activity_segments` | `id`, `channel_id`, `start_time`, `end_time`, `duration_sec`, `max_persons`, `avg_persons`, `max_confidence`, `avg_confidence`, `samples`, `sample_fps`, `model_name`, `source_task_id`, `reused`, `created_at`, `updated_at` | 人形活动时间段（按通道合并存储；固定 1fps，相邻检出时间戳差 ≤30s 合并；`reused=1` 表示最近一次覆盖该片段的扫描直接复用缓存） |
| `activity_scan_chunks` | `id`, `task_id`, `channel_id`, `window_start`, `window_end`, `status`（`pending/running/succeeded/failed/cancelled`）, `reused`, `recordings_total`, `frames_total`, `frames_with_person`, `segments_count`, `sample_fps`, `error`, `created_at`, `updated_at` | 扫描分块与覆盖状态；仅 `succeeded` 计入覆盖率/续扫复用；重启时 running→failed、pending→cancelled |
| `temp_media` | `id`, `kind`（`playback/download`）, `task_id`, `channel_id`, `start_time`, `end_time`, `file_path`, `filename`, `size_bytes`, `duration_sec`, `source_codec`, `created_at`, `expires_at`, `deleted_at`, `delete_reason` | 临时播放/下载文件登记与 TTL 清理；不占用 `data/videos` 1GB 统计 |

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
| GET | `/api/auth/status` | 公开登录/访问状态：`initialized/authenticated/login_required/setup_required/can_setup/access_granted/locked_reason/lan_mode/loopback/client_ip/listen_host/port/local_url/session_ttl_hours` |
| POST | `/api/auth/setup` | 仅未初始化且回环地址：设置管理员密码（≥8 字符，哈希写 `data/auth.json`）并下发会话 Cookie |
| POST | `/api/auth/login` | 管理员密码登录；失败 401，5 次/5 分钟 429 + `Retry-After`；成功下发 `monitor_session`（HttpOnly/SameSite=Lax，HTTPS 加 Secure） |
| POST | `/api/auth/logout` | 注销当前会话并清除 Cookie |
| POST | `/api/auth/change-password` | 已登录修改密码（校验当前密码、≥8 位）；旧会话全部失效并下发新 Cookie |
| GET/PUT | `/api/network/config` | 读取当前/已保存访问模式与地址列表；PUT `{mode:"lan"|"local"}` 写 `.env` 的 `APP_HOST`（不热切换监听，返回 `restart_required`） |
| GET | `/api/health` | `status`（`ok`/`degraded`）、`database.ok`、`ffmpeg`、`model`、`storage`、`gb28181.configured/missing/base_url/message`（无用户名密码）；未登录时仅回环地址可用于启动脚本健康检查 |
| GET | `/api/config` | 默认分析参数、允许的模型输入尺寸、导入根目录、模型状态、本地视频存储上限、`gb28181` 状态与默认录制/等待时长（无凭据） |
| GET | `/api/storage` | 当前本地视频存储：`used_bytes/limit_bytes/limit_mb/remaining_bytes/usage_percent/over_limit/video_files` |
| POST | `/api/videos/upload` | multipart `file`；表单可选 `auto_analyze`；返回 201 `{video, task}` |
| POST | `/api/videos/import-local` | JSON `{path, auto_analyze}`；返回 201 `{video, task}` |
| GET | `/api/videos` | `limit`(1–200，默认 50)、`offset`；返回列表（含 `latest_analysis` 摘要）与 `total` |
| PATCH | `/api/videos/{video_id}` | 重命名视频：JSON `{name}`；trim 后 1–120 字符、非空、拒绝控制字符；仅更新 `original_name`（不动磁盘文件/分析结果）；返回 `{video}`；400/404 |
| DELETE | `/api/videos/{video_id}` | 删除视频及归属媒体文件/分析/帧/检测/任务记录；同步 `/api/storage`；存在 queued/running 任务或分析中 409；文件被占用时暂存/回滚并返回 409（未修改数据），短暂占用退避重试；路径越界/非归属/其它视频帧目录跳过；200 JSON（含 `deleted_files/skipped_paths/records/storage`）/ 404 |
| GET | `/api/videos/{video_id}` | 视频详情、`latest_analysis`、`latest_task` |
| POST | `/api/videos/{video_id}/analyze` | JSON：`frame_fps` / `frame_interval_seconds`（二选一）、`confidence_threshold`、`iou_threshold`、`max_frames`、`input_size`；返回 202 `{task, task_id, status}`；未知视频 404、参数非法 400 |
| GET | `/api/videos/{video_id}/results` | `analysis_id`（可选，默认最新）、`only_with_person`；返回 `{video, analysis, frames[], counts}`；尚未分析 404 |
| GET | `/api/videos/{video_id}/export` | `format=json|csv`、`analysis_id`、`only_with_person`；附件下载 |
| GET | `/api/tasks` | `limit`、`type=analysis|gb28181_capture|gb28181_import|gb28181_history|dahua_download|activity_scan|activity_playback|nvr_download` |
| GET | `/api/tasks/{task_id}` | 任务状态/进度/消息/结果/错误 |
| GET | `/api/gb28181/status` | 恒 200：`{configured, base_url, default_record_seconds, max_record_seconds, recording_wait_sec, timeout_sec, history_timeout_sec, history_timeout_margin_sec, history_timeout_max_sec, history_max_fetch_sec, missing[], message}`；**绝不返回用户名/密码** |
| GET | `/api/dahua/status` | 恒 200：顶层兼容单台状态字段 + `nvr_count`、`default_nvr_id`、`nvrs[]`（每台含 `nvr_id/nvr_name/configured/ready/missing/sdk_available/host/port/timeout/limits/tz_offset/stream_type/channel_map/channel_map_env/message`）；**绝不返回用户名/密码** |
| GET | `/api/dahua/config` | 配置页读取：`{env_file, nvrs:[{nvr_id,legacy,name,host,port,username,password_set,channel_map,tz_offset,stream_type,configured,ready,missing,message}]}`；**绝不返回密码** |
| PUT | `/api/dahua/config` | JSON `{nvrs:[{nvr_id,name,host,port,username,password?,channel_map,tz_offset,stream_type}]}`；校验（ID 唯一/主机/端口/用户名/密码/映射/时区/码流），密码留空沿用已有密码、新增必填；原子更新 `.env`（仅大华 NVR 键，保留其它行/注释，移除已删除项对应键）并热加载 `DahuaNetSdkPool`/settings/secrets；返回同 GET 载荷 + `saved=true`；校验失败 400、写 `.env` 失败 500（不改内存配置） |
| GET | `/api/dahua/channels` | `nvr_id`（多台必传，单台可省略）；登录对应 NVR 读取通道数/通道列表（含 NVR 定义的通道名 `name` 与映射的 GB 通道 ID；通道名优先 `ChannelTitle` JSON、回退 `CLIENT_QueryChannelName`）；响应含 `nvr_id/nvr_name`；未配置/缺 DLL 503、登录/网络错误 502、多台未传/未知 `nvr_id` 400 |
| GET | `/api/dahua/records` | `nvr_id`（多台必传）+ `channel`（0–1023）或 `channel_id`（该 NVR 独立映射）+ `start`/`end`（RFC3339 或该 NVR 本地时间）+ `stream_type=main|sub`；`CLIENT_QueryRecordFile` 返回含 `nvr_id/nvr_name` 的 `{channel, channel_id, start, end, stream_type, count, records[], elapsed_ms}` |
| POST | `/api/dahua/download` | JSON `{nvr_id?, channel?|channel_id?, start, end, stream_type?, auto_analyze?, ...分析选项}`；返回 202 `dahua_download` 任务；后台 `CLIENT_DownloadByTimeEx` → `.dav` → `remux_dav_to_mp4` → 登记 `source=dahua_netsdk`（`source_ref.nvr_id/nvr_name`）→ 可选分析 |
| POST | `/api/dahua/preview/capture` | JSON `{nvr_id?, stream_type?}`；返回 202 `{job_id,status:"running",job}`；后台一次登录顺序对所选录像机全部通道 `CLIENT_SnapPictureToFile` 截取一帧 JPEG（离线通道 1.5s 超时跳过）；同一时间仅允许一台录像机截取，重复请求 409；未配置/缺 SDK 503、上游/登录 502 |
| GET | `/api/dahua/preview/jobs/{job_id}` | 预览截取任务进度：`{job:{job_id,nvr_id,nvr_name,status,total,completed,succeeded,failed,current_channel,channels[{channel,name,channel_id,status,captured_at,elapsed_ms,size_bytes,error,version,image_url}]}}`；任务不存在/服务重启 404 |
| GET | `/api/dahua/preview/latest` | `nvr_id?`；读取 `data/dahua_previews/<nvr_id>/latest.json` 最新清单；无记录返回 `status:"empty"` |
| GET | `/api/dahua/preview/image/{nvr_id}/{channel}` | 返回该 NVR/通道最新 JPEG（`Cache-Control: no-store`）；不存在/非法路径 404 |
| GET | `/api/gb28181/channels` | 读取 MiBeeNvr 设备与通道：`{configured, devices[], channels[], count}`；未配置 503、上游错误 502 |
| POST | `/api/gb28181/channels/{channel_id}/invite` | 手动单路 INVITE：`{status, device_id, channel_id}`；上游错误 502 |
| POST | `/api/gb28181/channels/{channel_id}/bye` | 手动 BYE：`{status, channel_id}`；上游错误 502 |
| GET | `/api/gb28181/channels/{channel_id}/recordings` | `limit`(1–100，默认 20)；返回该通道录制列表（不含服务器文件路径） |
| GET | `/api/gb28181/channels/{channel_id}/records` | `start`/`end` 为带时区 RFC3339（跨度 ≤7 天）；返回设备侧录像索引 `{channel_id, channel_name, start, end, count, records[{name,start_time,end_time,duration_sec}]}`；无录像 200/count=0 |
| POST | `/api/gb28181/channels/{channel_id}/records/fetch` | JSON `{start, end, mode=playback|download, auto_analyze=true, ...分析选项}`；返回 202 任务 `gb28181_history`；后端按 `MIBEENVR_HISTORY_MAX_FETCH_SEC` 截断窗口，单路拉取/状态轮询/超时停止/等待落盘/下载/导入/分析 |
| POST | `/api/gb28181/channels/{channel_id}/capture` | JSON `{duration_sec?, auto_analyze=true, ...分析选项}`；返回 202 任务 `gb28181_capture`；后台完成录制 → BYE → 下载 → 导入 → 分析 |
| POST | `/api/gb28181/channels/{channel_id}/recordings/{recording_id}/import` | JSON `{auto_analyze=true, ...分析选项}`；返回 202 任务 `gb28181_import`；下载已有录制片段并导入/分析 |
| GET | `/media/{rel_path}` | 受控媒体文件服务（安全解析，见第 4 节） |
| GET | `/api/activity/config` | 活动索引/播放/下载限制与流量说明（不调用乐橙云；`transcode:false`） |
| POST | `/api/activity/scans` | 创建 `activity_scan` 任务（`{channel_id,start,end,source?=auto|mibeenvr|dahua,dahua_channel?}`；≤24h；已有活动扫描 409） |
| GET | `/api/activity/scans`、`/api/activity/scans/{task_id}` | 扫描任务列表 / 状态、进度、分块与覆盖范围 |
| POST | `/api/activity/scans/{task_id}/cancel` | 取消扫描（安全停止当前拉取/清理，已完成分块保留） |
| GET | `/api/activity/segments` | 查询活动时间段（`start/end` 或 `date` 或 `start_date/end_date` + `tz_offset`；返回 `segments/coverage`） |
| POST | `/api/activity/play` | 创建 `activity_playback` 任务（原始 MP4 不转码；>10min 截断并提示） |
| GET/DELETE | `/api/activity/play/{id}/file`、`/download`、`/api/activity/play/{id}` | inline 播放文件（Range）、原文件下载（attachment）、结束/关闭清理临时文件 |
| POST | `/api/gb28181/channels/{id}/download` | 创建 `nvr_download` 任务（任意时间段；≤10min/大小上限；超时长 400；不转码） |
| GET/DELETE | `/api/gb28181/downloads/{id}/file`、`/api/gb28181/downloads/{id}` | 附件下载（Range；完整下载后自动删本地临时文件）/主动清理 |
| GET | `/api/tasks?type=` | 新增 `activity_scan`/`activity_playback`/`nvr_download` |

通用错误约定：参数/路径/导入问题 400；未配置 MiBeeNvr / 大华凭据或缺少 NetSDK 503；MiBeeNvr / 大华 NetSDK 上游/网络/鉴权错误 502；资源不存在 404；上传超限 413；任务执行失败记录在任务 `status=failed` 与 `error`，不阻塞 HTTP 请求。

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
3.5 启动前先按请求窗口调用 `list_channel_records` 检查是否有已保存录像（无录像立即失败并提示，不启动回放/下载）；若该通道当前存在残留活动会话（上次进程异常退出等），先调用 `DELETE .../playback|download` 并确认 `active=false` 后继续。
4. 按 `MIBEENVR_POLL_INTERVAL_SEC` 轮询 `GET .../playback|download` 的 `active/frames`，超时默认动态计算为 `请求窗口 + MIBEENVR_HISTORY_TIMEOUT_MARGIN_SEC`（默认 30 秒），并受 `MIBEENVR_HISTORY_TIMEOUT_MAX_SEC`（默认 1800 秒）上限约束；`MIBEENVR_HISTORY_TIMEOUT_SEC>0` 时为显式固定超时（兼容旧配置）。超时/状态异常仍在活动时 `DELETE .../playback|download` 清理；0 帧结束或超时立即失败并返回中文错误 + 手动兜底提示（提示从 MiBeeNvr/客户端导出后本地导入）。
5. 观测到帧且会话结束后，等待新录制 ID 落盘（`MIBEENVR_RECORDING_WAIT_SEC`）；未发现新可下载片段则失败。
6. 复用 `_process_gb_recordings` 下载、登记（`source=gb28181`，`source_ref.origin=nvr_history`）、删除 VPS 上对应录像并复核、按需调用 `_execute_analysis`（成功后删除本地源视频）；结果写入任务 `result`。
7. 历史回放/下载 0 帧问题（item 53）：早期实测时 VPS MiBeeNvr 侧 SDP `t=` 使用 UNIX 时间且缺 `u=`、BYE Call-ID 不一致、回放片段被错误 Standalone 合并，导致设备侧 playback/download 30 秒内 0 帧被回收/BYE；VPS 更新修复版 MiBeeNvr（SDP `t=` UNIX、`u=`、TCP passive 30000、BYE Call-ID、回放片段不合并）后，16:00 前后实测回放/下载原样拉取成功并生成新录制且下载后删除，任务失败分支仅在设备确实无媒体时触发并展示手动兜底。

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

### 8.3 活动索引 / 播放 / 下载临时文件
- 活动扫描临时文件：`data/tmp/activity_<task>_<chunk>/`（原始下载片段 + 抽帧），分块结束即删；不写入 `data/videos/`、不建立 `videos` 记录。
- 播放临时文件：`data/playback/<playback_id>.mp4`；下载临时文件：`data/downloads/<download_id>.mp4`；登记在 `temp_media`，不占用 `data/videos` 1GB 配额，`data/` 已忽略不提交。
- 清理：播放结束/关闭 → `DELETE /api/activity/play/{id}`；下载完整 GET 完成 → BackgroundTask 立即删除本地临时文件（`delete_reason=download_completed`）；Range/取消/失败/闲置 → `DELETE` 或 TTL 清理线程（`CLEANUP_INTERVAL_SEC` 周期，`PLAYBACK_TTL_SEC`/`DOWNLOAD_TTL_SEC` 到期）与服务启动清理；遗留 `data/tmp/{activity_,play_,down_,nvr_}*` 由清理函数按 TTL/1 小时清理。
- VPS 不留存：扫描/播放/下载每次拉取产生的录制片段在本地下载成功后立即调用 `delete_recording`（DELETE + 404 复核 + SSH 文件不存在确认）；活动扫描单块多片段的 SSH 文件复核合并为一次批量调用（`verify_remote_files_deleted`）；超限/下载失败/取消/超时也会清理本次已发现与未下载的 VPS 录像；删除失败任务失败并清理本地临时文件（不静默成功）。
- 流量与串行：新任务与现有 GB 任务共用 `pipeline.operation_lock`。活动扫描流水线中 `operation_lock` 只覆盖单路 fetch 阶段（`fetch_nvr_window_records`），单端口同一时刻仍只允许 1 路 fetch；fetch 结束并登记新录制归属后释放锁，由单一后台 worker 执行 HTTP 下载/立即 API 删除/批量 SSH 复核/拼接/抽帧/检测/写库，与下一块 fetch 重叠。worker 不并发执行两个 fetch、不并行多通道；最多 2 个已 fetch 未完成后处理的分块（`Semaphore(2)`）以限制 VPS 未删除录像、本地临时空间（`data/tmp/activity_*`，每块结束即删）与 ffmpeg/检测资源。仅抽帧/检测/片段合并完成后才写 `activity_scan_chunks.status=succeeded` 计入覆盖；用户播放/下载仍经 `operation_lock` 排队，与后台 worker 的 HTTP 下载/检测可共存。不调用乐橙云。

## 9. 大华 NetSDK 局域网直连（v2.1）

### 9.1 设计目标与数据流

- 录像机位于局域网且能从本机访问 SDK 端口（默认 37777）时，绕过 `GB28181 实时推送（约 1×）→ VPS MiBeeNvr → SSH 隧道`，直接由官方 `dhnetsdk.dll` 读取 NVR 录像文件；避免 VPS 单端口并发限制与隧道带宽瓶颈。
- 官方 SDK 版本参考：`General_NetSDK_Eng_CSharp_Win64_IS_V3.058.0000004.0.R.2410211`，示例源码 `Demos/PlayBackAndDownloadDemo`（`NetSDK.cs` / `PlayBackAndDownLoadDemo.cs` / `NetSDKStruct.cs`）；本仓库 `app/dahua_netsdk.py` 按相同结构体与函数签名用 ctypes 调用，二进制不提交 Git，由 `scripts/install_dahua_sdk.py` 安装到 `.cache/dahua_sdk/sdk/libs`。
- 查询/下载流程：
  1. `CLIENT_InitEx` → `CLIENT_LoginEx2`（TCP，连接超时由 `SetConnectTime(timeout, 1)` 控制）。
  2. `CLIENT_SetDeviceMode(login, EM_USEDEV_MODE.RECORD_STREAM_TYPE=6, &stream)`（`main=1`/`sub=2`）。
  3. `CLIENT_QueryRecordFile(login, channel, EM_QUERY_RECORD_TYPE.ALL=0, &start, &end, NULL, buf, 2000*196, &count, waittime, 0)`；`NET_RECORDFILE_INFO` 196 字节、`NET_TIME` 24 字节、`NET_DEVICEINFO_Ex` 100 字节。
  4. `CLIENT_DownloadByTimeEx(login, channel, 0, &start, &end, dst.dav, fTimeDownLoadPosCallBack, user, NULL, NULL, NULL)`；回调 `dwDownLoadSize == 0xFFFFFFFF` 结束、`0xFFFFFFFE` 失败；`CLIENT_GetDownloadPos` 轮询进度；`CLIENT_StopDownload(handle)` 停止；取消/超时/超大小上限时停止并删除残留 `.dav`。
  5. `remux_dav_to_mp4`：ffmpeg 9.x `dhav` 解复用器 + `-map 0:v:0 -c:v copy -an -movflags +faststart` 无损转封装为 MP4（不转码；若下载内容为裸 H.264/H.265 流自动回退 `-f h264`/`-f hevc`）。
  6. `VideoImporter.register_existing_in_place` 登记 `source=dahua_netsdk`，`source_ref` 记录通道/时间段/码流/DAV 字节数/下载耗时/`download_speed_ratio`/转封装耗时/SDK 参考版本（不存密码、不存临时 URL）；可选 `_execute_analysis` 走既有 YOLO 人形检测并在成功后删除源视频。
- 多台 NVR：`Settings.dahua_nvr_list` 列出旧单台 id=`default` 与索引 `DAHUA_NVR_<ID>_*`（id 小写、仅字母数字，`DEFAULT` 保留）；`DahuaNetSdkPool` 为每台创建独立 `DahuaNetSdkClient`（共享官方 SDK、各自登录会话/通道映射/时区/码流），单台时省略 `nvr_id` 兼容旧调用，多台时查询/下载/活动扫描必须传 `nvr_id`；页面「大华直连」和「活动回放」均有录像机下拉框；任务参数、结果和视频 `source_ref` 写入 `nvr_id/nvr_name`。
- 活动扫描直连：`ActivityService._resolve_scan_source` 解析 `source=auto|mibeenvr|dahua` 与 `nvr_id`；`auto` 仅在所选 `nvr_id` 的 `configured && sdk_available && 通道在其独立映射中可解析` 时选择直连，否则回退原 MiBeeNvr 流程。`_execute_scan_dahua` 复用分块覆盖/复用计划，每块 `query_records → download_by_time → remux_dav_to_mp4 → _segment_from_detections`，结果写 `activity_scan_chunks/activity_segments`，`result.source=dahua_netsdk`、`result.nvr_id`；不再调用 `cleanup_nvr_recordings`/VPS 删除。
- 通道画面预览：`DahuaPreviewService` 接收 `nvr_id/stream_type`，先 `list_channels()` 拿 NVR 定义通道名（进度总数），再由后台线程调用 `DahuaNetSdkClient.capture_channel_snapshots()`：一次 `CLIENT_LoginEx2` 登录后对全部通道顺序 `CLIENT_SnapPictureToFile`（输出内存 JPEG 缓冲，结构体 40/304/24 字节与官方 C# 一致），每通道完成写入 `data/dahua_previews/<nvr_id>/ch_NNNN.jpg` 并更新任务进度；失败通道记录中文错误并删除旧图，避免把旧画面当新画面。完成后写 `latest.json` 清单，页面轮询任务（500ms）更新进度条/卡片/失败原因，点击成功卡片打开灯箱（新窗口打开原图）。同一时间全局只允许一个预览任务（并发 409），避免多台 NVR/多任务同时占用 SDK；单次全部 64 通道约 33–40s（在线通道约 0.1–0.3s/路，离线通道 1.5s 超时跳过）。
- 配置页保存与热加载：页面「配置」标签通过 `GET /api/dahua/config` 读取（密码只返回 `password_set` 布尔值），编辑/新增/移除后 `PUT /api/dahua/config`；`save_dahua_config` 校验后调用 `update_env_file` 原子写入 `settings.env_file`（默认项目根目录 `.env`），随后 `apply_dahua_settings` 用 `replace(settings, ...)` 生成新 `Settings`、`dahua_client.reconfigure(settings)` 重建内部客户端（保留注入 SDK）、并同步 `pipeline.settings/_secrets`、`activity.settings`、`preview.settings`、`TaskManager._secrets` 与全局脱敏 secrets。旧单台配置在页面 ID 为 `default`（写 `DAHUA_NVR_*` + `DAHUA_NVR_NAME`），索引 NVR 写 `DAHUA_NVR_<ID>_*`；删除时移除对应键。写入失败（OSError）或校验失败不影响 `.env` 与内存配置。
- 错误与安全：HTTP 未配置 / 缺 SDK 返回 503 中文可读消息；登录/查询/下载错误 502（错误码映射中文，如 `0x8000006B` 连接超时、`0x80000018` 未找到录像）；参数/映射/时间范围/多台未传或未知 `nvr_id` 400。状态/配置/错误永不返回各 NVR 密码、`IMOU` 凭据；`redact_text` 全局 secrets 汇总全部 `settings.dahua_nvr_secrets`。`status.nvrs[].channel_map` 只含通道 ID 映射，不含凭据。

### 9.2 配置项（摘要）

| 环境变量 | 默认 | 说明 |
| --- | --- | --- |
| `DAHUA_NVR_HOST` / `DAHUA_NVR_PORT` | 空 / `37777` | 单台/旧兼容配置的局域网 NVR 地址与 SDK 端口（id=`default`） |
| `DAHUA_NVR_USERNAME` / `DAHUA_NVR_PASSWORD` | 空 | 单台/旧兼容 NVR 凭据（仅 `.env`/环境变量；`repr=False`） |
| `DAHUA_NVR_NAME` | `大华 NVR` | 旧单台配置显示名（配置页面保存时写入） |
| `DAHUA_NVR_<ID>_HOST` / `_PORT` / `_USERNAME` / `_PASSWORD` | — | 多台 NVR 配置；`<ID>` 仅字母数字且不能为 `DEFAULT`（如 `NVR1`/`NVR2`），`_PORT` 缺省沿用 `DAHUA_NVR_PORT` |
| `DAHUA_NVR_<ID>_NAME` / `_CHANNEL_MAP` / `_TZ_OFFSET` / `_STREAM_TYPE` | — | 多台 NVR 的显示名、独立通道映射、时区、码流；时区/码流缺省沿用全局值 |
| `DAHUA_NETSDK_DIR` | `.cache/dahua_sdk/sdk/libs` | `dhnetsdk.dll` 等官方 libs |
| `DAHUA_NVR_TIMEOUT_SEC` / `DAHUA_DOWNLOAD_TIMEOUT_SEC` | `15` / `600` | 登录查询超时 / 下载等待超时 |
| `DAHUA_DOWNLOAD_MAX_SEC` / `DAHUA_DOWNLOAD_MAX_MB` | `1800` / `1024` | 单次直连下载时长 / 大小上限 |
| `DAHUA_NVR_TZ_OFFSET` | `+08:00` | 设备本地时区（NET_TIME 为本地时间） |
| `DAHUA_NVR_STREAM_TYPE` | `main` | 默认主/辅码流 |
| `DAHUA_NVR_CHANNEL_MAP` | 空 | `GB28181通道ID=0起始通道号`，逗号/空白分隔，用于活动扫描 auto 与直连 channel_id |

### 9.3 测试与验证边界

- `tests/test_dahua_netsdk.py`：NET_TIME/NET_RECORDFILE_INFO/NET_DEVICEINFO_Ex 大小（24/196/100）、本地/UTC 转换、通道映射与选择、通道名称 JSON 解析（`params.table[].Name`，列表/对象/非法）及 `CLIENT_QueryChannelName` 回退、配置校验、状态/缺失配置/缺 SDK、fake SDK 通道/查询/过滤无录像/登录错误/下载回调结束/停止/失败清理/大小上限、真实官方 DLL 加载与登录失败错误脱敏。
- `tests/test_dahua_api.py`：未配置接口 503、缺 SDK 503、通道/录像查询、参数校验、登录错误 502、无需真实 NVR 的下载→转封装（测试 mock remux）→登记→假检测器分析全链路、`auto_analyze=false`、失败任务/脱敏。
- `tests/test_dahua_activity.py`：`source=auto` 优先直连、分块结果/缓存复用、无录像分块、未配置 503、无映射 400。
- `tests/test_dahua_multi_nvr.py`：多台 `DAHUA_NVR_<ID>_*` 解析/部分缺失/旧单台共存/保留 ID/端口校验、聚合状态与密码脱敏、多台无 `nvr_id`/未知 `nvr_id` 400、按 NVR 独立路由与独立通道映射（通道/录像/下载）、任务结果与 `source_ref` 的 `nvr_id/nvr_name`、活动扫描按所选 NVR 映射与路由、多台显式 `source=dahua` 无 `nvr_id` 400。
- `tests/test_dahua_config_api.py`：`GET/PUT /api/dahua/config` 不回显密码；保存保留 `.env` 注释/无关键、更新 legacy 与索引键、密码特殊字符引号转义、留空保持已有密码；保存后热加载新 NVR 立即生效、`/api/config` 同步；移除旧单台/索引项删除对应键；残缺/重复/非法主机/非法映射/非法端口返回 400 且 `.env` 不变；重新解析 `.env` 得到相同配置。
- `tests/test_dahua_preview.py`：抓图结构体大小 40/304/24；fake SDK 一次登录顺序抓取、回调顺序/失败通道错误；API 启动 202/进度轮询/完成清单/图片 200 `image/jpeg`/失败通道 404/未知任务 404/并发 409/未配置 503；二次截取清理旧图；真实 NVR 实测 64 通道（41 在线成功、23 离线通道 1.5s 超时跳过，总耗时约 40.2s），预览页显示 64 卡片与错误原因，点击放大灯箱正常。
- 真实验证（本机）：官方 `dhnetsdk.dll` 可加载，端口 1 登录快速失败返回可读错误；官方示例包自带 DAV 样本（69,079 字节，4s 640×480 H.264）经 `remux_dav_to_mp4` 无损转封装（0.091s）、再经真实 YOLO11n 模型分析（4 帧、平均 39.54ms/帧、0 人形）成功；`ffmpeg -i sample.dav` 识别 `dhav`/H.264/A-law。
- **实测边界**：官方 SDK 广播搜索未发现大华 NVR；后在用户配置真实局域网 NVR 后已验证登录、64 个通道名称读取（`ChannelTitle` JSON，约 514ms）、`CLIENT_QueryRecordFile` 录像查询（映射通道 0 查到 3 段录像）与 `CLIENT_SnapPictureToFile` 64 通道预览截取（41 成功/23 离线超时，40.2s）。`CLIENT_DownloadByTimeEx` 真实下载与 `download.speed_ratio` 已于 2026-12-31 item 72 实测（1 小时直连扫描 12 块 × 300s，下载总 494,817,280 字节、约 107–120× 实时，415.26s 完成，见 docs/VERIFICATION.md 6.13）；此前仅通过 fake DLL 回调路径与单独 DAV 转换/分析验证。不得把本地复制样本的模拟速度当作 NVR 实测速度。

## 10. 局域网服务端/浏览器客户端与访问安全（2026-12-30）

### 10.1 拓扑与职责
- 服务端：单台 Windows x64 主机运行 FastAPI 单进程（uvicorn），负责大华 NetSDK、ffmpeg、YOLO11n ONNX CPU 推理、SQLite、文件存储与任务队列；默认 `.env.example` 监听 `APP_HOST=0.0.0.0:8000`。
- 客户端：同一内网的其它电脑/手机/平板只运行浏览器，访问 `http://<主机IP>:8000/`；不安装 Python、模型、SDK；上传文件经 HTTP multipart 传到服务端，播放/下载由服务端文件响应返回。所有登录用户共享同一套视频库、任务、NVR 配置与 1GB 配额。
- 主机要求：长期开机、关闭休眠、建议固定 IP/DHCP 保留；Windows 防火墙仅放行专用网络本地子网 TCP 8000；Linux/macOS 可运行纯本地视频分析，但大华 NetSDK 仍仅支持 Windows x64。

### 10.2 认证与会话（`app/auth.py` + `app/main.py` 中间件）
- 密码文件：`data/auth.json` 保存 `{version, version_id, iterations=210000, salt, hash, updated_at}`，哈希为 PBKDF2-HMAC-SHA256（16 字节随机盐），不保存明文，不写 `.env`/日志/响应；`version_id` 随每次设置/修改/重置变化。
- 会话：登录成功生成 `secrets.token_urlsafe(32)`，仅保存在进程内存（`AuthManager._sessions`）；Cookie `monitor_session`（`HttpOnly`、`SameSite=Lax`、HTTPS/`X-Forwarded-Proto=https` 时 `Secure`、`Path=/`、`Max-Age=AUTH_SESSION_TTL_HOURS*3600`，默认 168h）。重启服务清空内存会话；改密/重置使旧会话因 `version_id` 不一致立即失效。
- 密码策略：≥8 字符、≤128 字符、不能全为空白；首次设置仅允许回环地址且未初始化时调用 `POST /api/auth/setup`；已初始化返回 409。修改密码需要当前密码（`POST /api/auth/change-password`），成功后旧会话全部失效并给当前浏览器发新 Cookie。
- 登录限速：按客户端 IP 记录失败时间窗口 300 秒，连续失败 5 次后 `POST /api/auth/login` 返回 429 + `Retry-After`；成功登录清空该 IP 记录；`set_password` 清空全部失败计数。
- 访问策略（`AuthManager.access_status`）：
  - 已初始化：必须有效会话，所有 `/api/*`、`/media/*`、`/docs`、`/redoc`、`/openapi.json` 受保护（`/api/health` 仅回环地址免登录供 `start.ps1` 探活）。
  - 未初始化且 LAN 监听（`is_lan_bind(settings.host)`）：回环地址可访问/初始化；非回环客户端除公开认证端点外一律 403，`/api/auth/status` 返回 `locked_reason=setup_on_host_required`。
  - 未初始化且仅本机监听：保持本机开放（向后兼容本地开发），顶部提示设置密码。
- 中间件（`security_and_cache`）：对非 GET/HEAD/OPTIONS 的 `/api/*` 校验 `Origin/Referer` 与 `Host` 同源（缺 Origin 的非浏览器脚本请求放行，跨站或 `null` 返回 403）；响应统一添加 `Cache-Control: no-cache`（`/`、`/static/*`）或 `no-store`（`/api/*`）、`X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy: same-origin`。无 CORS 放行，默认同源。
- 公开认证端点：`/api/auth/status`、`/api/auth/login`、`/api/auth/setup`、`/api/auth/logout`；其余 `/api/auth/change-password` 等受保护。

### 10.3 访问配置持久化与客户端 UI
- `app/network.py`：`access_config_payload` 同时计算当前生效监听（`settings.host`）与 `.env` 已保存 `APP_HOST`（`dotenv_values` 直读，含 `env_override` 标记），返回本机/局域网 URL；`save_access_mode` 通过 `update_env_file` 行级更新 `.env` 的 `APP_HOST`（`local→127.0.0.1`、`lan→0.0.0.0`），不热切换监听，返回 `restart_required`。
- `server_daemon.py` 启动 `python -m app` 前移除继承的 `APP_HOST` 并设置 `APP_PORT=--port`，避免终端残留环境变量覆盖 `.env` 的监听配置。
- 前端：`init()` 先请求 `/api/auth/status`；`access_granted=false` 时显示全屏登录/锁定门（`#authGate`），`login_required` 显示登录，远程未初始化显示“请在服务器本机设置密码”锁定提示；本机未初始化显示顶部提示条和右上角“设置访问密码”。设置后右上角显示“管理员”，弹窗内可修改密码/退出；`api()` 收到 401 时清缓存并回到登录页。配置页「访问与登录」卡片显示当前监听、已保存模式、访问地址、密码状态，并保存访问模式/设置密码。

### 10.4 安装、防火墙与自启动
- `install.ps1`：默认 `Set-AccessMode lan`（`-LocalOnly` 改 local）；`Ensure-LanFirewall` 尝试 `New-NetFirewallRule -DisplayName "Imou Video Monitor TCP 8000" -Direction Inbound -Action Allow -Protocol TCP -LocalPort <port> -Profile Private -RemoteAddress LocalSubnet`；非管理员/失败时仅警告并打印同一命令；安装结束打印本机与局域网 URL。`-NoFirewall` 跳过防火墙；`-NoStart`/`-NoBrowser` 支持分步安装。
- `start.ps1`：`Get-ListenerAny` 支持任意本地监听地址；`Get-AccessUrls` 读取 `.env` 的 `APP_HOST` 并枚举非回环 IPv4；状态/启动成功/已运行分支输出本机与局域网地址，未设置 `data/auth.json` 时提示先在本机初始化密码。`-InstallAutostart`：管理员尝试 `Register-ScheduledTask`（`AtStartup`、SYSTEM、Highest、忽略重复实例、任务名 `ImouVideoServer`）；失败或非管理员回退 HKCU `Run\\ImouVideoServer`（登录后运行），`-UninstallAutostart` 同时清理计划任务与 HKCU 值。
- `scripts/reset_admin_password.py`：交互 getpass 或 `--password-stdin`（两行：新密码+确认），调用 `AuthManager.set_password` 写 `data/auth.json`；只输出状态，不输出密码。

### 10.5 验证与未覆盖边界
- 自动化：`tests/test_auth_lan.py` 覆盖网络辅助与设置校验、LAN 未初始化远程锁定/本机初始化、哈希不含明文、Cookie 属性、401/403 保护（含 `/media`、`/docs`、`/api/health` 回环豁免）、登录限速 429、跨站 Origin 403、改密/改版本使旧会话失效、双客户端独立会话与共享数据、WAL/busy_timeout、重启后旧会话失效、重置脚本 stdin 不泄露密码、`.env` 写入保留注释/CRLF/其它键并返回 `restart_required`；全量 pytest 135 passed, 3 skipped。
- 浏览器：隔离 8014 服务实测首次设置密码弹窗、配置页“访问与登录”卡片、退出登录、错误密码提示、正确登录；隔离 8015 预置密码服务实测 `browser_smoke`（Node API + Chrome UI 登录均成功，全部断言通过，0 console/page/资源错误）。真实 8000 服务（`.env` APP_HOST=0.0.0.0，未设置密码）实测 localhost 可访问并显示设置密码提示条；通过局域网 IP 访问 `/api/auth/status` 为锁定、`/api/config` 403。
- 未覆盖：当前执行环境非管理员，未能实际创建 Windows 防火墙规则或 SYSTEM 开机计划任务，需管理员身份运行 `install.cmd` / `start.cmd -InstallAutostart` 验证；未使用第二台物理电脑实测跨机器浏览器访问（本机以局域网 IP 请求已验证监听与远程锁定策略），未测试 HTTPS 反向代理部署；管理员密码当前为单账户共享权限，无多用户角色/审计。
