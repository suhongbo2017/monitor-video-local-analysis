# 监控视频分析（本地视频 + 大华 NetSDK 局域网直连）v2.1

本地化的视频人形检测应用：支持**本地视频上传/导入**与**大华 NetSDK 局域网直连快速读取回放/下载**（`dhnetsdk.dll`，绕过 VPS/SSH 与 GB28181 实时回放）；使用 `ffmpeg + 本地 YOLO11n ONNX 模型（CPU）` 做通用人形（COCO `person`）检测，结果写入 SQLite，并在轻量中文 Web 页面中查看、导出。

- **一键安装**：双击 `install.cmd` 自动创建虚拟环境、安装依赖、初始化 `.env`、下载模型、可选安装大华 SDK、配置访问方式、启动 8000 服务并打开浏览器；完成后在「配置」页填写大华 NVR 即可使用。
- **局域网共享（服务端 + 浏览器客户端）**：默认监听 `0.0.0.0`，内网其它电脑/手机无需安装 Python/模型/SDK，浏览器访问 `http://<主机IP>:8000/` 即可；NVR 直连、ffmpeg、YOLO 推理、数据库与文件全部由服务端完成。首次在本机设置管理员密码后，所有 `/api`、`/media` 与文档接口均需登录（HttpOnly 会话 Cookie、PBKDF2 哈希、失败限速、Origin/CSRF 校验）；未设置密码前局域网客户端保持锁定。
- 页面为方案 B「现代视频运营中台」单页（原生 HTML/CSS/JS，无构建链、无 CDN/外链）：默认顶部 8 模块（概览 / 导入检测 / 视频库 / 检测结果 / 大华直连 / 预览 / 配置 / 任务）+ 全局状态条（健康/存储/流量提示），支持桌面、平板与移动端；所有动态文本经 `esc()` 转义；「配置」页管理访问方式、管理员密码与大华 NVR 并自动写入 `.env`；「预览」页刷新时对所选录像机全部通道各截取一帧画面（非实时视频）。
- **默认收敛**：国标录制、NVR 录像、活动回放默认隐藏（`UI_HIDDEN_VIEWS=gb,nvr,activity`），启动不依赖 VPS/SSH；后端接口与数据保留，清空该配置即可恢复全部 11 个模块（详见第 3 节）。
- **大华 NetSDK 局域网直连**：录像机在局域网且提供大华 NetSDK（默认 37777）时，配置大华 NVR（页面「配置」或 `.env` 的 `DAHUA_NVR_*`）并安装官方 `dhnetsdk.dll` 后，经 **`CLIENT_QueryRecordFile`** 查询录像文件、**`CLIENT_DownloadByTimeEx`** 按时间直连下载 `.dav`（不经过 VPS/SSH、不触发设备实时 GB28181 回放），再由 ffmpeg `dhav` 解复用器**无损转封装 MP4**（`-c:v copy`，不转码）进入既有 YOLO 人形检测流水线；支持多台 NVR 独立通道映射。**通道映射**：页面「配置 → 大华 NVR 通道映射」或 `GET /api/dahua/mappings` 查看、`POST /api/dahua/mappings/auto` 按 NVR 通道名批量补齐（重名按通道顺序对齐并报告）、`PUT /api/dahua/mappings` 手动编辑保存并热加载；默认 NVR 已全量映射 42/43 个 GB28181 通道（剩余 `GB_Chn_065` 无同名 NVR 通道）。官方示例见安装包 `Demos/PlayBackAndDownloadDemo`，安装脚本 `scripts/install_dahua_sdk.py`。
- **视频重命名 / 删除**（item 59）：`PATCH /api/videos/{id}` 仅修改展示名称 `original_name`；`DELETE /api/videos/{id}` 删除视频归属源文件（若仍在）、缩略图、抽帧/标注图、检测结果与任务记录并同步存储统计；分析中/进行中任务或 Windows 文件被占用返回 409（占用时整体回滚、不产生半删除状态；短暂占用自动退避重试）；前端对 200/204/400/404/409/500 与网络不可达均给出中文可读提示，并在删除/重命名后刷新列表与 `/api/storage` 统计。
- GB28181 默认**只单路 INVITE**，录完立即 **BYE**，不自动 INVITE、不自动拉流；录制开关只在本次录制期间临时开启，结束后（含异常路径）恢复原值并校验。
- **VPS 不保存录像**：每次从 MiBeeNvr 下载并登记录像到本地后，立即调用 MiBeeNvr 删除录像 API（`DELETE /api/recordings/{id}`）并复核录像记录 404；再通过 SSH 复核 VPS 上录像文件确实不存在（必要/API 不可用时用 SSH `rm -f` 兜底删除并再次复核）。删除失败明确写入任务 `errors` 与日志，不静默成功。
- **本地存储策略**：`data/videos/` 源视频总量硬上限 1GB（`VIDEO_STORAGE_MAX_MB=1024`）；超限时从最旧的「已完成分析」视频开始删除源视频并重新核算直到不超限（正在分析/录制/下载、未分析视频不删；空间不足时拒绝新导入）。**分析成功后立即删除对应源视频文件**，保留 DB 记录、缩略图、抽帧原图与标注图；页面提供当前存储占用小字展示（`GET /api/storage`）。
- NVR 已保存录像：按通道 + 起止时间调用设备侧 `RecordInfo` 查询历史录像，再通过单路回放/下载拉取导入并自动做人形检测（单次拉取时长有上限，超时自动停止；设备无媒体/0 帧/BYE 时返回明确错误并给出手动兜底）。
- **人形活动索引**（item 61）：按通道 + 起止时间按需扫描 NVR 已保存录像（固定 1 fps 采样，相邻检出间隔 ≤30 秒合并为活动时间段；结果写入 SQLite 并记录分块覆盖/进度/错误，已完成分块复用缓存、支持增量扫描与断点续扫/取消；单次扫描范围最长 24 小时，单通道串行）。扫描数据源 `source` 支持 `auto`（默认：大华直连已就绪且通道已映射时优先，多台 NVR 按映射自动定位，否则回退 MiBeeNvr 国标）/ `mibeenvr` / `dahua`；直连模式下每块 `query → download → remux → 1 fps 抽帧/检测/合并`，不占用 VPS 单路端口。页面可显式选「大华录像机」+「大华通道号（0 起始）」；**真实 1 小时直连扫描实测**：12 块 × 300s，415.26s（约 6 分 55 秒），覆盖 100%、3600 帧、下载 471.9MB（107–120× 实时），再次提交 12/12 复用缓存 0 拉流，无需 VPS 回放/SSH 下载，详见 [docs/VERIFICATION.md](docs/VERIFICATION.md) 6.13。
- **活动片段播放**：点击活动段经 MiBeeNvr 单路回放原样拉取原始 MP4（H.265 不转码）供浏览器播放；浏览器无法解码 H.265 时页面给出中文提示并提供“下载该文件（原始 MP4，不转码）”；临时播放文件播完/关闭或 TTL 过期自动删除。
- **任意时间段下载**：选择通道 + 任意起止时间（单次最长 10 分钟、默认大小上限 200 MB）原样拉取原始 MP4 下载到用户电脑；下载完成后自动清理本地临时文件，失败/取消/闲置由 TTL 清理；VPS 本次拉取产生的录像下载后立即删除并复核。
- **流量边界**：局域网 NVR 优先走大华 NetSDK 直连；其余 GB28181 取流/录制/回放仍只走自建 VPS `47.116.199.150` 的 MiBeeNvr 国标平台（SSH 隧道 `127.0.0.1:19090`）；**不调用乐橙云**，源码无任何乐橙云接口/入口。
- 凭证只从本机 `.env` 读取，不出现在日志、异常信息、前端响应、README、测试或 Git 提交中。
- 运行方式：Python 3.11 + FastAPI + SQLite + `imageio-ffmpeg`（自带 ffmpeg）+ `onnxruntime` CPU 推理；页面无外部 CDN。
- **文档**：详细使用/验证/排障/架构/API/变更记录已拆分到 [docs/](docs/)，从本 README 与各文档顶部互链：[使用方式](docs/USAGE.md) · [真实验证记录](docs/VERIFICATION.md) · [已知限制与故障排查](docs/TROUBLESHOOTING.md) · [架构说明](docs/ARCHITECTURE.md) · [API 文档](docs/API_NVR_ACTIVITY_PLAYBACK.md) · [变更记录](docs/CHANGELOG.md)。

