# 使用方式

> 文档导航：[README](../README.md) · [架构说明](ARCHITECTURE.md) · [API 文档](API_NVR_ACTIVITY_PLAYBACK.md) · [使用方式](USAGE.md) · [真实验证记录](VERIFICATION.md) · [已知限制与故障排查](TROUBLESHOOTING.md) · [变更记录](CHANGELOG.md)

---

## 5. 使用方式

 ### 5.1 Web 页面

打开 <http://127.0.0.1:8000/>。页面为「现代视频运营中台」单页，默认显示 8 个模块（顶部标签 `概览 / 导入检测 / 视频库 / 检测结果 / 大华直连 / 预览 / 配置 / 任务`）；国标录制、NVR 录像、活动回放默认隐藏，可通过 `UI_HIDDEN_VIEWS=` 恢复全部 11 个模块。默认全局提示「流量只走大华局域网 SDK + 本地分析，不走乐橙」「服务端不存录像 · 本地存储 ≤1GB · 用完即删」；直接访问 `/?view=overview|import|library|results|dahua|preview|config|tasks` 或 `#view` 可定位模块。关键写操作（重命名、删除、任意时间段下载等）均使用应用内确认弹窗，支持 Esc 关闭与焦点恢复；无 `window.confirm/alert`。

- **概览**：KPI（视频总数、检出人形视频、活跃任务、本地存储）、运行健康状态（`/api/health`）、本地存储占用（≤1GB、已用/剩余/文件数、可手动刷新）、快捷工作流、最近任务/视频与策略说明。
- **导入检测**：本地上传（可自动分析）、受控本地目录导入、分析参数（从 `/api/config` 取值：fps / 置信度 / 最大帧 / 输入尺寸 / IoU）；提交后刷新任务与视频并轮询进度。
- **视频库**：卡片网格 + 详情抽屉，支持搜索/来源/状态/排序；卡片「⋯」菜单与抽屉提供查看结果、开始/重新分析（仅 `file_available=true` 且非分析中）、导出 CSV/JSON、打开源文件（仅 `file_available=true`）、复制 ID、**重命名视频**、**删除视频**；菜单 fixed 定位并钳制在视口内（移动端同样完整可见），Analyzing 中禁用删除并由后端 409 兜底。
- **大华直连**：选择 NVR 录像机与通道，按时间查询 NVR 录像并快速拉取转封装分析（多台 NVR 可切换）。
- **通道预览**：选择 NVR 录像机与抓图码流，点击「刷新画面（截取全部通道）」对全部通道各截取一帧 JPEG（非实时视频）；显示通道名/映射 ID/截取时间/失败原因，点击卡片放大图片。一次只允许一台录像机截取；图片按 NVR/通道保留最新一张。
- **配置**：顶部「访问与登录」展示当前监听/管理员密码状态、保存局域网或仅本机模式（写入 `.env`，重启后生效）、设置/修改管理员密码；大华 NVR 新增/编辑/移除；保存自动写入根目录 `.env` 并热加载，密码不回显。
- **登录与访问控制**：监听局域网且未设管理员密码时，本机页面显示“设置访问密码”提示条，远程客户端显示锁定页；设置密码后所有浏览器先进入管理员登录页，右上角「管理员」可修改密码/退出。会话过期或后端重启返回 401 时页面自动回到登录页。
- **任务**：进行中/历史任务与类型筛选、取消/进度查看。
- **检测结果**：摘要（抽帧总数/检出人形帧/检测框总数/单帧最多人数/首次末次出现/平均与总耗时/分析配置，可折叠）+ 前端筛选（仅有人形、最低置信度、开始/结束秒、排序）+ 分页（6/9/12/24 帧）+ 时间轴列表 + 帧详情抽屉（标注图、人数、时间、推理耗时、检测框明细、上一帧/下一帧）；`GET /api/videos/{id}/results` 一次返回全部帧，筛选/分页不改后端语义；导出仍为整次分析（`only_with_person` 语义保持，不受置信度/时间筛选影响）。
- **国标录制 / NVR 录像 / 活动回放 / 任务**：保留全部原有能力，UI 重做后分别位于独立标签；活动回放见下方步骤 5，任务中心展示 `activity_scan / activity_playback / nvr_download / gb28181_*` 与 `cancelled/failed/succeeded` 状态，自动轮询空闲 5s / 活跃 2s（签名比对避免无变化重绘）。

按旧版流程说明（功能保持）：

1. **导入本地视频**
   - 选择文件上传（`POST /api/videos/upload`），可勾选“导入后自动分析”。
   - 或把视频放入 `data/imports/`（或 `IMPORT_ALLOWED_ROOTS` 配置的目录），在“本地路径”填写 `sample.mp4` 或允许目录内绝对路径，点击“导入本地路径”。本地导入是**复制**到 `data/videos/`，不会移动原文件；越界路径、目录、不支持格式、损坏文件都会返回中文错误。
2. **本次分析设置**：抽帧帧率、置信度阈值、最大帧数、模型输入尺寸；点击视频卡片上的“分析”提交后台任务，页面显示进度并轮询 `/api/tasks/{id}`。
3. **GB28181 国标取流 / 录制**：
   - 未配置凭据时显示黄色提示；配置并重启、且 SSH 隧道可用后显示绿色状态（只显示 MiBeeNvr 地址、默认/最大录制时长，不显示凭据）。
   - 点击“刷新设备与通道”，下拉框展示设备/通道名称与国标通道 ID（设备自身伪通道会被过滤，默认选中第一个真实通道，例如成品仓2 `34020000001310000001`）。
   - 设置录制时长（默认 30 秒），勾选“下载后自动人形检测（使用上方本次分析设置）”，点击 **录制并分析**：
     1. 临时开启该通道摄像头录制开关（仅本次录制，结束后恢复关闭）；
     2. 发送单路 INVITE；
     3. 录制指定时长（页面“任务状态与结果”显示进度与剩余秒数）；
    4. 无论成功或异常都在 `finally` 中发送 BYE 并恢复录制开关原值并校验（通常为关闭 `false`）；
    5. 等待新录制文件在 MiBeeNvr 落盘（最多 `MIBEENVR_RECORDING_WAIT_SEC` 秒）；
    6. 逐个下载新录制片段到 `data/videos/`，登记为 `source=gb28181` 视频；登记成功后立即删除 MiBeeNvr 上该录像并复核记录与 VPS 文件均不存在；
    7. 自动调用同一人形检测流水线；分析成功后立即删除本地源视频（保留 DB 结果/缩略图/抽帧/标注图），完成后自动展示检测结果，视频列表新增卡片。
   - 手动按钮：**手动 INVITE**、**手动 BYE**（排查链路用，用完请立即 BYE）；**刷新录制列表**展示该通道已有片段（时间、时长、大小、格式、状态）；每行 **下载并分析** 可单独下载已有片段并进入分析。
   - 页面不会自动 INVITE、不会自动拉流；一次只操作一路。默认不修改 VPS 配置，录制开关只在录制期间临时开启并在 BYE 后恢复。
