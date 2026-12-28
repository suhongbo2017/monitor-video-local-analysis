# 乐橙视频分析（imou-video）v1.2

本地化的视频人形检测应用：导入本地视频文件、通过乐橙开放平台查询并拉取指定时间段的**云录像**或**设备本地录像**片段，或通过 **VPN/局域网直连大华 NVR（RTSP 回放）**拉取录像（不经过乐橙云、不消耗云带宽），使用 **ffmpeg + 本地 YOLO11n ONNX 模型（CPU）** 做通用人形（COCO `person`）检测，结果写入 SQLite，并在轻量中文 Web 页面中查看、导出。

- 视频来源：本地文件上传 / 受控本地路径导入 / 乐橙云录像回放 / 乐橙设备本地录像回放 / 大华 NVR 直连（局域网/VPN，免云带宽；不做实时直播）
- 分析能力：通用人形检测（person detection），输出每帧 bbox、置信度与时间点，生成标注图与视频摘要
- 运行方式：Python 3.11 + FastAPI + SQLite + `imageio-ffmpeg`（自带 ffmpeg 二进制，无需系统安装）+ `onnxruntime` CPU 推理
- 不依赖外网 CDN；页面样式与脚本全部本地提供

> 真实乐橙联调需要你自己的 `IMOU_APP_ID` / `IMOU_APP_SECRET`。未配置凭据时页面与接口会明确提示“未配置乐橙凭据”，本地视频功能不受影响；云录像/设备本地录像逻辑除 mock HTTP 测试外，已在真实凭据下完成设备列表、设备本地录像查询与回放接口验证（结果见 5.4 与 6.3，真实回放下载受账号带宽套餐限制）。

---

## 1. 环境要求

| 项目 | 要求 |
| --- | --- |
| 操作系统 | Windows 10/11 x64（开发与验证环境：Windows 11，Intel i5-9400，32 GB 内存） |
| Python | **3.11 x64**（推荐；3.15 可能缺少 onnxruntime 等二进制 wheel，不建议） |
| GPU | 不需要。按 CPU 推理设计；GT 710 1 GB 不参与计算 |
| 磁盘 | 约 1 GB 用于虚拟环境、依赖与模型；视频/帧文件另计 |
| 网络 | 首次安装依赖与下载模型需要网络；运行时可离线（模型已在本地缓存） |
| 系统 ffmpeg | 非必需。默认使用 `imageio-ffmpeg` 随包提供的 ffmpeg 9.x；也可用 `FFMPEG_BINARY` 指定自定义 ffmpeg |

---

## 2. 安装与启动（PowerShell，Windows）

在项目根目录 `D:\PI\imou-video\imou-video-v1`（或你自己的工作目录）执行：

```powershell
# 1) 创建 Python 3.11 独立虚拟环境
py -3.11 -m venv .venv

# 2) 安装依赖（开发/测试；仅运行可改用 requirements.txt）
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
# 仅运行：.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 3) 准备环境变量（不要提交 .env）
Copy-Item .env.example .env
# 用编辑器打开 .env：不配置乐橙时保持 IMOU_APP_ID / IMOU_APP_SECRET 为空即可

# 4) 预先下载并校验人形检测模型（可选：首次分析时也会自动下载）
.\.venv\Scripts\python.exe scripts\download_model.py

# 5) 启动服务（默认 http://127.0.0.1:8000）
.\.venv\Scripts\python.exe -m app
```

也可以使用 uvicorn 启动：

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

- Web 页面：<http://127.0.0.1:8000/>
- Swagger 接口文档：<http://127.0.0.1:8000/docs>
- 健康检查：<http://127.0.0.1:8000/api/health>

> 首次 `pip install` 需要下载 `imageio-ffmpeg`（约 39 MB）与 `onnxruntime`（约 17 MB）等 wheel，网络较慢时请耐心等待或配置 pip 镜像。  
> 如果 PowerShell 执行策略阻止激活脚本，不必激活，直接使用 `.\.venv\Scripts\python.exe` 即可。

### 依赖说明

`requirements.txt`：

| 包 | 用途 |
| --- | --- |
| `fastapi`、`uvicorn` | HTTP API 与 Web 服务 |
| `python-multipart` | 上传表单 |
| `httpx` | 乐橙 OpenAPI 客户端与测试 |
| `python-dotenv` | 读取 `.env` |
| `imageio-ffmpeg` | 自带 ffmpeg 可执行文件（本机验证版本 ffmpeg 9.0.2） |
| `onnxruntime` | 本地 CPU 推理（本机验证版本 1.32.0） |
| `numpy`、`Pillow` | 预处理 / 后处理、标注图与缩略图 |
| `pytest`（requirements-dev.txt） | 单元测试与接口测试 |

### 目录结构

```text
imou-video-v1/
├── app/
│   ├── main.py          # FastAPI 应用与全部 API
│   ├── config.py        # 环境变量 / .env 配置
│   ├── db.py            # SQLite 数据层
│   ├── security.py      # 导入路径与媒体路径安全
│   ├── media.py         # ffmpeg 探测、缩略图、抽帧、回放流下载
│   ├── nvr.py           # 大华 NVR 直连：RTSP 回放 URL、时间/跨度校验、ffmpeg RTSP/TCP 拉取与错误映射
│   ├── imou.py          # 乐橙签名、Token 缓存、设备/云录像/本地录像/回放地址
│   ├── detector.py      # YOLO11n ONNX 预处理/推理/NMS/标注/模型下载
│   ├── videos.py        # 视频导入与元数据登记
│   ├── pipeline.py      # 分析与乐橙录像（云录像/设备本地录像）、NVR 直连拉取后台流水线
│   ├── tasks.py         # 线程池任务执行器
│   ├── timeutil.py      # 云录像时间解析与 24h 分段
│   ├── redact.py        # URL / token / 密钥脱敏
│   └── static/          # index.html / app.css / app.js（无 CDN）
├── scripts/download_model.py
├── tests/               # pytest 测试
├── docs/ARCHITECTURE.md # 架构、数据表、接口与云 API 说明
├── .env.example         # 配置模板（不含真实凭据）
├── requirements.txt / requirements-dev.txt
└── README.md
```

运行期生成（均被 `.gitignore` 忽略）：

- `data/app.db`：SQLite 数据库
- `data/videos/`：托管视频副本（上传/本地导入副本、云录像/设备本地录像拉取结果 `.mkv`）
- `data/imports/`：默认本地导入目录（把文件放这里，再在页面填相对路径）
- `data/frames/<video_id>/analysis_<id>/`：按帧率抽取的 JPEG 帧
- `data/annotated/<video_id>/analysis_<id>/`：带检测框与置信度的标注图
- `data/thumbnails/`：视频缩略图
- `data/tmp/`：上传临时文件
- `.cache/models/yolo11n.onnx`：模型权重（不提交 Git）
- `.cache/e2e/`：本次端到端验证的测试素材（不提交 Git）

---

## 3. 配置（`.env` / 环境变量）