---

## 1. 运行环境

| 项目 | 要求 |
| --- | --- |
| 操作系统 | Windows 10/11 x64（开发与验证环境：Windows 11，Intel i5-9400，32 GB 内存） |
| Python | **3.11 x64**（推荐；3.15 可能缺少 onnxruntime 等二进制 wheel） |
| GPU | 不需要，按 CPU 推理设计 |
| 磁盘 | 约 1 GB 用于虚拟环境、依赖与模型；视频/帧文件另计 |
| 网络 | 首次安装依赖、下载模型与（可选）官方大华 SDK 需要网络；局域网直连需本机能访问 NVR 的 SDK 端口（默认 37777）；访问 MiBeeNvr API 需要本机到 VPS 的 SSH 隧道（见第 2 节） |
| 系统 ffmpeg | 非必需，默认使用 `imageio-ffmpeg` 自带的 ffmpeg；也可用 `FFMPEG_BINARY` 指定 |

---

## 2. 安装与启动（Windows）

### 一键安装（推荐）

双击项目根目录的 **`install.cmd`**（或在终端执行 `.\install.cmd`）。它会自动完成：

1. 创建/复用 `.venv`（优先 `py -3.11`，支持 Python 3.10–3.12 x64）
2. 安装 `requirements.txt` 依赖（`-Dev` 安装测试依赖，`-PipIndex` 可指定镜像）
3. `.env` 不存在时从 `.env.example` 创建（不覆盖已有配置、不写入凭据）
4. 配置访问方式（默认局域网 `APP_HOST=0.0.0.0`；`-LocalOnly` 仅本机）并尝试添加 Windows 防火墙专用网络规则（`-NoFirewall` 跳过；非管理员会给出具体命令）
5. 检查并下载 YOLO11n 模型
6. 自动发现 `Downloads` 中的官方大华 SDK 包（或 `-SdkZip` 指定）并安装到 `.cache/dahua_sdk/sdk`；未找到时给提示并继续
7. 启动 8000 常驻服务并自动打开 <http://127.0.0.1:8000/>

