# 真实验证记录

> 文档导航：[README](../README.md) · [架构说明](ARCHITECTURE.md) · [API 文档](API_NVR_ACTIVITY_PLAYBACK.md) · [使用方式](USAGE.md) · [真实验证记录](VERIFICATION.md) · [已知限制与故障排查](TROUBLESHOOTING.md) · [变更记录](CHANGELOG.md)

---

## 6. 真实验证记录（2026-12-28）

### 6.1 自动化测试

```powershell
.\.venv\Scripts\python.exe -m pytest -q
# 真实浏览器 smoke（需先启动本地服务，可选指定地址）：
$env:FRONTEND_E2E_URL="http://127.0.0.1:8010"; .\.venv\Scripts\python.exe -m pytest -q tests\test_frontend_browser.py
```

结果（**2026-12-31 item 72 最新**）：全量 `pytest -q` → **`137 passed, 3 skipped, 1 failed`**（共 141 项；2 个 skip 为 Windows 当前权限不支持创建符号链接的路径安全用例，第 3 个 skip 为需设置 `ACTIVITY_E2E=1` 的真实浏览器活动回归包装用例；唯一 failed 为 `tests/test_frontend_browser.py`：真实 8000 服务已启用管理员密码且未设置 `MONITOR_ADMIN_PASSWORD`，`browser_smoke.mjs` 在登录前退出，并非页面缺陷；排除该认证阻塞用例后重跑 `pytest -q --ignore=tests/test_frontend_browser.py` → **`137 passed, 3 skipped`**）。隔离 8016 服务（临时 data、无密码）直接执行同一 `node tests/browser_smoke.mjs`（默认 8 模块、上传/分析/删除/404/409/500/断网/结果页/移动端回归）**全流程通过（RC=0，0 console/page/资源错误）**，报告 `_tmp_verify/item72/ui_smoke_8016.json`、截图 `_tmp_verify/item72/ui_smoke_8016.png`。新增 `tests/test_dahua_mapping.py` 3 项（按名称匹配/重名/乱码还原、`.env` 保存与热加载、映射 API 自动补齐/手动编辑/重复通道 400/auto 扫描走映射/显式 nvr_id+dahua_channel/阶段计时）；`tests/test_dahua_multi_nvr.py` 更新为多台未传 `nvr_id` 按映射自动定位。旧记录（item 65 时点）为 `99 passed, 3 skipped`；6.12 时点为 `135 passed, 3 skipped`。`tests/test_video_management.py` 11 个用例覆盖重命名成功/校验/404、删除源文件+缩略图+抽帧/标注图+DB 记录+任务记录清理、`GET /api/storage` 同步、`file_available=false` 删除、关联结果不可查、路径越界/绝对路径/指向其它视频/其它视频帧目录跳过、进行中任务/分析中 409 策略、Windows 文件占用 409 回滚、瞬时占用重试成功、文件占用释放后重试成功、启动清理暂存目录、其它视频不受影响；更新 `tests/browser_smoke.mjs` 覆盖 8 模块切换、卡片菜单视口、重命名（校验/真实 PATCH/XSS 转义）、删除取消/确认真实 DELETE + 存储刷新、结果筛选/分页/帧抽屉、自动轮询无重叠、移动端无溢出、0 console/page/log 错误、0 外部请求；`tests/browser_activity.mjs` 按新 UI 更新为真实短窗口扫描/播放/下载/清理回归。原 `tests/test_activity_api.py` 等 item 61 覆盖继续通过；item 65 新增用例覆盖动态超时公式/上限/显式固定兼容、延迟推流不被截断、自动超时 0 帧清理、单块多片段延迟批量 SSH 复核，以及下载/分析流水线重叠（下一块 fetch 在上一块下载完成前启动、单路 fetch 不并发、跨分块段合并无重复、取消/后处理中断不提前覆盖并可续扫、超时 0 帧清理、多片段失败/取消时清理全部 VPS 录像与本地临时文件）。

原覆盖范围：配置校验、MiBeeNvr Mock HTTP 客户端（含 `DELETE /api/recordings/{id}` + GET 复核、SSH 兜底删除/失败报错；`tests/test_mibeenvr.py`）、通道列表、手动 INVITE/BYE、录制下载导入/分析全流程与失败分支（INVITE 失败清理、开启开关异常仍恢复原值、BYE 失败仍恢复开关、BYE 后无新录制、下载失败脱敏、缺失片段、VPS 删除失败明确记录与 SSH 兜底复核等）、**NVR 已保存录像**（录像索引查询/校验/脱敏、回放/下载两种拉取方式成功并自动分析、区间截断、0 帧/BYE 立即结束、0 帧超时停止清理、观测到帧但无新录制、启动/状态/下载上游失败、未配置 503；`tests/test_nvr_history_api.py`）、**本地存储策略**（分析成功后删源视频但保留 DB/缩略图/抽帧/标注图、结果/导出可查看、失败分析保留源视频、1GB 上限仅淘汰最旧已完成分析视频并重新核算、正在分析/有运行中任务/未分析视频受保护、空间不足拒绝导入、`/api/storage` 与旧库迁移；`tests/test_storage.py`）、本地导入/分析、路径安全、检测器后处理、真实 headless Chrome 页面 smoke（含 NVR 区块结构、只读查询交互与存储占用小字），以及 SSH 隧道端口复用/命令选项/断线重连退避（`tests/test_tunnel.py`）。真实隧道验证：已有手工隧道 `127.0.0.1:19090` 被应用启动直接复用（ssh 进程仍只有原手工进程），`127.0.0.1:8000` 重启后健康检查正常、通道接口返回 43 条、headless Chrome 页面 smoke 通过；另用本地端口 19091 -> VPS 19090 验证真实 ssh 自动建立、通道可加载并在停止后仅清理自身子进程。

### 6.2 真实 VPS / MiBeeNvr 30 秒链路验证

VPS 现状（未修改任何 MiBeeNvr 配置/端口/安全组/auto-INVITE）：

- MiBeeNvr API 监听 `127.0.0.1:19090`，本机通过 SSH 隧道 `127.0.0.1:19090 -> VPS 127.0.0.1:19090` 访问；VPS 上 `GB28181_AUTO_INVITE=0`，媒体端口单路 TCP 30000。
- `GET /api/gb28181/channels` 返回 1 台在线设备 `34020000001180000001`、原始 44 条通道（含设备自身伪通道），应用过滤后展示 43 条真实通道；目标通道 `34020000001310000001`（成品仓2）存在，摄像头 `gb-34020000001310000001`，编码 `h265`。
- 通过应用提交 30 秒单路录制任务（`POST /api/gb28181/channels/34020000001310000001/capture`，`duration_sec=30`，`frame_fps=1.0`，`input_size=640`）：

| 项目 | 实测结果 |
| --- | --- |
| 任务 | `gb28181_capture`，task `3eda128720eb464b86801b13754ffab7`，`succeeded`，progress 100 |
| 任务耗时 | `created_at 03:02:53Z` → `finished_at 03:03:36Z`，总计约 43 秒（含 30 秒录制 + 落盘/下载 + 检测） |
| 链路日志 | INVITE 请求 `11:02:59.278+08:00`；会话创建 `port=30000 transport=tcp-passive`；首包 RTP `11:02:59.493`；BYE sent `11:03:29.417`；session stopped `11:03:29.434` |
| 录制片段 | recording_id `1798427009433716940`，started `2026-12-28T03:02:59.672Z`，ended `2026-12-28T03:03:29.434Z`，MiBeeNvr duration 29.761 秒，file_size 3,771,879 字节 |
| 下载/导入视频 | video #5，`gb_34020000001310000001_1798427009433716940.mp4`，3,771,879 字节，sha256 `4bf6a9b12dcf51586f4a5eb3b862a45888bfd9d0e6d5985b9e489653e813f067` |
| ffprobe | Duration 29.57s，H.265/HEVC Main，1280x720，约 1019 kb/s，15.18 fps |
| 人形检测 | analysis #7，30 帧（1 fps），21 帧检测到 person，检测框总数 21，单帧最多 1 人，首次 6.0s / 末次 28.0s，平均推理 45.93 ms，总耗时 3204.7 ms，模型 YOLO11n ONNX (COCO, person) |
| 清理确认 | 摄像头 `recording_enabled=false`；`/api/gb28181/channels/.../playback` 返回 `active=false`；VPS 上 30000 端口无活动媒体连接；新录制片段 `1798427009433716940` 出现在录制列表；该次验证使用的临时服务已停止，SSH 隧道已关闭（当前本地服务以最新代码运行在 `127.0.0.1:8000`，见 6.3） |
| 页面验证 | 真实 headless Chrome 打开本地页面：5 个视频卡片，自动展示 video #5 检测结果（30 帧）；国标通道下拉 43 个选项，首项为成品仓2（`34020000001310000001`）；无 console error / pageerror / 资源加载错误 |

凭据检查：验证过程中密码只存在于本机 `.env`，未出现在应用日志、任务结果、视频 `source_ref`、`/api/config`、`/api/gb28181/status`、`/api/health`、页面响应、README、测试或提交中。

### 6.3 NVR 已保存录像：VPS API 与回放/下载实测

实测时间 `2026-12-28 11:29–11:40 +08:00`（只读查询 + 两次最小单路短时拉取，未修改 VPS 配置/端口/安全组/auto-INVITE，未改 MiBeeNvr 服务）：