完整模板见 [`.env.example`](.env.example)。关键项：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `APP_HOST` / `APP_PORT` | `127.0.0.1` / `8000` | 服务监听地址与端口（仅本机使用，默认不对外暴露） |
| `DATA_DIR` | `data` | 数据根目录（相对项目根或绝对路径） |
| `IMPORT_ALLOWED_ROOTS` | `data/imports` | 允许本地路径导入的根目录，多个用系统路径分隔符（Windows `;`）。**不要把整个磁盘配进来** |
| `FRAME_FPS` | `1.0` | 默认抽帧帧率（0.05–10 fps） |
| `FRAME_MAX_WIDTH` | `1280` | 抽帧最大宽度（超过则等比缩小；模型前再缩放到模型输入尺寸） |
| `MAX_FRAMES` | `1800` | 单视频默认最大抽帧数；配合 1 fps 默认最多分析前 30 分钟 |
| `CONFIDENCE_THRESHOLD` | `0.35` | person 置信度阈值（0–1） |
| `IOU_THRESHOLD` | `0.45` | NMS IoU 阈值 |
| `MODEL_INPUT_SIZE` | `640` | 模型输入尺寸：320 / 416 / 512 / 640；官方 yolo11n.onnx 空间维度动态，320 更快、640 精度更高 |
| `MAX_UPLOAD_MB` | `500` | 上传 / 导入 / 登记文件大小上限 |
| `TASK_WORKERS` | `2` | 后台任务线程数 |
| `MODEL_DIR` / `MODEL_PATH` | `.cache/models` / `.cache/models/yolo11n.onnx` | 模型目录 / 文件路径 |
| `MODEL_URL` | Ultralytics 官方 v8.3.0 资产 `yolo11n.onnx` | 自动下载地址；见下方模型说明 |
| `MODEL_SHA256` | 官方 yolo11n.onnx 的 SHA-256 | 下载/加载时校验；改用自定义模型时请改为对应值或留空跳过校验 |
| `AUTO_DOWNLOAD_MODEL` | `true` | 首次分析发现模型缺失时自动下载 |
| `ORT_INTRA_OP_THREADS` | `4` | ONNX Runtime CPU 线程数（0 表示自动） |
| `FFMPEG_BINARY` | 空 | 留空使用 `imageio-ffmpeg` 自带二进制；可指定系统 ffmpeg |
| `IMOU_APP_ID` / `IMOU_APP_SECRET` | 空 | 乐橙开放平台管理员凭据；**只放在本机 `.env` 或环境变量，不要提交、不要写进日志/文档/测试** |
| `IMOU_API_BASE` | `https://openapi.lechange.cn/openapi` | 乐橙 OpenAPI 基础地址（默认国内节点） |
| `IMOU_HTTP_TIMEOUT_SEC` | `30` | 乐橙 HTTP 超时 |
| `IMOU_TOKEN_REFRESH_MARGIN_SEC` | `300` | accessToken 到期前提前刷新的秒数（token 有效期 3 天） |
| `CLOUD_QUERY_PAGE_SIZE` | `50` | 云录像/设备本地录像查询每页条数（1–100） |
| `CLOUD_QUERY_MAX_PAGES` | `100` | 单次查询最大页数，超过则报错而不是静默截断 |
| `CLOUD_MAX_QUERY_DAYS` | `31` | 单次查询 / 拉取 / 回放请求的最大天数 |
| `CLOUD_PULL_MAX_RECORDS` | `3` | 单次拉取任务最多处理的录像条数（1–20） |
| `CLOUD_DOWNLOAD_TIMEOUT_SEC` | `600` | 单段回放流下载超时 |
| `NVR_HOST` | 空 | 大华 NVR 直连主机：可填 NVR 局域网 IP（如 `192.168.16.1`，需 VPN 子网路由）或现场常驻电脑的 WireGuard 地址（如 `10.10.0.20`，需端口转发）；只填 IP/主机名，不要带 `rtsp://` 或路径 |
| `NVR_USERNAME` / `NVR_PASSWORD` | 空 | 大华 NVR 本地账号密码；**只放在本机 `.env` 或环境变量，禁止提交、写入日志/数据库/接口响应** |
| `NVR_HTTP_PORT` | `80` | NVR HTTP 端口（独立于 RTSP，默认 80；预留给后续 CGI 能力） |
| `NVR_RTSP_PORT` | `554` | NVR RTSP 回放端口（默认 554；经现场电脑端口转发时可改为转发端口） |
| `NVR_DEFAULT_CHANNEL` | `1` | 大华 RTSP 通道号（从 1 开始） |
| `NVR_TIMEOUT_SEC` | `30` | NVR 连接/读写空闲超时（秒，透传 ffmpeg `-rw_timeout`），也是拉取进程总超时的基础余量 |
| `NVR_MAX_CLIP_MINUTES` | `30` | 单次 NVR 拉取最大时间跨度（分钟），超过请拆成多次请求 |

`.env` 已被 `.gitignore` 排除；服务不会把凭据写入日志、API 响应或数据库。

---

## 4. 模型说明（YOLO11n ONNX，CPU）

| 项目 | 值 |
| --- | --- |
| 模型名称 | YOLO11n ONNX（COCO 80 类，本应用只输出 `person`，class_id = 0） |
| 来源 | Ultralytics 官方发布资产：`https://github.com/ultralytics/assets/releases/download/v8.3.0/yolo11n.onnx` |
| 大小 | 10,930,182 字节（约 10.4 MB） |
| SHA-256 | `634279b40c07c6391472c51ad45b81ebc48706a9a1fe72dd3396322acd0c053b` |
| 输入 / 输出 | `images: float32[batch,3,H,W]`（H/W 动态）；`output0: float32[batch,84,anchors]`（4 bbox + 80 类分数） |
| 运行后端 | ONNX Runtime `CPUExecutionProvider`；不依赖 CUDA / GPU |
| 本地路径 | `.cache/models/yolo11n.onnx`（被 `.gitignore` 排除，不随仓库提交） |

- 手动下载并校验：

  ```powershell
  .\.venv\Scripts\python.exe scripts\download_model.py
  .\.venv\Scripts\python.exe scripts\download_model.py --force
  ```

- 自动下载：`.env` 中 `AUTO_DOWNLOAD_MODEL=true` 时，首次分析发现模型缺失会下载到 `.cache/models/`，校验 SHA-256 后原子替换；下载失败会返回可读错误并提示运行下载脚本。
- 自定义模型：设置 `MODEL_PATH` / `MODEL_URL`；若使用自己的模型哈希，请同步设置 `MODEL_SHA256`（或留空跳过校验）。当前后处理支持 YOLOv8/YOLO11 风格 `[1,84,N]` / `[1,N,84]` 以及带 objectness 的 YOLOv5 风格 85 通道输出；模型输入需为方形且边长为 32 的倍数（界面/接口允许 320、416、512、640）。
- 许可提示：模型来自 Ultralytics 官方发布资产，其许可（如 AGPL-3.0）由模型提供方决定；如用于分发或商业用途，请自行确认合规。
- 检测只保留 COCO `person` 类别；非人形类别即使置信度更高也会被过滤。每帧最多 1 个类别、NMS 后默认最多 100 个框。

---

## 5. 使用方式

### 5.1 Web 页面

打开 <http://127.0.0.1:8000/>：

1. **导入本地视频**
   - 选择文件上传（`POST /api/videos/upload`），可勾选“导入后自动分析”。
   - 或把视频放入 `data/imports/`（或 `IMPORT_ALLOWED_ROOTS` 配置的目录），在“本地路径”填写 `sample.mp4`（相对允许目录）或允许目录内绝对路径，点击“导入本地路径”。本地导入是**复制**到 `data/videos/`，不会移动原文件；路径越界、目录、不支持的格式、损坏文件都会返回中文错误。
2. **本次分析设置**：抽帧帧率、置信度阈值、最大帧数、模型输入尺寸，点击视频卡片上的“分析”。任务在后台线程池执行，页面显示进度并轮询 `/api/tasks/{id}`。
3. **查看结果**：点击“查看结果”展示视频摘要（抽帧数、有人形的帧数、检测框总数、单帧最大人数、首次/末次出现时间、平均推理耗时、总耗时）、逐帧缩略图/标注图与每个 person 的置信度、bbox；可只看有人形的帧，可导出 CSV / JSON。
4. **乐橙录像（云录像 / 设备本地录像）**：未配置凭据时显示黄色提示“未配置乐橙凭据…”，不会崩溃；配置凭据并重启后，可“获取设备与通道”，在“录像类型”选择“云录像”或“设备本地录像”（默认云录像），选择时间段、查询录像片段、拉取并分析。
   - **NVR/录像机没有开通乐橙云存储时，必须选择“设备本地录像”**（页面提示“设备本地录像（NVR / SD 卡，无需云存储）”）；选云录像会提示“未查询到云录像片段”。
   - 设备本地录像的前提：设备已绑定/分享到当前应用并具备录像回放权限（`RecordReplay`）、设备/通道在线、本地硬盘/SD 卡有录像且所选时间段已写入。短时间段（如 20–30 秒）只会拉取该窗口内的片段，不会下载整个小时文件。
5. **NVR 直连（局域网/VPN，免云带宽）**：新增独立区块。未配置时显示黄色中文提示（需在 `.env` 配置 `NVR_HOST` / `NVR_USERNAME` / `NVR_PASSWORD`，并确认已通过 WireGuard/VPN 或局域网访问 NVR）；已配置时仅显示 host、HTTP/RTSP 端口、默认通道与最大跨度（**不显示用户名/密码**），填写通道号、开始时间、结束时间后点击“拉取并分析”。后台任务进度显示在“任务状态”，完成后展示结果并可点击“查看分析结果”跳转到检测结果面板。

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

保存的元数据：原始文件名、大小、时长、分辨率、导入时间、来源（`upload` / `local_path` / `cloud_record` / `local_record`）、来源引用（本地导入的相对路径、云录像/设备本地录像的设备/通道/录像 ID/时间段/回放协议等）、缩略图。

### 5.3 触发分析与查询

```powershell
# 提交分析任务（202）；未传字段使用 .env 默认值
curl.exe -X POST http://127.0.0.1:8000/api/videos/1/analyze ^
  -H "Content-Type: application/json" ^
  -d "{\"frame_fps\":1,\"confidence_threshold\":0.35,\"iou_threshold\":0.45,\"max_frames\":1800,\"input_size\":640}"

# 抽帧间隔也可用 frame_interval_seconds（单位秒），与 frame_fps 二选一
# {"frame_interval_seconds": 2.0, "input_size": 320, "confidence_threshold": 0.6}

curl.exe http://127.0.0.1:8000/api/tasks/<task_id>
curl.exe "http://127.0.0.1:8000/api/videos/1/results?only_with_person=true"
curl.exe -OJ "http://127.0.0.1:8000/api/videos/1/export?format=csv"
curl.exe -OJ "http://127.0.0.1:8000/api/videos/1/export?format=json"
```