4. **NVR 已保存录像分析**（独立「NVR 录像」标签，复用同一组通道）：
   - 开始时间 / 结束时间默认**近 24 小时**（本地时间，可修改；支持最近 7 天内查询）；选择通道后点击 **查询 NVR 录像**，调用 MiBeeNvr `GET /api/gb28181/channels/{id}/records?start=<RFC3339>&end=<RFC3339>` 只读查询设备侧 `RecordInfo` 索引。
   - 结果列表显示每段录像的名称、开始/结束时间、时长；该时段无录像时显示空状态提示与手动兜底说明，不报错。
   - 点击某段 **拉取并分析**（可选“回放 `playback`”或“下载 `download`”方式；勾选“拉取后自动人形检测”）：前端把所选片段与你查询的起止时间取交集，后端再按 `MIBEENVR_HISTORY_MAX_FETCH_SEC`（默认 120 秒）从开始时间截断，提交 `gb28181_history` 后台任务：先按请求窗口查询 `RecordInfo` 索引（无录像直接失败并提示，不启动设备回放/下载）、如通道存在上次异常退出遗留的活动会话先 `DELETE` 停止确认 → 单路启动设备回放/下载 → 轮询状态与帧数 → 会话结束或超时后确认停止（避免残留活动流）→ 等待新录制片段落盘 → 下载到 `data/videos/` → 登记为 `source=gb28181` 视频（`source_ref.origin=nvr_history`）并立即删除 MiBeeNvr 上该录像且复核文件消失 → 进入现有人形检测流水线并自动展示结果（分析成功后删除本地源视频）。
   - 失败处理：上游不可达/鉴权失败、参数错误、无录像、拉取启动失败、设备 0 帧/BYE、等待超时、落盘超时都会显示明确中文状态与错误；NVR 页面提供 **刷新设备与通道** 按钮并在通道获取失败时显示具体原因与“检查 127.0.0.1:19090 SSH 隧道/MiBeeNvr”提示；502/上游错误会附加隧道与重连说明，回放/下载失败时页面高亮显示手动兜底说明与 **去导入本地视频** 入口（从 MiBeeNvr 管理界面或客户端导出该时段录像文件后，用本地视频上传/本地路径导入即可继续分析；也可尝试已有“录制片段”的“下载并分析”）。
   - 约束：同一时间只拉一路；不修改 VPS 配置、端口、安全组或连续录像开关；不产生乐橙云费用。
5. **活动回放**（独立「活动回放」标签：按需扫描 / 活动段 24 小时时间线+按天列表 / 页内播放 / 任意时间段下载）：
   - 页面明确提示：**所有视频流量只走 VPS 47.116.199.150 的 MiBeeNvr 国标平台（SSH 隧道 127.0.0.1:19090），不调用乐橙云**。
   - 选择通道 + 开始/结束时间 → 点击 **扫描所选时间段人形活动**：后台按 ≤`ACTIVITY_CHUNK_SEC`（默认 300 秒，可配置 2–600 秒）分块串行拉取该通道 NVR 录像、1 fps 抽帧人形检测、相邻检出 ≤30 秒合并为活动时间段；每块拉取等待超时默认按 `请求窗口 + 30 秒` 动态计算（`MIBEENVR_HISTORY_TIMEOUT_SEC=0`，上限 `MIBEENVR_HISTORY_TIMEOUT_MAX_SEC=1800`），不再被固定 45 秒截断；待扫描范围会先一次查询 `records` 复用录像索引，每块多片段下载完成后统一一次 SSH 复核 VPS 文件删除；页面显示进度条/分块/覆盖百分比，可 **取消扫描**；单次扫描最长 24 小时（超出提示分多次扫描），已完成分块复用缓存，失败/取消/重启后再次扫描同一范围会从已完成分块续扫；也可点击 **查询活动时间段** 按范围或按天（接口支持 `date`/`start_date`/`end_date` + `tz_offset`）查询已索引片段。
   - 活动时间段列表展示起止时间、时长、最大/平均人数、最大置信度、采样帧数、是否复用缓存；每行 **播放** / **填入下载**。
   - **播放**：点击后原样拉取该段原始 MP4（H.265 不转码）到临时文件，`<video controls>` 实际加载播放；若浏览器无法解码 H.265，页面显示中文原因与 **下载该文件（原始 MP4，不转码）** 按钮（用 VLC/PotPlayer 等本地播放器打开）；播放结束/关闭或闲置超时（`PLAYBACK_TTL_SEC`，默认 300 秒）自动删除临时文件；片段超过 10 分钟会从开始时间截断并在页面提示。
   - **下载**：选择通道 + 任意起止时间 → 点击 **下载所选时间段**（单次最长 10 分钟、默认大小上限 200 MB，超出返回中文错误）；后台经 MiBeeNvr 拉取原始 MP4（不转码）→ 返回附件下载；完整下载后本地临时文件自动清理（失败/取消/闲置由 TTL 清理）；VPS 本次拉取产生的录像在下载后立即删除并复核。
   - 限制文案来自 `/api/config.activity`（也提供 `GET /api/activity/config`），接口契约详见 `docs/API_NVR_ACTIVITY_PLAYBACK.md`。
6. **查看结果**（「检测结果」标签）：展示视频摘要（抽帧数、有人形的帧数、检测框总数、单帧最大人数、首次/末次出现时间、平均推理耗时、总耗时、分析配置）、逐帧原图/标注图与每个 person 的置信度、bbox；支持仅有人形、最低置信度、开始/结束秒、排序、每页 6/9/12/24 帧、帧详情抽屉与上一帧/下一帧；可导出 CSV / JSON（整次分析）。源视频在分析完成后已自动删除，结果查看与导出不依赖源视频；概览与顶部状态条展示本地视频存储占用（`GET /api/storage`）。
7. **任务中心**：进行中任务与历史任务，支持类型筛选（analysis / gb28181_capture / gb28181_import / gb28181_history / activity_scan / activity_playback / nvr_download）与 `queued/running/succeeded/failed/cancelled` 状态；显示实时进度；失败时显示中文错误原因。
8. **视频库**：卡片网格 + 右侧详情抽屉；搜索名称/来源/通道/ID、来源/状态筛选、排序；卡片「⋯」菜单与抽屉提供查看结果、开始/重新分析、导出 CSV/JSON、打开源文件（仅 `file_available=true`）、复制 ID、重命名视频、删除视频。重命名调用 `PATCH /api/videos/{id}`（仅改展示名称）；删除调用 `DELETE /api/videos/{id}`（删除归属媒体、检测结果与任务记录，不可恢复；分析中禁用并返回 409）。

### 5.2 本地视频导入 API

```powershell
# 上传（multipart；auto_analyze 可选）
curl.exe -F "file=@D:\videos\sample.mp4" -F "auto_analyze=true" http://127.0.0.1:8000/api/videos/upload

# 受控本地路径导入（路径必须在允许根目录内）
curl.exe -X POST http://127.0.0.1:8000/api/videos/import-local ^
  -H "Content-Type: application/json" ^
  -d "{\"path\":\"sample.mp4\",\"auto_analyze\":false}"

curl.exe http://127.0.0.1:8000/api/videos
curl.exe http://127.0.0.1:8000/api/videos/1
```

