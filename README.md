# 监控视频分析（本地视频 + 大华 NetSDK 局域网直连）v2.1

本地化的视频人形检测应用：支持**本地视频上传/导入**与**大华 NetSDK 局域网直连快速读取回放/下载**（`dhnetsdk.dll`，绕过 VPS/SSH 与 GB28181 实时回放）；使用 `ffmpeg + 本地 YOLO11n ONNX 模型（CPU）` 做通用人形（COCO `person`）检测，结果写入 SQLite，并在轻量中文 Web 页面中查看、导出。

- **一键安装**：双击 `install.cmd` 自动创建虚拟环境、安装依赖、初始化 `.env`、下载模型、可选安装大华 SDK、配置访问方式、启动 8000 服务并打开浏览器；完成后在「配置」页填写大华 NVR 即可使用。
- **局域网共享（服务端 + 浏览器客户端）**：默认监听 `0.0.0.0`，内网其它电脑/手机无需安装 Python/模型/SDK，浏览器访问 `http://<主机IP>:8000/` 即可；NVR 直连、ffmpeg、YOLO 推理、数据库与文件全部由服务端完成。首次在本机设置管理员密码后，所有 `/api`、`/media` 与文档接口均需登录（HttpOnly 会话 Cookie、PBKDF2 哈希、失败限速、Origin/CSRF 校验）；未设置密码前局域网客户端保持锁定。
- 页面为方案 B「现代视频运营中台」单页（原生 HTML/CSS/JS，无构建链、无 CDN/外链）：默认顶部 8 模块（概览 / 导入检测 / 视频库 / 检测结果 / 大华直连 / 预览 / 配置 / 任务）+ 全局状态条（健康/存储/流量提示），支持桌面、平板与移动端；所有动态文本经 `esc()` 转义；「配置」页管理访问方式、管理员密码与大华 NVR 并自动写入 `.env`；「预览」页刷新时对所选录像机全部通道各截取一帧画面（非实时视频）。
- **默认收敛**：国标录制、NVR 录像、活动回放默认隐藏（`UI_HIDDEN_VIEWS=gb,nvr,activity`），启动不依赖 VPS/SSH；后端接口与数据保留，清空该配置即可恢复全部 11 个模块（详见第 3 节）。
- **大华 NetSDK 局域网直连**：录像机在局域网且提供大华 NetSDK（默认 37777）时，配置大华 NVR（页面「配置」或 `.env` 的 `DAHUA_NVR_*`）并安装官方 `dhnetsdk.dll` 后，经 **`CLIENT_QueryRecordFile`** 查询录像文件、**`CLIENT_DownloadByTimeEx`** 按时间直连下载 `.dav`（不经过 VPS/SSH、不触发设备实时 GB28181 回放），再由 ffmpeg `dhav` 解复用器**无损转封装 MP4**（`-c:v copy`，不转码）进入既有 YOLO 人形检测流水线；支持多台 NVR 独立通道映射。官方示例见安装包 `Demos/PlayBackAndDownloadDemo`，安装脚本 `scripts/install_dahua_sdk.py`。
- **视频重命名 / 删除**（item 59）：`PATCH /api/videos/{id}` 仅修改展示名称 `original_name`；`DELETE /api/videos/{id}` 删除视频归属源文件（若仍在）、缩略图、抽帧/标注图、检测结果与任务记录并同步存储统计；分析中/进行中任务或 Windows 文件被占用返回 409（占用时整体回滚、不产生半删除状态；短暂占用自动退避重试）；前端对 200/204/400/404/409/500 与网络不可达均给出中文可读提示，并在删除/重命名后刷新列表与 `/api/storage` 统计。
- GB28181 默认**只单路 INVITE**，录完立即 **BYE**，不自动 INVITE、不自动拉流；录制开关只在本次录制期间临时开启，结束后（含异常路径）恢复原值并校验。
- **VPS 不保存录像**：每次从 MiBeeNvr 下载并登记录像到本地后，立即调用 MiBeeNvr 删除录像 API（`DELETE /api/recordings/{id}`）并复核录像记录 404；再通过 SSH 复核 VPS 上录像文件确实不存在（必要/API 不可用时用 SSH `rm -f` 兜底删除并再次复核）。删除失败明确写入任务 `errors` 与日志，不静默成功。
- **本地存储策略**：`data/videos/` 源视频总量硬上限 1GB（`VIDEO_STORAGE_MAX_MB=1024`）；超限时从最旧的「已完成分析」视频开始删除源视频并重新核算直到不超限（正在分析/录制/下载、未分析视频不删；空间不足时拒绝新导入）。**分析成功后立即删除对应源视频文件**，保留 DB 记录、缩略图、抽帧原图与标注图；页面提供当前存储占用小字展示（`GET /api/storage`）。
- NVR 已保存录像：按通道 + 起止时间调用设备侧 `RecordInfo` 查询历史录像，再通过单路回放/下载拉取导入并自动做人形检测（单次拉取时长有上限，超时自动停止；设备无媒体/0 帧/BYE 时返回明确错误并给出手动兜底）。
- **人形活动索引**（item 61）：按通道 + 起止时间按需扫描 NVR 已保存录像（固定 1 fps 采样，相邻检出间隔 ≤30 秒合并为活动时间段；结果写入 SQLite 并记录分块覆盖/进度/错误，已完成分块复用缓存、支持增量扫描与断点续扫/取消；单次扫描范围最长 24 小时，单通道串行）。扫描数据源 `source` 支持 `auto`（默认：大华直连已就绪且通道有映射时优先，否则 MiBeeNvr 国标）/ `mibeenvr` / `dahua`；直连模式下每块直接 SDK 查询/下载 DAV → MP4 → 检测，不占用 VPS 单路端口。
- **活动片段播放**：点击活动段经 MiBeeNvr 单路回放原样拉取原始 MP4（H.265 不转码）供浏览器播放；浏览器无法解码 H.265 时页面给出中文提示并提供“下载该文件（原始 MP4，不转码）”；临时播放文件播完/关闭或 TTL 过期自动删除。
- **任意时间段下载**：选择通道 + 任意起止时间（单次最长 10 分钟、默认大小上限 200 MB）原样拉取原始 MP4 下载到用户电脑；下载完成后自动清理本地临时文件，失败/取消/闲置由 TTL 清理；VPS 本次拉取产生的录像下载后立即删除并复核。
- **流量边界**：局域网 NVR 优先走大华 NetSDK 直连；其余 GB28181 取流/录制/回放仍只走自建 VPS `47.116.199.150` 的 MiBeeNvr 国标平台（SSH 隧道 `127.0.0.1:19090`）；**不调用乐橙云**，源码无任何乐橙云接口/入口。
- 凭证只从本机 `.env` 读取，不出现在日志、异常信息、前端响应、README、测试或 Git 提交中。
- 运行方式：Python 3.11 + FastAPI + SQLite + `imageio-ffmpeg`（自带 ffmpeg）+ `onnxruntime` CPU 推理；页面无外部 CDN。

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
| `DAHUA_NVR_CHANNEL_MAP` | 空 | 可选映射 `GB28181通道ID=通道号`（逗号/空白分隔，通道号 0 起始），用于既有 NVR/活动扫描/大华直连互认 |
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
```

直连流程与实现（`app/dahua_netsdk.py` 按官方 C# Demo 的接口/结构体用 ctypes 调用 `dhnetsdk.dll`）：

- **登录**：`CLIENT_InitEx` → `CLIENT_LoginEx2`（TCP，连接超时由 `DAHUA_NVR_TIMEOUT_SEC` 设置）→ `CLIENT_Logout`；错误码通过 `CLIENT_GetLastError` 映射中文（如 `0x8000006B` 连接超时、`0x80000018` 未找到录像、`0x80000075` 用户名或密码错误），不输出凭据。
- **录像查询**：`CLIENT_SetDeviceMode(RECORD_STREAM_TYPE)` 选择主/辅码流 → `CLIENT_QueryRecordFile`（返回文件名/通道/起止时间/大小/帧数等）。
- **快速下载**：`CLIENT_DownloadByTimeEx` 按时间直接读取 NVR 储存的录像，写出 `.dav`；回调 `fTimeDownLoadPosCallBack`（结束 `0xFFFFFFFF`/失败 `0xFFFFFFFE`）与 `CLIENT_GetDownloadPos` 更新进度/超时/大小上限；结束时 `CLIENT_StopDownload`。下载统计写入任务结果：`download.elapsed_sec`、`download.size_bytes`、`download.speed_bps`、`download.speed_ratio = 录像时长 / 墙钟耗时`。
- **无损转封装**：ffmpeg 9.x 的 `dhav` 解复用器读取 `.dav`（若实际是裸 H.264/H.265 流自动回退 `-f h264`/`-f hevc`），执行 `-map 0:v:0 -c:v copy -an -movflags +faststart` 生成 MP4（不重编码、不转码；`remux_dav_to_mp4`），再经既有 `VideoImporter` 登记为 `source=dahua_netsdk` 并进入同一 YOLO 人形检测流水线；分析成功后源视频按既有策略清理。
- **多台 NVR**：`DahuaNetSdkPool` 按 `nvr_id` 共享 SDK、为每台 NVR 维护独立登录会话与通道映射；`DAHUA_NVR_<ID>_*` 与旧 `DAHUA_NVR_*`（id=`default`）可共存。页面「大华直连」与活动扫描均提供录像机选择；任务参数、任务结果和 `video.source_ref` 记录 `nvr_id/nvr_name`，多台时下载/查询/活动扫描必须显式传 `nvr_id`（单台免传兼容旧调用）。
- **活动扫描直连**：`ActivityService._execute_scan_dahua` 每块直接 `query_records → download_by_time → remux → 1 fps 抽帧/检测/合并`，不占 VPS 单路端口。默认 `source=auto` 在所选 `nvr_id` 的**大华直连已就绪且通道在其独立映射中可解析**时启用，否则回退原有 MiBeeNvr 流程；可通过 `DAHUA_NVR_<ID>_CHANNEL_MAP` / `DAHUA_NVR_CHANNEL_MAP` 或显式 `source=dahua` / `mibeenvr`、`nvr_id`、`dahua_channel` 控制。直连扫描成功分块同样计入覆盖缓存，再次扫描同范围复用不重复下载。
- **为什么不依赖乐橙云**：全部调用本机/局域网内 `dhnetsdk.dll` 与本地 ffmpeg，不访问公网云平台；凭据只从 `.env` 读取，响应/日志/任务结果不包含密码。

> 大华 NVR 的 `CLIENT_DownloadByTimeEx` 是否达到超实时速度取决于录像机型号/固件/硬盘与网络；代码按 LAN 直连设计并记录实际 `speed_ratio`。用户配置真实局域网 NVR 后已验证登录、64 个通道名称读取与录像查询；**真实 `CLIENT_DownloadByTimeEx` 下载速度尚未实测**。已另外验证真实官方 DLL 加载/登录失败路径、真实官方示例 DAV 样本 `dav → mp4` 转封装与真实 YOLO 分析，以及完整 mock/接口/多 NVR/活动扫描/浏览器回归。不要把本机的模拟速度当作实机速度。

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

## 6. 真实验证记录（2026-12-28）

### 6.1 自动化测试

```powershell
.\.venv\Scripts\python.exe -m pytest -q
# 真实浏览器 smoke（需先启动本地服务，可选指定地址）：
$env:FRONTEND_E2E_URL="http://127.0.0.1:8010"; .\.venv\Scripts\python.exe -m pytest -q tests\test_frontend_browser.py
```

结果（本次 item 65 修复后最新）：`99 passed, 3 skipped`（2 个 skip 为 Windows 当前权限不支持创建符号链接的路径安全用例；第 3 个 skip 为需设置 `ACTIVITY_E2E=1` 的真实浏览器活动回归包装用例，真实浏览器活动回归已通过 `node tests/browser_activity.mjs` 直接执行，见 6.6）。`tests/test_video_management.py` 11 个用例覆盖重命名成功/校验/404、删除源文件+缩略图+抽帧/标注图+DB 记录+任务记录清理、`GET /api/storage` 同步、`file_available=false` 删除、关联结果不可查、路径越界/绝对路径/指向其它视频/其它视频帧目录跳过、进行中任务/分析中 409 策略、Windows 文件占用 409 回滚、瞬时占用重试成功、真实文件占用释放后重试成功、启动清理暂存目录、其它视频不受影响；更新 `tests/browser_smoke.mjs` 覆盖 8 模块切换、卡片菜单视口、重命名（校验/真实 PATCH/XSS 转义）、删除取消/确认真实 DELETE + 存储刷新、结果筛选/分页/帧抽屉、自动轮询无重叠、移动端无溢出、0 console/page/log 错误、0 外部请求；`tests/browser_activity.mjs` 按新 UI 更新为真实短窗口扫描/播放/下载/清理回归。原 `tests/test_activity_api.py` 等 item 61 覆盖继续通过；item 65 新增用例覆盖动态超时公式/上限/显式固定兼容、延迟推流不被截断、自动超时 0 帧清理、单块多片段延迟批量 SSH 复核，以及下载/分析流水线重叠（下一块 fetch 在上一块下载完成前启动、单路 fetch 不并发、跨分块段合并无重复、取消/后处理中断不提前覆盖并可续扫、超时 0 帧清理、多片段失败/取消时清理全部 VPS 录像与本地临时文件）。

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
  - 官方 SDK 局域网设备广播搜索在本机 LAN 未发现大华 NVR（`CLIENT_StartSearchDevices` 0 设备）；后续在用户配置真实局域网 NVR 后实测：登录成功读取 64 个通道及 NVR 中定义的通道名称（如 `成品仓2`、`3F仓库` 等，`ChannelTitle` 返回 514ms），`GET /api/dahua/records` 对映射通道查到 3 段录像；**真实 `CLIENT_DownloadByTimeEx` 下载速度尚未实测**（见第 7 节）；不要把测试替身或本地复制样本的耗时当作真实 LAN 速度。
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
- **安装/启动脚本**：`install.ps1` 新增默认局域网模式（`-LocalOnly` 切回本机）、`-NoFirewall`、`-NoStart` 等；尝试添加 Windows 防火墙规则 `Imou Video Monitor TCP 8000`（仅 Private + LocalSubnet，管理员权限才可写入），失败时打印可直接执行的 `New-NetFirewallRule` 命令。`start.ps1` 状态/启动输出本机与局域网访问地址，未设置密码时提示先初始化；`server_daemon.py` 启动服务前移除继承的 `APP_HOST` 并显式设置 `APP_PORT`（避免终端环境变量覆盖 `.env`）。`-InstallAutostart` 管理员下注册 SYSTEM 开机计划任务，否则回退 HKCU Run。**验证限制**：当前进程非管理员，Windows 防火墙规则未能实际创建、SYSTEM 计划任务未能实际注册（脚本语法解析通过，失败提示逻辑已实现）；需以管理员身份运行 `install.cmd`/`start.cmd -InstallAutostart` 完成这两项系统级操作。

## 7. 已知限制与风险

1. **SSH 隧道依赖**：VPS 上 MiBeeNvr API 只监听回环 `127.0.0.1:19090`。应用启动时默认自动建立/复用本机 SSH 隧道并在断线后重连（见 8.1）；若禁用自动隧道或本机 SSH 不可用，上游请求会失败（502/WinError 10061），请按 8.1 自检或手工兜底。不要为图省事把 VPS API 暴露到公网或修改监听/端口配置。
2. **单路与单端口限制**：VPS 仅开放 TCP 30000、auto-INVITE 关闭；MiBeeNvr 当前 `port_range=30000-30000` 与单端口安全组决定同一时刻只能拉一路（多路需老板批准扩端口+安全组+应用并发调度，见 6.8；实测当前第二个不同通道 playback 在分配端口即失败 `no available RTP ports`，同通道新拉取会替换旧拉取）。请勿并发提交多个录制任务或同时手动 INVITE；应用内 GB28181 录制/导入/历史拉取与活动扫描/播放/下载任务共用全局串行锁，同一时刻只执行 1 路 NVR 拉流/检测，但仍建议等前一路结束/BYE 后再提交下一个任务。
3. **录制开关临时变更**：录制期间会把该摄像头 `recording_enabled` 临时设为 `true`，BYE 后在 `finally` 中恢复为 `false`（或原已开启状态）。若应用进程在录制中被强杀/断电，开关可能停留在 `true`；请手动在 MiBeeNvr 界面/API 关闭该摄像头录制并 BYE。
4. **设备侧回放/下载**：VPS 上 MiBeeNvr 已修复历史回放/下载（SDP `t=` UNIX、`u=`、TCP passive 30000、BYE Call-ID、回放片段 Standalone 不合并；单路 TCP 30000、auto-INVITE 关闭、port_range 30000-30000），真实 Playback/Download 可生成新录制并在下载后删除。若设备 0 帧/BYE/超时，新功能任务会返回明确中文错误并清理 VPS 本次拉取记录；请确认通道在线与 `records` 时间范围后重试。
5. **NVR 历史录像拉取上限与清理**：`records/fetch` 单次拉取最多 `MIBEENVR_HISTORY_MAX_FETCH_SEC`（默认 120 秒，超出从开始时间截断），等待超时默认按 `请求窗口 + 30 秒` 动态计算（`MIBEENVR_HISTORY_TIMEOUT_SEC=0`，上限 `MIBEENVR_HISTORY_TIMEOUT_MAX_SEC=1800`；显式设置 `MIBEENVR_HISTORY_TIMEOUT_SEC>0` 时按固定值且仍受上限约束）；超时/异常会调用 `DELETE /api/gb28181/channels/{id}/playback|download` 停止单路拉取。活动扫描单次扫描范围最长 24 小时（每块 ≤`ACTIVITY_CHUNK_SEC`，默认 300 秒串行）；播放/下载单次最长 10 分钟（600 秒）且带上限提示。禁止并发多路或长时间拉流，以免占满 VPS（2C/1.6G）与设备端口。
6. **录制分段**：MiBeeNvr 单段约 30 秒滚动，一次录制可能产生多段新录制；应用会导入并分析所有新片段（过滤不足 1 秒的尾段，没有 ≥1 秒片段时回退最大的一个）。MiBeeNvr 后续滚动合并可能改变录制 ID/文件，建议录制后尽快下载。
7. **落盘等待超时**：BYE 或历史拉取结束后默认最多等待 30 秒（`MIBEENVR_RECORDING_WAIT_SEC`）；若超时未看到新录制，任务失败并提示刷新录制列表手动下载导入。
8. **局域网访问与传输安全**：监听 `0.0.0.0` 时已增加管理员密码登录、HttpOnly 会话 Cookie、登录限速与 Origin 校验；未设置管理员密码前局域网客户端保持锁定（仅服务器本机可初始化）。但默认仍是 **HTTP 明文**，仅适合受信任内网，**禁止直接映射到公网/公网端口转发**；跨网段或不可信网络请前置 HTTPS 反向代理/VPN。当前只有单个管理员密码，所有登录用户权限相同、共享同一套视频库/任务/NVR 配置，没有多用户角色/审计日志；Windows 防火墙规则需要管理员权限添加；会话存于进程内存，重启服务后需要重新登录。
9. **H.265 播放**：活动片段播放与时间段下载均**原样返回 MiBeeNvr 原始 MP4（H.265/HEVC），不转码**。浏览器对 H.265 支持不一致：不支持时 `<video>` 会报解码/格式错误，页面会显示明确中文提示并提供“下载该文件（原始 MP4，不转码）”按钮，请用本地播放器（VLC / PotPlayer 等）打开。活动片段超过 10 分钟时只截断播放前 10 分钟并提示；下载超过 10 分钟直接拒绝。原有分析后源视频用完即删策略不变。
10. **源视频用完即删的取舍**：分析成功后源视频文件立即删除，仅保留 DB 结果、缩略图、抽帧原图与标注图；因此不能二次分析或回放原片，需要保留原片时请在导入前自行备份或关闭自动分析（未分析视频不会被自动删除，但会受 1GB 上限/新导入空间校验约束）。
11. **本地 1GB 硬上限**：`data/videos/` 总量超过 `VIDEO_STORAGE_MAX_MB` 时只淘汰最旧的「已完成分析」视频源文件；正在分析/录制/下载中、未分析、失败视频不会被删除。若仍无法腾出空间，新导入/下载登记会被拒绝（400），需等待任务完成或手动处理。
12. **VPS 文件复核依赖 SSH**：删除录像后需通过本机现有 SSH 访问（与隧道相同 host/user/ssh）复核/兜底删除 VPS 录像文件；SSH 不可用时删除校验会失败并记录在任务 `errors`（`stage=vps_delete`），不会静默成功。仅允许操作 `MIBEENVR_REMOTE_STORAGE_DIR` 下的录像扩展名文件。活动扫描单块多片段已合并为一次批量 SSH 复核（残留时批量兜底删除并复核），仍逐片段立即调用 MiBeeNvr API 删除并复核 404。
13. **多片段拼接采样损耗**：300s 单块 10 个约 30s 片段 `ffmpeg -c copy` 拼接后 1fps 抽帧实测 296/300（约 1.3%，60s 2 片段为 60/60），解码总帧数与取流帧数一致（4501）；不影响活动段/覆盖结论，后续可评估逐片段抽帧再合并以消除边界丢样。
14. **并行回放未开放**：单通道/多通道并行需扩 VPS `port_range`、安全组端口和本机并发调度（未实施，评估见 6.8）；`download` 模式与 `playback` 实测同速（约实时），不要期待 download 加速。
15. **活动扫描流水线边界**：item 65 C 只重叠“下一块单路 fetch”与“上一块下载/删除/SSH复核/拼接/抽帧/检测/写库”，任何时刻仍只有 1 个 fetch、1 个后台 worker，不并行多通道，也不改变单路约 1× 实时取流下限（1h 预计约 65 分钟，见 6.9）；后台 worker 不持 `operation_lock`，用户播放/下载可与 worker 的 HTTP 下载/检测共存但与 fetch 互斥排队。最多 2 个已 fetch 未完成后处理的分块；进程在 fetch/下载/后处理中被强杀时，运行中分块恢复为 `failed`（不覆盖）、临时文件由 TTL 清理，但 VPS 上本次未及删除的临时录像需人工在 MiBeeNvr 清理（正常取消/失败/超时路径会自动 DELETE + SSH …
16. **大华直连的平台/设备依赖**：仅支持 Windows x64（`dhnetsdk.dll`）；需官方 `General_NetSDK_*_Win64` 包（官网下载需大华账号登录/扫码；本仓库不提交 SDK 二进制）与真实 NVR 管理员凭据；NVR 需在局域网可达且开放 SDK 端口（默认 37777）。真实 NVR 的登录/通道名称/录像查询已验证，**`CLIENT_DownloadByTimeEx` 真实下载速度尚未实测**；不同 NVR 型号/固件对 `CLIENT_DownloadByTimeEx` 是否超实时、输出 DAV 格式与码流选择存在差异。未验证/不支持的场景（非 Windows、仅公网且无 WAN SDK 映射）应继续使用原有 VPS GB28181 流程或导出文件后本地导入。
17. **大华直连功能边界**：目前离线/局域网直连仅覆盖录像查询、按时间下载 `.dav` → 无损转 MP4 → 导入/分析，以及活动索引扫描（`source=dahua/auto`）；直连视频没有单独的浏览器原始文件播放台账（活动回放/任意时间段下载仍使用 MiBeeNvr 路径或其临时文件服务）。DAV→MP4 依赖 ffmpeg 的 `dhav` 解复用与 `-c:v copy`；若设备输出加密/私有编码或异常 DAV，会返回可读转封装错误，可改用官方客户端导出后本地导入。H.265 的浏览器兼容性仍与第 9 条相同。通道画面预览使用 `CLIENT_SnapPictureToFile` 单帧截图（非实时视频；离线/无信号通道约 1.5s 超时并显示失败原因），每个 NVR 只保留每通道最新图与 `latest.json`（位于 `data/dahua_previews/`），不进入视频库/检测；同一时间只允许一个预览任务；64 路顺序截取约 33–40 秒。NVR 开启动态密码/锁定或设备限制了并发抓图时，预览可能需要稍后重试。
18. **大华直连配置边界**：`DAHUA_NVR_TZ_OFFSET` 默认 `+08:00`，若设备时区不同需按设备实际时间配置，否则查询/下载时间会偏移；直连下载受 `DAHUA_DOWNLOAD_MAX_SEC`（默认 1800 秒）与 `DAHUA_DOWNLOAD_MAX_MB`（默认 1024 MB）限制。支持多台 NVR（`DAHUA_NVR_<ID>_*`），每台通道映射独立：多台时 API/活动扫描必须传 `nvr_id`，`source=auto` 仅在所选 `nvr_id` 的凭据+SDK 就绪且其映射可解析时直连，否则回退国标；页面「大华直连」与活动扫描提供录像机下拉选择。页面「配置」保存直接写项目根目录 `.env`（服务需对 `.env` 有写权限；多进程/手工同时编辑 `.env` 时以最后写入为准；写入采用同目录临时文件原子替换，校验失败/写失败不改内存配置），保存后热加载 NVR 池立即生效；密码只写不读、接口永不回显。所有大华直连仍共用 `dahua_lock` 串行执行，避免 SDK 并发下载争用；直连与 VPS 下载互不共用锁。
19. **多客户端共享与并发**：服务端单实例由守护进程保证；多个浏览器共用同一 SQLite（WAL + 30s busy_timeout）、1GB 本地存储配额、任务队列、大华直连/预览串行锁与 NVR 配置。大华预览同一时间全局只允许一台录像机截取；下载/分析任务会排队，重任务会占用服务端 CPU/磁盘和局域网带宽。当前没有按用户划分视频库或配额，删除/重命名/配置修改对所有登录用户都生效。
20. **局域网访问的平台与主机要求**：大华 NetSDK 仅 Windows x64，因此服务端主机必须是 Windows x64；客户端只需现代浏览器（桌面/手机/平板，同一内网可达主机）。主机需长期开机、关闭休眠、保留固定内网 IP；防火墙只放行专用网络本地子网 TCP 8000，且该规则需管理员权限创建。`install.cmd -Autostart` 的 SYSTEM 开机计划任务同样需要管理员权限，否则回退为当前用户登录后启动。

---

## 8. 故障排查

| 现象 | 排查方向 |
| --- | --- |
| 页面徽标显示“国标接口未配置” | 检查本机 `.env` 是否填写 `MIBEENVR_BASE_URL` / `MIBEENVR_USERNAME` / `MIBEENVR_PASSWORD` 并重启服务；`.env.example` 只含占位符 |
| 国标区块提示连接失败/超时（502）或 `WinError 10061` | 本机 `127.0.0.1:19090` 未监听（MiBeeNvr 只监听 VPS 回环）；按 8.1 自检隧道，确认 VPS 上 MiBeeNvr 服务 active、端口仍为 `127.0.0.1:19090` |
| 提示鉴权失败 | 检查本机 `.env` 的 `MIBEENVR_USERNAME` / `MIBEENVR_PASSWORD` 是否为 VPS 当前管理员凭据（不在日志/页面输出明文） |
| 通道列表为空/设备离线 | 确认设备已注册在线（MiBeeNvr 设备状态 online）；应用会过滤设备自身伪通道 |
| 录制任务失败在 INVITE | 设备可能离线或前一路流未释放；先手动 BYE，刷新通道后重试 |
| BYE 后等待超时未发现新录制 | 确认录制期间摄像头 `recording_enabled=true` 且设备实际有 RTP（MiBeeNvr 日志）；稍后刷新录制列表手动“下载并分析”，或按 5.5 手动兜底 |
| NVR 已保存录像查询无结果 | 确认通道正确、起止时间在设备有录像的范围内（默认近 24 小时；设备本地时间/UTC 已在后端统一为 RFC3339 UTC）；可用 `GET .../records?start=&end=` 直接核对；无录像返回 200/count=0 |
| NVR 历史录像拉取失败：0 帧 / BYE / 超时 | 当前设备侧回放/下载无媒体时 MiBeeNvr 会回收/BYE 或超时后自动停止；检查 VPS `journalctl -u mibee-nvr` 中 `playback fetch produced no media`/`playback BYE sent`，确认无残留活动流后按 5.5 手动兜底（MiBeeNvr 或客户端导出录像后本地导入）；不要反复并发拉流 |
| NVR 录像查询/拉取返回 502/503 | 503 为未配置 MiBeeNvr 凭据；502 为隧道/上游不可达或接口错误，按 8.1 检查 `127.0.0.1:19090` 隧道与 MiBeeNvr 状态；错误信息已脱敏 |
| 上传/导入报不支持格式或越界 | 支持 mp4/mov/avi/mkv/webm/flv/ts/m4v/wmv/mpeg/mpg；本地路径必须在 `IMPORT_ALLOWED_ROOTS` 内 |
| 模型缺失/下载失败 | 运行 `.\.venv\Scripts\python.exe scripts\download_model.py`，检查网络与 `MODEL_SHA256` |
| 导入/下载报“本地视频存储已达上限” | `data/videos/` 已超过 `VIDEO_STORAGE_MAX_MB` 且没有可淘汰的已完成分析视频（正在分析/录制/下载中、未分析、失败视频不会自动删）；等待任务完成或按 5.7 手动处理后重试 |
| 任务结果 `errors` 含 `stage=vps_delete` | 录像已下载到本地但删除/复核 VPS 录像失败；检查本机 SSH（`MIBEENVR_TUNNEL_HOST/USER/SSH_BINARY` 与密钥）、`MIBEENVR_REMOTE_STORAGE_DIR` 权限及 MiBeeNvr 删除接口；失败原因已脱敏记录 |
| 视频卡片显示“源视频已删除” | 分析成功后按“用完即删”策略清理源视频，属预期；检测结果、缩略图、抽帧/标注图仍可查看与导出，列表标题旁可查看存储占用 |
| 活动扫描提示“单次扫描时间范围不能超过 24 小时” | 缩小起止时间分多次扫描；已完成分块会复用缓存，失败/取消/重启后再次扫描同一范围只补未完成分块 |
| 活动扫描提示“已有扫描任务正在进行”（409） | 等待当前扫描完成，或在页面点击“取消扫描”/调用 `POST /api/activity/scans/{task_id}/cancel` 后再提交 |
| 活动片段播放失败/黑屏（浏览器不支持 H.265） | 页面会显示解码提示与“下载该文件（原始 MP4，不转码）”按钮；用 VLC/PotPlayer 打开。不要期待服务端转码（按 item 61 明确不转码） |
| 活动片段/下载文件 404“已清理/已过期” | 播放/下载临时文件播完、关闭、完整下载完成或 TTL 到期后自动删除；重新点击活动段/下载即可重新拉取 |
| 下载提示“下载时长超过单次上限 600 秒（10 分钟）” | 缩短起止时间；下载不会截断 |
| 下载提示“超过大小上限（X MB）” | 缩短时间段或调整 `DOWNLOAD_MAX_MB`（1–2048）后重启服务；已拉取的 VPS 本次录像会被清理 |
| 下载/播放任务提示“所选时间段内 NVR 没有已保存录像” | 先用 `GET /api/gb28181/channels/{id}/records?start=&end=` 核对通道与可用录像范围（RFC3339 带时区） |
| 下载任务失败“删除 MiBeeNvr 服务端录像 … 失败” | 任务不会静默成功：检查 SSH（复核文件）与 MiBeeNvr 删除接口；确认 VPS 无本次残留 mp4、摄像头 `recording_enabled=false` 后重试 |
| 活动扫描/播放/下载全程未调用乐橙云 | 设计约束：局域网 NVR 优先大华 NetSDK 直连，其余走 VPS MiBeeNvr 国标平台（SSH 隧道 127.0.0.1:19090）；若怀疑有旧进程/旧日志，确认服务重启加载当前代码并检查 `app/` 无乐橙接口调用 |
| 大华直连页面提示“未配置大华 NVR 直连” | 单台：在 `.env` 设置 `DAHUA_NVR_HOST`、`DAHUA_NVR_USERNAME`、`DAHUA_NVR_PASSWORD`（端口 `DAHUA_NVR_PORT` 默认 37777）；多台：为每台设置 `DAHUA_NVR_<ID>_HOST/_USERNAME/_PASSWORD`（可选 `_NAME/_PORT/_CHANNEL_MAP/_TZ_OFFSET/_STREAM_TYPE`）。重启后确认 `GET /api/dahua/status.nvrs` 每台 `missing` 为空；环境变量/`.env` 优先级与 `MIBEENVR_*` 相同 |
| 大华直连提示“已配置凭据但未找到大华 NetSDK” | 按 5.4.1 从大华官网下载 Win64 SDK 包并执行 `scripts/install_dahua_sdk.py --zip <官方zip>`；确认 `DAHUA_NETSDK_DIR`（默认 `.cache/dahua_sdk/sdk/libs`）存在 `dhnetsdk.dll`、`Infra.dll`、`dhconfigsdk.dll` 等完整 `libs`；`/api/dahua/status` 的 `sdk_available` 应为 true |
| 大华直连 `/api/dahua/channels` 返回 502 或连接超时/密码错误 | 检查 NVR 局域网连通性、端口 37777（`Test-NetConnection <NVR_IP> -Port 37777`）、账号密码与锁定状态；错误已映射中文错误码且不显示密码。确认 NVR 已启用 SDK/网络访问权限 |
| 大华直连查询无录像 / 下载失败 | 确认通道号是 NVR SDK 的 0 起始通道（可能不是 GB28181 末尾编号）与录像时间范围；`DAHUA_NVR_CHANNEL_MAP` 仅映射既有 GB 通道 ID；检查 `stream_type=main/sub` 与 NVR 实际录像码流；任务错误中的错误码（如 `0x80000018` 未找到录像）与转封装 stderr 摘要可定位 |
| 大华直连活动扫描没有走直连（仍走国标） | `source=auto` 只有所选 `nvr_id` 的凭据+SDK 就绪且该 NVR 的通道映射（`DAHUA_NVR_<ID>_CHANNEL_MAP` 或旧 `DAHUA_NVR_CHANNEL_MAP`）能解析所选 `channel_id` 时才启用直连；多台需在活动页选择对应「大华录像机」或 API 传 `nvr_id`；也可显式 `source=dahua` + 映射/`dahua_channel`；`/api/dahua/status.nvrs[].ready` 应为 true |
| 大华 DAV 转封装失败 | 确认 ffmpeg 来自 `imageio-ffmpeg`（支持 `dhav` 解复用）或系统 ffmpeg 9.x；查看任务错误的 ffmpeg stderr 摘要；文件损坏/加密录像请改用官方客户端导出 MP4 后通过「导入检测」本地导入 |
| 页面「配置」保存失败 | 查看提示（400 为字段校验/缺密码/通道映射格式，500 为写入 `.env` 失败）；确认服务进程对项目根目录 `.env` 有写权限且磁盘空间正常；校验失败不会修改 `.env` 或内存配置 |
| 页面看起来还是旧样式 | 浏览器强制刷新；静态资源已带 mtime 版本号并返回 `Cache-Control: no-cache` |
| 页面删除/重命名报 `Failed to fetch` 或“无法连接本地服务” | 先看 `.\start.cmd -Status`；服务未监听则执行 `.\start.cmd` 恢复常驻，查看 `logs/daemon.log`、`logs/server.err.log`、`logs/server.out.log`；不要依赖前台终端运行 |
| 删除视频返回 409 | 两种语义：①消息含“进行中任务/分析中”——等待任务结束；②消息含“文件正在被其它程序占用/未修改任何数据”——关闭正在播放/打开该视频或占用缩略图的程序后重试；重试前数据完整未变 |
| NVR 页面提示获取通道失败/502 | 先确认 `127.0.0.1:19090` 隧道与 VPS MiBeeNvr 可用（8.1），在页面点击 **刷新设备与通道** 重试；应用隧道线程会自动重连；错误信息已附隧道提示并保留手动兜底 |

| 其它电脑打不开 `http://<主机IP>:8000/` | 先确认主机服务监听 `0.0.0.0:8000`（`.\start.cmd -Status`、`netstat -ano \| findstr :8000`）；再检查 Windows 防火墙是否已添加 `Imou Video Monitor TCP 8000` 专用网络规则（管理员运行 `install.cmd` 或执行脚本打印的 `New-NetFirewallRule` 命令）；确认两台电脑在同一可达内网且网络配置文件为“专用”而不是“公用”；`APP_HOST` 若为 `127.0.0.1` 则只允许本机。 |
| 局域网客户端显示“访问受限 / 尚未设置管理员访问密码” | 出于安全默认锁定：在服务器本机浏览器打开 `http://127.0.0.1:8000/`，点击「设置访问密码」设置至少 8 位管理员密码后再让客户端刷新并登录。 |
| 忘记管理员密码 / 重置密码后旧会话仍在？ | 在服务器本机执行 `.\.venv\Scripts\python.exe scripts\reset_admin_password.py`（交互输入新密码，不输出密码）；密码哈希版本变化会让所有旧会话立即失效。重启服务也会清空内存会话。 |
| 局域网客户端点击后跳回登录页 | 会话已过期/被修改密码或重置密码/服务重启：重新登录即可；默认会话 `AUTH_SESSION_TTL_HOURS=168` 小时。错误信息“登录失败次数过多”请等待 5 分钟（同一客户端 IP 连续 5 次失败触发限速）。 |
| 配置页修改访问方式后没有生效 | 监听地址切换需要重启：执行 `.\start.cmd -Stop` 后重新 `.\start.cmd`；检查是否存在系统/终端环境变量覆盖 `APP_HOST`（`start.ps1` 启动的服务会忽略该环境变量，前台 `python -m app` 不会）。 |

