# 变更记录（提交记录与补齐记录）

> 文档导航：[README](../README.md) · [架构说明](ARCHITECTURE.md) · [API 文档](API_NVR_ACTIVITY_PLAYBACK.md) · [使用方式](USAGE.md) · [真实验证记录](VERIFICATION.md) · [已知限制与故障排查](TROUBLESHOOTING.md) · [变更记录](CHANGELOG.md)

本文件记录 2026-12-29 ~ 2026-12-31 期间已在 `origin/main` 的提交及对应文档/验证记录；此前缺少文档记录的 7 个提交（`cb8cc6e`、`c99bb75`、`c83f1e2`、`0d91fba`、`d572146`、`b0f4645`、`66a3d36`）在此补齐摘要；`5c9f045`/`a43a1e9`/`f5a28db` 已有对应记录（见 VERIFICATION 6.10–6.12）。

## 2026-12-29 ~ 2026-12-31 提交记录（origin/main）

| 提交 | 日期 | 摘要 | 记录/验证 |
| --- | --- | --- | --- |
| `5c9f045` | 2026-12-29 | 接入大华 NetSDK 局域网直连快速回放/下载（v2.1）：`app/dahua_netsdk.py`（`dhnetsdk.dll` ctypes）、`remux_dav_to_mp4`、`dahua_download` 任务、活动扫描 `source=dahua/auto` | VERIFICATION 6.10；USAGE 5.4.1 |
| `a43a1e9` | 2026-12-29 | 修正 README 大华新增测试用例数量说明 | VERIFICATION 6.1/6.10 |
| `cb8cc6e` | 2026-12-29 | 大华直连通道列表读取 NVR 定义的通道名称：`CLIENT_GetNewDevConfig("ChannelTitle", -1)` JSON 解析，失败回退 `CLIENT_QueryChannelName`，无名称显示 `通道 N` | `tests/test_dahua_netsdk.py` 通道名解析/回退；VERIFICATION 6.10 真实 NVR 64 通道名称 |
| `c99bb75` | 2026-12-29 | 多台大华 NVR 独立通道映射与页面切换：`DAHUA_NVR_<ID>_*`、`DahuaNetSdkPool` 按 `nvr_id` 路由/登录/映射/码流、旧 `default` 兼容、活动扫描 `nvr_id`+`dahua_channel` | `tests/test_dahua_multi_nvr.py`；VERIFICATION 6.10 “多台 NVR 验证” |
| `c83f1e2` | 2026-12-29 | 大华 NVR 网页配置页并自动写入 `.env` 热加载：`app/dahua_config_store.py` 行级原子更新（保留注释/其它键、密码只写不读、留空保持）、`GET/PUT /api/dahua/config`、`reconfigure()` | `tests/test_dahua_config_api.py`；VERIFICATION 6.10 “配置页面验证” |
| `0d91fba` | 2026-12-29 | 顶部导航重构为双层布局并优化页面视觉：品牌/状态行 + 全宽模块栏，移动端/1920 宽屏布局 | `tests/browser_smoke.mjs` 视口/移动端无溢出断言；VERIFICATION 6.10 |
| `d572146` | 2026-12-29 | 页面默认模块收敛为 8 个并新增一键安装：`UI_HIDDEN_VIEWS=gb,nvr,activity` 默认隐藏旧模块（可配置恢复）、`scripts/install.ps1`、`scripts/check_env.py`、`install.cmd` | `tests/test_ui_convergence.py`；VERIFICATION 6.11 |
| `b0f4645` | 2026-12-29 | 添加一键安装 PowerShell 脚本 `scripts/install.ps1`（venv/依赖/`.env`/模型/SDK/访问方式/防火墙提示/启动/诊断 `-Check`） | VERIFICATION 6.11 “安装验证”；`install.cmd -Check` |
| `66a3d36` | 2026-12-29 | 新增通道画面预览页并截取录像机全部通道单帧：`app/dahua_preview.py`、`POST /api/dahua/preview/capture`、`GET /api/dahua/preview/jobs/{id}`、`latest`、`image/{nvr_id}/{channel}`，单任务/单录像机限制，离线通道超时跳过 | `tests/test_dahua_preview.py`；VERIFICATION 6.10 “通道画面预览验证” |
| `f5a28db` | 2026-12-30 | 支持局域网服务端共享与管理员登录：`app/auth.py`（PBKDF2 哈希/会话/限速/CSRF/Origin）、`app/network.py`（访问方式 `.env` 保存）、访问配置页面、`scripts/reset_admin_password.py`、`scripts/configure_lan.py`、守护进程环境隔离与局域网地址提示 | `tests/test_auth_lan.py`；VERIFICATION 6.12 |

## 2026-12-31 item 72（本次）