保存的元数据：原始文件名、大小、时长、分辨率、导入时间、来源（`upload` / `local_path` / `gb28181`）、来源引用（GB28181 保存设备/通道/通道名/recording_id/录制起止时间/时长/文件大小，不含凭据）、缩略图。

### 5.3 触发分析与查询

```powershell
# 提交分析任务（202）；未传字段使用 .env 默认值
curl.exe -X POST http://127.0.0.1:8000/api/videos/1/analyze ^
  -H "Content-Type: application/json" ^
  -d "{\"frame_fps\":1,\"confidence_threshold\":0.35,\"iou_threshold\":0.45,\"max_frames\":1800,\"input_size\":640}"

# 抽帧间隔也可用 frame_interval_seconds（单位秒），与 frame_fps 二选一

curl.exe http://127.0.0.1:8000/api/tasks/<task_id>
curl.exe "http://127.0.0.1:8000/api/videos/1/results?only_with_person=true"
curl.exe -OJ "http://127.0.0.1:8000/api/videos/1/export?format=csv"
curl.exe -OJ "http://127.0.0.1:8000/api/videos/1/export?format=json"
```

- 单次分析可覆盖：`frame_fps`（0.05–10）、`frame_interval_seconds`（与 `frame_fps` 二选一，换算后仍须 0.05–10）、`confidence_threshold`（>0–1）、`iou_threshold`（>0–1）、`max_frames`（1–10000）、`input_size`（320 / 416 / 512 / 640）。
- 帧时间戳为相对视频起点的秒数（`frame_index / frame_fps`）。
- 标注图只在检测到 person 的帧生成；无人形的帧使用原帧图。
- CSV 列：`frame_index,timestamp_sec,person_count,class_id,class_name,confidence,x1,y1,x2,y2,annotated_image`；每个检测框一行，无人形的帧保留一行空检测字段；UTF-8 BOM。

### 5.4 GB28181 国标 API 示例

```powershell
# 配置状态（不含凭据）
curl.exe http://127.0.0.1:8000/api/gb28181/status

# 设备与通道列表（已过滤设备自身伪通道）
curl.exe http://127.0.0.1:8000/api/gb28181/channels

# 某通道已有录制片段（limit 1-100，默认 20）
curl.exe "http://127.0.0.1:8000/api/gb28181/channels/34020000001310000001/recordings?limit=20"

# 手动单路 INVITE / BYE（排查或手动操作后用，用完务必 BYE）
curl.exe -X POST http://127.0.0.1:8000/api/gb28181/channels/34020000001310000001/invite
curl.exe -X POST http://127.0.0.1:8000/api/gb28181/channels/34020000001310000001/bye

# 单路录制并分析（202 返回 task_id；默认时长 30 秒）
curl.exe -X POST http://127.0.0.1:8000/api/gb28181/channels/34020000001310000001/capture ^
  -H "Content-Type: application/json" ^
  -d "{\"duration_sec\":30,\"auto_analyze\":true,\"frame_fps\":1.0,\"confidence_threshold\":0.35,\"iou_threshold\":0.45,\"max_frames\":1800,\"input_size\":640}"

# 轮询任务状态与结果
curl.exe http://127.0.0.1:8000/api/tasks/<task_id>

# 已有录制片段单独下载导入并可自动分析
curl.exe -X POST http://127.0.0.1:8000/api/gb28181/channels/34020000001310000001/recordings/<recording_id>/import ^
  -H "Content-Type: application/json" ^
  -d "{\"auto_analyze\":true,\"frame_fps\":1.0}"

# NVR 已保存录像：按通道 + 起止时间（RFC3339，带时区）查询设备侧录像索引（只读 RecordInfo）
curl.exe "http://127.0.0.1:8000/api/gb28181/channels/34020000001310000001/records?start=2026-12-28T03:00:00Z&end=2026-12-28T03:30:00Z"

# 拉取所选历史录像并自动分析（202 返回 task_id；mode=playback 或 download）
# start/end 为要拉取的时间窗口；超过 MIBEENVR_HISTORY_MAX_FETCH_SEC 时后端从 start 截断
curl.exe -X POST http://127.0.0.1:8000/api/gb28181/channels/34020000001310000001/records/fetch ^
  -H "Content-Type: application/json" ^
  -d "{\"start\":\"2026-12-28T03:00:00Z\",\"end\":\"2026-12-28T03:02:00Z\",\"mode\":\"playback\",\"auto_analyze\":true,\"frame_fps\":1.0}"
```

`gb28181_history` 任务成功时 `result` 示例（失败时任务 `status=failed`，`error` 为中文可读原因并附手动兜底说明）：

```json
{
  "channel_id": "34020000001310000001",
  "channel_name": "成品仓2",
  "device_id": "34020000001180000001",
  "camera_id": "gb-34020000001310000001",
  "mode": "playback",
  "requested_start": "2026-12-28T03:00:00Z",
  "requested_end": "2026-12-28T03:10:00Z",
  "fetch_start": "2026-12-28T03:00:00Z",
  "fetch_end": "2026-12-28T03:02:00Z",
  "fetch_clamped": true,
  "frames_seen": 4,
  "recordings_found": 1,
  "videos": [
    {
      "video_id": 6,
      "analysis_id": 8,
      "recording_id": "1798427309488631778",
      "summary": { "frames_total": 10, "frames_with_person": 10 }
    }
  ],
  "errors": []
}
```

`gb28181_capture` 任务成功时 `result` 结构示例：

```json
{
  "channel_id": "34020000001310000001",
  "channel_name": "成品仓2",
  "device_id": "34020000001180000001",
  "camera_id": "gb-34020000001310000001",
  "duration_sec": 30,
  "recordings_found": 1,
  "videos": [
    {
      "video_id": 5,
      "analysis_id": 7,
      "recording_id": "1798427009433716940",
      "duration_sec": 29.761,
      "file_size": 3771879,
      "summary": { "frames_total": 30, "frames_with_person": 21 }
    }
  ],
  "errors": []
}
```

### 5.4.1 大华 NetSDK 局域网直连（快速回放/下载，v2.1）

当录像机位于本机可访问的局域网时，优先使用大华设备网络 SDK（NetSDK）直连，绕过 `设备 GB28181 实时推送 → VPS → SSH 隧道` 的 1× 回放链路：

1. 从官方获取 Win64 SDK 包：`https://support.dahuatech.com/sdkindex/sdkExploit` → 设备网络SDK → `设备网络SDK_C_Win64_*` / `CSharp_Win64_*`（官网下载需登录/扫码；官方示例位于包的 `Demos/PlayBackAndDownloadDemo`，含 `CLIENT_QueryRecordFile` / `CLIENT_DownloadByTimeEx` 用法）。本仓库通过 `scripts/install_dahua_sdk.py` 解压官方包（SDK 二进制不提交 Git）。
2. 安装到默认目录 `.cache/dahua_sdk/sdk/libs`：
   ```powershell
   .\.venv\Scripts\python.exe scripts\install_dahua_sdk.py --zip D:\downloads\General_NetSDK_*_Win64_*.zip
   ```