首次打开后先点击「设置访问密码」设置管理员密码（至少 8 位）；之后在「**配置**」页新增/编辑大华 NVR 并保存（自动写入 `.env` 并热加载），在「**大华直连**」查询/下载录像。其它电脑用浏览器访问 `http://<主机IP>:8000/` 并登录即可。

常用参数：

```powershell
.\install.cmd -Check                 # 只做环境诊断（Python/依赖/ffmpeg/模型/SDK/访问方式/配置）
.\install.cmd -SdkZip D:\downloads\General_NetSDK_*_Win64_*.zip
.\install.cmd -PipIndex https://pypi.tuna.tsinghua.edu.cn/simple
.\install.cmd -LocalOnly             # 只监听 127.0.0.1，不开放局域网
.\install.cmd -NoFirewall            # 不改 Windows 防火墙
.\install.cmd -Dev -Autostart        # 测试依赖 + 开机自启动（管理员为 SYSTEM 计划任务，否则当前用户登录自启动）
.\install.cmd -SkipModel -SkipSdk -NoBrowser   # 跳过模型/SDK/浏览器
```

之后单独启动/停止服务仍可用 `.\start.cmd`、`.\start.cmd -Status`、`.\start.cmd -Stop`。

### 局域网共享与管理员登录

- **服务端/客户端分工**：服务端（一台与 NVR 同网段的 Windows x64 主机）负责大华 NetSDK、ffmpeg、YOLO11n 推理、SQLite 与文件存储；客户端只运行浏览器，负责显示页面、上传/下载文件与触发操作，不需要 Python、模型或 SDK。所有登录用户共享同一套视频库、任务与大华 NVR 配置。
- **首次初始化**：在服务器本机打开 <http://127.0.0.1:8000/>，点击顶部「设置访问密码」或提示条中的「设置访问密码」，设置至少 8 个字符的管理员密码。密码只保存 PBKDF2-HMAC-SHA256 加盐哈希到 `data/auth.json`，不写入 `.env`、日志或接口响应。未设置密码前，局域网监听模式仅允许服务器本机访问，远程客户端返回明确“请在服务器本机完成初始化”的锁定提示。
- **登录保护**：设置密码后所有 `/api`、`/media`、`/docs` 与 `/openapi.json` 均需登录；会话 Cookie 为 `HttpOnly`、`SameSite=Lax`（HTTPS 时加 `Secure`），默认有效期 `AUTH_SESSION_TTL_HOURS=168`。修改/重置密码或重启服务会使旧会话失效；登录失败 5 次/5 分钟按客户端 IP 限速（429）；非 GET 请求校验 `Origin/Referer` 与 `Host` 一致（跨站 403）。
- **访问地址**：`.\start.cmd -Status` 与安装结束会列出 `http://127.0.0.1:8000/` 及本机局域网地址（如 `http://192.168.100.17:8000/`）。网络有多块网卡时会列出多个，请选择其它电脑可达的网段；建议在路由器为服务器保留固定 IP/DHCP 绑定。
- **Windows 防火墙**：`install.cmd` 默认尝试添加规则 `Imou Video Monitor TCP 8000`（入站、TCP 8000、仅「专用网络」+ 本地子网）。该操作通常需要管理员权限；若当前不是管理员，脚本会打印需要执行的命令，请以管理员身份重新运行 `install.cmd`（或执行打印的 `New-NetFirewallRule ... -Profile Private -RemoteAddress LocalSubnet` 命令）。
- **配置页**：「配置」→「访问与登录」可在局域网/仅本机之间切换、查看当前访问地址与管理员密码状态；保存会更新 `.env` 的 `APP_HOST`，**需重启服务生效**（`.\start.cmd -Stop` 后重新 `.\start.cmd`）。顶部「访问密码/管理员」按钮可设置/修改密码与退出登录。
- **忘记密码**：在服务器本机执行以下命令重置（交互输入新密码，不输出/不记录密码；旧的登录会话立即失效）：

  ```powershell
  .\.venv\Scripts\python.exe scripts\reset_admin_password.py
  # 自动化/脚本场景（两行：新密码 + 确认密码）：
  # Get-Content .\new-password.txt | .\.venv\Scripts\python.exe scripts\reset_admin_password.py --password-stdin
  ```

- **安全边界**：默认使用内网 HTTP + 管理员登录，仅适合受信任局域网；HTTP 下密码与会话传输未加密，**不要直接映射到公网**。需要跨网段/不完全可信网络时，请在本项目前加反向代理启用 HTTPS（并限制来源网段/VPN）。当前只有一个管理员密码，所有登录用户权限相同，没有按用户隔离的视频库或审计日志。
- **主机常驻**：服务器需长期开机并关闭休眠；`install.cmd -Autostart` 在管理员权限下注册 SYSTEM 开机计划任务 `ImouVideoServer`（无需登录桌面），非管理员则回退为当前用户 `HKCU Run` 登录自启动；卸载用 `.\start.cmd -UninstallAutostart`。`start.ps1` 启动服务时会忽略继承的 `APP_HOST` 环境变量，确保以 `.env` 中的监听配置为准。

### 恢复隐藏的旧模块（可选）

默认隐藏「国标录制 / NVR 录像 / 活动回放」，因此默认安装与启动**不需要 VPS、SSH 或 MiBeeNvr 凭据**。如以后需要恢复：