- **大华直连通道全量映射**：`app/dahua_netsdk.py` 新增 `normalize_channel_name`（含 GBK 字节被按 UTF-8 解码成希腊字母的乱码还原，如 `涂头5F`）、`mapping_view`、`match_channel_mapping`（保留已有映射 + 按名称顺序 LCS 对齐，重名/未匹配在 `warnings`/`duplicate_names`/`unmatched_gb` 报告）、`format_channel_map`；`app/dahua_config_store.py` 新增 `save_dahua_channel_map`（只更新对应 NVR 的 `CHANNEL_MAP` 键，原子写入 `.env`，热加载）；`app/activity.py` 的 `auto` 未指定 `nvr_id` 时按配置顺序查找映射了该 `channel_id` 的 NVR，显式 `dahua_channel` 优先并允许扫描未映射通道；新增每块 `remux_sec/extract_sec/detect_sec/merge_sec` 计时。
- **接口/页面**：`GET /api/dahua/mappings`（查看每台 NVR 映射/未映射/NVR 通道名编号/重名与未匹配警告）、`POST /api/dahua/mappings/auto`（按 NVR 通道名批量补齐并保存热加载）、`PUT /api/dahua/mappings`（手动编辑保存，校验重复通道）；页面「配置 → 大华 NVR 通道映射」表格查看/编辑/批量补齐；「活动回放」新增 `大华录像机` + `大华通道号（可选，0 起始）` 选择。
- **真实 1 小时直连扫描（仅一次完整运行）**：通道 `34020000001310000001`（成品仓2 → NVR 通道 0），窗口 `2026-12-30T13:00:00Z ~ 14:00:00Z`，`source=auto` 解析为 `dahua`/`default`/通道 0，12 块 × 300s；任务 `5b99d7353ab147ef9cf92fb7de2fc400` `succeeded`，415.26s（约 6 分 55 秒），覆盖 100%，3600 帧、人形帧 0、活动段 0，下载 494,817,280B（107–120× 实时），缓存复用任务 `6a664d8ace3541cdb7549e46bfca9f62` 12/12 复用 0 拉流；实测数据与合规核对见 VERIFICATION 6.13，证据在 `D:/PI/imou-video/_tmp_verify/item72/`（不提交）。
- **文档**：README 拆分到 `docs/USAGE.md`、`docs/VERIFICATION.md`、`docs/TROUBLESHOOTING.md` 并互链；补齐上述 7 个提交记录；更正过期测试数/直连实测状态；清理空目录 `ৠ⊭翹`；条目 53/66 更正文字见下（条目归老张维护，本 bot 不直接改其名下条目）。
- **8000 端口认证环境测试收尾**：`tests/test_frontend_browser.py` 在服务已启用管理员登录且未提供 `MONITOR_ADMIN_PASSWORD` 时，先读取公开 `/api/auth/status` 判断需登录/未授权，随后 `pytest.skip` 并提示设置 `MONITOR_ADMIN_PASSWORD`（或使用隔离无密码服务 + `FRONTEND_E2E_URL`）后重跑；不读取/输出/写入真实密码。最新全量 `pytest -q` → `137 passed, 4 skipped`（0 failed）；隔离 8016 无密码服务上 `node tests/browser_smoke.mjs` 全流程通过（证据 `_tmp_verify/item72/ui_smoke_8016.json`）。

## 条目 53/66 更正（供老张粘贴到对应条目）

### item 53：历史回放 0 帧根因/修复 + 真机验证

```text
更正（2026-12-31）：此前历史回放/下载 0 帧不是应用代码缺陷，根因在 VPS MiBeeNvr 的设备侧回放/下载：SDP `t=` 使用 UNIX 时间戳且缺 `u=`，BYE 的 Call-ID 与设备侧不一致，媒体传输需 TCP passive（单端口 30000），回放片段被错误 Standalone 合并。VPS 已更新修复版 MiBeeNvr（上述项均修复，auto-INVITE=0、port_range=30000-30000、stall_watchdog=90s 未改），「NVR 已保存录像」playback/download 真机验证已成功生成录制、下载并自动删除清理（recordings total=0、VPS 无残留 mp4、30000 无连接、摄像头 recording_enabled=false）；应用侧只需保留现有流程与手动态兜底，无需再按 0 帧失败处理。详见 README/docs/VERIFICATION.md 6.3、6.5、6.8。
```

### item 66：实时/辅码流/扩端口评估结论与老板决定

```text
更正（2026-12-31）：评估结论——① 不做 GB28181 实时视频/常驻拉流（按需扫描/播放/下载即可）；② 暂不通过辅码流降码率来加速（现有 720p H.265 约 1.04 Mbps，瓶颈不在本地解码/检测，且主码流保证检测画质）；③ 暂不扩展 VPS 端口/port_range/安全组做多路并行（当前单端口 30000、auto-INVITE 关闭；并行需改 VPS 配置与安全组，未批准）。老板决定：暂不做实时/辅码流/扩端口，优先单路提速——已通过大华 NetSDK 局域网直连下载 + 300s 分块 + 流水线重叠/覆盖缓存落地（1h 直连活动扫描实测 415.26s ≈ 6 分 55 秒，见 VERIFICATION 6.13）；VPS 配置/端口/安全组保持不动。详见 docs/API_NVR_ACTIVITY_PLAYBACK.md 8.3 与 docs/VERIFICATION.md 6.13。
```