| 项目 | 实测结果 |
| --- | --- |
| 通道与设备 | `GET /api/gb28181/devices` 1 台设备 `34020000001180000001` online；`GET /api/gb28181/devices/.../channels` 返回 44 条（含 1 条设备伪通道），真实通道含 `34020000001310000001`（成品仓2） |
| 录像索引 | `GET /api/gb28181/channels/34020000001310000001/records?start=<RFC3339>&end=<RFC3339>` 200，近 24 小时 `count=26`，记录形如 `{"name":"NVR","start_time":"2026-12-27T03:29:47Z","end_time":"2026-12-27T04:00:00Z"}`；缺少/非法 `start` 返回 400 `start must be RFC3339`；查询只读，不产生流 |
| 回放拉取（单路） | `POST /api/gb28181/channels/34020000001310000001/playback` + `{"start":"2026-12-28T03:20:00Z","end":"2026-12-28T03:20:10Z"}` → 202 `{"status":"playback_started"}`；随后 `GET .../playback` 约 30 秒内 `active=true, frames=0`；VPS 日志 `11:31:34.997 WARN gb28181: playback fetch produced no media — recycling`、`11:31:34.999 INFO gb28181: playback BYE sent`；之后状态 `active=false`，录制列表无新片段（无 0 字节/空片段入库） |
| 下载拉取（单路） | `POST /api/gb28181/channels/34020000001310000001/download` 同窗口 → 202 `{"status":"download_started"}`；`GET .../download` 约 30 秒 `active=true, frames=0`；日志 `11:32:14.732` 同样因无媒体回收并 `11:32:14.734` 发送 BYE；状态恢复 `active=false`，录制列表无新片段 |
| 清理确认 | 两次测试后 `GET .../playback`、`GET .../download` 均为 `active=false`；`DELETE` 返回 `playback_stopped`；无残留活动流；摄像头录制列表仍为原 2 条；未触发录制开关/INVITE 自动动作 |
| 应用实测（重启后 `127.0.0.1:8000`） | `/api/health` 返回 `history_timeout_sec=45`、`history_max_fetch_sec=120`；`GET /api/gb28181/channels` 返回 43 个真实通道；`GET /api/gb28181/channels/34020000001310000001/records?start=近24h&end=now` 返回 200/count=26；真实 headless Chrome 打开页面，默认起止约 24h，点击“查询 NVR 录像”显示 26 段（截图 `_tmp_verify/page-after-nvr.png`），无 console/page/log 错误 |
| 应用失败路径（真实单路） | 在真实页面点击第一条“拉取并分析”提交 `gb28181_history` 任务（按上限截断为前 120 秒，`mode=playback`）；约 30 秒后 MiBeeNvr 回收/BYE，任务 `failed`，错误为 `NVR 历史录像回放失败：拉取会话在产生任何媒体前已结束（0 帧，可能设备 200 OK 后立即 BYE，或 MiBeeNvr 无媒体回收）…` 并附手动兜底说明；页面显示错误与“去导入本地视频”入口；测试后通道 playback `active=false`、无新录制、无活动流 |
| 页面流程（Mock MiBeeNvr 成功路径 + 失败路径） | 同一前端用 mock MiBeeNvr 验证：查询 1 段 → 点击“拉取并分析” → 后台下载/导入/自动人形检测并自动展示结果（10 帧均检测到 person，截图 `_tmp_verify/nvr-history-success.png`、`_tmp_verify/nvr-history-success-results.png`）；mock 0 帧/BYE 失败时展示红色错误与手动兜底框（截图 `_tmp_verify/nvr-history-failure.png`）；均无 JS 错误 |

结论：本次（11:29–11:40）实测时 VPS 的 MiBeeNvr 版本 `RecordInfo` 查询正常，但设备侧 `playback` 与 `download` 两种拉取在 ACK 后约 30 秒仍为 0 帧并被 MiBeeNvr 回收/BYE；**后续 VPS 已更新修复版 MiBeeNvr（SDP `t=` UNIX、`u=`、TCP passive 30000、BYE Call-ID、回放片段 Standalone 不合并），16:00 前后实测回放/下载原样拉取已成功并生成可下载文件，详见 6.5。** 代码无需修改即可走通下载导入与检测。

凭据检查：实测期间密码只存在于本机 `.env`，未出现在任何接口响应、任务结果、日志、截图、README 或测试中。

### 6.4 录像存储策略真实验证（2026-12-28 12:13–12:18 +08:00）

#### VPS 残留录像清理
- 使用本次实现的客户端删除流程（`DELETE /api/recordings/{id}` → `GET` 复核 404 → SSH `test -e` 复核文件不存在）清理 VPS 现存 2 条测试残留：
  - `1798427309488631778`（`/var/lib/mibee-nvr/gb-34020000001310000001/202612/28/11/gb-34020000001310000001_20261228_110829_1798427309446735533.mp4`，3,775,407 字节）→ `{'status':'deleted','verified':True,'remote_files_checked':1,'remote_removed_via_ssh':0}`
  - `1798420113658897992`（`/var/lib/mibee-nvr/gb-34020000001310000001/202612/28/09/gb-34020000001310000001_20261228_091343_1798420423556541503.mp4`，4,849,531 字节）→ `{'status':'deleted','verified':True,'remote_files_checked':1,'remote_removed_via_ssh':0}`
- 清理后 `GET /api/recordings?camera_id=gb-34020000001310000001` 返回 `total=0`；SSH `find /var/lib/mibee-nvr/gb-34020000001310000001 -type f -name "*.mp4"` 数量为 `0`；`09/11/12` 小时目录保留，未改 `mibee-nvr.yaml`/`mibee-nvr.db`/密钥或其它文件。

#### 真实链路：录制并分析
- 通过页面同一 API 提交：`POST /api/gb28181/channels/34020000001310000001/capture`，`duration_sec=10`、`auto_analyze=true`、`frame_fps=1.0`、`max_frames=100`、`input_size=640`。
- 任务 `gb28181_capture`：task `4f6f48f797ae4226a13f4f8cc73fc020`，`succeeded`，`recordings_found=1`，`errors=[]`。
- 录制结果：recording_id `1798431477800526999`，started `2026-12-28T04:17:47.957Z`，ended `2026-12-28T04:17:57.800Z`，duration 9.843 秒，file_size 1,156,043 字节；本地视频 #6，分析 #8（10 帧，0 帧检测到 person，平均推理 35.98 ms）。
- VPS 删除与复核：日志显示 `GET /api/recordings/1798431477800526999/download` 200 → `GET /api/recordings/1798431477800526999` 200（取路径）→ `DELETE /api/recordings/1798431477800526999` 200 → `GET /api/recordings/1798431477800526999` 404 → `monitor_video.pipeline: 录像已下载到本地 video=6，已删除 MiBeeNvr 录像 1798431477800526999 并复核 VPS 文件不存在`；任务条目 `vps_deleted=true`、`vps_delete_error=null`；验证后 `GET /api/recordings` 仍为 `total=0`，VPS `find ... -name "*.mp4"` 数量为 `0`（含本次真实录制及验证期间产生的额外录像文件均已删除）。
- 录制开关恢复：真实请求顺序 `PUT /api/cameras/gb-34020000001310000001`（开启，12:17:42.127）→ `POST .../bye`（12:17:52.328）→ `PUT ...`（恢复关闭，12:17:52.378）→ `GET ...`（校验，12:17:52.484）；任务结束后直接 GET 摄像头 `recording_enabled=false`，通道 `playback`/`download` 均为 `active=false`。
- 本地源视频删除与结果保留：视频 #6 的 `stored_path=videos/gb_123a17dcf60b4aaf8699005a5db139df.mp4` 已不在 `data/videos/`；DB 记录保留，`status=analyzed`、`file_available=false`、`file_url=null`、`file_deleted_at=2026-12-28T04:17:58Z`、`file_deleted_reason=analysis_completed`，缩略图 `/media/thumbnails/gb_123a17dcf60b4aaf8699005a5db139df.jpg` 200；日志 `monitor_video.storage: 已删除本地源视频 video=6 reason=analysis_completed`。
- 结果仍可查看：`GET /api/videos/6/results` 200（10 帧，analysis #8 `succeeded`）；帧原图 `/media/frames/6/analysis_8/frame_000000.jpg` 200；原文件 `/media/videos/...` 404；JSON/CSV 导出均 200；再次分析返回 400「源视频已删除…请重新导入视频」。本次真实视频 10 帧未检出 person，故无标注图（`annotated_url=null`）；标注图保留逻辑由自动化测试覆盖（Mock 检测器返回 person 时标注图 200）。
- 占用展示：`GET /api/storage` 返回 `used_bytes=82,534,606`、`limit_bytes=1,073,741,824`（1024 MB）、`usage_percent=7.7`、`over_limit=false`、`video_files=6`；真实 headless Chrome 页面 smoke 通过：6 张视频卡片、自动展示视频 #6 的 10 帧检测结果、页面显示“本地视频存储：78.7 MB / 1.00 GB（上限 1024 MB，7.7%）；分析完成后自动删除源视频”，`consoleErrors/pageErrors/logErrors` 均为空，截图 `_tmp_verify/page-storage.png`。
- 凭据检查：以上接口响应、任务结果、页面与日志中均未出现账号密码。

### 6.5 人形活动索引 / 播放 / 任意时间段下载真实验证（2026-12-28 15:56–16:02 +08:00）