1. 在 `.env` 中设置 `UI_HIDDEN_VIEWS=`（留空，表示全部显示）。
2. 如需要国标功能，再配置 `MIBEENVR_*` 凭据；`MIBEENVR_TUNNEL_ENABLED=auto` 会在旧模块可见时自动启动 SSH 隧道。
3. 执行 `.\start.cmd -Stop` 后重新 `.\start.cmd`（或 `.\install.cmd`），页面恢复全部 11 个模块。

后端接口与历史数据始终保留，清空 `UI_HIDDEN_VIEWS` 只是恢复前端入口。

### 手动安装（高级/排错）

在项目根目录执行：

```powershell
# 1) 创建 Python 3.11 独立虚拟环境
py -3.11 -m venv .venv

# 2) 安装依赖（开发/测试；仅运行可改用 requirements.txt）
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
# 仅运行：.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 3) 准备环境变量（不要提交 .env）
Copy-Item .env.example .env
# 用编辑器打开 .env：
#   - 填写 MIBEENVR_USERNAME / MIBEENVR_PASSWORD（MiBeeNvr 管理员凭据，只放本机 .env）
#   - 其余按需修改；不配置凭据时国标功能显示未配置提示，本地视频分析不受影响

# 4) 预先下载并校验人形检测模型（可选：首次分析时也会自动下载）
.\.venv\Scripts\python.exe scripts\download_model.py

# 4.1) 可选：安装官方大华 NetSDK（录像机在局域网时使用；二进制不提交 Git）
#      官方获取入口（需大华账号登录/扫码）：https://support.dahuatech.com/sdkindex/sdkExploit
#      设备网络SDK -> 设备网络SDK_C_Win64_* / CSharp_Win64_* -> 下载 zip/7z
#      拿到官方 zip 后执行（也可设置 DAHUA_SDK_ZIP/DAHUA_SDK_URL 后不带 --zip）：
.\.venv\Scripts\python.exe scripts\install_dahua_sdk.py --zip D:\downloads\General_NetSDK_*_Win64_*.zip
#      在 .env 设置 DAHUA_NVR_HOST / DAHUA_NVR_PORT=37777 / DAHUA_NVR_USERNAME / DAHUA_NVR_PASSWORD
#      以及可选 DAHUA_NVR_CHANNEL_MAP（GB28181 通道ID=NVR 0起始通道号，逗号分隔）
#      未配置时“大华直连”标签会显示未配置提示，不影响本地视频与 VPS 国标功能。

# 5) SSH 隧道：应用启动时会自动建立/复用 127.0.0.1:19090 隧道（端口已监听则直接复用）
#    如需手工兜底，可另开 PowerShell 窗口执行：
ssh -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -o BatchMode=yes -L 127.0.0.1:19090:127.0.0.1:19090 root@47.116.199.150

# 6) 启动应用（默认 http://127.0.0.1:8000）
.\.venv\Scripts\python.exe -m app
```

也可以使用 uvicorn 启动：

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

- Web 页面：<http://127.0.0.1:8000/>
- Swagger 接口文档：<http://127.0.0.1:8000/docs>
- 健康检查：<http://127.0.0.1:8000/api/health>

### 常驻运行（避免服务随终端/Orca 会话退出）

直接在前台运行 `python -m app` 会在终端/终端所属会话结束时被一起回收，导致浏览器出现 `Failed to fetch`（8000 无监听）。推荐使用仓库根目录的 `start.cmd`（调用 `scripts/start.ps1` + `scripts/server_daemon.py`）：

```powershell
# 启动/复用 8000 常驻服务：已有健康实例时直接复用，不启动第二实例
.\start.cmd
# 查看端口/健康/PID/日志路径
.\start.cmd -Status
# 停止受管服务（只停止本项目的守护/`python -m app` 监听进程）
.\start.cmd -Stop
# 安装/移除开机/登录自启动（管理员 → SYSTEM 开机计划任务；否则当前用户 HKCU Run）
.\start.cmd -InstallAutostart
.\start.cmd -UninstallAutostart
```

工作方式与文件（运行文件全部被 `.gitignore` 忽略，不提交）：