- 单次分析可覆盖：`frame_fps`（0.05–10）、`frame_interval_seconds`（与 `frame_fps` 二选一，换算为 fps 后仍须在 0.05–10）、`confidence_threshold`（>0–1）、`iou_threshold`（>0–1）、`max_frames`（1–10000）、`input_size`（320 / 416 / 512 / 640）。
- 帧时间戳为相对视频起点的秒数（`frame_index / frame_fps`）。
- 标注图只在检测到 person 的帧生成；没有检测到人的帧使用原帧缩略图。
- CSV 列：`frame_index,timestamp_sec,person_count,class_id,class_name,confidence,x1,y1,x2,y2,annotated_image`；每个检测框一行，无人形的帧保留一行空检测字段；UTF-8 BOM，便于 Excel 打开。`only_with_person=true` 可只导出/查询有人的帧。
- JSON 导出包含 `video`、`analysis` 摘要、`frames`（含每帧检测框）与 `counts`。

### 5.4 乐橙录像接入与拉取（云录像 / 设备本地录像）

#### 配置凭据

在 `.env` 中填写（或通过进程环境变量提供）：

```dotenv
IMOU_APP_ID=你的AppId
IMOU_APP_SECRET=你的AppSecret
```

重启服务后访问 `/api/cloud/status` 应为 `configured: true`。没有凭据时相关接口返回 `503` 与明确提示，不会影响本地视频功能。凭据只从本机 `.env`/环境变量读取，不会写入日志、数据库、任务结果、文档或测试。

#### 页面操作步骤

1. 点击“刷新状态”确认凭据已配置。
2. 点击“获取设备与通道”（`GET /api/cloud/devices`），选择设备与通道；也可手动填写 `deviceId` / `channelId`。
3. 在**录像类型**选择 `云录像` 或 `设备本地录像`（默认云录像）：
   - 设备/应用已开通乐橙云存储 → 选“云录像”，可继续选择查询方式（`queryCloudRecords` / `getCloudRecords`）。
   - **NVR/录像机未开通云存储（设备 `csStatus=notExist`）→ 必须选“设备本地录像”**；此时查询固定走 `queryLocalRecords`，不需要云存储套餐。前提是设备已绑定/分享到当前应用且具备录像回放权限（`RecordReplay`）、设备/通道在线、本地硬盘/SD 卡有录像且所选时间段已写入。
4. 选择时间段（设备本地时间，无时区），可先“查询云录像片段”/“查询本地录像片段”确认是否有录像。本地录像片段通常是整小时/整段文件（例如 1 小时一段），拉取时会自动裁剪到你选择的时间窗口（例如只选 20 秒，就只拉取 20 秒），并按 ≤24 小时规则拆段；同一窗口可先缩短到 20–30 秒验证。
5. 点击“拉取并分析”：后台按时间段查询录像、生成回放地址、用 ffmpeg 拉取片段为 `.mkv`、登记视频并接入同一个分析流水线；可在“任务状态”查看结果与部分失败原因。

#### 接口示例

```powershell
curl.exe http://127.0.0.1:8000/api/cloud/status
curl.exe "http://127.0.0.1:8000/api/cloud/devices?fetch_all=true&page_size=50"

# 查询云录像（record_type 默认 cloud；时间使用设备本地时间；URL 中空格需编码为 %20）
curl.exe "http://127.0.0.1:8000/api/cloud/records?device_id=TESTQWERXXXX&channel_id=0&record_type=cloud&begin_time=2026-12-20%2000:00:00&end_time=2026-12-20%2006:00:00&method=queryCloudRecords"

# 查询设备本地录像（无需云存储）
curl.exe "http://127.0.0.1:8000/api/cloud/records?device_id=TESTQWERXXXX&channel_id=0&record_type=local&begin_time=2026-12-26%2013:00:00&end_time=2026-12-26%2014:00:00"

# 拉取并分析云录像（最长 31 天；单次最多 CLOUD_PULL_MAX_RECORDS 条；返回 202 task_id）
curl.exe -X POST http://127.0.0.1:8000/api/cloud/pull ^
  -H "Content-Type: application/json" ^
  -d "{\"device_id\":\"TESTQWERXXXX\",\"channel_id\":\"0\",\"record_type\":\"cloud\",\"begin_time\":\"2026-12-20 00:00:00\",\"end_time\":\"2026-12-20 06:00:00\",\"method\":\"queryCloudRecords\",\"max_records\":1,\"analyze\":true,\"frame_fps\":1,\"confidence_threshold\":0.35,\"input_size\":640}"

# 拉取设备本地录像的 20 秒窗口并分析（record_type=local，method 会被忽略并固定为 queryLocalRecords）
curl.exe -X POST http://127.0.0.1:8000/api/cloud/pull ^
  -H "Content-Type: application/json" ^
  -d "{\"device_id\":\"TESTQWERXXXX\",\"channel_id\":\"0\",\"record_type\":\"local\",\"begin_time\":\"2026-12-26 13:00:00\",\"end_time\":\"2026-12-26 13:00:20\",\"max_records\":1,\"analyze\":true,\"frame_fps\":1,\"input_size\":640}"

# 只生成回放地址（按 ≤24 小时自动拆段；record_type 支持 cloud/local；返回的地址是临时签名 URL，请勿写入日志/提交）
curl.exe -X POST http://127.0.0.1:8000/api/cloud/playback-url ^
  -H "Content-Type: application/json" ^
  -d "{\"device_id\":\"TESTQWERXXXX\",\"channel_id\":\"0\",\"record_type\":\"local\",\"begin_time\":\"2026-12-26 13:00:00\",\"end_time\":\"2026-12-26 13:00:20\",\"allow_hls_fallback\":true}"
```

#### 乐橙 API 对接规则（云录像 / 设备本地录像）

- 请求：`POST https://openapi.lechange.cn/openapi/<method>`，JSON body：

  ```json
  {
    "system": {"ver": "1.0", "appId": "<appId>", "sign": "<sign>", "time": 1706511734, "nonce": "<uuid>"},
    "id": "<uuid>",
    "params": {"token": "<accessToken>", "...": "..."}
  }
  ```

- 签名：`password = lowercase_hex(SHA-256(appSecret))`；`sign = Base64(HMAC-SHA256("time:{time},nonce:{nonce},appSecret:{appSecret}", password))`。官方标准向量（time=1706511734，nonce=f5a1ae2d-c09c-4d39-a744-83a5c2c653c2，appSecret=test123456789test123456789）→ `xjhCQBoJ9hRDsCjyDcHjtDNzRZ3ZJezcawsfWeiaoxU=` 已作为单元测试固定验证。
- `accessToken`：进程内线程安全缓存，默认 TTL 取响应 `expireTime` 并封顶 3 天；到期前 `IMOU_TOKEN_REFRESH_MARGIN_SEC` 秒主动刷新；调用返回 `TK1002` 时刷新 token 并只重试原请求一次；token 获取接口失败不缓存；不会每次请求都换 token。
- 设备与通道：`device.detail.page` 当前官方路径为 `POST /openapi/v2/device.detail.page`，参数 `token`、`page`（≥1）、`pageSize`（1–50）、`source`（`bind`/`share`/`bindAndShare`）。应用默认 `fetch_all=true` 时最多翻 10 页（500 台设备），返回设备与 `channelList` 简化字段（含 `channelStatus` / `csStatus`，不返回 `playTokenV2`、设备密码等敏感字段）。
- 云录像查询：
  - 方法：`queryCloudRecords`（正序）或 `getCloudRecords`（倒序）；仅 `record_type=cloud` 生效。
  - `queryCloudRecords` 使用 `queryRange="1-N"`（N≤100 且与 `count` 二选一）；下一页把本批最大 `endTime` 作为新的 `beginTime`；当返回条数 < N、最大 `endTime` ≥ 查询结束时间或游标不前进时停止；按 `recordId` 去重。
  - `getCloudRecords` 使用 `count=N`（1–100）；下一页把本批最小 `beginTime - 1 秒` 作为新的 `endTime`；当返回条数 < N、游标不再前进或越过开始时间时停止。
  - 超过最大页数会抛出 `PAGINATION_LIMIT` 可读错误，不静默截断。`OP1019`（该时间段无录像）按空结果处理。
- **设备本地录像查询**（`record_type=local`，无需云存储）：
  - 方法：`POST /openapi/queryLocalRecords`（官方当前文档推荐新接入使用设备能力 `record.file.list`，旧 HTTP 路径仍可用；真实账号下两者返回的片段一致，本应用使用 `queryLocalRecords` 以复用现有 `openapi/<method>` 签名与管理员 token 流程）。
  - 参数：`token`、`deviceId`、`channelId`、`beginTime`、`endTime`、`type="All"`、`queryRange="1-N"`（N≤100）。响应可能含 `sessionId` 与 `records[]`：`recordId`（设备本地文件路径）、`channelID`、`beginTime`、`endTime`、`type`（如 `normal`）、`fileLength`。
  - 分页：下一页把本批最大 `endTime` 作为新的 `beginTime`；当返回条数 < N、空结果、最大 `endTime` ≥ 查询结束时间或游标不前进时停止；按 `recordId` 去重（缺 `recordId` 时按设备/通道/时间/大小生成 `auto-local-...` 稳定标识）；`OP1019` 按空结果处理；超最大页数抛 `PAGINATION_LIMIT`。
  - 规范化字段：`record_id` / `device_id` / `channel_id` / `begin_time` / `end_time` / `size`（来自 `fileLength`）/ `type` / `record_type="local"`；查询结果缓存到 `cloud_records` 表。