验证环境：本机服务 `127.0.0.1:8000`（最新代码，重启后验证见下），先经既有 SSH 隧道 `127.0.0.1:19090 -> VPS 47.116.199.150:19090` 访问 MiBeeNvr；未修改 VPS 配置/端口/auto-INVITE/安全组，未调用乐橙云。

#### 真实扫描（通道 `34020000001310000001` 成品仓2）
- 扫描窗口：`2026-12-28T03:02:59Z ~ 2026-12-28T03:03:19Z`（CST 11:02:59–11:03:19，20 秒；`records` 确认 03:00–03:30 有录像）。
- task：`activity_scan` `b3214b33c4144b6cbc9a8796b6882910`，`succeeded`，`chunks_total=1 / chunks_scanned=1 / chunks_reused=0`，`frames_total=20`、`frames_with_person=13`（与此前实测“20 帧中 13 帧检测到人”一致）。
- 活动片段（SQLite `activity_segments` id=1，`GET /api/activity/segments` 返回）：`start_time=2026-12-28T03:03:05Z`、`end_time=2026-12-28T03:03:19Z`、`duration_sec=14.0`、`max_persons=1`、`avg_persons=1.0`、`max_confidence=0.8712`、`avg_confidence=0.799`、`samples=13`、`sample_fps=1.0`、`model_name=YOLO11n ONNX (COCO, person)`、`reused=false`；覆盖 `covered_seconds=20.0 / covered_percent=100.0`；分块记录 `recordings_total=1`。
- 浏览器（headless Chrome，`node tests/browser_activity.mjs ...`）：页面扫描时进度条/状态可见（`progressSnapshot.visible=true`，`width=1%` 起步）、完成后显示“扫描完成：新扫描 1 块、复用 0 块，发现 1 个活动片段”、活动列表 1 行（11:03:05–11:03:19 / 14.0 秒 / 最大 1 人 / 平均 1.0 / 最大置信度 0.87 / 13 帧 @1fps）；无 console/page/log 错误；截图 `_tmp_verify/activity-real.png`。

#### 真实活动片段播放（原样 H.265，不转码）
- 浏览器点击活动段“播放”：task `activity_playback` `2f8c5d109e7344558d54e943f8e5dc75` `succeeded`；`playback_id=a7e74c9885a742cb8f036eb597ddfe8b`；原始文件 **hevc / 1280×720 / 14.52 秒 / 2,005,563 字节**，`transcoded=false`、`vps_deleted=true`、`duration_sec=14.52`、`file_url=/api/activity/play/<id>/file`。
- 直接 API 复核：task `48122381eef140fe960a3f9a50f1c21e` → `playback_id=c9df83f2af554ae38459fddcdf82ed47`，原始文件同为 2,005,563 字节 / 14.52 秒 / hevc / 1280×720；`GET file` 带 `Range: bytes=0-1023` 返回 `206`、`Content-Range: bytes 0-1023/2005563`、`Accept-Ranges: bytes`；完整文件保存到 `_tmp_verify/real_playback_030305_030319.mp4` 并用 ffmpeg 探测确认可解析。
- 浏览器兼容性：Chrome headless 对原样 H.265 `<video>` 报 `error.code=4`（不支持格式），页面按 item 61 显示明确中文提示“浏览器不支持该视频格式（活动片段为原始 H.265/HEVC 时不支持）…下载该文件（原始 MP4，不转码）”，并显示原文件下载按钮（`/api/activity/play/<id>/download`）；未做任何 H.264 转码；截图 `_tmp_verify/activity-real-player.png`。
- 清理：点击“关闭播放并清理临时文件”后 `DELETE /api/activity/play/<id>` 返回 `200`、`deleted=true`、`delete_reason=ended`，本地临时文件删除、再次 GET 文件 `404`；`data/playback/` 为空。

#### 任意时间段下载（原样 H.265，不转码）
- 页面下载（`browser_activity.mjs`）：task `nvr_download` `691cb99982364bc8ba3100e0c29a3d13` `succeeded`，`download_id=136bf2d33b7640e59dde747f412e8eb8`，文件名 `nvr_34020000001310000001_20261228T030259Z_20261228T030319Z.mp4`，**hevc / 20.46 秒 / 2,774,831 字节**，`transcoded=false`、`vps_deleted=true`；页面“录像已就绪”并显示下载链接/触发浏览器下载；完整下载后本地临时文件自动删除（DB `delete_reason=download_completed`）。
- 直接 API 复核：`POST /api/gb28181/channels/34020000001310000001/download` `{start:"2026-12-28T03:02:59Z",end:"2026-12-28T03:03:19Z"}` → task `818f4c5a0913451a81a45ed51080d72a` `succeeded`，`download_id=e86651603e154c11883b3966d0b92386`，`nvr_records=1`，`duration_sec=20.46`、`size_bytes=2,774,831`、`video_codec=hevc`、`transcoded=false`、`vps_deleted=true`；`GET /api/gb28181/downloads/<id>/file` 返回 `200`、`Content-Type: video/mp4`、`Content-Disposition: attachment; filename="nvr_34020000001310000001_20261228T030259Z_20261228T030319Z.mp4"`；保存为 `_tmp_verify/real_download_030259_030319.mp4`，ffmpeg 探测 **20.46 秒 / 1280×720 / hevc**；响应完成后本地 `data/downloads/<id>.mp4` 已删除（`dl_temp_after=False`），再次 GET 返回 `404`。
- 上限提示：页面把结束时间设为开始后 700 秒并点击下载，立即显示中文错误“下载时长 700 秒超过单次上限 600 秒（10 分钟），请缩短时间段后重试”，未访问 VPS。

#### 清理 / 无乐橙 / 重启确认
- VPS 清理确认（全部真实任务完成后）：`GET /api/cameras/gb-34020000001310000001` → `recording_enabled=false`；`GET /api/recordings?camera_id=gb-34020000001310000001` → `total=0`；SSH `find /var/lib/mibee-nvr -type f \( -name '*.mp4' -o -name '*.ts' -o -name '*.flv' \)` 数量 `0`；`ss` 30000 端口已建立连接数 `0`；`free -m` 已用约 990 MB / 1613 MB；`journalctl -u mibee-nvr` 无活动 playback 会话；本地 `data/playback/`、`data/downloads/`、`data/tmp/` 均为空；`/api/storage` 仍为 `used_bytes=82,534,606`、`video_files=6`、上限 1GB（本功能未占用 `data/videos` 配额、未新增视频记录）。
- 无乐橙确认：服务日志（重启后新日志 `data/server.out.log` / `data/server.err.log`）中所有 httpx 请求均为 `http://127.0.0.1:19090/api/...`（MiBeeNvr 隧道）；`grep -inE "lechange|easy4ip|ezviz|openapi.imou|lcapi"` 为空；`app/` 源码与 `.env.example` 无乐橙接口标识，页面/README/docs 写明“所有视频流量只经 VPS MiBeeNvr 国标平台，不调用乐橙云”。
- 重启确认：服务重启后 `/api/health` 返回 `status=ok`、`version=2.0.0`、`database.ok=true`、`gb28181.configured=true`；`GET /api/activity/segments` 仍返回 1 段活动（03:03:05–03:03:19，13 帧，覆盖 100%）；首页含 `#activityCard`/`#actPlayer`/“不调用乐橙云”；真实 headless Chrome smoke（`PAGE_SCREENSHOT=_tmp_verify/page-after.png`）通过，无 console/page/log 错误（断言活动区块/流量说明/下载限制文案/通道同步）。

### 6.6 现代视频运营中台 UI / 视频重命名与删除真实验证（2026-12-28 17:32–17:44 +08:00）

环境：本机服务 `127.0.0.1:8000` 重启后加载当前代码（`python -m app`，日志 `logs/app-out.log` / `logs/app-err.log`），`/api/health` 返回 `status=ok`；验证脚本与截图位于仓库外 `C:/Users/42220/.orca/bots/bot-10/proposals/imou-video-ui/impl-verify/`（不提交）。