3. 在 `.env` 配置（凭据只放本机 `.env`）：
   ```dotenv
   DAHUA_NVR_HOST=192.168.1.50
   DAHUA_NVR_PORT=37777
   DAHUA_NVR_USERNAME=admin
   DAHUA_NVR_PASSWORD=你的密码
   # 可选：把现有 GB28181 通道 ID 映射到 NVR 通道号（0 起始）
   DAHUA_NVR_CHANNEL_MAP=34020000001310000001=0,34020000001310000002=1
   ```
   **多台 NVR**：为每台使用唯一 ID（只含字母/数字，不能为 `DEFAULT`），配置 `DAHUA_NVR_<ID>_HOST/PORT/USERNAME/PASSWORD/NAME/CHANNEL_MAP/TZ_OFFSET/STREAM_TYPE`，可与旧单台 `DAHUA_NVR_*` 共存（旧配置 id 为 `default`）。每台通道映射独立；多台时页面在「NVR 录像机」下拉框选择，API/活动扫描需传 `nvr_id`（小写 ID，如 `nvr1`）。
   ```dotenv
   DAHUA_NVR_NVR1_NAME=一号厂房录像机
   DAHUA_NVR_NVR1_HOST=192.168.1.50
   DAHUA_NVR_NVR1_USERNAME=admin
   DAHUA_NVR_NVR1_PASSWORD=你的密码
   DAHUA_NVR_NVR1_CHANNEL_MAP=34020000001310000001=0,34020000001310000002=1
   DAHUA_NVR_NVR2_NAME=二号厂房录像机
   DAHUA_NVR_NVR2_HOST=192.168.1.51
   DAHUA_NVR_NVR2_USERNAME=admin
   DAHUA_NVR_NVR2_PASSWORD=你的密码
   DAHUA_NVR_NVR2_CHANNEL_MAP=34020000001310000003=0
   ```
   未设置 `_PORT/_TZ_OFFSET/_STREAM_TYPE` 时沿用全局 `DAHUA_NVR_PORT / DAHUA_NVR_TZ_OFFSET / DAHUA_NVR_STREAM_TYPE`。
4. 重启后打开页面「大华直连」标签：选择「NVR 录像机」（单台自动选中；多台可切换）→ `连接 NVR / 刷新通道` → 通道下拉框显示该 NVR 内配置的通道名称（优先 `CLIENT_GetNewDevConfig("ChannelTitle", -1)` JSON，失败回退 `CLIENT_QueryChannelName`，无名称时显示 `通道 N`） → 选择通道与时间 → `查询直连录像`（`CLIENT_QueryRecordFile`）→ `快速拉取并分析`（后台任务 `dahua_download`）。`GET /api/dahua/status` 返回 `nvrs` 列表（每台含 `nvr_id/nvr_name/configured/ready/channel_map/...`）及顶层兼容字段，未配置时给出中文提示，不影响其他功能。
5. 打开页面「**预览**」标签：选择「NVR 录像机」与「抓图码流」→ 点击「**刷新画面（截取全部通道）**」。系统用官方 `CLIENT_SnapPictureToFile` 对所选录像机的全部通道顺序截取一帧 JPEG（单次登录、每通道约 100–300ms，离线通道最多等待 1.5s 后跳过并显示失败原因），页面实时显示 `已截取/总数` 进度与每个通道的名称、映射 ID、截取时间；点击图片可放大查看或新窗口打开。同一时间只允许一台录像机执行截取（并发请求返回 409）；图片按 NVR/通道保存在 `data/dahua_previews/<nvr_id>/`（每通道仅保留最新一张），最新清单为 `latest.json`。**不是实时视频**。
6. 也可以在页面「**配置**」标签直接新增/编辑/移除大华 NVR 并点击「保存并应用」：
   - 保存自动写入项目根目录 `.env`（仅更新大华 NVR 相关键，保留其它配置/注释，临时文件原子替换）；立即热加载 NVR 池，**无需重启服务**。
   - 密码输入框永不回显；编辑已有录像机时密码留空表示保持原密码；新增录像机必须填写密码。`GET/PUT /api/dahua/config` 均不会返回密码。
   - 旧单台配置在页面中显示为 `default`（ID 只读，名称可改，写入 `DAHUA_NVR_NAME`）；新增录像机写入 `DAHUA_NVR_<ID>_*`。移除配置后对应 `.env` 键会删除。

接口示例：

```powershell
curl.exe http://127.0.0.1:8000/api/dahua/status
# 单台可省略 nvr_id；多台必须传 nvr_id（小写配置 ID，如 nvr1）
curl.exe "http://127.0.0.1:8000/api/dahua/channels?nvr_id=nvr1"

# 通道画面预览：启动截取（202，一次只能截取一台录像机全部通道）→ 轮询进度 → 读取最新清单/图片
curl.exe -X POST http://127.0.0.1:8000/api/dahua/preview/capture -H "Content-Type: application/json" -d "{\"nvr_id\":\"default\",\"stream_type\":\"main\"}"
curl.exe http://127.0.0.1:8000/api/dahua/preview/jobs/<job_id>
curl.exe "http://127.0.0.1:8000/api/dahua/preview/latest?nvr_id=default"
# 单通道最新图片：/api/dahua/preview/image/{nvr_id}/{channel}

# 按通道号（0 起始）查询录像文件（时间为 RFC3339；无时区按该 NVR 的时区）
curl.exe "http://127.0.0.1:8000/api/dahua/records?nvr_id=nvr1&channel=0&start=2026-12-29T04:00:00Z&end=2026-12-29T04:30:00Z&stream_type=main"

# 直连下载 + 可选自动分析（202 task；实际返回结果含 nvr_id/下载耗时/速度比与转封装耗时）
curl.exe -X POST http://127.0.0.1:8000/api/dahua/download ^
  -H "Content-Type: application/json" ^
  -d "{\"nvr_id\":\"nvr1\",\"channel\":0,\"start\":\"2026-12-29T04:00:00Z\",\"end\":\"2026-12-29T04:05:00Z\",\"stream_type\":\"main\",\"auto_analyze\":true,\"frame_fps\":1,\"input_size\":640}"

# 活动扫描可选 source=auto（默认，所选 nvr_id 的大华直连就绪且通道有映射时优先）/mibeenvr/dahua
curl.exe -X POST http://127.0.0.1:8000/api/activity/scans ^
  -H "Content-Type: application/json" ^
  -d "{\"channel_id\":\"34020000001310000001\",\"nvr_id\":\"nvr1\",\"start\":\"2026-12-29T04:00:00Z\",\"end\":\"2026-12-29T04:30:00Z\",\"source\":\"auto\"}"

# 显式指定 NVR + 通道号（不要求 channel_id 已映射；channel_id 仍作为活动索引键）
curl.exe -X POST http://127.0.0.1:8000/api/activity/scans ^
  -H "Content-Type: application/json" ^
  -d "{\"channel_id\":\"34020000001310000001\",\"nvr_id\":\"default\",\"dahua_channel\":0,\"start\":\"2026-12-29T04:00:00Z\",\"end\":\"2026-12-29T04:30:00Z\",\"source\":\"dahua\"}"

# 通道映射：查看 / 按 NVR 通道名批量补齐（写 .env 并热加载）/ 手动编辑保存
curl.exe "http://127.0.0.1:8000/api/dahua/mappings?nvr_id=default"
curl.exe -X POST http://127.0.0.1:8000/api/dahua/mappings/auto -H "Content-Type: application/json" -d "{\"nvr_id\":\"default\",\"overwrite\":false}"
curl.exe -X PUT http://127.0.0.1:8000/api/dahua/mappings -H "Content-Type: application/json" -d "{\"nvr_id\":\"default\",\"channel_map\":\"34020000001310000001=0,34020000001310000002=1\"}"
```