- `scripts/start.ps1` 先检查 `http://127.0.0.1:8000/api/health` 与端口监听；已有健康实例直接退出；端口被占但健康检查失败时拒绝再起第二个实例。
- 未运行时通过 WMI `Win32_Process.Create` 启动 `scripts/server_daemon.py`：父进程是系统 `WmiPrvSE.exe`，不隶属于当前 PowerShell/Orca 会话，关闭终端后继续常驻。
- 守护进程用文件锁保证单实例，启动 `.venv\Scripts\python.exe -m app`，子进程异常退出后 3 秒自动重启；收到 `-Stop` 标记后停止子进程并退出。
- 日志：`logs/server.out.log`、`logs/server.err.log`、`logs/daemon.log`（超 5 MB 启动时轮转为 `.prev`）；PID：`logs/daemon.pid`、`logs/server.pid`；单实例锁/停止标记：`logs/daemon.lock`、`logs/daemon.stop`。
- 自启动：以管理员身份执行 `-InstallAutostart` 时注册 Windows 计划任务 `ImouVideoServer`（触发器 AtStartup、账户 SYSTEM、最高权限），开机即启动、无需登录桌面；非管理员或创建失败时回退写入当前用户 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\ImouVideoServer`（登录后隐藏运行 `scripts/start.ps1`）。卸载用 `-UninstallAutostart`（同时移除计划任务与 HKCU 值）。
- 服务进程由守护启动时会移除继承的 `APP_HOST` 环境变量并把 `APP_PORT` 设为 `-Port`，确保监听配置以 `.env` 为准，避免终端环境变量覆盖配置页修改。
- 手动排查仍可用前台命令 `.\.venv\Scripts\python.exe -m app`（请确认先 `.\start.cmd -Stop`，否则端口冲突；前台启动时当前进程的 `APP_HOST/APP_PORT` 环境变量会覆盖 `.env`）。

说明：

- 当前 VPS 约定：MiBeeNvr 监听 `127.0.0.1:19090`、SIP 单路、媒体端口仅开放 TCP 30000、auto-INVITE 关闭。**不要修改 VPS 上的 MiBeeNvr 配置、端口、安全组或 auto-INVITE 设置**；本机只用 SSH 隧道访问 API。
- 如果后续 API 通过其他可达地址/端口暴露，可把 `.env` 的 `MIBEENVR_BASE_URL` 改为对应地址；该地址不能内嵌用户名/密码。
- 应用启动时会自动确保 SSH 隧道：探测 `127.0.0.1:19090`，已监听则复用（不启动第二个 ssh、不终止已有进程）；未监听则后台启动 ssh 转发，断线/ssh 退出后自动重连；应用退出只清理自己启动的 ssh。详见第 8.1 节。
- 隧道不可用时，页面国标区块会显示上游连接失败错误，本地视频功能仍可用；此时按第 5.5 节手动兜底。
- 首次 `pip install` 需要下载 `imageio-ffmpeg` 与 `onnxruntime` 等 wheel，网络较慢时请耐心等待或配置 pip 镜像。
- 如果 PowerShell 执行策略阻止激活脚本，不必激活，直接使用 `.\.venv\Scripts\python.exe` 即可。

### 依赖说明

`requirements.txt`：

| 包 | 用途 |
| --- | --- |
| `fastapi`、`uvicorn` | HTTP API 与 Web 服务 |
| `python-multipart` | 上传表单 |
| `httpx` | MiBeeNvr HTTP 客户端与测试 |
| `python-dotenv` | 读取 `.env` |
| `imageio-ffmpeg` | 自带 ffmpeg 可执行文件（本机验证版本 ffmpeg 9.0.2） |
| `onnxruntime` | 本地 CPU 推理（本机验证版本 1.32.0） |
| `numpy`、`Pillow` | 预处理 / 后处理、标注图与缩略图 |
| `pytest`（requirements-dev.txt） | 单元测试与接口测试 |

### 目录结构

```text
project-root/
├── app/
│   ├── main.py          # FastAPI 应用与全部 API
│   ├── config.py        # 环境变量 / .env 配置
│   ├── mibeenvr.py      # MiBeeNvr HTTP 客户端（设备/通道、INVITE/BYE、录制列表/下载/删除校验、NVR 历史录像 records/回放/下载）
│   ├── dahua_netsdk.py  # 大华 NetSDK ctypes 封装（dhnetsdk.dll：登录、CLIENT_QueryRecordFile、CLIENT_DownloadByTimeEx）
│   ├── remote_files.py  # 通过 SSH 复核/兜底删除 VPS 上的录像文件（仅允许录像存储目录内视频文件）
│   ├── storage.py       # 本地 data/videos 总量上限、超限淘汰与源视频删除（保留检测结果）
│   ├── db.py            # SQLite 数据层
│   ├── security.py      # 导入路径与媒体路径安全
│   ├── media.py         # ffmpeg 探测、缩略图、抽帧
│   ├── detector.py      # YOLO11n ONNX 预处理/推理/NMS/标注/模型下载
│   ├── videos.py        # 视频导入与元数据登记
│   ├── pipeline.py      # 分析流水线与 GB28181 单路录制/下载导入/NVR 历史录像拉取流水线；全局串行锁与 NVR 窗口拉取助手
│   ├── activity.py      # 人形活动索引扫描（1fps/30s 合并/分块复用续扫）、活动片段播放、任意时间段下载与临时文件清理
│   ├── tasks.py         # 线程池任务执行器
│   ├── timeutil.py      # UTC 时间工具
│   ├── auth.py          # 管理员密码哈希、内存会话、登录限速与访问策略
│   ├── network.py       # 监听模式/局域网地址、APP_HOST 写入 .env
│   ├── redact.py        # URL / Bearer / Authorization / 密钥脱敏
│   ├── schemas.py       # 请求体模型
│   └── static/          # index.html / app.css / app.js（无 CDN）
├── install.cmd          # 一键安装入口：venv/依赖/.env/模型/SDK/启动/打开浏览器（调用 scripts/install.ps1）
├── start.cmd            # 常驻启动/查看/停止/登录自启动入口（调用 scripts/start.ps1）
├── scripts/install.ps1  # 一键安装脚本（幂等；支持 -Check/-Dev/-Force/-SdkZip/-PipIndex/-Autostart/-LocalOnly/-NoFirewall/-NoStart/-NoBrowser）
├── scripts/check_env.py # 安装环境诊断（Python/依赖/ffmpeg/模型/SDK/访问方式/配置）
├── scripts/start.ps1    # 端口/健康检查 + WMI 脱离会话启动守护 + 状态/停止/自启动
├── scripts/configure_lan.py # 查看/切换仅本机或局域网监听模式（写 .env 的 APP_HOST）
├── scripts/reset_admin_password.py # 本机重置管理员访问密码（仅保存新哈希，不输出密码）
├── scripts/server_daemon.py # 常驻守护进程（单实例、日志、异常重启、停止标记）
├── scripts/download_model.py
├── scripts/install_dahua_sdk.py
├── tests/               # pytest 测试（含真实 headless Chrome 前端 smoke）
├── docs/ARCHITECTURE.md # 架构、数据表、接口与 GB28181 流程
├── docs/API_NVR_ACTIVITY_PLAYBACK.md # 人形活动索引/播放/下载接口契约（定稿，供 UI 接入）
├── .env.example         # 配置模板（不含真实凭据）
├── requirements.txt / requirements-dev.txt
└── README.md
```

运行期生成（均被 `.gitignore` 忽略）：

- `data/app.db`：SQLite 数据库
- `data/videos/`：托管源视频（上传/本地导入副本、GB28181 下载的 `.mp4`）；分析成功后自动删除源文件，超限时自动淘汰最旧的已完成分析视频源文件
- `data/imports/`：默认本地导入目录
- `data/frames/<video_id>/analysis_<id>/`：抽帧 JPEG
- `data/annotated/<video_id>/analysis_<id>/`：带检测框的标注图
- `data/thumbnails/`：视频缩略图
- `data/tmp/`：上传临时文件
- `.cache/models/yolo11n.onnx`：模型权重（不提交 Git）

---

## 3. 配置（`.env` / 环境变量）

完整模板见 [`.env.example`](.env.example)。关键项：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `APP_HOST` / `APP_PORT` | `0.0.0.0` / `8000`（`.env.example`；未配置时默认 `127.0.0.1`） | 服务监听地址与端口：`0.0.0.0` 局域网共享，`127.0.0.1` 仅本机；修改后重启服务生效 |
| `AUTH_SESSION_TTL_HOURS` | `168` | 管理员登录会话有效期（1–720 小时）；会话仅存内存，重启服务、修改或重置密码后失效 |
| `UI_HIDDEN_VIEWS` | `gb,nvr,activity` | 隐藏的前端模块（逗号分隔）；默认隐藏国标录制、NVR 录像、活动回放，新增的「预览」默认可见。留空 `UI_HIDDEN_VIEWS=` 恢复全部 11 个模块，修改后重启服务 |
| `DATA_DIR` | `data` | 数据根目录（相对项目根或绝对路径） |
| `IMPORT_ALLOWED_ROOTS` | `data/imports` | 允许本地路径导入的根目录，多个用系统路径分隔符（Windows `;`）。**不要把整个磁盘配进来** |
| `FRAME_FPS` | `1.0` | 默认抽帧帧率（0.05–10 fps） |
| `FRAME_MAX_WIDTH` | `1280` | 抽帧最大宽度（超过则等比缩小） |
| `MAX_FRAMES` | `1800` | 单视频默认最大抽帧数；1 fps 下默认最多分析前 30 分钟 |
| `CONFIDENCE_THRESHOLD` | `0.35` | person 置信度阈值（0–1） |
| `IOU_THRESHOLD` | `0.45` | NMS IoU 阈值 |
| `MODEL_INPUT_SIZE` | `640` | 模型输入尺寸：320 / 416 / 512 / 640 |
| `MAX_UPLOAD_MB` | `500` | 上传 / 导入 / 登记文件大小上限 |
| `TASK_WORKERS` | `2` | 后台任务线程数 |
| `VIDEO_STORAGE_MAX_MB` | `1024` | 本地 `data/videos/` 源视频总量硬上限（MB）；超过时自动删除最旧已完成分析视频的源文件 |
| `MODEL_DIR` / `MODEL_PATH` | `.cache/models` / `.cache/models/yolo11n.onnx` | 模型目录 / 文件路径 |
| `MODEL_URL` | Ultralytics 官方 v8.3.0 资产 `yolo11n.onnx` | 自动下载地址 |
| `MODEL_SHA256` | 官方 yolo11n.onnx 的 SHA-256 | 下载/加载时校验；改用自定义模型时请改为对应值或留空 |
| `AUTO_DOWNLOAD_MODEL` | `true` | 首次分析发现模型缺失时自动下载 |
| `ORT_INTRA_OP_THREADS` | `4` | ONNX Runtime CPU 线程数（0 表示自动） |
| `FFMPEG_BINARY` | 空 | 留空使用 `imageio-ffmpeg` 自带二进制；可指定系统 ffmpeg |
| `DAHUA_NVR_HOST` | 空 | 局域网大华 NVR 的 IP/主机名；未配置时大华直连提示“未配置大华 NVR 直连”，不影响其他功能 |
| `DAHUA_NVR_PORT` | `37777` | 大华 NetSDK 设备端口（TCP，默认 37777） |
| `DAHUA_NVR_USERNAME` / `DAHUA_NVR_PASSWORD` | 空 | 大华 NVR 管理员凭据；**只填本机 `.env`，禁止提交、写入文档/日志/接口响应/测试** |
| `DAHUA_NVR_NAME` | `大华 NVR` | 旧单台配置在页面/状态中的显示名称（可选；页面「配置」保存时写入） |
| `DAHUA_NETSDK_DIR` | `.cache/dahua_sdk/sdk/libs` | 官方 NetSDK `dhnetsdk.dll` 所在 libs 目录（由 `scripts/install_dahua_sdk.py` 安装或手动放置） |
| `DAHUA_NVR_TIMEOUT_SEC` | `15` | 登录/查询超时（1–300 秒）；同时设置 SDK `SetConnectTime` 只尝试 1 次 |
| `DAHUA_DOWNLOAD_TIMEOUT_SEC` | `600` | 单次 `CLIENT_DownloadByTimeEx` 下载等待超时（1–3600 秒） |
| `DAHUA_DOWNLOAD_MAX_SEC` | `1800` | 直连单次下载/活动分块时长上限（1–86400 秒）；超出 400 拒绝或前端截取 |
| `DAHUA_DOWNLOAD_MAX_MB` | `1024` | 直连下载 DAV/视频大小上限（1–10240 MB）；超限中止并清理 |
| `DAHUA_NVR_TZ_OFFSET` | `+08:00` | NVR 本地时区（NetSDK `NET_TIME` 使用设备本地时间；API UTC/RFC3339 按此偏移转换） |
| `DAHUA_NVR_STREAM_TYPE` | `main` | 默认录像码流：`main` 主码流 / `sub` 辅码流（`CLIENT_SetDeviceMode(RECORD_STREAM_TYPE)`） |
| `DAHUA_NVR_CHANNEL_MAP` | 空 | 可选映射 `GB28181通道ID=通道号`（逗号/空白分隔，通道号 0 起始），用于既有 NVR/活动扫描/大华直连互认；页面「配置 → 大华 NVR 通道映射」或 `POST /api/dahua/mappings/auto` 可按 NVR 通道名批量补齐并写回本机 `.env`（不入库） |
| `DAHUA_NVR_<ID>_HOST` / `_PORT` / `_USERNAME` / `_PASSWORD` | — | 多台 NVR 配置（`<ID>` 仅字母数字，不能为 `DEFAULT`；可用 `NVR1/NVR2` 等），与旧单台 `DAHUA_NVR_*` 共存；`_PORT` 默认沿用 `DAHUA_NVR_PORT` |
| `DAHUA_NVR_<ID>_NAME` / `_CHANNEL_MAP` / `_TZ_OFFSET` / `_STREAM_TYPE` | — | 多台 NVR 的显示名、独立通道映射、时区、码流；未设时区/码流沿用全局 `DAHUA_NVR_TZ_OFFSET` / `DAHUA_NVR_STREAM_TYPE` |
| `MIBEENVR_BASE_URL` | `http://127.0.0.1:19090` | MiBeeNvr API 基础地址；本地经 SSH 隧道映射到同端口。不能内嵌账号密码 |
| `MIBEENVR_USERNAME` / `MIBEENVR_PASSWORD` | 空 | MiBeeNvr 管理员账号/密码；**只填本机 `.env`，禁止提交、写入文档/日志/接口响应/测试** |
| `MIBEENVR_TIMEOUT_SEC` | `30` | MiBeeNvr 普通 API 连接/读写超时（秒） |
| `MIBEENVR_DOWNLOAD_TIMEOUT_SEC` | `300` | 下载录制文件的 HTTP 超时（秒） |
| `MIBEENVR_RECORD_SECONDS` | `30` | 默认录制时长（秒），页面/接口可单次覆盖 |
| `MIBEENVR_MAX_RECORD_SECONDS` | `300` | 单次录制允许的最大时长（秒，1–600） |
| `MIBEENVR_RECORDING_WAIT_SEC` | `30` | BYE 后等待录制文件在 MiBeeNvr 落盘并可下载的最长秒数 |
| `MIBEENVR_POLL_INTERVAL_SEC` | `1.0` | 录制进度、历史拉取状态与录制列表轮询间隔（秒） |
| `MIBEENVR_HISTORY_TIMEOUT_SEC` | `0` | NVR 已保存录像拉取等待媒体/结束超时（0–3600 秒）。`0`（默认）按实际请求窗口动态计算：`窗口 + MIBEENVR_HISTORY_TIMEOUT_MARGIN_SEC`；`>0` 为显式固定超时（兼容旧配置，仍受 MAX 上限约束）；超时自动停止拉取并失败 |
| `MIBEENVR_HISTORY_TIMEOUT_MARGIN_SEC` | `30` | 动态超时余量（秒，0–600）；覆盖设备回放启动/尾部多余推流与网络抖动 |
| `MIBEENVR_HISTORY_TIMEOUT_MAX_SEC` | `1800` | 动态/固定超时的合理上限（秒，1–3600），避免异常会话无限等待 |
| `MIBEENVR_HISTORY_MAX_FETCH_SEC` | `120` | NVR 已保存录像单次拉取最大时长（1–3600 秒）；超出时从所选开始时间截断，避免 VPS 长流 |
| `ACTIVITY_CHUNK_SEC` | `300` | 活动扫描分块时长（秒，2–600）；每块串行经 MiBeeNvr 单路回放拉取；默认 300 秒（可配置），仍受单次扫描≤24 小时约束 |
| `MIBEENVR_TUNNEL_ENABLED` | `auto` | `auto`（默认）仅在 `gb/nvr/activity` 任一模块可见时自动启动 SSH 隧道；`true/false` 强制开启/关闭 |
| `MIBEENVR_TUNNEL_HOST` | `47.116.199.150` | 隧道目标 VPS 主机（只接受主机名/IP） |
| `MIBEENVR_TUNNEL_USER` | `root` | SSH 用户名；沿用本机现有 SSH 密钥/配置，不保存密码 |
| `MIBEENVR_TUNNEL_LOCAL_PORT` | `19090` | 本机监听端口（固定绑定 `127.0.0.1`，不暴露非回环地址） |
| `MIBEENVR_TUNNEL_REMOTE_PORT` | `19090` | VPS 回环目标端口（固定 `127.0.0.1`） |
| `MIBEENVR_TUNNEL_SSH_BINARY` | `ssh` | 可选：自定义 ssh 可执行文件路径 |
| `MIBEENVR_REMOTE_STORAGE_DIR` | `/var/lib/mibee-nvr` | VPS 上 MiBeeNvr 录像存储根目录；SSH 复核/兜底删除仅允许该目录下的录像文件，禁止碰 YAML/DB/目录 |