- **后端与前端自动化（本次修复）**：`.venv/Scripts/python.exe -m pytest -q` → `90 passed, 3 skipped`（新增 `test_video_management.py` 的帧越界跳过、Windows 占用 409 回滚、瞬时占用重试成功、真实打开文件占用释放后删除成功、暂存目录启动清理 5 项，以及 `test_nvr_history_api.py` 的“无索引录像不拉流”“残留活动会话先停止再拉取”“索引查询失败脱敏”3 项；`tests/test_frontend_browser.py` 运行更新后的真实 Chrome `browser_smoke.mjs`，覆盖 409/500/断网/404 错误提示与 NVR 查询/拉取 Mock 流程）。
- **浏览器 smoke（真实 headless Chrome，`node tests/browser_smoke.mjs`）**：8 模块切换、概览 KPI/健康/存储真实数据、卡片「⋯」菜单 fixed 定位与 1440/390 视口内约束（390 视口 rect `left=22,right=322,bottom=836.5 <= 844`）、重命名空名校验 + XSS 名称 `<img src=x onerror=...>` 转义（`window.__xss=0`、卡片/概览无注入 img）、抽屉重命名同步、删除取消不请求后端、确认删除真实 DELETE（API 404、卡片移除、`video_files 7→6`、`used_bytes - size_bytes`）、结果筛选/分页/帧抽屉上一帧下一帧、移动端 8 模块横向溢出均为 `0`、0 console error / 0 pageerror / 0 资源错误 / 0 外部请求、自动轮询无重叠、`app.js?v=` 缓存破坏与 `no-cache` 头、磁盘与服务端 app.js 哈希一致。
- **浏览器活动回放（真实短窗口，`node tests/browser_activity.mjs`）**：通道 `34020000001310000001`，窗口 `2026-12-28T03:02:59Z ~ 03:03:19Z`；扫描命中已有覆盖复用缓存（1/1 分块，覆盖 100%）并显示 1 个活动段；点击活动段真实拉取原始 H.265 MP4（14.5 秒 / 1.9 MB / hevc，`vps_deleted=true`），Chrome headless 报 `error.code=4`，页面显示明确中文 H.265/HEVC 提示与 `/download` 下载按钮；关闭播放器后临时文件 GET 404（DELETE 生效）。任意时间段下载（同窗口）经确认弹窗 → `nvr_download` 任务成功（20.5 秒 / 2.6 MB / hevc，`download_url=/api/gb28181/downloads/<id>/file`），点「删除临时文件（DELETE）」后 `delete_reason=cancelled`、未进入视频库；下载前后视频总数均为 15；无 console/page/log 错误。
- **截图与 end-to-end 汇总脚本（`verify_shots.mjs` / `verification-summary.txt`）**：18 张截图覆盖 8 模块、视频库卡片菜单/重命名弹窗/重命名后/删除确认/删除后、检测结果与帧抽屉、NVR 查询结果、活动段时间线/列表/播放器（H.265 提示+下载兜底）/下载确认与就绪/清理、任务中心、390 移动端概览与视频库；`verification-summary.txt` 记录 0 console error / 0 page error / 0 资源错误 / 0 外部请求；UI 真实重命名自建视频 `运营中台_待重命名测试.mp4 → 运营中台_真实重命名测试.mp4` 后删除，DELETE 返回 404 后卡片移除，存储回到基线 `used_bytes=82,534,606 / video_files=6 / videos=15`。
- **真实功能回归（不破坏既有 15 个视频，测试视频全部用新 DELETE 清理）**：
  - 本地上传 `e2e_item59_*.mp4`（4 秒 320×240）→ 重命名校验（空名/121 字符/控制字符均 400；成功 200 且磁盘文件字节不变、存储不变）→ `POST /api/videos/{id}/analyze` 成功（4 帧，平均推理 46.01 ms）→ `/results` 可查、源视频按策略删除（`file_available=false`）→ 新 `DELETE /api/videos/{id}`（`deleted_files` 含缩略图与 4 张抽帧、`records={videos:1,analyses:1,frames:4,detections:0,tasks:1}`；GET video/results/task 均 404；再次 DELETE 404；其余视频 15 个不变；`GET /api/storage` 回到基线）→ 证据 `e2e_item59_report.json`。
  - 真实国标取流录制（频道 `34020000001310000001`，`duration_sec=6`、`auto_analyze=false`）：任务 `49922395c0d94dacae163681ff9d5164` `succeeded`，录制片段 5.846 秒 / 671,831 字节，`vps_deleted=true`；视频 #22 登记后经新 DELETE 清理（`deleted_files` 含源文件与缩略图，storage 从 83,206,437 / 7 文件回到 82,534,606 / 6 文件）；`GET recordings` 在录制前后均为 `total=0`（VPS 无残留录像）。
  - 手动 INVITE / BYE：`POST .../invite` 返回 `invite_sent`，1.5 秒后 `POST .../bye` 返回 `bye_sent`，录制列表仍 `total=0`、无新流/新录像。
  - NVR 已保存录像查询与短拉取：近 24h 查询 `count=26`；取最新录像内 8 秒窗口 `2026-12-28T09:00:02Z ~ 09:00:10Z`、`mode=playback`、`auto_analyze=false`，任务 `b8ab69c3b34a453284ab16933c5368d2` `succeeded`（`recordings_found=1`、`frames_seen=124`、新录制 20.47 秒 / 1,142,555 字节、`vps_deleted=true`），视频 #23 经新 DELETE 清理（源文件/缩略图删除、任务记录删除、storage 回基线）。
  - 证据文件：`e2e_item59_report.json`、`e2e_gb_nvr_report.json`、`verification-summary.txt`、`verification-summary.json` 与全部截图都在 `impl-verify/`；`data/videos` 仍 6 个既有源文件、`data/playback` / `data/downloads` / `data/tmp` 均为空、`/api/storage` 仍为基线 82,534,606 字节 / 6 文件。

### 6.7 删除/NVR 拉取修复与 8000 常驻真实验证（2026-12-28 18:00–18:25 +08:00）

- **8000 原实例退出原因**：旧实例日志 `logs/app-out.log` / `logs/app-err.log` 止于 `17:52:13` 且无 traceback、无 shutdown 日志，随后端口无监听；属随启动终端/会话被回收的外部终止。改为 `start.cmd`（WMI → `scripts/server_daemon.py` 父进程 `WmiPrvSE.exe` → `.venv\Scripts\python.exe -m app`，守护进程 PID 常驻）后，`127.0.0.1:8000` 在工作者会话关闭后仍存活；重复执行 `start.cmd` 输出“服务已在运行…不重复启动”，不会起第二个实例；`logs/daemon.log`、`logs/server.err.log`、`logs/server.out.log` 可查。
- **浏览器回归（真实 headless Chrome，`node tests/browser_smoke.mjs`）**：mock 上游模式下 `ok=true`、0 console error / 0 pageerror / 0 未预期资源错误；覆盖删除 409/500/断网在弹窗内显示中文错误并保留卡片、DELETE 404 失效卡片清理、重命名 500 错误与卡片保持、删除成功后的卡片移除/`/api/storage` 与概览存储同步、NVR 502 隧道提示 + 手动兜底、NVR 查询列表与拉取任务（校验提交 `mode/start/end/auto_analyze` 与完成文案）。
- **真实 NVR 页面拉取（`NVR_REAL_E2E=1 node tests/browser_smoke.mjs`）**：真实通道 `34020000001310000001` 页面查询最近录像窗口 → 点击“拉取并分析”（`playback`、不自动分析）→ 任务 `053c5b49ac78427f8b0544af21600a6a` `succeeded`，页面显示“NVR 历史录像回放完成：生成 1 个视频片段。视频 #49 已导入”；测试视频已通过真实 `DELETE /api/videos/49` 清理，卡片刷新移除；`nvrFlow.mode=real`、0 console error / 0 pageerror / 0 未预期资源错误。
- **截图（不提交，`D:/PI/imou-video/_tmp_verify/`）**：`page-after.png`、`delete-error-409.png`、`nvr-error.png`、`nvr-records.png`、`nvr-success.png`、`nvr-real-records.png`、`nvr-real-success.png`、`page-after-real.png`。
- **本地/服务验证**：`scripts/start.ps1 -Status` 端口监听与 `/api/health=ok`；`-InstallAutostart` 写入当前用户 `HKCU:\Software\Microsoft\Windows\CurrentVersion\Run\ImouVideoServer` 登录自启动；守护进程父进程为 `WmiPrvSE.exe`（脱离 Orca/终端会话）。

### 6.8 item 65 超时截断修复 / 大分块 / Playback vs Download / 多路并行评估（2026-12-29；方案 C 流水线重叠实施后实测见 6.9）

**超时来源（已证实为应用侧，不是 MiBeeNvr 硬限制）**
- 旧任务 `6d7d368e`（60 块 × 60s 窗口）VPS 日志每块 `fetch started 08:07:19.668 → playback BYE sent 08:08:04.744 = 45.076s`，正是本地 `MIBEENVR_HISTORY_TIMEOUT_SEC=45` 到期后应用调用 `DELETE .../playback` 触发 BYE；每块只拿到 `frames_total=44`（约 44s），60 块共 2639 帧（完整应约 3600）。
- MiBeeNvr 源码（`D:/PI/mibee-nvr-fix/src/gb28181-go`）与 VPS 配置确认：站端无 45s 硬限制；仅 `playbackStartupTimeout=30s`（无媒体回收）、`playbackStallTimeout=12s`（流结束后静默约 12–15s 才判定 ended，构成每块约 +15s 尾部）、`stall_watchdog=90s`。截断根因是应用固定 45s 等待短于 60s 块实际拉取时长。

**修复与优化（默认配置）**
- `MIBEENVR_HISTORY_TIMEOUT_SEC=0`（默认自动）：`超时 = min(实际请求窗口 + MIBEENVR_HISTORY_TIMEOUT_MARGIN_SEC(默认30), MIBEENVR_HISTORY_TIMEOUT_MAX_SEC(默认1800))`；`>0` 仍为显式固定超时（兼容旧配置，受 max 约束）；超时/异常仍 `DELETE` 停止并失败。回放/下载/活动扫描/历史拉取共用该规则，结果返回 `timeout_sec`。
- `ACTIVITY_CHUNK_SEC` 默认 `300`（可配置 2–600，单次扫描≤24h 不变）；活动扫描对待扫描范围一次预查询 `records` 复用录像索引（预查询失败回退逐块）；单块多片段下载后 API 立即删除并统一一次 SSH 批量复核/兜底删除；保留缓存复用、断点续扫、进度、取消、合并逻辑。
- 活动扫描本来就是每块先下载原始片段到 `data/tmp/activity_*`，再 `ffmpeg` 1fps 抽帧、本地 YOLO 检测（实测约 2s/分钟，不是瓶颈）；瓶颈在设备实时回放取流与下载。