直连流程与实现（`app/dahua_netsdk.py` 按官方 C# Demo 的接口/结构体用 ctypes 调用 `dhnetsdk.dll`）：

- **登录**：`CLIENT_InitEx` → `CLIENT_LoginEx2`（TCP，连接超时由 `DAHUA_NVR_TIMEOUT_SEC` 设置）→ `CLIENT_Logout`；错误码通过 `CLIENT_GetLastError` 映射中文（如 `0x8000006B` 连接超时、`0x80000018` 未找到录像、`0x80000075` 用户名或密码错误），不输出凭据。
- **录像查询**：`CLIENT_SetDeviceMode(RECORD_STREAM_TYPE)` 选择主/辅码流 → `CLIENT_QueryRecordFile`（返回文件名/通道/起止时间/大小/帧数等）。
- **快速下载**：`CLIENT_DownloadByTimeEx` 按时间直接读取 NVR 储存的录像，写出 `.dav`；回调 `fTimeDownLoadPosCallBack`（结束 `0xFFFFFFFF`/失败 `0xFFFFFFFE`）与 `CLIENT_GetDownloadPos` 更新进度/超时/大小上限；结束时 `CLIENT_StopDownload`。下载统计写入任务结果：`download.elapsed_sec`、`download.size_bytes`、`download.speed_bps`、`download.speed_ratio = 录像时长 / 墙钟耗时`。
- **无损转封装**：ffmpeg 9.x 的 `dhav` 解复用器读取 `.dav`（若实际是裸 H.264/H.265 流自动回退 `-f h264`/`-f hevc`），执行 `-map 0:v:0 -c:v copy -an -movflags +faststart` 生成 MP4（不重编码、不转码；`remux_dav_to_mp4`），再经既有 `VideoImporter` 登记为 `source=dahua_netsdk` 并进入同一 YOLO 人形检测流水线；分析成功后源视频按既有策略清理。
- **多台 NVR**：`DahuaNetSdkPool` 按 `nvr_id` 共享 SDK、为每台 NVR 维护独立登录会话与通道映射；`DAHUA_NVR_<ID>_*` 与旧 `DAHUA_NVR_*`（id=`default`）可共存。页面「大华直连」与活动扫描均提供录像机选择；任务参数、任务结果和 `video.source_ref` 记录 `nvr_id/nvr_name`，多台时下载/查询/活动扫描必须显式传 `nvr_id`（单台免传兼容旧调用）。
- **活动扫描直连**：`ActivityService._execute_scan_dahua` 每块直接 `query_records → download_by_time → remux → 1 fps 抽帧/检测/合并`，不占 VPS 单路端口。默认 `source=auto` 在所选 `nvr_id` 的**大华直连已就绪且通道在其独立映射中可解析**时启用；未指定 `nvr_id` 时按配置顺序查找映射了该 `channel_id` 的 NVR（多台 NVR 自动定位），否则回退原有 MiBeeNvr 流程。可通过 `DAHUA_NVR_<ID>_CHANNEL_MAP` / `DAHUA_NVR_CHANNEL_MAP` 或显式 `source=dahua` / `mibeenvr`、`nvr_id`、`dahua_channel` 控制（显式 `dahua_channel` 优先且不要求 `channel_id` 已映射）。直连扫描成功分块同样计入覆盖缓存，再次扫描同范围复用不重复下载；每块时间记录 `fetch_sec/download_sec/remux_sec/extract_sec/detect_sec/merge_sec/post_sec`。
- **通道映射全量补齐**：`app/dahua_netsdk.py` 的 `normalize_channel_name`（含 GBK 字节被按 UTF-8 解码成希腊字母的乱码还原，如 `涂头5F`）、`match_channel_mapping`（保留已有映射 + 对剩余 GB/NVR 通道按名称序列 LCS 顺序对齐；重名/数量不等在 `warnings`/`duplicate_names` 报告；无法匹配保持未映射不猜测）、`mapping_view`（页面视图）；`app/dahua_config_store.py` 的 `save_dahua_channel_map` 只更新目标 NVR 的 `CHANNEL_MAP` 键并原子写 `.env`，接口返回后热加载。默认 NVR（`default`）43 个真实 GB 通道实测映射 42 个，`GB_Chn_065` 因无同名 NVR 通道保持未映射。页面入口：「配置 → 大华 NVR 通道映射」表格可查看/下拉编辑/「按 NVR 通道名批量补齐」/「保存映射」。
- **为什么不依赖乐橙云**：全部调用本机/局域网内 `dhnetsdk.dll` 与本地 ffmpeg，不访问公网云平台；凭据只从 `.env` 读取，响应/日志/任务结果不包含密码。

> 大华 NVR 的 `CLIENT_DownloadByTimeEx` 是否达到超实时速度取决于录像机型号/固件/硬盘与网络；代码按 LAN 直连设计并记录 `speed_ratio`/各阶段耗时。真机实测（2026-12-31，item 72）：通道 `成品仓2` 1 小时录像 12 块 × 300s 直连扫描，每块约 41MB DAV 约 2.5 秒下载完成（约 107–120× 实时），1 小时总墙钟 415.26s（约 6 分 55 秒，含本地 1 fps 抽帧+YOLO 检测 3600 帧），详见 `docs/VERIFICATION.md` 6.13；不要把模拟速度当作实机速度。

### 5.5 手动兜底（API 不可用/隧道断开/录制或 NVR 回放失败时）

1. 先停止可能仍在进行的取流：在 MiBeeNvr 管理界面或 API 中发送该通道 BYE，并确认该摄像头 `recording_enabled` 为 `false`（避免残留拉流/VPS 开销）；NVR 历史录像任务超时/失败时后端会自动调用 `DELETE /api/gb28181/channels/{id}/playback|download` 停止拉取。
2. 从 MiBeeNvr 管理界面或客户端导出/下载需要的录像文件（`.mp4`）到本机；MiBeeNvr 已有录制片段也可调用 `GET /api/recordings/{id}/download` 手动下载。
3. 把文件放入 `data/imports/`（或 `IMPORT_ALLOWED_ROOTS` 配置的目录），在页面“导入本地视频”上传/填写相对路径导入，或调用 `POST /api/videos/upload` / `POST /api/videos/import-local`。
4. 勾选“导入后自动分析”或导入后在视频卡片点击“分析”，即可继续走同一人形检测流水线与结果导出。
5. **NVR 已保存录像拉取失败（设备 0 帧/BYE、超时、无媒体）**：页面会显示错误原因和“NVR 已保存录像”内的手动兜底提示，点击 **去导入本地视频** 跳到上传区；按第 2–4 步把从 MiBeeNvr 或客户端导出的该时段文件本地导入分析即可。也可尝试下方“录制片段”列表中的已有片段“下载并分析”，或按 5.1 第 3 步用“录制并分析”从实时流生成新片段。

