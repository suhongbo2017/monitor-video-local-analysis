# 已知限制、风险与故障排查

> 文档导航：[README](../README.md) · [架构说明](ARCHITECTURE.md) · [API 文档](API_NVR_ACTIVITY_PLAYBACK.md) · [使用方式](USAGE.md) · [真实验证记录](VERIFICATION.md) · [已知限制与故障排查](TROUBLESHOOTING.md) · [变更记录](CHANGELOG.md)

---

## 7. 已知限制与风险

1. **SSH 隧道依赖**：VPS 上 MiBeeNvr API 只监听回环 `127.0.0.1:19090`。应用启动时默认自动建立/复用本机 SSH 隧道并在断线后重连（见 8.1）；若禁用自动隧道或本机 SSH 不可用，上游请求会失败（502/WinError 10061），请按 8.1 自检或手工兜底。不要为图省事把 VPS API 暴露到公网或修改监听/端口配置。
2. **单路与单端口限制**：VPS 仅开放 TCP 30000、auto-INVITE 关闭；MiBeeNvr 当前 `port_range=30000-30000` 与单端口安全组决定同一时刻只能拉一路（实测当前第二个不同通道 playback 在分配端口即失败 `no available RTP ports`，同通道新拉取会替换旧拉取）。**老板决定（item 66）：暂不做实时/辅码流/扩端口并行，优先单路提速**——已通过大华 NetSDK 局域网直连下载 + 300s 分块 + 流水线重叠/覆盖缓存落地；VPS 配置/端口/安全组保持不动。请勿并发提交多个录制任务或同时手动 INVITE；应用内 GB28181 录制/导入/历史拉取与活动扫描/播放/下载任务共用全局串行锁，同一时刻只执行 1 路 NVR 拉流/检测。
3. **录制开关临时变更**：录制期间会把该摄像头 `recording_enabled` 临时设为 `true`，BYE 后在 `finally` 中恢复为 `false`（或原已开启状态）。若应用进程在录制中被强杀/断电，开关可能停留在 `true`；请手动在 MiBeeNvr 界面/API 关闭该摄像头录制并 BYE。
4. **设备侧回放/下载**：VPS 上 MiBeeNvr 已修复历史回放/下载（**item 53 更正：0 帧根因在 MiBeeNvr 侧 SDP `t=` 使用 UNIX 时间且缺 `u=`、BYE Call-ID 不一致、需 TCP passive 30000、回放片段被错误 Standalone 合并；修复后真机 Playback/Download 已成功生成录制、下载并删除清理**；单路 TCP 30000、auto-INVITE 关闭、port_range 30000-30000 未改），真实 Playback/Download 可生成新录制并在下载后删除。若设备 0 帧/BYE/超时，新功能任务会返回明确中文错误并清理 VPS 本次拉取记录；请确认通道在线与 `records` 时间范围后重试。
5. **NVR 历史录像拉取上限与清理**：`records/fetch` 单次拉取最多 `MIBEENVR_HISTORY_MAX_FETCH_SEC`（默认 120 秒，超出从开始时间截断），等待超时默认按 `请求窗口 + 30 秒` 动态计算（`MIBEENVR_HISTORY_TIMEOUT_SEC=0`，上限 `MIBEENVR_HISTORY_TIMEOUT_MAX_SEC=1800`；显式设置 `MIBEENVR_HISTORY_TIMEOUT_SEC>0` 时按固定值且仍受上限约束）；超时/异常会调用 `DELETE /api/gb28181/channels/{id}/playback|download` 停止单路拉取。活动扫描单次扫描范围最长 24 小时（每块 ≤`ACTIVITY_CHUNK_SEC`，默认 300 秒串行）；播放/下载单次最长 10 分钟（600 秒）且带上限提示。禁止并发多路或长时间拉流，以免占满 VPS（2C/1.6G）与设备端口。
6. **录制分段**：MiBeeNvr 单段约 30 秒滚动，一次录制可能产生多段新录制；应用会导入并分析所有新片段（过滤不足 1 秒的尾段，没有 ≥1 秒片段时回退最大的一个）。MiBeeNvr 后续滚动合并可能改变录制 ID/文件，建议录制后尽快下载。
7. **落盘等待超时**：BYE 或历史拉取结束后默认最多等待 30 秒（`MIBEENVR_RECORDING_WAIT_SEC`）；若超时未看到新录制，任务失败并提示刷新录制列表手动下载导入。
8. **局域网访问与传输安全**：监听 `0.0.0.0` 时已增加管理员密码登录、HttpOnly 会话 Cookie、登录限速与 Origin 校验；未设置管理员密码前局域网客户端保持锁定（仅服务器本机可初始化）。但默认仍是 **HTTP 明文**，仅适合受信任内网，**禁止直接映射到公网/公网端口转发**；跨网段或不可信网络请前置 HTTPS 反向代理/VPN。当前只有单个管理员密码，所有登录用户权限相同、共享同一套视频库/任务/NVR 配置，没有多用户角色/审计日志；Windows 防火墙规则需要管理员权限添加；会话存于进程内存，重启服务后需要重新登录。
9. **H.265 播放**：活动片段播放与时间段下载均**原样返回 MiBeeNvr 原始 MP4（H.265/HEVC），不转码**。浏览器对 H.265 支持不一致：不支持时 `<video>` 会报解码/格式错误，页面会显示明确中文提示并提供“下载该文件（原始 MP4，不转码）”按钮，请用本地播放器（VLC / PotPlayer 等）打开。活动片段超过 10 分钟时只截断播放前 10 分钟并提示；下载超过 10 分钟直接拒绝。原有分析后源视频用完即删策略不变。
10. **源视频用完即删的取舍**：分析成功后源视频文件立即删除，仅保留 DB 结果、缩略图、抽帧原图与标注图；因此不能二次分析或回放原片，需要保留原片时请在导入前自行备份或关闭自动分析（未分析视频不会被自动删除，但会受 1GB 上限/新导入空间校验约束）。
11. **本地 1GB 硬上限**：`data/videos/` 总量超过 `VIDEO_STORAGE_MAX_MB` 时只淘汰最旧的「已完成分析」视频源文件；正在分析/录制/下载中、未分析、失败视频不会被删除。若仍无法腾出空间，新导入/下载登记会被拒绝（400），需等待任务完成或手动处理。
12. **VPS 文件复核依赖 SSH**：删除录像后需通过本机现有 SSH 访问（与隧道相同 host/user/ssh）复核/兜底删除 VPS 录像文件；SSH 不可用时删除校验会失败并记录在任务 `errors`（`stage=vps_delete`），不会静默成功。仅允许操作 `MIBEENVR_REMOTE_STORAGE_DIR` 下的录像扩展名文件。活动扫描单块多片段已合并为一次批量 SSH 复核（残留时批量兜底删除并复核），仍逐片段立即调用 MiBeeNvr API 删除并复核 404。
13. **多片段拼接采样损耗**：300s 单块 10 个约 30s 片段 `ffmpeg -c copy` 拼接后 1fps 抽帧实测 296/300（约 1.3%，60s 2 片段为 60/60），解码总帧数与取流帧数一致（4501）；不影响活动段/覆盖结论，后续可评估逐片段抽帧再合并以消除边界丢样。
14. **并行回放未开放（老板决定暂不做）**：单通道/多通道并行需扩 VPS `port_range`、安全组端口和本机并发调度；**item 66 结论：暂不做实时/辅码流/扩端口，优先单路提速**（已落地大华 NetSDK 局域网直连 + 300s 分块流水线重叠，1h 直连扫描实测见 VERIFICATION 6.13）。`download` 模式与 `playback` 在国标链路上实测同速（约实时），不要期待 GB28181 download 加速。
15. **活动扫描流水线边界**：item 65 C 只重叠“下一块单路 fetch”与“上一块下载/删除/SSH复核/拼接/抽帧/检测/写库”，任何时刻仍只有 1 个 fetch、1 个后台 worker，不并行多通道，也不改变单路约 1× 实时取流下限（1h 预计约 65 分钟，见 6.9）；后台 worker 不持 `operation_lock`，用户播放/下载可与 worker 的 HTTP 下载/检测共存但与 fetch 互斥排队。最多 2 个已 fetch 未完成后处理的分块；进程在 fetch/下载/后处理中被强杀时，运行中分块恢复为 `failed`（不覆盖）、临时文件由 TTL 清理，但 VPS 上本次未及删除的临时录像需人工在 MiBeeNvr 清理（正常取消/失败/超时路径会自动 DELETE + SSH …
16. **大华直连的平台/设备依赖**：仅支持 Windows x64（`dhnetsdk.dll`）；需官方 `General_NetSDK_*_Win64` 包（官网下载需大华账号登录/扫码；本仓库不提交 SDK 二进制）与真实 NVR 管理员凭据；NVR 需在局域网可达且开放 SDK 端口（默认 37777）。真实 NVR 的登录、64 个通道名称读取、录像查询与 **`CLIENT_DownloadByTimeEx` 真实下载（1h 活动扫描 12 块实测，约 107–120× 实时，415.26s 完成 3600 帧扫描）已验证**（VERIFICATION 6.13）；不同 NVR 型号/固件对 `CLIENT_DownloadByTimeEx` 是否超实时、输出 DAV 格式与码流选择存在差异。未验证/不支持的场景（非 Windows、仅公网且无 WAN SDK 映射）应继续使用原有 VPS GB28181 流程或导出文件后本地导入。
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