- 回放地址（云录像与本地录像共用）：
  - 优先 `createDeviceFlvLive`：`type="playback"`、`recordType` 按录像类型取 `cloudRecord` 或 `localRecord`、`beginTime` / `endTime`（`yyyy-MM-dd HH:mm:ss`），单次跨度 **≤24 小时，可跨自然日**；响应优先取 `flvHD`，否则 `flv`；不传 `speed`（默认 1）。
  - 同一天内 FLV 失败时回退 `createDeviceRecordHls`：`recordType` 同样按录像类型取 `cloudRecord` / `localRecord`，`beginTime` / `endTime` 必须同一天；跨自然日不会调用 HLS（返回带“跨自然日…无法回退”的可读错误）。
  - 超过 24 小时的时间段在查询/拉取前用 `split_time_range_24h` 自动拆成连续 ≤24h 段；单条录像超过 24h 也按段分别拉取并分析（单任务最多 12 个分段，超出会记入 `errors`）。
- 拉取流程：按时间段拆 ≤24h 查询 → 去重取前 `max_records` 条 → 对每条按 ≤24h 拆回放段（**本地录像片段会先裁剪到请求时间段 `[begin_time, end_time]`**，避免把整小时文件整段下载）→ 生成回放地址（`recordType` 对应 cloud/local）→ `ffmpeg -c copy` 拉流封装为 MKV（失败时尝试 libx264/AAC 转码）→ ffprobe（ffmpeg -i）读取元数据、生成缩略图、登记视频（云录像 `source=cloud_record`，本地录像 `source=local_record`；`source_ref` 记录设备/通道/record_id/录像原始起止/拉取分段起止/查询与回放方法）→ 可选立即走人形分析流水线。部分片段失败会记录在任务 `result.errors` 中；全部失败则任务失败并给出脱敏后的可读错误。
- 错误处理与错误映射：
  - 未配置凭据 → HTTP `503`（`ImouNotConfiguredError`，不发 HTTP 请求）。
  - 参数非法（`record_type` 非 `cloud/local`、`method` 非云录像方法、时间倒序/超 `CLOUD_MAX_QUERY_DAYS`、`page_size`、`max_records` 超限、`frame_fps` 等）→ HTTP `400`。
  - 无录像 → `OP1019` 查询返回空列表；拉取任务失败并提示“未查询到云录像片段/未查询到设备本地录像片段（请确认设备在线、本地存储有录像且该时段已写入）”。
  - 设备/通道不支持或不存在 → `DV1019`（设备能力集不支持）、`DV1026`（不支持此功能）、`DV1028`（未绑定或通道不存在）、`DV2003`/`DV2011`、`OP_SUB_NO_USE` → HTTP `502` 可读中文。
  - 设备/通道离线或休眠 → `DV1007` / `DV1009` / `DV1020` / `DV1030` → HTTP `502`。
  - 权限/托管不足 → `OP1009` / `DV1012` / `SUB1001` / `SUB1002` / `SUB1006` / `SUB1008` → HTTP `502`；确认应用已绑定/分享该设备且管理员 token 具备录像回放权限。
  - 限流 → `OP1013` / `OP1014` / `OP1039` / `OP1040` → HTTP `502` 可读提示，降低调用频率或稍后重试。
  - 回放/带宽套餐限制 → `OP1021` / `OP1022` / `FL1003`（带宽超额度）/ `FL1005`（无可用带宽/流量不足）/ `FL1006`（并发路数达套餐上限）→ HTTP `502`。
  - 网络超时/网络错误、HTTP 状态码、非 JSON 响应等同样转为可读中文错误；错误消息与任务记录会脱敏 URL、`At_...` token 与 `appSecret`。回放地址带临时签名，不写入日志与任务结果。
- 安全：AppId/AppSecret/token 只来自本机 `.env`/环境变量；不会写入日志、数据库、任务 `result`、README 或测试；回放 URL 只在显式调用 `/api/cloud/playback-url` 的响应中返回，拉取任务不持久化完整 URL。

> **真实联调状态（2026-12-26，本机已配置 `.env`，已脱敏）**：
> - 通过项目 App 调用 `/api/cloud/status`（`configured=true`）、`/api/cloud/devices`（8 台设备；多台在线 NVR，例如型号 `DH-NVR808-64-HDS2`，通道 `0` 在线且 `csStatus=notExist`，即未开通云存储）正常。
> - 最近 24 小时 `GET /api/cloud/records?record_type=local` 走 `queryLocalRecords` 返回 25 条本地录像片段（`type=normal`，按小时/整段返回，含当前未写完的尾部片段）；同一时段 `record_type=cloud`（`queryCloudRecords`）返回 0 条。返回结构符合文档（`records[].recordId/channelID/beginTime/endTime/type/fileLength`，另含 `sessionId`）。
> - 直接调用 `createDeviceFlvLive(type=playback, recordType=localRecord)` 对已结束的同日 20 秒窗口曾成功返回 `flv`/`flvHD` 两个地址字段；随后短时间内批量探测触发过 `FL1006`（个人版套餐 3 路并发上限）与 `OP1039`（分钟级限流）。
> - 通过 `POST /api/cloud/pull` 拉取已结束的 20 秒本地窗口（`record_type=local`、`analyze=true`）时，本地查询与参数校验成功；生成回放地址阶段 FLV 返回 `FL1005`（开发者没有可用带宽且剩余流量不足），同一天 HLS 回退返回 `FL1003`（开发者当前使用带宽超过额度限制）。任务按设计失败并已脱敏记录，未修改录像机配置、未调用任何设置/删除/格式化接口。
> - 结论：设备本地录像**查询链路已真实可用**；**回放下载/检测生成**受应用带宽/流量套餐额度限制尚未在真实云端跑通，需要在乐橙控制台确认应用带宽套餐/剩余流量或额度恢复后按“拉取 20 秒窗口 + analyze=true”复测。mock 测试已覆盖本地录像查询分页、回放地址 `recordType=localRecord`、HLS 回退、拉取裁剪、ffmpeg→MKV→登记→分析全链路。

### 5.5 NVR 直连（局域网/VPN，免云带宽）

适用场景：大华 NVR（如 `DH-NVR808-64-HDS2`）录像只保存在本地硬盘、未购买乐橙云带宽/流量套餐；现场有常开电脑，可通过 VPN（WireGuard/Tailscale/ZeroTier 等）让本机访问 NVR。本功能直接向 NVR 请求 RTSP 回放流，**不调用乐橙 OpenAPI、不产生乐橙云带宽费用**。

#### WireGuard 接入拓扑与两种方式（参考）

当前现场拓扑：NVR `192.168.16.1`；现场常驻电脑 `192.168.16.2`，其 WireGuard 地址 `10.10.0.20`；本机 WireGuard 地址 `10.10.0.1`，本机 LAN `192.168.100.17`。本应用通过 `NVR_HOST` + `NVR_RTSP_PORT` + `NVR_HTTP_PORT` 访问 NVR，RTSP/HTTP 端口可独立配置（默认 `554` / `80`）。

1. **方式 A：现场电脑端口转发（推荐，改动最小）**
   - 本机 `.env` 填写 `NVR_HOST=10.10.0.20`、`NVR_RTSP_PORT=554`、`NVR_HTTP_PORT=80`。
   - 现场常驻电脑把 WireGuard 地址上的 TCP `554` / `80` 转发到 NVR `192.168.16.1:554` / `192.168.16.1:80`（路由器端口映射、Windows `netsh interface portproxy`、Linux `iptables/nftables DNAT` 任选其一），并放行防火墙。
   - Windows 现场电脑示例（管理员 PowerShell）：
     ```powershell
     netsh interface portproxy add v4tov4 listenaddress=10.10.0.20 listenport=554 connectaddress=192.168.16.1 connectport=554
     netsh interface portproxy add v4tov4 listenaddress=10.10.0.20 listenport=80  connectaddress=192.168.16.1 connectport=80
     # 查看/删除：netsh interface portproxy show v4tov4 / delete v4tov4 listenaddress=10.10.0.20 listenport=554
     ```
   - 本机验证：`Test-NetConnection 10.10.0.20 -Port 554`（PowerShell）应 `TcpTestSucceeded : True`。
   - 若改用其他转发端口（如 `1554`/`8080`），只需同步修改 `NVR_RTSP_PORT` / `NVR_HTTP_PORT`，`NVR_HOST` 仍填 `10.10.0.20`。