**真实短扫描（通道 `34020000001310000001`，都是未覆盖段、单分块）**

| 分块 | 任务/窗口 | 帧数/人形帧 | 耗时分解（HTTP 日志与任务时间） | 总耗时 |
| --- | --- | --- | --- | --- |
| 60s | `21d08388` / `03:05:00Z~03:06:00Z` | `frames_total=60`（无 44 截断）、人形 6、覆盖 100% | 解析/预查询/基线/POST 0.4s；fetch 75.7s（窗口 60s + 约 15s 尾部，VPS 912 帧）；落盘等待 0.1s；2 片段下载+删除 18.1s；批 SSH 复核+拼接/抽帧/检测/写库约 9.5s | 104s（01:48:20→01:50:04Z） |
| 300s | `8e793e7d` / `03:00:00Z~03:05:00Z` | `frames_total=296`（≈300，无截断）、人形 144、活动段 1 段 219s（最大 2 人）、覆盖 100% | 预查询/基线/POST 0.6s；fetch 315.1s（VPS 4501 帧，窗口 300s + 约 15s 尾部）；落盘等待 0.04s；10 片段下载+API 删除 92.1s；批 SSH 复核+拼接/抽帧/检测/写库 28s | 437s（01:40:20→01:47:37Z） |

- 对比：每媒体秒墙钟 60s 块 1.73 s/s、300s 块 1.46 s/s；每块固定尾部约 15s 与下载（约 0.41–0.46 MB/s，SSH 隧道约 3.3–3.7 Mbps）随字节线性增长；300s 块显著摊薄尾部/索引/启动开销。按单路推算 1h 完整扫描：300s 块约 87 分钟，60s 块约 104 分钟（旧 45s 截断 65 分钟但每 60s 漏约 16s，不可用）。残留：10 片段 concat 后 1fps 采样 296/300（约 1.3%，片段边界 PTS/容器时长漂移，解码帧数 4501 完整；60s 2 片段为 60/60）；后续可评估避免 concat 边界丢样。

**同一 3 分钟窗口 Playback vs Download（`03:00:00Z~03:03:00Z`，1280×720 H.265 无音频，有人活动）**

| 指标 | Playback | Download |
| --- | --- | --- |
| POST 返回 | 0.097s | 0.123s |
| fetch 墙钟（POST→active=false） | 195.42s（180s 窗口 + 15.4s 尾部，2701 帧） | 195.50s（2701 帧） |
| 新录制片段 | 6 段，共 23,171,367 字节（单段 31.8–34.7s；容器时长和 194.36s） | 6 段，共 23,171,367 字节（逐段字节完全相同） |
| 合并后媒体/解码 | 177.88s（ffmpeg Duration）/ 2701 帧可解码（rc=0，5 条片段边界 DTS 提示）；1280×720，bitrate 1041.47 kbps | 177.88s / 2701 帧（rc=0，同样 5 条提示）；bitrate 相同 |
| 下载+删除（本地落盘） | 56.59s（约 0.41 MB/s） | 56.90s |
| 总墙钟（POST→合并文件就绪） | 252.40s（0.705× 实时；fetch 段 0.91× 实时） | 252.84s（0.704×；fetch 段 0.91×） |
| VPS 资源（MiBeeNvr cgroup） | CPU 4.15s/4.2min；RSS 约 72–76 MB；memory.peak 261 MB 未变化 | CPU 4.18s；RSS 约 72 MB |

结论：DH-NVR808-64-HDS2 对 `s=Download` 未产生超实时/更低固定开销（设备仍按接近实时推送，且 MiBeeNvr 同样有约 15s 结束尾部）；两者耗时/字节/帧数一致。**现有活动扫描本来就是每块先下载到本地再抽帧/检测**，瓶颈在设备实时取流（约 1x）+ MiBeeNvr 尾部 + SSH 隧道下载（约 0.41 MB/s），不在本地检测（约 2s/分钟）。不建议扫描改用 download 模式；后续可评估“取流过程中边下已落盘片段”的并发下载优化以隐藏下载时间，但涉及录制清理时序，需单独验证，本次未改。

**多路并行可行性（只读评估 + 现有条件下实测；未改 VPS 配置/端口/安全组）**
- MiBeeNvr/gb28181-go 源码：`PortManager` 每个 INVITE 会话独占一个端口（无 SO_REUSEPORT/同端口多路复用，各会话独立 TCP 监听与 SSRC）；`playbacks`/`playbackSessions` 按 channelID 管理，**同通道**新拉取会先停止旧拉取（`StopPlayback` → BYE），不能同通道并发；**不同通道**并发受端口池限制，`port_range=30000-30000` 时第二个会话在分配端口即失败。
- 实测（当前配置）：CH1 启动 playback 后立即启动 CH2 playback → CH2 返回 `HTTP 502 playback start failed: ... failed to allocate port: gb28181: no available RTP ports`；`ss` 仅见 `172.28.55.189:30000 ← 120.196.153.210` 单条连接；CH1 不受影响。同通道第二次 playback 被接受并替换首个（日志 BYE/session stopped 第一路后新建第二路，状态 start/end 更新为第二路）。清理后 `recordings total=0`、无 mp4、30000 无连接、`recording_enabled=false`。
- 设备：Dahua DH-NVR808-64-HDS2（64 路/8 盘位）。同系列公开资料：808-16-HDS2 与 808-64-HDS3/I 均标注“最大支持 16 路回放”、解码约 16×1080P/32×720P；808-64-HDS2 精确页面未取到，按同系列推断并非 2–3 路上限（需端口放开后实测 GB28181 并发会话）。实测单路 720p H.265 码率约 **1.04 Mbps**，每路需约 1.04 Mbps 设备上行 + VPS→本机同量级下行（SSH 隧道单流实测约 0.41 MB/s≈3.3 Mbps）；N 路约 N×1.04 Mbps（3 路约 3.1 Mbps 上行 + 下载）。
- VPS/本机容量：VPS 2C/1.6G（当前其他服务占用后约 600MB 可用；MiBeeNvr `MemoryMax=400M`、`GOMEMLIMIT=256MiB`、单流 RSS≈70–76MB、历史峰值 261MB；磁盘剩 22GB）；2–3 路内存/CPU 余量可接受（单流 CPU 约 4s/4min），5 路需监控 400M 上限与磁盘临时文件（每路 5min 块约 42MB），10 路风险高。本机 6 核：10 路 × 1fps × 约 35ms ≈ 0.35 核理论推理 + ffmpeg/下载，CPU 不是首要瓶颈；SSH 隧道带宽（约 3.3 Mbps 量级）与 VPS 内存/公网带宽、设备并发能力才是限制。
- 需要老板批准的改动清单（本次均未执行）：① VPS `mibee-nvr.yaml` 的 `gb28181.port_range` 从 `30000-30000` 扩为 `30000-(30000+N-1)` 并在低峰重启 mibee-nvr（`media_transport=tcp-passive`、`auto-INVITE=0`、`stall_watchdog=90s` 可保持不变）；② 阿里云安全组入站放行 TCP `30000-(30000+N-1)`（建议仅放行设备源 IP `120.196.153.210/32`；若源 IP 不固定则按现有 30000 规则处理风险更高）；③ 本机应用改造：全局 `operation_lock` 改为可配置 N 并发信号量 + 按通道锁（同通道仍串行），并补充并发/清理/回归测试；④ 端口放开后做 2–3 路真实并发验证（监控 VPS 内存/CPU/网卡、设备日志、本机下载与检测），再决定是否扩到 5 路。
- 建议与预期：先上 **2 路**、观察后最多 **3 路**（开放 TCP 30000-30001 或 30000-30002）；仅并行不同通道，禁止同通道并发（MiBeeNvr 会替换）。单通道 1h 扫描约 87 分钟（300s 块；60s 块约 104 分钟）；并行不会加速单通道（每路仍是实时流且同通道仅允许一个 fetch），N 路并行可让 N 个通道在约 87–100 分钟内都完成（受共享隧道下载/CPU/内存影响可能略慢），不是把单路 1h 变 1h/N。download 模式不更快；未来单通道可考虑边取边下，但需单独设计与验证。


### 6.9 item 65 方案 A+B+C 已实施：动态超时 + 默认 300s 分块 + 下载/分析流水线重叠（2026-12-29）