### 5.6 API 一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
 | GET | `/api/auth/status` | 公开：返回 `initialized/authenticated/login_required/setup_required/can_setup/access_granted/locked_reason/lan_mode/loopback/client_ip/listen_host/port/local_url/session_ttl_hours`（无凭据） |
 | POST | `/api/auth/setup` | 首次设置管理员密码（仅回环地址、仅未初始化时；至少 8 位；成功后创建会话 Cookie） |
 | POST | `/api/auth/login` | 管理员登录；错误 401，连续失败 5 次/5 分钟返回 429 + `Retry-After`；成功设置 HttpOnly 会话 Cookie |
 | POST | `/api/auth/logout` | 注销当前会话并清除 Cookie |
 | POST | `/api/auth/change-password` | 已登录：`{current_password,new_password}` 修改密码；旧会话全部失效并下发新会话 Cookie |
 | GET | `/api/network/config` | 已登录：当前监听、已保存 `.env` 配置、访问地址列表、`restart_required`、`env_override` |
 | PUT | `/api/network/config` | 已登录：`{mode:"lan"|"local"}` 更新 `.env` 的 `APP_HOST`（不热切换监听，重启生效） |
 | GET | `/api/health` | 健康检查、ffmpeg/模型/存储占用/`gb28181` 配置状态（未登录时仅本机回环可用于启动脚本健康检查） |
| GET | `/api/config` | 前端默认参数、导入目录、本地视频存储上限、`gb28181` 默认时长与状态 |
| GET | `/api/storage` | 当前本地视频存储占用：`used_bytes/limit_bytes/limit_mb/remaining_bytes/usage_percent/over_limit/video_files` |
| POST | `/api/videos/upload` | 上传本地视频（可选 `auto_analyze`） |
| POST | `/api/videos/import-local` | 从允许目录导入本地视频 |
| GET | `/api/videos`、`/api/videos/{id}` | 视频列表 / 详情 |
| POST | `/api/videos/{id}/analyze` | 提交人形分析任务 |
| GET | `/api/videos/{id}/results` | 查询分析结果与帧/检测 |
 | GET | `/api/videos/{id}/export` | 导出 JSON / CSV |
| PATCH | `/api/videos/{id}` | 重命名视频（JSON `{name}`，1–120 字符、trim 非空、禁止控制字符；仅改 `original_name`；返回 `{video}`；400/404） |
| DELETE | `/api/videos/{id}` | 删除视频及全部归属媒体文件、分析/检测/任务记录并同步存储统计（200 JSON；分析中/进行中任务 409；404） |
| GET | `/api/tasks`、`/api/tasks/{id}` | 任务列表（可按 `type` 过滤）与任务状态 |
| GET | `/api/gb28181/status` | MiBeeNvr 配置状态与默认时长（不含凭据） |
| GET | `/api/gb28181/channels` | 设备/通道列表（过滤设备伪通道） |
| POST | `/api/gb28181/channels/{id}/invite` | 手动单路 INVITE |
| POST | `/api/gb28181/channels/{id}/bye` | 手动 BYE |
| GET | `/api/dahua/status` | 大华局域网直连状态（`nvrs[]` 每台含 `nvr_id/nvr_name/configured/ready/sdk_available/missing/host/port/channel_map/...`，顶层保留兼容字段；不含密码） |
| GET | `/api/dahua/config` | 读取大华 NVR 配置页数据：`{env_file, nvrs:[{nvr_id,legacy,name,host,port,username,password_set,channel_map,tz_offset,stream_type,configured,ready,missing,message}]}`；**不回显密码** |
| PUT | `/api/dahua/config` | 保存配置：JSON `{nvrs:[{nvr_id,name,host,port,username,password?,channel_map,tz_offset,stream_type}]}`；校验后原子写入 `.env`（保留其它键/注释）并热加载 NVR 池立即生效；密码留空沿用原密码；错误 400/500 不修改 `.env` |
| GET | `/api/dahua/channels` | 可选 `nvr_id`（多台必传，单台可省略）；经 `dhnetsdk.dll` 登录对应 NVR 读取通道数/通道列表（含 NVR 定义的通道名 `name`：`ChannelTitle` JSON 优先，回退 `CLIENT_QueryChannelName`；503 未配置/缺 SDK，502 上游错误） |
| GET | `/api/dahua/records` | `nvr_id`（多台必传）+ `channel`（0 起始）或 `channel_id`（该 NVR 独立映射）+ `start`/`end`/`stream_type`，`CLIENT_QueryRecordFile` 查询录像文件，响应含 `nvr_id/nvr_name` |
| POST | `/api/dahua/download` | `nvr_id`（多台必传）+ 通道/时间段等；直连下载 `.dav` → 无损转封装 MP4 → 登记 `source=dahua_netsdk`（含 `nvr_id/nvr_name`）→ 可选人形分析（202 后台任务 `dahua_download`） |
| GET | `/api/gb28181/channels/{id}/recordings` | 该通道录制列表 |
| GET | `/api/gb28181/channels/{id}/records?start=&end=` | 查询 NVR 设备侧已保存录像索引（`start/end` 为带时区 RFC3339，最多 7 天） |
| POST | `/api/gb28181/channels/{id}/records/fetch` | 拉取 NVR 历史录像→导入→可选分析（202 后台任务 `gb28181_history`；`mode=playback\|download`，单次拉取时长自动截断） |
| POST | `/api/gb28181/channels/{id}/capture` | 单路录制→BYE→下载→导入→分析（202 后台任务） |
| POST | `/api/gb28181/channels/{id}/recordings/{recording_id}/import` | 下载已有录制片段→导入→可选分析（202 后台任务） |
| GET | `/api/activity/config` | 活动索引/播放/下载限制（1fps、30s 合并、24h 扫描、10min 播放/下载、大小/TTL、`transcode:false`、流量说明） |
| POST | `/api/activity/scans` | 创建人形活动扫描任务（202 `activity_scan`；`{channel_id,start,end,source?,nvr_id?,dahua_channel?}`；`source=auto|mibeenvr|dahua`；多台 NVR 直连需 `nvr_id`；单次 ≤24h；已有扫描任务 409） |
| GET | `/api/activity/scans`、`/api/activity/scans/{task_id}` | 扫描任务列表 / 状态、进度、分块状态与覆盖范围 |
| POST | `/api/activity/scans/{task_id}/cancel` | 取消扫描任务（当前分块拉取停止/清理，已完成分块保留） |
| GET | `/api/activity/segments` | 查询活动时间段（`channel_id` + `start/end` 或 `date` 或 `start_date/end_date` + `tz_offset`；返回 segments + coverage） |
| POST | `/api/activity/play` | 创建活动片段播放拉取任务（202 `activity_playback`；原样 MP4 不转码；超 10 分钟截断并提示） |
| GET | `/api/activity/play/{id}/file`、`/download`；DELETE `/api/activity/play/{id}` | 播放文件（inline、支持 Range）、原文件下载（attachment）、播完/关闭清理临时文件 |
| POST | `/api/gb28181/channels/{id}/download` | 任意时间段下载任务（202 `nvr_download`；≤10 分钟、大小上限；超时长 400；原样 MP4 不转码） |
| GET | `/api/gb28181/downloads/{id}/file`；DELETE `/api/gb28181/downloads/{id}` | 下载原始文件（attachment、支持 Range；完整下载完成后自动清理临时文件）/ 主动清理 |