### 8.1 SSH 隧道（WinError 10061）排查

**原因**：MiBeeNvr API 只监听 VPS 回环 `127.0.0.1:19090`。本机没有 SSH 隧道时，请求 `http://127.0.0.1:19090` 会直接收到 `WinError 10061`（目标计算机积极拒绝连接）；本地视频导入/分析不受影响。

**自动隧道行为**（`python -m app` 启动应用时生效）：

- 探测 `127.0.0.1:19090`：已监听则复用现有隧道（不启动第二个 ssh、不终止已有进程，包括手工启动的隧道）。
- 未监听则后台启动：
  `ssh -N -T -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -o ConnectTimeout=10 -o BatchMode=yes -L 127.0.0.1:19090:127.0.0.1:19090 root@47.116.199.150`
- ssh 退出或转发端口不可达时自动重连，退避 1 秒起、最长 30 秒；同一时刻只有一个守护线程，不会并发启动多个 ssh。
- 应用退出时只结束自己启动的 ssh 子进程，不动外部已有隧道；只转发回环 `127.0.0.1`，不修改 VPS 配置/端口/安全组，不产生乐橙云费用。
- 密钥与主机配置沿用本机现有 SSH（`~/.ssh/config`、`ssh-agent` 或默认密钥）；`BatchMode=yes` 表示不交互输入密码，缺少可用密钥时会快速失败并重试，日志会给出失败原因。