**实现摘要**
- **A 动态超时（修 45s 截断）**：`MIBEENVR_HISTORY_TIMEOUT_SEC=0`（默认）按实际请求窗口动态计算 `min(窗口 + MIBEENVR_HISTORY_TIMEOUT_MARGIN_SEC(30), MIBEENVR_HISTORY_TIMEOUT_MAX_SEC(1800))`；显式 `>0` 保持固定超时兼容并受 MAX 约束；`/api/gb28181/status` 返回三个配置项，回放/下载/历史/活动扫描结果返回 `timeout_sec`；超时仍 `DELETE` 停止并失败。
- **B 默认 300s 分块 + 批量清理**：`ACTIVITY_CHUNK_SEC` 默认 300（2–600 可配）；扫描待处理范围一次预查询 `records` 复用录像索引；下载后逐片段立即 `DELETE /api/recordings/{id}` 并复核 404，单块多片段 SSH 文件复核合并为一次批量调用（残留则批量 `rm -f` 兜底并复核）。
- **C 下载/分析流水线重叠**：把单路 fetch 阶段与后处理队列分离。`pipeline.fetch_nvr_window_records` 仅在占用唯一 TCP 30000 的 fetch 阶段持 `operation_lock`，拿到新录制列表并登记归属后立即释放锁；由单一后台 worker 执行 `download_nvr_recordings`（HTTP 下载 → 逐片段 API 删除 → 批量 SSH 复核）→ 拼接 → 1fps 抽帧 → 人形检测 → 跨块合并写库，同时下一块开始 fetch；`Semaphore(2)` 限制最多 2 个已 fetch 未完成后处理的分块；不并发两个 fetch、不并行多通道。仅后处理完成后才写 `activity_scan_chunks.status=succeeded` 计入覆盖，崩溃/取消/失败不会把未处理分块当已覆盖；取消/失败/超时时清理活动会话、本次新建及未下载的 VPS 录像（批量 SSH 复核）、后台队列与 `data/tmp/activity_*` 临时文件；用户播放/下载仍经 `operation_lock` 与单路 fetch 排队。任务结果新增 `pipeline`、`wall_sec`、`chunk_timings[]`（每块 fetch/download/delete/ssh_verify/post 与相对时间线）。

**真实短测（默认配置，常驻 8000 新代码，通道 `34020000001310000001`，窗口 `2026-12-28T03:06:00Z~03:13:00Z`，420s，两块：300s + 120s）**
- 任务 `5784fd473a164257ab95b20d0eb59f4e`：`succeeded`，`02:40:19Z→02:48:42Z`，`result.wall_sec=502.469s`（8m22s，0.196× 额外开销，即 **1.196× 实时**）；覆盖 `420/420s=100%`；分块均 `succeeded`（recordings_total=1/1）。
- 结果：`frames_total=416`（297+119，为窗口 420s 的 99.0%，无超时截断；两块 `fetch_timeout_sec=330/150s`，实际 fetch 315.5/135.9s）；`frames_with_person=204`；3 个活动段：`03:06:42–03:07:40`（58s，最大 2 人，max_conf 0.9181，samples 52）、`03:08:44–03:10:26`（102s，最大 3 人，max_conf 0.9005，samples 102）、`03:11:53–03:12:52`（59s，最大 2 人，max_conf 0.9102，samples 50）。

| 块 | 窗口 | fetch（timeout） | 下载/删除/SSH复核 | 后处理（拼接+抽帧+检测+写库） | 帧数/人形帧 | 段 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 03:06–03:11（300s） | 315.469s（330s；VPS 4505 帧） | 91.546s / 1.217s / 1.750s（10 片段 38,603,271B） | 24.500s（410.328→434.828s） | 297 / 154 | 2 |
| 2 | 03:11–03:13（120s） | 135.875s（150s；VPS 1801 帧） | 36.047s / 0.594s / 1.437s（4 片段 15,524,988B） | 12.828s（489.594→502.422s） | 119 / 50 | 1 |

- **流水线重叠实测**：块 2 fetch 在 `t=315.469s`（块 1 下载开始的同一时刻）启动，持续到 `t=451.344s`；块 1 的下载+删除+SSH复核+后处理 `315.469→434.828s`（共 119.36s）完全落在块 2 fetch 窗口内被隐藏。按顺序总和 `fetch+download+post=616.265s` 对比实际 `wall_sec=502.469s`，**节省 113.8s（18.5%）**。
- **1h 推算**：12×300s 块时每块 fetch≈315.5s（300s 实时 + 约 15.5s MiBeeNvr 结束尾部）→ `12×315.5≈3786s（63.1min）`，仅最后一块需追加约 120s 下载+后处理（其余块均被下一块 fetch 隐藏）→ 加上准备/落盘等待约 2s，预计完整 1h 约 **65.2 分钟（≈1.09× 实时）**，接近单路物理下限 60 分钟（不可消除：设备 1× 回放 + 每块约 15s MiBeeNvr 尾部）；若改 60s 块约 60×75.5s+最后约 28s ≈ **76 分钟**（仍显著优于串行 104 分钟）。300s 块仍有 concat 边界采样损耗（本次 416/420≈1.0%，此前 296/300≈1.3%）；不提供多通道并行能力（单端口限制不变）。

**清理与状态确认（短测前后 + 最终复查）**
- VPS：`recordings total=0`、`find /var/lib/mibee-nvr -name '*.mp4'` 计数 0、`ss` 30000 无连接、通道 `recording_enabled=false`、`mibee-nvr` active；`mibee-nvr.yaml` SHA-256 前后一致 `4e255114118adc49809df9118762a1cbff47e35e9c00e2518853fce264bf6936`（`port_range=30000-30000`、`media_transport=tcp-passive`、`stall_watchdog=90s` 未改，未动安全组/NVR 配置）。
- 本地：`data/tmp` 无 `activity_*` 残留；`/api/storage` 前后均 `82,534,606B / 1GB（7.7%，6 个视频文件）`；8000 常驻 `scripts/start.ps1` 守护（WMI 脱离会话），`/api/health=ok`、`/api/activity/config` 默认 `chunk_sec=300`、`/api/gb28181/status` 默认 `history_timeout=0/margin=30/max=1800`；全程只访问 MiBeeNvr（127.0.0.1:19090 隧道）与 SSH，无乐橙请求。
- **app.db 清理**：备份 `D:/PI/imou-video/_tmp_verify/app.db.before_item65_cleanup.bak` 后精确删除评估遗留 2 条测试扫描（任务 `8e793e7d351f4340bce0bfa63c53f7a4`、`21d08388f77c4a9c90c02f33eef0a9eb`，对应 2 分块与 1 合并活动段 id 14；通道 `34020000001310000001`，`03:00–03:06Z`）；`GET /api/activity/scans` 已不再显示这两条，其余历史任务保留。
- **测试与产物**：`pytest -q` 全量 `99 passed, 3 skipped`；`tests/test_frontend_browser.py`（headless Chrome `browser_smoke`）在重启后的新 8000 上 `1 passed`；真实活动浏览器回归 `node tests/browser_activity.mjs`（窗口 `03:06:42Z~03:06:52Z`，复用覆盖 1 块、显示活动段 #15 58s）通过：点击播放真实拉取原始 H.265（7.3 MB，fetch+下载约 90–100s；脚本播放加载等待由 90s 调整为 180s 以适配真实活动段长于旧 20s 测试段）、Chrome `error.code=4` 显示中文 H.265 不转码提示 + 原文件下载按钮、关闭后临时文件 DELETE/404；时间下载 10.7s/1.4MB hevc 就绪并 DELETE 清理；视频库 17→17、0 console/page/资源错误。截图/日志：`D:/PI/imou-video/_tmp_verify/item65_real_test.log`、`item65_real_test_task.json`、`item65_real_test_snapshots.json`、`item65_browser_activity.png`、`item65_browser_activity-player.png`、`item65_browser_activity.log`。

---

### 6.10 大华 NetSDK 局域网直连（v2.1，2026-12-29）

- **官方 SDK 获取与安装**：大华官网 `https://support.dahuatech.com/sdkindex/sdkExploit` 的设备网络SDK列表显示最新 `设备网络SDK_C_Win64_IS_V3.061.0000002.0.R.261113`（2026-11-27）；官网下载需大华账号登录/扫码。本次使用官方发布包 `General_NetSDK_Eng_CSharp_Win64_IS_V3.058.0000004.0.R.2410211.zip`（64,961,553 字节，SHA-256 `4337b7b30db865afe33684464f65ce91271a3b2e6b699cb2fe5afdcd388279e3`），官方示例 `Demos/PlayBackAndDownloadDemo/NetSDKCS/NetSDK.cs`、`PlayBackAndDownloadDemo.cs`、`NetSDKStruct.cs` 即本次实现依据；SDK 二进制仅安装到 `.cache/dahua_sdk/sdk/libs`，不提交 Git。
- **代码实现**：`app/dahua_netsdk.py`（ctypes 调用 `dhnetsdk.dll`：`CLIENT_InitEx` / `CLIENT_LoginEx2` / `CLIENT_SetDeviceMode` / `CLIENT_QueryRecordFile` / `CLIENT_DownloadByTimeEx` / `CLIENT_GetDownloadPos` / `CLIENT_StopDownload` / `CLIENT_Logout`，结构体大小实测 24 / 196 / 100 字节与官方 C# 一致；`DahuaNetSdkPool` 支持多台 NVR 按 `nvr_id` 独立路由/通道映射/时区/码流、`reconfigure()` 热加载，旧单台配置兼容）；`app/config.py` 解析 `DAHUA_NVR_<ID>_*` 与旧 `DAHUA_NVR_*` 共存（`DAHUA_NVR_NAME` 可选）；`app/dahua_config_store.py` 实现配置页校验、`.env` 行级原子更新（保留其它配置/注释、密码只写不读、已有留空保持、删除对应键）与热加载；`app/media.py` 新增 `remux_dav_to_mp4`；`app/pipeline.py` 新增 `dahua_download` 后台任务并在参数/结果/`source_ref` 记录 `nvr_id/nvr_name`；`app/activity.py` 直连扫描按 `nvr_id` 解析独立映射；`app/main.py` 大华接口支持 `nvr_id` 并新增 `GET/PUT /api/dahua/config`；页面「配置」页管理多台 NVR 并自动写 `.env`，「大华直连」与活动扫描均有录像机下拉选择。
- **本机真实验证**：
  - 真实官方 `dhnetsdk.dll` 可正常加载（`DahuaSdkLibrary` 初始化成功）；对 `127.0.0.1:1` 登录快速失败并返回可读中文错误码（无崩溃、无密码泄露）。
  - 官方示例包附带的真实 DAV 样本 `sample.dav`（69,079 字节，4 秒 640×480 H.264/A-law）：`ffmpeg -i` 识别为 `dhav` 解复用；`remux_dav_to_mp4` 无损转封装 MP4 耗时 **0.091 秒**（输出 31,224 字节、4.0 秒、640×480、无音频）；再经真实 YOLO11n 模型（CPU）分析：**4 帧、4 帧全部处理成功、平均推理 39.54 ms/帧、总耗时 344.1 ms、检出 0 人形**（该样本画面无人物，非检测失败）。用同一 DAV 样本模拟直连任务可走通 `dahua_download → remux → 登记 source=dahua_netsdk → 结果查询`。
  - 官方 SDK 局域网设备广播搜索在本机 LAN 未发现大华 NVR（`CLIENT_StartSearchDevices` 0 设备）；后续在用户配置真实局域网 NVR 后实测：登录成功读取 64 个通道及 NVR 中定义的通道名称（如 `成品仓2`、`3F仓库` 等，`ChannelTitle` 返回 514ms），`GET /api/dahua/records` 对映射通道查到 3 段录像；~~真实 `CLIENT_DownloadByTimeEx` 下载速度尚未实测~~（**2026-12-31 item 72 已实测：1 小时直连扫描 12 块，下载 494,817,280 字节、约 107–120× 实时，总墙钟 415.26s，见 6.13**）；不要把测试替身或本地复制样本的耗时当作真实 LAN 速度。