错误约定：参数/路径/导入问题 400；未配置 MiBeeNvr / 大华 NVR 凭据或缺少 NetSDK 503；MiBeeNvr / 大华 NetSDK 上游/网络/鉴权错误 502；资源不存在 404；已有扫描任务 409；上传超限 413；后台任务失败写入任务 `status=failed` 与 `error`，不阻塞 HTTP 请求。NVR 历史录像查询无结果返回 200 + `count=0`；拉取失败（0 帧/BYE/超时/未落盘/下载失败）写入任务 `error`（中文可读，含手动兜底提示，凭据已脱敏）。活动索引/播放/下载的完整请求/响应字段见 `docs/API_NVR_ACTIVITY_PLAYBACK.md`。大华直连详情见 5.4.1 与 `docs/ARCHITECTURE.md`。

### 5.7 存储策略与保留/删除边界

#### VPS（MiBeeNvr）不保存录像
- 每次 `gb28181_capture` / `gb28181_import` / `gb28181_history` 把录像下载到本地并登记成功后，立即调用 MiBeeNvr 删除录像 API（`DELETE /api/recordings/{id}`）；删除后再 `GET /api/recordings/{id}` 确认 404。
- 客户端使用删除前查询到的 `file_path` / `merge_path`，通过本机 SSH（沿用 `MIBEENVR_TUNNEL_HOST` / `MIBEENVR_TUNNEL_USER` / `MIBEENVR_TUNNEL_SSH_BINARY`）执行 `test -e` 复核 VPS 文件确实不存在；若 API 删除后文件仍残留，或删除 API 不可用（405/501），则通过 SSH `rm -f` 兜底删除并再次复核。仅允许操作 `MIBEENVR_REMOTE_STORAGE_DIR`（默认 `/var/lib/mibee-nvr`）下的视频扩展名文件，不会动目录、`.yaml`、`.db`、密钥或其它文件。
- 任一环节失败都会写入任务 `result.errors[]`（`stage=vps_delete`）、任务消息“失败 N 项”、视频条目 `vps_deleted=false / vps_delete_error` 与服务日志，不静默当作成功；下载或本地登记失败时不删除 VPS 原录像。
- 实时录制在 `finally` 中始终 BYE 并恢复 `recording_enabled` 原值（通常 `false`）；即使开启开关的 PUT 报错/超时（可能已在服务端生效），也会恢复并 GET 校验当前值。
- 已有 VPS 测试残留录像已按同一删除+复核流程清理（仅删录像文件，目录与配置未动）；见第 6.4 节实测记录。

#### 本地保留与删除边界

| 项 | 处理 |
| --- | --- |
| 源视频文件 `data/videos/*` | **删除**：分析成功后立即删除；本地总量超过 `VIDEO_STORAGE_MAX_MB`（默认 1GB）时按 `imported_at, id` 从最旧开始删除「已完成分析」视频源文件，每删一个重新核算直到不超限 |
| DB `videos` 记录（元数据、`source_ref`、`file_deleted_at`/`file_deleted_reason`） | **保留** |
| DB `analyses` / `frames` / `detections` | **保留** |
| 缩略图 `data/thumbnails/*.jpg` | **保留** |
| 抽帧原图 `data/frames/<video_id>/analysis_*/` | **保留** |
| 标注图 `data/annotated/<video_id>/analysis_*/` | **保留** |

- 结果页、缩略图、逐帧原图/标注图、CSV/JSON 导出只依赖 DB + `data/frames` + `data/annotated` + `data/thumbnails`，**不依赖源视频**；删除源视频后仍可正常查看/导出（实测见 6.4）。
- 删除源视频后 API 返回 `file_available=false`、`file_url=null`，页面隐藏“原文件”按钮并显示“源视频已删除”；因源文件不可用，禁止再次提交分析（返回 400 并提示重新导入）。这是“用完即删”的取舍：放弃原片回放与二次分析，保留检测结果与可视化帧。
- 分析失败不删除源视频，便于排查与重试；未勾选自动分析的导入/下载视频保留源文件。
- 超限淘汰只选择 `status=analyzed`、存在成功分析记录且没有被 `queued/running` 任务引用的视频；正在分析、录制/下载中、未分析、失败视频不会被删除。若清理后仍无法容纳新文件，拒绝导入/下载登记并返回明确错误，不会突破硬上限。
- 当前占用展示：`GET /api/storage` 返回字节数/上限/百分比（统计 `data/videos` 下实际文件总大小）；页面概览、顶部状态条与视频库实时展示存储占用；`/api/health` 与 `/api/config` 也包含存储摘要/上限。
- **手动删除（item 59）**：`DELETE /api/videos/{id}` 会永久删除该视频的 DB 记录、分析/帧/检测结果与任务记录，并删除归属的源文件（若仍在）、缩略图、抽帧原图与标注图；只删除位于 `data/videos`、`data/thumbnails`、`data/frames/{video_id}`、`data/annotated/{video_id}` 且属于该视频的文件，越界或指向其他视频的路径被跳过；删除后 `GET /api/storage` 的 `used_bytes / video_files / remaining_bytes / usage_percent` 立即重新核算。该操作不可恢复，不提供回收站。

 #### 视频重命名 / 删除接口（item 59）

##### `PATCH /api/videos/{video_id}`（重命名）

- 请求 JSON：`{"name": "新的展示名称.mp4"}`。
- 校验：`name` 必须为字符串；拒绝控制字符（`\x00-\x1f\x7f`）；`trim` 后非空；长度 1–120 字符；不合法返回 `400` 中文错误（`视频名称不能为空` / `视频名称长度不能超过 120 个字符` / `视频名称不能包含控制字符`）。
- 语义：只更新 `videos.original_name` 展示名称；**不移动/重命名磁盘文件**，不改 `stored_path`、缩略图、源文件内容/哈希、分析结果与存储占用。
- 响应：`200 {"video": {...更新后的视频对象（含 latest_analysis / file_available / file_url）...}}`；视频不存在返回 `404 {"detail": "视频不存在"}`。
- 限制：不校验/不限制扩展名，可包含空格、中文与 HTML 字符（前端所有展示均转义）；建议保留原扩展名便于识别。

##### `DELETE /api/videos/{video_id}`（删除视频）

- 删除内容：
  - 源文件：`data/videos/...`（若仍存在；`file_available=false` 或已被分析清理时跳过）；
  - 缩略图：`data/thumbnails/...`；
  - 抽帧原图与标注图：DB 中该视频 `frames.image_path/annotated_path` 指向的文件 + `data/frames/{video_id}/`、`data/annotated/{video_id}/` 整个目录；
  - DB（单事务）：`videos` 记录、该视频全部 `analyses` / `frames` / `detections` 以及 `tasks` 中 `video_id=该视频` 的任务记录；其它视频与全局任务（如 `activity_scan` / `activity_playback` / `nvr_download` 的 `video_id=null` 记录）不受影响。