2. **方式 B：WireGuard 子网路由（直连 NVR 局域网 IP）**
   - 本机 `.env` 填写 `NVR_HOST=192.168.16.1`（默认端口 `554`/`80`，也可与转发端口组合使用）。
   - 本机 WireGuard Peer 的 `AllowedIPs` 增加 `192.168.16.0/24`（至少包含 `192.168.16.1/32`），使发往 NVR 的流量走隧道。
   - 现场常驻电脑开启 IP 转发并对 `10.10.0.0/24` → `192.168.16.0/24` 做 NAT/放行（Linux：`net.ipv4.ip_forward=1` + 转发规则/MASQUERADE；Windows：启用路由转发/Internet Connection Sharing 或等价防火墙规则），确保 NVR 回包能回到现场电脑；WireGuard 防火墙放行 `10.10.0.0/24` 访问本机 `554/80`。
   - 本机验证：`ping 192.168.16.1` 与 `Test-NetConnection 192.168.16.1 -Port 554`。
   - 也可用 Tailscale/ZeroTier 的 subnet router 功能替代（在现场电脑发布 `192.168.16.0/24` 子网路由，或使用其端口转发能力）。

> 安全：`NVR_PASSWORD` 只放在本机 `.env`（或进程环境变量），不要发到聊天、提交 Git 或写入文档；页面与 `/api/nvr/status` 只显示 host/端口/默认通道/缺少的环境变量，绝不返回密码或用户名；任务结果、数据库 `source_ref` 与错误信息也不包含凭据或完整带密码的 RTSP URL。

#### 配置（`.env`）

```dotenv
NVR_HOST=10.10.0.20
NVR_USERNAME=admin
NVR_PASSWORD=你的NVR本地密码
NVR_HTTP_PORT=80
NVR_RTSP_PORT=554
NVR_DEFAULT_CHANNEL=1
NVR_TIMEOUT_SEC=30
NVR_MAX_CLIP_MINUTES=30
```

配置后重启服务；`GET /api/nvr/status` 应返回 `configured: true`。未配置时页面显示中文提示，`POST /api/nvr/pull` 返回 `503`，不影响本地视频与乐橙云功能。

#### 回放地址构造规则

- 通道从 `1` 开始；时间使用 NVR 本地时间（无时区，`YYYY-MM-DD HH:MM:SS` 输入），URL 中格式为 `YYYY_MM_DD_HH_MM_SS`。
- 用户名/密码做 URL 编码（`@`、`:`、`/`、`#`、`?`、`&`、`%`、空格等均编码）。
- 构造结果（仅传给 ffmpeg，不写日志/数据库/接口响应）：

  ```text
  rtsp://<url-encoded-user>:<url-encoded-pass>@<NVR_HOST>:<NVR_RTSP_PORT>/cam/playback?channel=<ch>&subtype=0&starttime=YYYY_MM_DD_HH_MM_SS&endtime=YYYY_MM_DD_HH_MM_SS
  ```

- ffmpeg 命令关键参数：`-rtsp_transport tcp -rw_timeout <NVR_TIMEOUT_SEC 微秒> -i <url> -t <片段秒数> -map 0:v:0 -map 0:a:0? -c copy -f matroska <data/videos/nvr_<uuid>.mkv>`；进程总超时 = 片段时长向上取整 + `NVR_TIMEOUT_SEC`，超时会杀掉 ffmpeg 子进程并删除不完整文件。
- 成功拉取后经现有 `VideoImporter` 探测元数据、生成缩略图、登记为视频（`source=nvr_direct`，`source_ref` 记录 host/端口/通道/起止时间），需要时复用同一条人形分析流水线，结果/导出与本地视频一致。

#### API 示例

```powershell
# 状态：只返回 configured / host / http_port / rtsp_port / default_channel / missing（+中文提示），不含凭据
curl.exe http://127.0.0.1:8000/api/nvr/status

# 拉取并分析（202；返回 task_id/task/status；时间使用 NVR 本地时间）
curl.exe -X POST http://127.0.0.1:8000/api/nvr/pull ^
  -H "Content-Type: application/json" ^
  -d "{\"channel\":1,\"begin_time\":\"2026-12-26 13:00:00\",\"end_time\":\"2026-12-26 13:00:20\",\"auto_analyze\":true,\"frame_fps\":1,\"input_size\":640}"

curl.exe http://127.0.0.1:8000/api/tasks/<task_id>
curl.exe "http://127.0.0.1:8000/api/tasks?type=nvr_pull"
curl.exe "http://127.0.0.1:8000/api/videos/<video_id>/results"
```

- 请求字段：`channel`（默认 `NVR_DEFAULT_CHANNEL`，1–256）、`begin_time`、`end_time`（`YYYY-MM-DD HH:MM:SS`，也接受 `T` 分隔，**不接受时区偏移**）、`auto_analyze`（默认 `true`）、以及可选的 `frame_fps` / `frame_interval_seconds` / `confidence_threshold` / `iou_threshold` / `max_frames` / `input_size`。
- 校验：时间段不超过 `NVR_MAX_CLIP_MINUTES`（默认 30 分钟）、开始早于结束、未配置 `503`、参数非法 `400`。
- 任务类型为 `nvr_pull`；`result` 示例：

  ```json
  {
    "channel": 1,
    "begin_time": "2026-12-26 13:00:00",
    "end_time": "2026-12-26 13:00:20",
    "video_id": 3,
    "analysis_id": 4,
    "summary": {"frames_total": 20, "frames_with_person": 2, "max_persons": 1},
    "videos": [{"video_id": 3, "analysis_id": 4, "summary": {}, "channel": 1, "begin_time": "...", "end_time": "..."}],
    "errors": []
  }
  ```

#### 错误映射（中文可读，且不泄露密码/完整 URL）

| 场景 | 表现 |
| --- | --- |
| 未配置 NVR_* | HTTP `503`，提示缺少哪些环境变量及需配置 `.env` + 通过 VPN/局域网访问 |
| 参数/通道/时间/跨度/分析参数非法 | HTTP `400`，中文说明（如“单次拉取时间段不能超过 30 分钟”） |
| NVR 认证失败（401/403） | 任务失败：“NVR 认证失败（用户名或密码错误，或该账号无回放权限）” |
| VPN 未通 / 网络不可达 / 域名解析失败 | 任务失败：“无法访问 NVR（网络不可达或主机名无法解析）…” |
| 端口未转发 / NVR RTSP 未开启（connection refused） | 任务失败：“无法连接 NVR（连接被拒绝）…” |
| 连接/拉取超时 | 任务失败：“拉取 NVR 录像超时…已终止 ffmpeg 子进程”或“NVR 连接超时…” |
| 该时段无录像 / 通道不存在（404 等） | 任务失败：“所选时间段无录像或通道不存在…” |
| 回放连接中断 / 无有效视频流 | 任务失败：“NVR 中断了回放连接…”或“NVR 未返回有效录像” |
| 其他 ffmpeg 失败 | 任务失败：“ffmpeg 拉取 NVR 录像失败：<已脱敏 stderr 尾部>” |
| 拉取成功但人形分析失败 | 任务 `failed`，错误含已登记视频编号；视频保留在列表并标记分析失败，可重新提交分析 |

#### 已知限制（NVR 直连）

- 首版只做“指定时间段 RTSP 回放拉取”，**未实现**大华 CGI `mediaFileFind` 录像片段列表查询；页面直接填写起止时间（建议先用 20–30 秒已结束时段验证）。
- 单次请求只拉取一个通道的一个连续片段，跨度受 `NVR_MAX_CLIP_MINUTES` 限制；更长区间请拆多次提交。
- 不做实时直播；录像通过 ffmpeg `-c copy` 封装为 MKV，若 NVR 码流编码/容器异常导致复制失败，会返回 ffmpeg 脱敏错误（可尝试较短时间段或调整 NVR 编码为 H.264/H.265）。
- 时间按 NVR 本地时间（naive）解释，不做时区换算；跨时区访问请确认本机/NVR 时钟一致。
- 真实 NVR 拉取依赖现场 VPN/端口转发可达、NVR 本地硬盘该时段有录像、账号具备回放/RTSP 权限；自动化测试用假 ffmpeg/假下载覆盖协议与错误映射，实机联调待现场 VPN 建立后进行。