- **自动化测试**：`pytest -q` → **128 passed, 3 skipped**（约 73 秒；2 个 skipped 为 Windows 当前权限无法创建符号链接，1 个为需设置环境变量的真实浏览器活动回归包装；`tests/test_frontend_browser.py` 的 headless Chrome smoke 在重启后的 8000 新代码上通过，默认 8 模块（含「预览」与隐藏模块入口拦截断言）、0 console/page/资源错误）。新增 `tests/test_dahua_netsdk.py`（9 项，含通道名 JSON 解析与 `CLIENT_QueryChannelName` 回退）、`tests/test_dahua_api.py`（5 项）、`tests/test_dahua_activity.py`（2 项）、`tests/test_dahua_multi_nvr.py`（4 项）、`tests/test_dahua_config_api.py`（3 项）、`tests/test_ui_convergence.py`（2 项）、`tests/test_dahua_preview.py`（4 项，抓图结构体 40/304/24、fake 顺序抓取/失败通道、预览 API 进度/清单/图片/409/503、二次截取清理），共 29 项，覆盖官方结构体/时间换算/通道映射/通道名称/错误码/真实 DLL 加载/fake SDK 查询与下载回调/停止清理/大小上限/接口 503-502-400/直连下载与分析/活动扫描 auto 直连与缓存复用/未配置与无映射/多台 NVR 配置与独立路由/按 NVR 通道映射/任务 `nvr_id` 记录/配置页 `.env` 写入与热加载/密码保留与脱敏/非法配置 400。
- **Web/API**：`/api/health`、`/api/config`、`/api/dahua/status` 均返回大华直连状态（含 `nvrs[]` 聚合列表）且不含凭据；未配置时「大华直连」页面显示红色“未配置大华 NVR 直连”。用户配置真实 NVR 后 `dahua.configured=true / ready=true`；`/api/dahua/channels` 返回 64 个通道且通道 `name` 为 NVR 定义名称（映射通道同时带 `channel_id`）；多台配置时页面「NVR 录像机」下拉框切换，通道/查询/下载请求自动携带 `nvr_id`；浏览器 smoke（默认 8 模块、可恢复 11 模块、0 console/page/资源错误）通过。顶部导航改为双层排版（品牌/状态 + 全宽模块栏），1920 宽屏下所有可见模块标签（含「配置」「预览」）全部可见；「配置」页单卡多列排版，密码框样式/只读态/通道映射宽列已统一。
- **通道画面预览验证**：真实 NVR 上 `POST /api/dahua/preview/capture` → 64 个通道顺序 `CLIENT_SnapPictureToFile` 截取：41 个在线通道成功（单通道约 75–228ms，JPEG 25KB–378KB，720p 画面），23 个离线/未接入通道按 1.5s 超时跳过并显示“网络错误”，整轮耗时约 40.2s；页面实时进度、卡片名称/映射 ID/截取时间、失败原因与点击放大灯箱均实测通过，刷新后从 `latest.json` 恢复最新画面；并发截取返回 409。真实截图像素与通道名称已人工核对（如 `成品仓2`、`3F仓库` 等）。预览图片为单帧 JPEG（非实时视频），保存在 `data/dahua_previews/<nvr_id>/`，不进入视频库/检测。
- **配置页面验证**：隔离 8012 服务（临时 env_file、无真实凭据）实测真实浏览器打开「配置」标签、新增录像机并点击「保存并应用」：页面写入临时 `.env` 的 `DAHUA_NVR_TESTNVR_*` 8 个键、接口返回 `saved=true` 并热加载（无需重启），密码输入框/页面 DOM 不回显密码；`tests/test_dahua_config_api.py` 另外验证保留 `.env` 注释/无关项、旧单台与索引键写入/删除、密码含 `# " ${HOME}` 引号转义并留空保持、热加载新 NVR 可立即读取通道列表、非法配置 400 不改 `.env`、重复解析 `.env` 结果一致。
- **多台 NVR 验证**：用隔离 8011 服务（真实 `.env` 的 NVR 复制一份为第二台测试项 `id=second`、名称“二号测试录像机”、独立临时 data，不改 `.env`）实测浏览器：「大华直连」NVR 下拉显示 2 台，切换 `second` 后通过 `?nvr_id=second` 重新登录并读取 64 个通道（684.7ms，`成品仓2` 等名称正确）；「活动回放」的「大华录像机」下拉显示 2 项；真实 8000 服务保持单台 `default` 兼容（`nvrs` 1 项、64 通道名称正常）。**未在两台不同物理 NVR 上同时联调**；可在页面「配置」新增第二台（保存自动写 `.env` 并热加载），或按 5.4.1 在 `.env` 添加 `DAHUA_NVR_<ID>_*` 后重启。
- **活动扫描流程改动**：`POST /api/activity/scans` 支持 `source=auto|mibeenvr|dahua`、`nvr_id` 与 `dahua_channel`；`auto` 在所选 `nvr_id` 的大华凭据+SDK 就绪且其独立通道映射可解析时优先直连，否则保持原 MiBeeNvr 流程。直连模式按块 `query → download → remux → 1fps 检测`，不经过 VPS 生成/删除录像与 SSH 复核；页面提供「大华录像机（直连用）」下拉选择。

### 6.11 页面收敛与一键安装（2026-12-29）

- **收敛验证**：默认 `UI_HIDDEN_VIEWS=gb,nvr,activity`；真实 8000 服务 `/api/config.ui.hidden_views=["gb","nvr","activity"]`、首页注入一致、默认 8 个可见模块（新增「预览」）；浏览器 smoke 通过（8 标签、隐藏模块入口点击回退概览、任务类型筛选隐藏旧类型、概览无国标健康行、顶部流量提示收敛），`tests/test_ui_convergence.py` 覆盖默认隐藏/恢复/非法值/`auto` 隧道判断/HTML 注入。隔离服务验证 `UI_HIDDEN_VIEWS=` 空值时恢复 11 模块注入与 SSH 隧道启用（未运行真实 NVR 流程）。
- **安装验证**：`install.cmd -Check`（真实浏览器/依赖/模型/SDK 诊断）通过；`install.cmd -SkipModel -SkipSdk -NoBrowser` 实测复用 `.venv`、安装依赖、保留 `.env`、调用 `start.ps1` 并复用运行中的 8000 服务成功；默认双击流程会继续启动服务并 `Start-Process http://127.0.0.1:8000/`。SDK 安装脚本新增 `.7z` 支持（7z/7zz/Windows tar 自动回退）。未在干净机器上验证从零创建 `.venv` 的完整网络安装（当前机器复用现有 `.venv`）。

### 6.12 局域网共享、登录与访问安全（2026-12-30）