- 路径安全：仅删除解析后位于上述四个 `data/` 子目录内、且属于该视频的路径（帧/标注图还必须在 `data/frames/{video_id}/`、`data/annotated/{video_id}/` 专属目录内）；`..`、绝对路径、盘符、指向 `data/` 外、指向其它视频/目录（例如把 `thumbnail_path` 篡改成 `videos/other.mp4` 或把帧路径指向其它视频目录）的路径会被跳过并在响应 `skipped_paths` 中列出，不会误删外部/其它视频文件；不存在的文件跳过。
- Windows 文件占用与一致性：待删文件/目录先整体移动到 `data/tmp/delete_<video_id>_*` 暂存目录（遇到 `PermissionError`/WinError 5/32/33 按 0.05/0.15/0.3/0.5 秒退避重试），全部成功后才单事务删除 DB 记录，最后清理暂存目录；任一文件被长效占用时把已移动文件全部回滚，返回 `409 {"detail":"视频文件正在被其它程序占用，无法删除（...）；未修改任何数据，请关闭占用程序后重试"}`，DB、磁盘与存储统计均保持原状。其它文件操作异常返回 `500` 中文错误且同样回滚/不提交 DB 删除。服务启动时会清理遗留的 `data/tmp/delete_*` 暂存目录。
- 安全策略（进行中任务）：若该视频存在 `queued/running` 任务（analysis / gb28181_* 等 `tasks.video_id=video_id` 且状态进行中）、或存在 `analyses.status=running`、或 `videos.status=analyzing`，返回 `409` 中文错误（含任务 ID 前缀），不删除任何文件与 DB 记录，避免后台任务写回/报错；请等待任务结束后再删除。`POST /api/videos/{id}/analyze` 创建任务与删除共用同一存储锁，避免“删除检查通过后又创建任务”的竞态。
- 响应：`200 {"deleted": true, "video_id": id, "deleted_files": [...相对 data 的路径], "skipped_paths": [...], "records": {"videos":1,"analyses":N,"frames":N,"detections":N,"tasks":N}, "storage": {...最新 GET /api/storage 摘要...}}`（暂存清理失败时附带 `cleanup_pending`）。删除后立即重新扫描目录计算存储统计（`used_bytes / video_files / remaining_bytes / usage_percent` 同步准确；不出现负数）。视频不存在返回 `404 {"detail": "视频不存在"}`；前端把 DELETE 404 视为“已在其它页面删除”，清理失效卡片并刷新列表与存储统计。
- 限制：不可恢复；删除后 `GET /api/videos/{id}`、`/results`、`/export` 返回 `404`，`/media/...` 对已删文件返回 `404`；不删除不属于该视频的文件；删除不影响 `data/imports/` 原文件与 `data/playback/`、`data/downloads/` 临时文件（分别由 TTL/DELETE 管理）。

#### 活动索引 / 播放 / 下载临时文件（item 61）
- 活动扫描不写入 `data/videos/`、不新增 `videos` 记录；每块拉取的临时视频/抽帧位于 `data/tmp/activity_*`，块结束（成功/失败/取消）立即删除，只保留 SQLite 中的活动片段与分块覆盖记录。
- 播放临时文件 `data/playback/<playback_id>.mp4`、下载临时文件 `data/downloads/<download_id>.mp4` 登记在 `temp_media` 表；不占用 `data/videos/` 1GB 配额统计，也不进入仓库（`data/` 已在 `.gitignore`）。
- 清理：播放结束/关闭由前端 `DELETE /api/activity/play/{id}` 清理；下载完整响应（非 Range）完成后由后台任务立即删除本地临时文件；显式 `DELETE /api/gb28181/downloads/{id}` 可取消清理；服务端清理线程每 `CLEANUP_INTERVAL_SEC`（默认 30 秒）按 `PLAYBACK_TTL_SEC`/`DOWNLOAD_TTL_SEC` 删除过期文件，服务启动时执行一次清理并清理遗留 `data/tmp/{activity_,play_,down_,nvr_}*` 目录。
- VPS：扫描/播放/下载每次通过 MiBeeNvr playback 拉取产生的新录制片段，下载到本地后立即删除该 MiBeeNvr 录像并复核（API 404 + SSH 文件不存在）；超限/下载失败也会尽力删除本次拉取的 VPS 录像；删除失败时任务失败并清理本地临时文件，不静默成功。所有操作共用全局串行锁，同一时刻只允许 1 路 NVR 拉流/检测。

### 5.8 前端 UI（方案 B）实现说明（item 59）
- 静态资源：`app/static/index.html`（结构）、`app/static/app.css`（样式）、`app/static/app.js`（原生 JS，无构建链）；保留 `__ASSET_VERSION__`，`/static/app.js?v=...` 随文件 mtime 变化，`/` 与 `/static/*` 返回 `Cache-Control: no-cache`。
- 尺寸/兼容：桌面 1440、平板与移动端 390 宽均无页面横向溢出；窄屏顶部模块标签可横向滚动；视频卡片「⋯」菜单使用 `position: fixed` + 视口边界计算，移动端也完整可见。
- 安全与交互：所有动态文本经 `esc()` 转义（含重命名输入、错误信息、任务消息、活动段/帧数据）；无 `window.confirm/alert`；重命名/删除/下载使用应用内弹窗并支持 Esc 与遮罩关闭（取消/遮罩不发起写请求）、焦点恢复；Toast 与后端错误均为中文。
- 无外部请求：无 CDN、无外链字体/脚本/图片；媒体仅来自同源 `/media/...`、`/static/...` 与 `/api/...`；不泄漏密钥/真实敏感信息到页面。
- 活动回放：严格按 `docs/API_NVR_ACTIVITY_PLAYBACK.md` 调用真实接口；扫描不自动触发（按钮按需）；播放使用 `<video controls preload="metadata" playsinline>`，监听 `error`（code 3/4 提示 + `/download` 下载兜底）与 `ended`（DELETE 清理）；关闭/切换/离开页面调用 DELETE（必要时 `keepalive`），TTL 300s 兜底；下载走确认弹窗 → `nvr_download` 任务 → 临时 `download_url`，完整下载后服务端删除临时文件（`delete_reason=download_completed`），不进入视频库、不占 1GB 配额。
- 浏览器回归：`tests/browser_smoke.mjs` 覆盖 8 模块切换、卡片菜单视口、重命名（校验/真实 PATCH/XSS 转义）、删除取消/确认真实 DELETE + 存储刷新、结果筛选/分页/帧抽屉、自动轮询无重叠、移动端无溢出、0 console/page/log 错误、0 外部请求；`tests/browser_activity.mjs` 覆盖真实短窗口扫描、活动段播放（H.265 解码失败提示+下载兜底）、DELETE 清理播放临时文件、超限禁用、确认弹窗下载与 DELETE 清理、不新增视频记录；`tests/test_video_management.py` 覆盖重命名/删除后端全部边界。

---