### 5.6 API 一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/` | 中文 Web 页面 |
| GET | `/api/health` | 健康检查：数据库、ffmpeg、模型文件、乐橙凭据是否配置 |
| GET | `/api/config` | 可用默认值、允许导入目录、模型/云配置状态（无密钥） |
| POST | `/api/videos/upload` | multipart 上传视频：`file`、可选 `auto_analyze` |
| POST | `/api/videos/import-local` | JSON `{path, auto_analyze}`，受控根目录导入 |
| GET | `/api/videos` | 视频列表（`limit` / `offset`），含最近一次分析摘要 |
| GET | `/api/videos/{id}` | 视频详情与最新分析/任务 |
| POST | `/api/videos/{id}/analyze` | 提交后台人形分析任务（202） |
| GET | `/api/videos/{id}/results` | 查询检测结果（`analysis_id`、`only_with_person`） |
| GET | `/api/videos/{id}/export` | 导出 `format=csv` 或 `json`（`analysis_id`、`only_with_person`） |
| GET | `/api/tasks` | 最近任务列表（`limit`、`type=analysis|cloud_pull|nvr_pull`） |
| GET | `/api/tasks/{task_id}` | 任务状态、进度、结果或错误 |
| GET | `/api/cloud/status` | 乐橙凭据配置状态（未配置也返回 200 与提示） |
| GET | `/api/cloud/devices` | 获取设备与通道（`source`、`page_size`、`fetch_all`） |
| GET | `/api/cloud/records` | 查询指定时间段录像：`device_id`、`channel_id`、`record_type=cloud|local`（默认 `cloud`）、`begin_time`、`end_time`、`method`（仅云录像）、`page_size`；未配置 503、参数/`record_type` 非法 400、乐橙错误 502 |
| POST | `/api/cloud/pull` | 提交录像拉取（+可选分析）后台任务（202）；JSON 支持 `record_type=cloud|local`、`method`、`max_records`、`analyze` 与分析参数 |
| POST | `/api/cloud/playback-url` | 生成临时回放地址，支持 `record_type=cloud|local`，超过 24h 自动拆段 |
| GET | `/api/nvr/status` | NVR 直连配置状态（未配置也返回 200）：`configured`、`host`、`http_port`、`rtsp_port`、`default_channel`、`missing[]`、`message`；**不返回用户名/密码** |
| POST | `/api/nvr/pull` | 提交大华 NVR 直连拉取（+可选 `auto_analyze`）后台任务（202）；JSON `{channel, begin_time, end_time, auto_analyze, ...分析选项}`；未配置 503、参数非法 400 |
| GET | `/media/{相对路径}` | 仅允许读取 `data/` 下 `videos` / `frames` / `annotated` / `thumbnails`，防目录穿越 |

后台任务返回 `task_id`，用 `GET /api/tasks/{task_id}` 轮询 `status`（`queued` / `running` / `succeeded` / `failed`）、`progress`、`message`、`result` / `error`。任务表在服务启动时会把上次进程遗留的 `queued` / `running` 任务标记为失败（单进程内存队列，不支持跨进程恢复）。

---

## 6. 验证记录

以下命令均在项目独立虚拟环境（Python 3.11.4）中实际执行。

### 6.1 自动化测试

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

结果：**78 passed, 2 skipped**（耗时约 10 秒；2 个 skipped 是 Windows 当前权限下无法创建符号链接的测试，测试本身在其他权限/平台会验证符号链接越界）。覆盖：

- 签名标准向量、`system` 字段、不泄露 `appSecret`
- Token 缓存复用、提前刷新窗口、`TK1002` 刷新并只重试一次、失败不缓存、未配置报错且不发 HTTP
- `device.detail.page` 分页与字段简化、`queryCloudRecords` / `getCloudRecords` 分页规则与停止条件、`OP1019`、分页上限、参数校验
- `queryLocalRecords` 本地录像分页（`queryRange=1-N`、下一页 `beginTime=本批最大 endTime`）、按 `recordId` 去重、缺失 `recordId` 生成稳定标识、`OP1019`、分页上限、`INVALID_RESPONSE`、参数校验
- `createDeviceFlvLive` 参数与 HD/SD 选择、`recordType=cloudRecord|localRecord`、同一天 HLS 回退（含 localRecord）、跨日不回退、两者失败、非 http 地址拒绝、错误脱敏、HTTP/超时/非 JSON 错误、`FL1003`/`FL1005`/`FL1006` 错误提示
- 云接口未配置 503（含 `record_type=local`）、配置后 mock HTTP 的接口联调、本地录像查询与错误映射（`OP1019`/`OP1009`/`DV1019`/`DV1028`）/非法 `record_type` 400、回放拆段、拉取拆段（28 小时查询拆 2 段、26 小时录像拆 2 段回放并分析）、无录像失败、错误脱敏
- 本地录像拉取：请求 20 秒窗口裁剪整小时片段、`recordType=localRecord` 回放、下载→MKV→登记 `source=local_record`→人形分析、无录像/回放失败错误脱敏与参数校验
- 导入路径与媒体路径穿越/越界/非法扩展名/损坏文件清理、上传大小限制、真实 ffmpeg 元数据/缩略图
- letterbox 预处理、YOLO 输出布局、NMS/阈值/坐标反变换、80/85 通道、标注图缩放、固定/动态输入 fake session
- 分析选项校验与幂等、假检测器端到端分析 + SQLite + 文件 + 结果/CSV/JSON 导出 + 失败清理、上传/本地导入后自动分析
- NVR 直连（`tests/test_nvr.py`）：NVR_* 配置默认值/校验/`.env` 读取、密码不出现在 `repr`；大华 RTSP 回放 URL 构造与用户名/密码 URL 编码（含 IPv6/自定义端口）；时间与最大跨度校验；`rtsp://` 凭据脱敏；ffmpeg 命令 `-rtsp_transport tcp`/`-rw_timeout`/`-t` 构造与各类失败中文映射；超时杀子进程并清理半成品；未配置 503 与状态接口不泄露密码；假 ffmpeg/假下载的 `nvr_pull` 任务全链路（URL、登记 `source=nvr_direct`、分析、`auto_analyze=false`、失败脱敏、数据库/任务/响应均无密码）
- 浏览器端回归（`tests/browser_smoke.mjs`，`tests/test_frontend_browser.py` 包装）：真实 headless Chrome 打开 `http://127.0.0.1:8000/`，断言 4 个视频卡片渲染、id 4 已分析结果无需手动刷新/点击即展示、自动轮询 `/api/videos` 且请求不重叠、无 console/pageerror、`app.js` 带缓存破坏版本且响应头 `Cache-Control: no-cache`、页面执行 JS 与磁盘一致；脚本同时保存整页截图

```powershell
# 先启动本地服务（python -m app），再运行：
node tests/browser_smoke.mjs http://127.0.0.1:8000 D:\PI\imou-video\_tmp_verify\page-after.png
# 或通过 pytest（服务/Node/Chrome 不可用时自动 skip）：
.\.venv\Scripts\python.exe -m pytest tests/test_frontend_browser.py -q
```

### 6.2 真实本地视频端到端验证（真实 YOLO11n 模型，真实 ffmpeg）

测试素材不提交 Git，放在 `.cache/e2e/`：

1. 下载公开人物图片 `https://ultralytics.com/images/bus.jpg`（810×1080，含 3 名行人）。
2. 用 ffmpeg 生成 5 秒测试视频 `.cache/e2e/person_bus_5s.mp4`（810×1080，10 fps，H.264，227,615 字节）。
3. 启动真实服务 `.venv\Scripts\python.exe -m app`（http://127.0.0.1:8000）。
4. 通过 HTTP API `POST /api/videos/upload` 上传 → 元数据入库（时长 5.0 秒，810×1080）→ `POST /api/videos/1/analyze`（`frame_fps=1`、`confidence_threshold=0.35`、`iou_threshold=0.45`、`input_size=640`）→ 轮询任务 → `GET /api/videos/1/results` 与导出。

实际输出摘要（`input_size=640`，1 fps）：

| 指标 | 实际值 |
| --- | --- |
| 抽帧总数 | 5 |
| 检测到人形的帧 | 5 / 5 |
| 检测框总数 | 15 |
| 单帧最大人数 | 3 |
| 首次 / 末次出现 | 0.0 s / 4.0 s |
| 平均推理耗时（640 输入） | 35.23 ms/帧（重复运行约 35–44 ms/帧） |
| 单次分析总耗时（抽帧+检测+标注+入库） | 556.2 ms |
| 第 0 帧 person 置信度 | 0.9001 / 0.8522 / 0.8335 |
| 导出 | CSV 15 条检测 + 表头；JSON 完整结果；标注图 5 张（例如 `/media/annotated/1/analysis_1/frame_000000.jpg`） |

同一视频再次通过 API 提交 `frame_interval_seconds=2.0`、`confidence_threshold=0.6`、`input_size=320`：

| 指标 | 实际值 |
| --- | --- |
| 抽帧总数 | 3（0.5 fps） |
| 检测到人形的帧 / 检测框 | 3 / 3，共 9 框 |
| 单帧最大人数 | 3 |
| 平均推理耗时（320 输入） | 9.28 ms/帧 |
| 总耗时 | 297.4 ms |

结论：真实本地视频从 API 导入、抽帧、YOLO11n CPU 推理、结果入库到查询/导出的端到端链路可用；API 输出的每帧均是 `person` 检测，置信度与坐标来自真实模型输出，非造假数据。

### 6.3 真实乐橙联调（2026-12-26，已脱敏）