`.env` 已被 `.gitignore` 排除；服务不会把凭据写入日志、API 响应、数据库或任务结果。`GET /api/gb28181/status`、`/api/dahua/status`、`/api/health`、`/api/config` 和页面只显示配置状态、主机/端口、SDK 路径与时长限制，不返回用户名/密码。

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

- 自动下载：`AUTO_DOWNLOAD_MODEL=true` 时，首次分析发现模型缺失会下载到 `.cache/models/`，校验 SHA-256 后原子替换。
- 自定义模型：设置 `MODEL_PATH` / `MODEL_URL`，必要时同步设置 `MODEL_SHA256`（或留空跳过校验）。
- 检测只保留 COCO `person` 类别；每帧最多 1 个类别、NMS 后默认最多 100 个框。
- 模型来自 Ultralytics 官方发布资产，许可由模型提供方决定；分发或商业用途请自行确认合规。

---

## 5. 使用方式

详见 **[docs/USAGE.md](docs/USAGE.md)**：本地视频导入/分析、GB28181 国标 API、NVR 已保存录像、**大华 NetSDK 局域网直连（含 43 通道全量映射与批量补齐、活动扫描直连）**、活动片段播放/任意时间段下载、存储策略与前端操作说明。

当前功能要点（2026-12-31）：