- **后台认证**：新增 `app/auth.py` + `app/network.py`。`data/auth.json` 只保存 PBKDF2-HMAC-SHA256（210,000 次迭代、16 字节随机盐）与随机 `version_id`；会话为进程内随机会话 + HttpOnly/SameSite=Lax Cookie（HTTPS 时 Secure），默认 168 小时；重启、改密、重置密码（`version_id` 变化）使旧会话失效；登录失败 5 次/5 分钟按 IP 返回 429 + Retry-After；非 GET `/api/*` 校验 Origin/Referer 与 Host 一致（不一致 403）；设置密码后所有 `/api`、`/media`、`/docs`、`/openapi.json` 均需登录（`/api/health` 仅本机回环免登录供 `start.ps1` 健康检查）。
- **首次初始化/访问策略**：局域网监听（`APP_HOST=0.0.0.0`）且未设置密码时，服务器本机可访问并显示“设置访问密码”提示条；非回环客户端 `/api/auth/status` 返回 `access_granted=false`/`locked_reason=setup_on_host_required`，其它 `/api`/`/media` 返回 403 并提示到服务器本机初始化；设置密码后所有客户端都需登录（本机同样需登录）。仅本机模式（`APP_HOST=127.0.0.1`）未设置密码时保持原有开放本地使用，并提示可设置密码。
- **真实服务验证**：`.env` 已切换 `APP_HOST=0.0.0.0` 并通过 `scripts/start.ps1` 重启，`netstat` 显示 `0.0.0.0:8000 LISTENING`；本机 `GET /api/auth/status` 为 `lan_mode=true, access_granted=true, setup_required=true`，`GET /api/config` 200；从本机局域网地址 `http://192.168.100.17:8000` 请求 `status` 返回 `can_setup=false, access_granted=false, locked_reason=setup_on_host_required`，`GET /api/config` 返回 403 中文初始化提示。当前未设置管理员密码（留给用户在服务器本机首次设置），因此未在真实 `.env` 中写入任何测试密码或认证文件。
- **浏览器真实交互**：隔离 8014 服务（临时 data，不改 `.env`）实测：本机首次设置密码弹窗 → 设置成功并刷新 → “配置/访问与登录”显示“局域网已监听”、当前监听 `0.0.0.0`、访问地址、管理员密码已设置 → 退出登录 → 登录页错误密码显示“管理员密码错误” → 正确密码登录成功。隔离 8015 服务（预置测试密码，临时 data）实测开启管理员登录后的完整 `browser_smoke`：Node API 与 Chrome UI 均登录成功，全部断言通过（导航计数 2 = 登录页 + 刷新，`app.js` 200/304 接受），0 console/page/资源错误。
- **测试**：`pytest -q` → **135 passed, 3 skipped**（新增 `tests/test_auth_lan.py` 7 项：网络辅助/配置校验、局域网未初始化本机/远程策略、首次设置密码与哈希不落明文、限速/CSRF/改密使旧会话失效、双客户端独立会话与共享数据、WAL/busy_timeout、重置脚本 stdin 不输出密码、网络配置写 `.env` 保留注释/CRLF/其它键、重启后旧会话失效）。浏览器 smoke 在真实 8000 服务（LAN 未设密码、本机访问显示设置密码提示条）与隔离 8015 登录服务各通过 1 次。
- **安装/启动脚本**：`install.ps1` 新增默认局域网模式（`-LocalOnly` 切回本机）、`-NoFirewall`、`-NoStart` 等；尝试添加 Windows 防火墙规则 `Imou Video Monitor TCP 8000`（仅 Private + LocalSubnet，管理员权限才可写入），失败时打印可直接执行的 `New-NetFirewallRule` 命令。`start.ps1` 状态/启动输出本机与局域网访问地址，未设置密码时提示先初始化；`server_daemon.py` 启动服务前移除继承的 `APP_HOST` 并显式设置 `APP_PORT`（避免终端环境变量覆盖 `.env`）。`-InstallAutostart` 管理员下注册 SYSTEM 开机计划任务，否则回退 HKCU Run。**验证限制**：当前进程非管理员，Windows 防火墙规则未能实际创建、SYSTEM 计划任务未实测（脚本语法解析通过，失败提示逻辑已实现）；需以管理员身份运行 `install.cmd`/`start.cmd -InstallAutostart` 完成这两项系统级操作。

### 6.13 item 72：43 通道全量映射 + 真实 1 小时大华直连活动扫描（2026-12-31）

**通道映射（默认 NVR `default` / `192.168.110.176`）**

- 数据来源：MiBeeNvr 设备 `34020000001180000001` 过滤设备伪通道后 43 个 GB28181 通道（`gb_channels.json`）；大华 NVR `list_channels()` 64 个通道（`dahua_channels.json`）。
- `POST /api/dahua/mappings/auto`（`overwrite=true`，隔离实例临时 `.env` + 真实 NVR 只读）实测：`gb_total=43 / gb_mapped=42 / gb_unmapped=1`，NVR 64 通道已映射 42、未映射 22，`channel_map_env=DAHUA_NVR_CHANNEL_MAP`，`saved=true`，写入 `.env` 42 项（`.env` 已被 `.gitignore` 忽略、未入库）。真实 `.env` 已写回同一映射（修复前仅 2 项）。
- 未匹配：`34020000001310000065`（`GB_Chn_065`）无同名 NVR 通道，保持未映射并报告（不猜测）。
- 重名处理（按两侧通道顺序 LCS 对齐并报告）：`3F仓库` GB 9 ↔ NVR 9 匹配 9；`原膜仓` 3↔3 匹配 3；`成品仓` 2↔2 匹配 2；`涂头5F` 5↔5 匹配 5（GB 侧为 `Ϳͷ5F` 乱码，`normalize_channel_name` 还原）；`货梯4` GB 1 / NVR 2 匹配 1；`IPC` GB 3 / NVR 7 匹配 3；`办公室4F` GB 1 / NVR 2 匹配 1。映射顺序与 NVR 0–42 通道一致。
- 接口/页面验证：隔离 8016 真实数据 `GET /api/dahua/mappings?nvr_id=default` → 42/43（证据 `mapping_api_view.json`）；`POST /auto` 写入并热加载（`mapping_api_auto.json`）；`PUT` 手动编辑 2 项返回 `saved=true`、重复映射同一 NVR 通道返回 400；页面「配置 → 大华 NVR 通道映射」与活动页「大华录像机/大华通道号」在隔离浏览器 smoke 中无 JS/资源错误（`ui_smoke_8016.json`）。所有响应不含密码。

**真实 1 小时直连活动扫描（完整运行一次；`source=auto`）**

- 任务 `5b99d7353ab147ef9cf92fb7de2fc400`：`succeeded`，参数 `channel_id=34020000001310000001`（成品仓2）→ `source=dahua`、`nvr_id=default`、`dahua_channel=0`（auto 经映射自动定位），窗口 `2026-12-30T13:00:00Z ~ 14:00:00Z`（本地 21:00–22:00，records 确认 1 段完整 3600s / 496,893,952B），`chunk_sec=300`、12 块。
- 结果：`chunks_total=12 / chunks_scanned=12 / chunks_reused=0`，全部 `succeeded`（每块 `recordings_total=1`），`wall_sec=414.735s`（客户端 415.26s ≈ **6 分 55 秒**，8.68× 实时），`coverage=3600/3600s=100%`，`recordings_total=12`，`frames_total=3600`（每块 300 帧，1 fps 无缺帧），`frames_with_person=0`，`segments_found=0`（该时段成品仓2画面未检出人形，活动段 0；扫描/覆盖/帧数正常）。
- 阶段耗时合计（12 块，`chunk_timings` 逐块在 `scan_1h_result.json`）：NVR 查询 `fetch_sec` 7.17s（每块 0.55–0.69s）；下载 `download_sec` 31.34s（每块 2.48–2.81s，每块 41.2MB，总 **494,817,280 字节 ≈ 471.9MB**，`speed_ratio` 106.95–120.28，约 **107–120× 实时**）；无损转封装 `remux_sec` 2.31s（每块 0.17–0.23s）；后处理 `post_sec` 371.34s = 抽帧 `extract_sec` 77.53s + 检测 `detect_sec` 268.53s + 合并/写库 `merge_sec` ≈ 0s（无活动段）+ 帧读取/开销；每块临时目录 `data/tmp/dahua_activity_*` 在 `finally` 删除。
- 缓存复用验证（不重复拉流）：同窗口再次提交 `source=auto` → 任务 `6a664d8ace3541cdb7549e46bfca9f62` `succeeded`，`chunks_total=12 / chunks_reused=12 / chunks_scanned=0`、`reused=true`，客户端 0.24s，消息“全部 12 个分块命中已有扫描覆盖（复用缓存，未重新拉流）”，无 NVR/SDK 下载调用（证据 `scan_1h_cache_reuse.json`）。
- 清理与合规：扫描前后本地 `data/videos/` 均 **82,534,606 字节 / 1024MB（7.7%，6 个视频文件）** 不变；`data/tmp`、`data/downloads/`、`data/playback/` 扫描后为空；VPS（通过隧道 API 与 SSH 只读核对）`recordings total=0`、本地 `*.mp4/*.dav` 计数 0、30000 端口 established=0、43 个摄像头 `recording_enabled=true` 数 0、`mibee-nvr` active；直连不经过 VPS 媒体端口/SSH 下载（`vps_baseline.json` / `vps_after.json`）。未修改 VPS 配置/端口/安全组/auto-INVITE、NVR 配置；未调用乐橙；无凭据输出。
- **运行环境说明（如实披露）**：首次启动 runner（旧任务 `cc75efaa3bc54c1bafc92400691c2858`）被工具 30s 后台超时在启动约 7s 时中断（分块 1 处于抽帧/检测阶段，0 个分块成功，已标记 `failed` 并清理临时目录，非代码缺陷/非扫描数据错误）；随后按同样窗口完整运行一次得到上述任务 `5b99d735...`，未重复整小时拉流。
- 8000 常驻服务已通过 `start.cmd -Stop` / `start.cmd` 重启加载新代码，`/api/health=ok`、`/api/auth/status` 显示已初始化管理员登录（未输出/修改密码）；`/api/dahua/mappings` 需登录后访问。