- 使用项目 App 真实 `.env` 凭据，通过 `/api/cloud/status`、`/api/cloud/devices` 获取设备与通道：8 台设备，多台在线 NVR；示例在线 NVR 型号 `DH-NVR808-64-HDS2`，通道 `0` 在线，`csStatus=notExist`（未开通云存储）。
- 最近 24 小时 `GET /api/cloud/records?record_type=local` → `200`，`method=queryLocalRecords`，返回 25 条本地录像片段；同时间 `record_type=cloud` → `0` 条（与未开云存储一致）。
- 直接调用 `createDeviceFlvLive(type=playback, recordType=localRecord)` 对已结束的同日 20 秒窗口曾成功返回 `flv`/`flvHD` 字段；短时间批量探测触发 `FL1006`（个人版套餐 3 路并发上限）与 `OP1039`（分钟级限流）。
- `POST /api/cloud/pull`（`record_type=local`、20 秒窗口、`analyze=true`）：查询/校验通过，回放阶段 FLV 返回 `FL1005`（开发者没有可用带宽且剩余流量不足）、HLS 回退返回 `FL1003`（当前使用带宽超过额度限制），任务失败并脱敏记录。真实视频下载与检测结果生成待应用带宽/流量额度可用后复测；本次未修改录像机配置。
- 安全确认：未在日志/文档/测试/任务结果中写入 AppId、AppSecret、token 或完整回放 URL。

### 6.4 Web/API 可用性

- `GET /api/health` → `status: ok`，ffmpeg 9.0.2 可用，模型已就绪，`imou.configured: false` 且返回未配置提示。
- `GET /api/cloud/status`、`/api/cloud/devices` 等未配置路径按设计返回 200 提示 / 503 可读错误；页面展示黄色“未配置乐橙凭据”提示，不崩溃。
- 页面新增“录像类型：云录像（已开通乐橙云存储）/ 设备本地录像（NVR / SD 卡，无需云存储）”选择（默认云录像），本地类型时隐藏查询方式并切换按钮/提示文案；`/api/config` 返回 `cloud.record_types=["cloud","local"]`。
- 使用 Orca 内置浏览器实际打开 `http://127.0.0.1:8000/`：确认健康徽章、视频列表、分析结果面板（摘要、逐帧标注图、置信度、导出按钮）、乐橙录像面板（含录像类型选择、未配置提示）、任务状态均正确渲染，浏览器控制台无错误。
- 页面为纯本地 HTML/CSS/JS，无任何外部 CDN 请求。

### 6.5 NVR 直连自动化验证与实机联调状态（2026-12-26）

- 已执行 `.\.venv\Scripts\python.exe -m pytest tests/test_nvr.py -q` → **19 passed**；完整套件 `.\.venv\Scripts\python.exe -m pytest -q` → **78 passed, 2 skipped**（跳过项仍为 Windows 非管理员符号链接用例）。
- 已用真实 ffmpeg 拉起测试视频并 monkeypatch 下载步骤验证“拉取→登记→人形分析→结果查询”；用假 ffmpeg 进程验证命令参数、失败分类、超时杀进程与密码脱敏；**未连接真实 NVR**（本机尚未建立现场 WireGuard 通道，也没有 NVR 账号密码）。
- 待实机联调项（需要现场 VPN 打通后执行）：
  1. 在 `.env` 配置 `NVR_HOST=10.10.0.20`（端口转发）或 `NVR_HOST=192.168.16.1`（子网路由）、`NVR_USERNAME`、`NVR_PASSWORD`（密码只填本机 `.env`，不要发到聊天），重启服务后确认 `GET /api/nvr/status` 返回 `configured: true`。
  2. 本机确认 `Test-NetConnection <NVR_HOST> -Port 554` 成功；先用已结束的 20–30 秒时间段、通道 1 调 `POST /api/nvr/pull`（`auto_analyze=true`）验证真实 RTSP 回放拉取、MKV 探测、缩略图与检测结果。
  3. 若认证失败核对 `NVR_USERNAME` / `NVR_PASSWORD` 与账号回放权限；若无录像核对通道号、NVR 本地时间与硬盘录像时段；若连接被拒绝核对现场电脑端口转发/防火墙与 NVR RTSP 端口。
- 安全确认：自动化测试与文档中只使用测试假密码，NVR 真实密码未写入数据库、日志、任务结果、接口响应、测试或 Git。

---

## 7. 已知限制

1. **仅 CPU 推理**：按 i5-9400 设计，不使用 GT 710 / CUDA。CPU 推理速度取决于视频分辨率、抽帧率、输入尺寸（320 约 9–10 ms/帧，640 约 40–45 ms/帧，本机实测）。
2. **只做人形检测**：仅输出 COCO `person` 框与置信度；不做人脸识别、属性/衣着分析、行为/跌倒/越界、车辆/宠物检测、跨帧 ReID 跟踪。摘要中的“最大人数”是单帧最多检测框数，不等于去重后的独立人数。
3. **不做实时直播**：仅支持本地视频文件与云录像/设备本地录像回放片段（`type=playback`）；不接入实时 FLV/RTSP/WebRTC 流。不接乐橙云 AI，分析全部在本地完成。
4. **真实联调范围有限**：本环境已用真实凭据验证设备列表、云录像查询（0 条）、设备本地录像查询（`queryLocalRecords` 返回本地片段）及回放接口错误结构；真实回放下载与检测生成因应用带宽/流量套餐返回 `FL1005`/`FL1003` 未跑通，需要在乐橙控制台确认带宽套餐/设备回放权限后复测。`snapshot` 类型录像未专门处理；`encryptMode=1` 的用户加密录像可能无法直接播放/解码（未实现解密密钥流程）；本地录像使用兼容接口 `queryLocalRecords`，官方推荐的新接入方式 `record.file.list`（`v2/device.service.invoke`）未接入。
5. **录像拉取限制**：单任务默认最多 3 条（`CLOUD_PULL_MAX_RECORDS`，1–20），单次时间段默认最多 31 天，单任务最多 12 个 24h 回放分段，超出会记入 `errors` / 报错；单段下载默认 600 秒超时；FLV 失败仅在**同一自然日**回退 HLS；临时回放地址有效期由乐橙控制，过期需重新生成；只处理查询返回的前 N 条（按开始时间升序），不会自动选择最有价值的片段；本地录像返回的是整小时/整段文件，拉取时只取所选时间窗口，窗口越小拉取越快；设备本地录像需已完成写入（正在录制中的尾部片段可能返回 `OP1019`）。
   - 乐橙个人版套餐存在回放并发路数（`FL1006`，实测提示 3 路）、带宽/流量额度（`FL1003`/`FL1005`）与分钟级限流（`OP1039`）；拉取失败时先确认控制台套餐与剩余额度，不要高频重试。
6. **单进程内存任务队列**：`ThreadPoolExecutor` + SQLite，无 Celery/Redis；默认 2 个 worker，串行处理各自任务。服务重启后，上一个进程的 `queued`/`running` 任务会被标记为失败（需重新提交）；不要用多 worker 启动 uvicorn（token 缓存与任务状态不共享）。
7. **Token 缓存仅限当前进程**：不落盘（避免把 token 写入磁盘/泄漏），服务重启后首次云调用重新获取；多实例部署会各自获取 token。遇到 `TK1002` 自动刷新一次，不处理持续失效或账号风控。
8. **时间与时区**：云录像查询/回放使用设备/账号本地时间（naive，`YYYY-MM-DD HH:MM:SS`，不接受带时区偏移）；帧时间戳是相对视频起点的秒数，不映射到绝对摄像头时间。服务端事件时间使用 UTC。
9. **长视频截断**：默认 1 fps 且 `MAX_FRAMES=1800`，超过 30 分钟的视频默认只分析前 1800 帧；更长的视频请降低 `frame_fps` 或调大 `max_frames`（上限 10000）。
10. **解码格式依赖 ffmpeg 构建**：`imageio-ffmpeg` 自带 essentials 构建支持常见 H.264/HEVC/AAC 等；极少数 10-bit、私有编码或损坏文件可能解码失败并返回可读错误。浏览器原文件链接仅适合浏览器支持的容器/编码（MP4 等）；MKV/HEVC 请以结果页 JPEG 帧为准。
11. **无删除/清理功能**：视频、帧、标注图、录像查询缓存（云/本地录像片段）、任务记录会持续占用磁盘；当前版本无删除接口/自动清理策略，需要手动清理 `data/`。
12. **本地单用户、无鉴权**：默认绑定 `127.0.0.1`；如暴露到局域网/公网，请自行加反向代理与鉴权。路径导入有允许根目录白名单与路径穿越防护，但不要将敏感目录加入 `IMPORT_ALLOWED_ROOTS`。
13. **模型精度限制**：YOLO11n 是轻量模型，对遮挡、小目标、极暗/逆光、特殊视角可能漏检或误检；阈值可调，但误检/漏检无法消除。模型权重不随仓库提交，离线下需预先下载。
14. **Python 版本**：仅验证 Python 3.11；Python 3.15 可能缺少 onnxruntime 等预编译 wheel。
15. **NVR 直连限制（v1.2）**：仅支持指定时间段的大华 RTSP 回放拉取（`/cam/playback?channel=<ch>&subtype=0&starttime=...&endtime=...`），未实现 CGI `mediaFileFind` 片段查询；单次一个通道一个连续片段，跨度受 `NVR_MAX_CLIP_MINUTES` 限制；不做实时直播；`-c copy` 封装 MKV，个别编码异常时会返回 ffmpeg 脱敏错误；时间按 NVR 本地 naive 时间解释；需要现场 VPN/局域网可达且 NVR 账号具备回放权限；真实 NVR 拉取/分析尚未实机联调（待 WireGuard 打通后按 6.5 验证）。