- 本地视频上传/受控路径导入 + YOLO11n ONNX CPU 人形检测，分析后源视频用完即删，`data/videos/` ≤1GB。
- 大华 NetSDK 局域网直连：查询/快速下载/无损转封装/活动扫描；支持多台 NVR 与独立通道映射。
- **通道映射页面/API**：`GET /api/dahua/mappings` 查看每台 NVR 的 GB↔NVR 映射（已映射/未映射、NVR 通道名/编号、重名与未匹配提示）；`POST /api/dahua/mappings/auto` 按 NVR 通道名批量补齐（保留已有映射，重名按通道顺序对齐，写入 `.env` 并热加载）；`PUT /api/dahua/mappings` 手动编辑保存。页面位于「配置 → 大华 NVR 通道映射」。
- **活动扫描**默认 `source=auto`：已映射通道（含多台 NVR 按映射自动定位）优先走大华直连，不占 VPS 单路端口；页面支持显式选择「大华录像机」与「大华通道号（0 起始）」。
- 国标/播放/下载仍走 VPS MiBeeNvr（SSH 隧道 127.0.0.1:19090）；VPS 不留存录像，不调用乐橙云，不修改 VPS 配置/端口/安全组/auto-INVITE。
- 页面默认 8 模块（概览 / 导入检测 / 视频库 / 检测结果 / 大华直连 / 预览 / 配置 / 任务），`UI_HIDDEN_VIEWS` 可恢复国标/活动模块。