**自检**：

```powershell
.\.venv\Scripts\python.exe -m app.tunnel   # 输出 127.0.0.1:19090 是否已监听
Test-NetConnection 127.0.0.1 -Port 19090
curl.exe -s -o NUL -w "%{http_code}\n" http://127.0.0.1:19090/   # 有 HTTP 响应（如 401/404）即隧道连通
```

**手工兜底**（自动隧道关闭或临时排查）：

```powershell
ssh -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -o BatchMode=yes -L 127.0.0.1:19090:127.0.0.1:19090 root@47.116.199.150
```

**关闭自动隧道**：在 `.env` 中设置 `MIBEENVR_TUNNEL_ENABLED=false` 后重启应用（例如改用其他 SSH 客户端/跳板机）；端口已监听时应用本来就会复用，无需额外配置。

**故障排查**：

| 现象 | 排查方向 |
| --- | --- |
| 启动日志反复出现 `MiBeeNvr SSH 隧道启动失败` | 检查 `MIBEENVR_TUNNEL_HOST` / `MIBEENVR_TUNNEL_USER` 是否可达；本机 `ssh -v` 手工命令测试密钥、`~/.ssh/known_hosts`；`BatchMode=yes` 不会弹出密码输入 |
| 自动隧道未生效且 19090 未监听 | 确认 `.env` 未设置 `MIBEENVR_TUNNEL_ENABLED=false`；确认服务是通过 `python -m app` 或 uvicorn 启动且已加载新代码 |
| 19090 已监听但国标仍报错 | 可能是其他程序占用 19090：`netstat -ano | findstr 19090` 查看 PID；确认 VPS 上 MiBeeNvr 服务 active 且仍监听 `127.0.0.1:19090` |
| 希望手动控制隧道 | 设 `MIBEENVR_TUNNEL_ENABLED=false` 并重启，使用上面的手工 ssh 命令；此时应用不会启动或清理 ssh 进程 |