---

## 8. 故障排查

| 现象 | 处理 |
| --- | --- |
| `未找到 ffmpeg` / `ffmpeg 不可用` | 确认已安装 `imageio-ffmpeg`：`.\.venv\Scripts\python.exe -m pip install -r requirements.txt`；或安装系统 ffmpeg 后在 `.env` 设置 `FFMPEG_BINARY=完整路径`；查看 `/api/health` 的 `ffmpeg.error` |
| 首次分析卡在“加载本地人形检测模型…”或模型下载失败 | 检查网络/代理后运行 `.\.venv\Scripts\python.exe scripts\download_model.py --force`；或从官方 URL 手动下载 `yolo11n.onnx` 放到 `.cache/models/yolo11n.onnx`（SHA-256 必须匹配） |
| 模型 SHA-256 校验失败 | 删除 `.cache/models/yolo11n.onnx` 后重新运行下载脚本；如使用自定义模型，更新 `MODEL_SHA256` 或留空跳过校验 |
| 上传/导入返回 400 “不支持的视频格式” / “无法解析视频” | 确认扩展名在允许列表（mp4/mov/avi/mkv/webm/flv/ts/m4v/wmv/mpeg/mpg）且文件未损坏、包含视频流；可先用 `ffmpeg -i 文件` 自检 |
| 本地路径导入返回“找不到本地视频文件” | 把文件放入 `data/imports/` 后使用相对文件名；或把信任目录加入 `IMPORT_ALLOWED_ROOTS` 并重启；路径不能是目录，也不能用 `..` 越界 |
| 分析任务失败/视频状态“失败” | 查看结果面板或 `GET /api/tasks/{id}` 的 `error`；常见原因：模型未下载/校验失败、视频文件被手动移动、ffmpeg 超时、磁盘权限问题 |
| 视频解码失败或抽帧超时 | 检查 `/api/health` 中 ffmpeg 版本；特别大/长视频可降低 `frame_fps`、`MAX_FRAMES` 或增大 `FFMPEG_EXTRACT_TIMEOUT_SEC`（环境变量）后重启 |
| 没有检测到人形 | 检查画面是否有可辨识的人形、光照是否足够；降低 `confidence_threshold`（如 0.2–0.3）、提高抽帧率/输入尺寸 640；注意默认最大 1800 帧限制 |
| 页面显示“乐橙凭据未配置” | 在 `.env` 设置 `IMOU_APP_ID` 与 `IMOU_APP_SECRET`，重启服务；确认 `.env` 位于项目根目录且未被其他环境变量覆盖；`GET /api/cloud/status` 可确认 |
| 乐橙接口 `SN1001` | 签名失败：检查系统时间是否准确（时差需在数分钟内）、`IMOU_APP_SECRET` 是否复制完整（注意首尾空格）；确认没有手工修改签名逻辑 |
| 乐橙接口 `TK1002` / 频繁获取 token | 检查 `IMOU_APP_ID` 与 `IMOU_APP_SECRET` 是否对应、系统时间是否准确；程序会自动刷新并重试一次；不要在多个进程/实例间反复启动导致频繁取 token |
| 乐橙接口 `OP1002` / `OP1003` | 参数缺失/非法：核对 `deviceId`、`channelId`、时间格式与查询方法；`queryCloudRecords`/`queryLocalRecords` 使用 `queryRange`，`getCloudRecords` 使用 `count`；本地录像的 `type` 默认 `All` |
| 乐橙接口 `OP1009` / `DV1012` / `SUB1001`–`SUB1008` | 应用/子账号权限不足或设备未授权；确认应用已绑定/分享设备并具备 `RecordReplay` 等权限，使用管理员 accessToken |
| 乐橙接口 `OP1019` / 无录像 | 该时间段没有录像；**云录像**需确认设备已开通云存储，**设备本地录像**需确认 NVR/SD 卡有录像、设备在线且所选时间段已写入（设备本地时间）；查询接口会把 `OP1019` 当作空结果 |
| 乐橙接口 `DV1007` / `DV1020` / `DV1030` | 设备或通道离线/休眠；确认设备在线后重试 |
| 乐橙接口 `DV1019` / `DV1026` / `DV1028` / `DV2003` / `DV2011` | 设备能力集不支持本地录像/通道不存在/无能力权限；确认录像机型号与固件支持本地录像回放，核对 `deviceId`/`channelId`，应用需有对应权限 |
| 播放地址生成失败 | FLV 失败时同一天会回退 HLS；跨自然日无法回退 HLS；检查设备套餐/云解码授权（`OP1022`）；返回的是临时 URL，过期需重试 |
| 播放地址返回 `FL1003` / `FL1005` / `FL1006` | 应用带宽/流量套餐不足或回放并发路数超过套餐上限（个人版实测 3 路）；在乐橙开放平台确认带宽/流量套餐、等待已有回放结束/额度恢复后重试，避免高频请求 |
| 乐橙接口 `OP1013` / `OP1014` / `OP1039` / `OP1040` | 触发接口次数/日限额/分钟级限流；降低调用频率、等待 1 分钟后重试 |
| 查询页面显示“未查询到云录像片段”但 NVR 有本地录像 | 未开通云存储的 NVR 必须在“录像类型”选择**设备本地录像**（`record_type=local`）；云录像查询在未开通云存储的设备上会返回 0 条 |
| 本地录像拉取只下载了所选时间段的几十秒 | 设计如此：本地录像通常为整小时片段，拉取时会裁剪到所选 `[begin_time, end_time]`；需要更多内容请扩大时间范围并注意 `MAX_FRAMES`/`frame_fps` |
| 页面显示“NVR 直连未配置” / `/api/nvr/status` 的 `configured=false` | 在本机 `.env` 设置 `NVR_HOST`、`NVR_USERNAME`、`NVR_PASSWORD`（只放本机 `.env`，不要提交/发聊天），重启服务；状态接口的 `missing` 会列出缺少的变量 |
| NVR 直连失败“无法访问 NVR（网络不可达…）” | 检查本机 WireGuard 是否已连接、现场常驻电脑 `10.10.0.20` 是否在线、`NVR_HOST` 填法（`10.10.0.20` 走端口转发，`192.168.16.1` 需子网路由 `192.168.16.0/24` 且现场电脑开启转发/NAT）、防火墙是否放行 |
| NVR 直连失败“无法连接 NVR（连接被拒绝）” | 目标端口未监听：检查现场电脑端口转发（`10.10.0.20:554/80 -> 192.168.16.1:554/80`）、NVR RTSP 服务是否开启、`NVR_RTSP_PORT` 是否与转发端口一致；先 `Test-NetConnection <NVR_HOST> -Port 554` |
| NVR 直连失败“认证失败” | 核对 `.env` 的 `NVR_USERNAME` / `NVR_PASSWORD`（注意特殊字符会被正确 URL 编码）与账号回放权限；错误信息与日志不会显示密码 |
| NVR 直连失败“所选时间段无录像或通道不存在” / “未返回有效录像” | 核对通道号从 1 开始、时间使用 NVR 本地时间、所选时段已写入 NVR 本地硬盘；先用 20–30 秒已结束时段验证；确认 NVR 固件支持 `/cam/playback` RTSP 回放 |
| NVR 拉取超时 | 默认连接/读写超时 `NVR_TIMEOUT_SEC=30`；确认 VPN 带宽稳定、缩短时间段、检查通道码流；超时会自动杀掉 ffmpeg 子进程并清理不完整文件 |
| NVR 拉取成功但人形分析失败 | 看任务 `error` 中“已登记为视频 #N”的提示；视频仍在列表（状态 failed），可点击“分析”重新提交；常见原因是模型缺失/未下载或抽帧超时 |
| 拉取任务超时或下载失败 | 单段下载默认 600 秒，可调大 `CLOUD_DOWNLOAD_TIMEOUT_SEC` 或缩小时间范围/`max_records`；部分片段失败详见任务 `result.errors`；检查服务端网络能否访问乐橙回放域名 |
| 端口 8000 被占用 | `.env` 设置 `APP_PORT=8010` 后重启，或 `.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8010` |
| 页面样式/脚本不显示 | 确认 `app/static/` 下存在 `index.html`、`app.css`、`app.js`，访问 `/static/app.css` 应为 200；浏览器强刷缓存 |
| 服务重启后任务显示“服务重启，任务中断” | 这是设计行为（内存队列不跨进程恢复）；重新提交分析/拉取任务即可 |
| 测试出现 2 个 skipped | Windows 非管理员权限无法创建符号链接，属于环境限制；其余 59 项通过 |

---

更多架构、数据库表与乐橙 API 细节见 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)。