## 6. 真实验证记录

详见 **[docs/VERIFICATION.md](docs/VERIFICATION.md)**（6.1–6.13：国标链路、存储策略、活动索引、UI 回归、超时修复、大华直连、页面收敛/安装、局域网登录、**item 72 全量映射与 1 小时直连扫描实测**）。最新全量测试结果见 VERIFICATION.md 6.1/6.13。

## 7. 已知限制与风险 / 8. 故障排查

详见 **[docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md)**。关键限制：单路串行（不并行多通道，不扩 VPS 端口）；大华直连仅 Windows x64（需官方 `dhnetsdk.dll`）；直连下载/扫描按块用完即删；VPS 录像删除后 SSH 复核。

## 9. 文档索引

- [docs/USAGE.md](docs/USAGE.md) — 使用方式与 API 示例（大华直连/映射/活动扫描/GB28181/存储）。
- [docs/VERIFICATION.md](docs/VERIFICATION.md) — 真实验证记录与实测数据。
- [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) — 已知限制、风险与故障排查。
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — 架构与模块职责。
- [docs/API_NVR_ACTIVITY_PLAYBACK.md](docs/API_NVR_ACTIVITY_PLAYBACK.md) — 活动索引/播放/下载 API 定稿。
- [docs/CHANGELOG.md](docs/CHANGELOG.md) — 提交记录与变更摘要（含补齐的 10 个提交记录）。
