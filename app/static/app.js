/* 监控视频分析前端：原生 JS，无外部依赖。所有动态文本都经过 esc() 转义。 */
(function () {
  "use strict";

  const state = {
    config: null,
    health: null,
    videos: [],
    tasks: [],
    gbChannels: [],
    watched: new Map(),
    pollTimer: null,
    polling: false,
    currentVideoId: null,
    currentResults: null,
    initialized: false,
    autoRefreshTimer: null,
    refreshInFlight: false,
    videosLoading: false,
    tasksLoading: false,
    videosSignature: "",
    tasksSignature: "",
    resultsLoadingKey: null,
    resultsRetryKey: "",
    autoSelected: false,
    nvrRecords: [],
    nvrQuery: null,
    storage: null,
    activity: null,
    actScanTaskId: null,
    actScanTimer: null,
    actScanSeq: 0,
    actSegments: [],
    actPlaybackId: null,
    actPlaybackTaskId: null,
    actPlaybackTimer: null,
    actPlaybackSeq: 0,
    actDownloadTaskId: null,
    actDownloadTimer: null,
    actDownloadSeq: 0,
  };

  const NVR_FALLBACK_TEXT =
    "拉取失败时的手动兜底：在 MiBeeNvr 管理界面或客户端导出该时段录像文件，" +
    "再使用上方“导入本地视频”上传/填写本地路径并勾选“导入后自动分析”；" +
    "也可在“录制片段”列表中尝试已有片段的“下载并分析”。";

  // 空闲时低频轮询；有进行中任务/分析时加快，保证新视频与分析结果无需手动刷新即可出现。
  const AUTO_REFRESH_IDLE_MS = 5000;
  const AUTO_REFRESH_ACTIVE_MS = 2000;

  const $ = (id) => document.getElementById(id);

  function esc(value) {
    return String(value === null || value === undefined ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function pad(num) {
    return String(num).padStart(2, "0");
  }

  function fmtSize(bytes) {
    const n = Number(bytes || 0);
    if (n >= 1024 * 1024 * 1024) return (n / (1024 * 1024 * 1024)).toFixed(2) + " GB";
    if (n >= 1024 * 1024) return (n / (1024 * 1024)).toFixed(1) + " MB";
    if (n >= 1024) return (n / 1024).toFixed(1) + " KB";
    return n + " B";
  }

  function fmtDuration(sec) {
    const s = Math.max(0, Number(sec || 0));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const r = Math.floor(s % 60);
    return h > 0 ? `${h}:${pad(m)}:${pad(r)}` : `${pad(m)}:${pad(r)}`;
  }

  function fmtSeconds(sec) {
    const n = Number(sec);
    if (!Number.isFinite(n)) return "-";
    return n.toFixed(1) + " 秒";
  }

  function fmtClock(sec) {
    const s = Math.max(0, Number(sec || 0));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const r = s % 60;
    const secText = r.toFixed(1).padStart(4, "0");
    return h > 0 ? `${h}:${pad(m)}:${secText}` : `${pad(m)}:${secText}`;
  }

  function fmtIso(iso) {
    if (!iso) return "-";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  }

  function fmtNum(value, digits) {
    const n = Number(value);
    if (!Number.isFinite(n)) return "-";
    return n.toFixed(digits === undefined ? 2 : digits);
  }

  function statusLabel(status) {
    return {
      imported: "待分析",
      analyzing: "分析中",
      analyzed: "已分析",
      failed: "分析失败",
      queued: "排队中",
      running: "运行中",
      succeeded: "已完成",
      cancelled: "已取消",
    }[status] || status || "未知";
  }

  function statusClass(status) {
    if (status === "succeeded" || status === "analyzed") return "pill-ok";
    if (status === "running" || status === "analyzing" || status === "queued") return "pill-info";
    if (status === "failed") return "pill-err";
    if (status === "cancelled") return "pill-warn";
    return "";
  }

  function sourceLabel(source) {
    return {
      upload: "上传",
      local_path: "本地路径",
      gb28181: "国标录制",
    }[source] || source || "-";
  }

  function toast(message, kind) {
    const box = $("toasts");
    const el = document.createElement("div");
    el.className = "toast" + (kind ? " " + kind : "");
    el.textContent = message;
    box.appendChild(el);
    setTimeout(() => {
      el.remove();
    }, kind === "error" ? 7000 : 4500);
  }

  function showTopError(message) {
    const el = $("globalAlert");
    el.textContent = message;
    el.classList.remove("hidden");
  }

  async function api(url, options) {
    const opts = Object.assign({}, options || {});
    const resp = await fetch(url, opts);
    const contentType = resp.headers.get("content-type") || "";
    let data = null;
    if (contentType.includes("application/json")) {
      data = await resp.json().catch(() => null);
    } else {
      data = await resp.text().catch(() => null);
    }
    if (!resp.ok) {
      let detail = data && typeof data === "object" ? data.detail : data;
      if (Array.isArray(detail)) {
        detail = detail.map((item) => item.msg || JSON.stringify(item)).join("；");
      } else if (detail && typeof detail === "object") {
        detail = JSON.stringify(detail);
      }
      throw new Error(detail || `请求失败（HTTP ${resp.status}）`);
    }
    return data;
  }

  // ---------------- 健康状态 / 配置 ----------------

  async function loadHealth() {
    const badgeBox = $("healthBadges");
    try {
      const health = await api("/api/health");
      state.health = health;
      const badges = [];
      badges.push({
        cls: health.status === "ok" ? "ok" : "warn",
        text: health.database && health.database.ok ? "服务正常" : "数据库异常",
        title: `版本 ${health.version}`,
      });
      if (health.ffmpeg && health.ffmpeg.available) {
        badges.push({ cls: "ok", text: "ffmpeg 可用", title: health.ffmpeg.version || "" });
      } else {
        badges.push({ cls: "bad", text: "ffmpeg 不可用", title: (health.ffmpeg && health.ffmpeg.error) || "" });
      }
      if (health.model && health.model.exists) {
        badges.push({ cls: "ok", text: "人形模型已就绪", title: health.model.path || "" });
      } else {
        badges.push({
          cls: health.model && health.model.auto_download ? "warn" : "bad",
          text: health.model && health.model.auto_download ? "模型首次分析时下载" : "模型缺失",
          title: "运行 python scripts/download_model.py 可预先下载",
        });
      }
      badges.push({
        cls: health.gb28181 && health.gb28181.configured ? "ok" : "warn",
        text: health.gb28181 && health.gb28181.configured ? "国标接口已配置" : "国标接口未配置",
        title:
          health.gb28181 && health.gb28181.message
            ? health.gb28181.message
            : health.gb28181 && health.gb28181.base_url
              ? `MiBeeNvr：${health.gb28181.base_url}`
              : "",
      });
      badgeBox.innerHTML = badges
        .map((b) => `<span class="badge ${esc(b.cls)}" title="${esc(b.title)}">${esc(b.text)}</span>`)
        .join("");
    } catch (err) {
      badgeBox.innerHTML = `<span class="badge bad">健康检查失败</span>`;
      showTopError("无法连接后端服务：" + err.message);
    }
  }

  function renderGbStatus(info) {
    const banner = $("gbBanner");
    const panel = $("gbConfigured");
    const configured = Boolean(info && info.configured);
    if (configured) {
      banner.className = "alert alert-ok";
      banner.textContent =
        `已配置 MiBeeNvr 接口：${info.base_url || "-"}。` +
        `默认录制 ${info.default_record_seconds ?? 30} 秒（最长 ${info.max_record_seconds ?? 300} 秒，落盘等待 ${info.recording_wait_sec ?? 30} 秒）。` +
        `NVR 已保存录像单次最多拉取 ${info.history_max_fetch_sec ?? 120} 秒；单路手动 INVITE/回放，用完立即 BYE；凭据只从本机 .env 读取，不会显示在页面或日志中。`;
      panel.classList.remove("hidden");
      const maxSeconds = Number(info.max_record_seconds) || 300;
      $("gbDuration").max = String(maxSeconds);
      if (!$("gbDuration").value || Number($("gbDuration").value) > maxSeconds) {
        $("gbDuration").value = String(info.default_record_seconds ?? 30);
      }
      const maxFetch = Number(info.history_max_fetch_sec) || 120;
      $("nvrLimitHint").textContent =
        `单次最多拉取所选开始时间起 ${maxFetch} 秒（超出自动截断）；单路操作，任务结束或超时后自动停止拉取，避免 VPS 长流。`;
    } else {
      const missing =
        info && Array.isArray(info.missing) && info.missing.length
          ? `（缺少：${info.missing.join(" / ")}）`
          : "";
      banner.className = "alert";
      banner.textContent =
        (info && info.message) ||
        `未配置 MiBeeNvr 接口${missing}：请在项目根目录 .env 中设置 MIBEENVR_BASE_URL / MIBEENVR_USERNAME / MIBEENVR_PASSWORD 后重启服务。本地视频导入/分析不受影响。`;
      panel.classList.add("hidden");
    }
    $("gbConfigInfo").textContent = configured
      ? `MiBeeNvr：${info.base_url || "-"} · 单路手动取流 · 录制默认 ${info.default_record_seconds ?? 30} 秒`
      : "";
  }

  async function loadConfig() {
    const config = await api("/api/config");
    state.config = config;
    const d = config.defaults || {};
    if (!state.initialized) {
      $("optFps").value = d.frame_fps;
      $("optConf").value = d.confidence_threshold;
      $("optMaxFrames").value = d.max_frames;
      const sizes = config.allowed_model_input_sizes || [640];
      $("optInputSize").innerHTML = sizes
        .map((size) => `<option value="${esc(size)}"${size === d.model_input_size ? " selected" : ""}>${esc(size)} × ${esc(size)}</option>`)
        .join("");
      $("analysisHint").textContent =
        `默认按 ${d.frame_fps} fps 抽帧，最大 ${d.max_frames} 帧；本地 CPU 推理 YOLO11n ONNX，只保留 COCO person（人形）类别。` +
        "官方模型的输入尺寸是动态的，可选 320 / 416 / 512 / 640（640 精度更高，320 更快）。" +
        `分析成功后自动删除源视频（本地 data/videos 总量上限 ${d.video_storage_max_mb ?? 1024} MB），检测结果/缩略图/抽帧/标注图保留。`;
      const gb = config.gb28181 || {};
      $("gbDuration").value = String(gb.default_record_seconds ?? 30);
      state.initialized = true;
    }
    const roots = (config.import_allowed_roots || []).join("、");
    $("importHint").textContent =
      `允许的本地导入目录：${roots}。上传/导入会把文件复制到 data/videos；单文件上限 ${d.max_upload_mb} MB；` +
      `本地源视频总量上限 ${d.video_storage_max_mb ?? 1024} MB，超限时自动删除最旧的已完成分析视频源文件。`;
    renderGbStatus(config.gb28181 || {});
    renderActivityConfig(config);
  }

  async function loadStorage() {
    try {
      const info = await api("/api/storage");
      state.storage = info;
      const el = $("storageUsage");
      if (!el) return;
      const used = fmtSize(info.used_bytes);
      const limit = fmtSize(info.limit_bytes);
      const percent = Number(info.usage_percent || 0).toFixed(1);
      el.textContent =
        `本地视频存储：${used} / ${limit}（上限 ${info.limit_mb ?? 1024} MB，${percent}%）` +
        (info.over_limit ? " · 已超限" : "") +
        "；分析完成后自动删除源视频";
      el.style.color = info.over_limit ? "var(--err)" : "";
    } catch (err) {
      const el = $("storageUsage");
      if (el) el.textContent = "本地视频存储：获取失败";
    }
  }

  async function refreshGbStatus() {
    try {
      const info = await api("/api/gb28181/status");
      if (state.config) state.config.gb28181 = info;
      renderGbStatus(info);
      await loadHealth();
      if (info.configured) {
        await loadGbChannels();
      }
      toast("国标接口状态已刷新", "ok");
    } catch (err) {
      toast("刷新国标状态失败：" + err.message, "error");
    }
  }

  // ---------------- GB28181 国标取流 / 录制 ----------------

  function setGbResult(html, kind) {
    const box = $("gbResult");
    const cls = kind === "ok" ? "alert-ok" : kind === "error" ? "alert-error" : "alert-info";
    box.className = "alert " + cls;
    box.innerHTML = html;
    box.classList.remove("hidden");
  }

  function selectedGbChannel() {
    const select = $("gbChannel");
    const channelId = select.value;
    if (!channelId) throw new Error("请先点击“刷新设备与通道”并选择通道");
    const channel = state.gbChannels.find((item) => String(item.id) === String(channelId));
    const label = channel
      ? `${channel.name || channel.id}（${channel.id}，${channel.device_name || channel.device_id || "设备"}）`
      : channelId;
    return { channelId, label };
  }

  async function loadGbChannels() {
    const button = $("loadGbChannels");
    const hint = $("gbChannelsHint");
    button.disabled = true;
    hint.textContent = "正在读取 MiBeeNvr 设备与通道列表…";
    try {
      const data = await api("/api/gb28181/channels");
      state.gbChannels = data.channels || [];
      const select = $("gbChannel");
      const previous = select.value;
      if (!state.gbChannels.length) {
        select.innerHTML = `<option value="">未获取到通道</option>`;
        hint.textContent = "MiBeeNvr 返回 0 个通道，请确认设备已注册在线。";
        $("gbRecordsWrap").classList.add("hidden");
        syncActivityChannels();
        return;
      }
      select.innerHTML = state.gbChannels
        .map((ch) => {
          const device = ch.device_name || ch.device_id || "设备";
          const status = ch.status ? ` · ${ch.status}` : "";
          return `<option value="${esc(ch.id)}">${esc(ch.name || ch.id)}（${esc(ch.id)}）· ${esc(device)}${esc(status)}</option>`;
        })
        .join("");
      if (previous && state.gbChannels.some((ch) => String(ch.id) === String(previous))) {
        select.value = previous;
      }
      const deviceCount = (data.devices || []).length;
      hint.textContent = `已获取 ${deviceCount} 台设备、${state.gbChannels.length} 个通道。默认只单路 INVITE，录完立即 BYE。`;
      syncActivityChannels();
      await loadGbRecords();
    } catch (err) {
      state.gbChannels = [];
      $("gbChannel").innerHTML = `<option value="">通道加载失败</option>`;
      hint.textContent = "获取通道失败：" + err.message;
      setGbResult(`获取设备/通道失败：${esc(err.message)}`, "error");
      toast("获取国标通道失败：" + err.message, "error");
      syncActivityChannels();
    } finally {
      button.disabled = false;
    }
  }

  function renderGbRecords(data) {
    const wrap = $("gbRecordsWrap");
    const body = $("gbRecordsBody");
    const records = data.recordings || [];
    $("gbRecordsCount").textContent =
      `共 ${data.total ?? records.length} 条` + ((data.channel_name || data.channel_id) ? ` · ${data.channel_name || data.channel_id}` : "");
    wrap.classList.remove("hidden");
    if (!records.length) {
      body.innerHTML = `<tr><td colspan="8" class="hint">该通道暂无录制片段。可使用上方“录制并分析”生成新片段。</td></tr>`;
      return;
    }
    body.innerHTML = records
      .map((rec) => {
        return `<tr>
          <td>${esc(rec.id)}</td>
          <td>${esc(fmtIso(rec.started_at))}</td>
          <td>${esc(fmtIso(rec.ended_at))}</td>
          <td>${esc(fmtSeconds(rec.duration))}</td>
          <td>${esc(fmtSize(rec.file_size))}</td>
          <td>${esc(rec.format || "-")}</td>
          <td>${esc(rec.merge_status || "-")}</td>
          <td><button class="btn btn-sm" type="button" data-action="import-recording" data-recording-id="${esc(rec.id)}">下载并分析</button></td>
        </tr>`;
      })
      .join("");
  }

  async function loadGbRecords() {
    let channel;
    try {
      channel = selectedGbChannel();
    } catch (err) {
      $("gbRecordsWrap").classList.add("hidden");
      return;
    }
    const button = $("gbRefreshRecords");
    button.disabled = true;
    try {
      const data = await api(
        `/api/gb28181/channels/${encodeURIComponent(channel.channelId)}/recordings?limit=20`
      );
      renderGbRecords(data);
    } catch (err) {
      setGbResult(`查询录制列表失败：${esc(err.message)}`, "error");
      toast("查询录制列表失败：" + err.message, "error");
    } finally {
      button.disabled = false;
    }
  }

  // ---------------- NVR 已保存录像（设备历史录像查询 / 拉取） ----------------

  function toLocalInputValue(date) {
    const d = date instanceof Date ? date : new Date(date);
    return (
      `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}` +
      `T${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
    );
  }

  function resetNvrRange() {
    const end = new Date();
    end.setMilliseconds(0);
    const start = new Date(end.getTime() - 24 * 3600 * 1000);
    $("nvrStart").value = toLocalInputValue(start);
    $("nvrEnd").value = toLocalInputValue(end);
  }

  function initNvrHistoryDefaults() {
    if (!$("nvrStart").value || !$("nvrEnd").value) {
      resetNvrRange();
    }
    $("nvrFallbackText").textContent = NVR_FALLBACK_TEXT;
  }

  function nvrIsoFromInput(id, label) {
    const raw = $(id).value;
    if (!raw) throw new Error(`${label}不能为空`);
    const date = new Date(raw);
    if (Number.isNaN(date.getTime())) throw new Error(`${label}格式无效`);
    return date.toISOString();
  }

  function setNvrResult(html, kind) {
    const box = $("nvrResult");
    const cls = kind === "ok" ? "alert-ok" : kind === "error" ? "alert-error" : "alert-info";
    box.className = "alert " + cls;
    box.innerHTML = html;
    box.classList.remove("hidden");
  }

  function showNvrFallback(detail) {
    const box = $("nvrFallback");
    const text = $("nvrFallbackText");
    if (detail) {
      // 后端任务错误里已附手动兜底说明；这里只保留首段错误原因，避免重复整段兜底文案。
      const reason = String(detail).replace(/如需继续分析[\s\S]*$/, "").trim();
      text.innerHTML = `拉取失败：<strong>${esc(reason || detail)}</strong><br>${esc(NVR_FALLBACK_TEXT)}`;
    } else {
      text.textContent = NVR_FALLBACK_TEXT;
    }
    box.classList.remove("hidden");
  }

  function hideNvrFallback() {
    $("nvrFallback").classList.add("hidden");
    $("nvrFallbackText").textContent = NVR_FALLBACK_TEXT;
  }

  function resetNvrResults() {
    state.nvrRecords = [];
    state.nvrQuery = null;
    $("nvrRecordsWrap").classList.add("hidden");
    $("nvrRecordsBody").innerHTML = "";
    $("nvrRecordsCount").textContent = "";
    $("nvrResult").classList.add("hidden");
    $("nvrResult").innerHTML = "";
    hideNvrFallback();
  }

  function renderNvrRecords(data, channel) {
    const records = Array.isArray(data.records) ? data.records : [];
    state.nvrRecords = records;
    state.nvrQuery = {
      channelId: channel.channelId,
      startIso: data.start,
      endIso: data.end,
    };
    const wrap = $("nvrRecordsWrap");
    const body = $("nvrRecordsBody");
    const channelName = data.channel_name || channel.label || channel.channelId;
    $("nvrRecordsCount").textContent =
      `共 ${data.count ?? records.length} 段 · ${channelName}` +
      ` · ${fmtIso(data.start)} ~ ${fmtIso(data.end)}`;
    wrap.classList.remove("hidden");
    if (!records.length) {
      body.innerHTML = `<tr><td colspan="6" class="hint">该时间范围内未查询到 NVR 已保存录像。可调整起止时间后重试；也可从 MiBeeNvr 或客户端导出该时段文件后使用“导入本地视频”。</td></tr>`;
      return;
    }
    body.innerHTML = records
      .map((rec, index) => {
        return `<tr>
          <td>${index + 1}</td>
          <td>${esc(rec.name || "-")}</td>
          <td>${esc(fmtIso(rec.start_time))}</td>
          <td>${esc(fmtIso(rec.end_time))}</td>
          <td>${esc(fmtSeconds(rec.duration_sec))}</td>
          <td><button class="btn btn-sm btn-primary" type="button" data-action="fetch-nvr" data-index="${index}">拉取并分析</button></td>
        </tr>`;
      })
      .join("");
  }

  async function queryNvrRecords() {
    let channel;
    let startIso;
    let endIso;
    try {
      channel = selectedGbChannel();
      startIso = nvrIsoFromInput("nvrStart", "开始时间");
      endIso = nvrIsoFromInput("nvrEnd", "结束时间");
      const startMs = Date.parse(startIso);
      const endMs = Date.parse(endIso);
      if (endMs <= startMs) throw new Error("结束时间必须晚于开始时间");
      if (endMs - startMs > 7 * 24 * 3600 * 1000) {
        throw new Error("查询时间范围不能超过 7 天");
      }
    } catch (err) {
      setNvrResult(`查询参数错误：${esc(err.message)}`, "error");
      toast(err.message, "error");
      return;
    }
    const button = $("nvrQuery");
    const originalText = button.textContent;
    button.disabled = true;
    button.textContent = "查询中…";
    hideNvrFallback();
    setNvrResult(`正在查询 NVR 已保存录像：${esc(channel.label)}…`, "info");
    try {
      const data = await api(
        `/api/gb28181/channels/${encodeURIComponent(channel.channelId)}/records` +
          `?start=${encodeURIComponent(startIso)}&end=${encodeURIComponent(endIso)}`
      );
      renderNvrRecords(data, channel);
      if (!(data.records || []).length) {
        setNvrResult(
          `该时间范围内未查询到 NVR 录像：${esc(channel.label)}` +
            `（${esc(fmtIso(data.start))} ~ ${esc(fmtIso(data.end))}）。` +
            "可能设备未在该时段录像，请调整时间重试；也可从 MiBeeNvr 或客户端导出后使用“导入本地视频”。",
          "info"
        );
      } else {
        setNvrResult(
          `查询成功：共 ${esc(data.count ?? data.records.length)} 段 NVR 录像（${esc(fmtIso(data.start))} ~ ${esc(fmtIso(data.end))}）。` +
            "选择一段点击“拉取并分析”。",
          "ok"
        );
      }
    } catch (err) {
      state.nvrRecords = [];
      state.nvrQuery = null;
      $("nvrRecordsWrap").classList.add("hidden");
      $("nvrRecordsBody").innerHTML = "";
      $("nvrRecordsCount").textContent = "";
      setNvrResult(`查询 NVR 已保存录像失败：${esc(err.message)}`, "error");
      showNvrFallback(err.message);
      toast("查询 NVR 录像失败：" + err.message, "error");
    } finally {
      button.disabled = false;
      button.textContent = originalText;
    }
  }

  async function fetchNvrRecord(index, button) {
    const rec = (state.nvrRecords || [])[index];
    if (!rec) {
      toast("请先查询 NVR 录像并选择一段", "error");
      return;
    }
    let channel;
    let options;
    let startIso;
    let endIso;
    let mode;
    try {
      channel = selectedGbChannel();
      options = analysisOptions();
      const recStart = Date.parse(rec.start_time);
      const recEnd = Date.parse(rec.end_time);
      if (!Number.isFinite(recStart) || !Number.isFinite(recEnd) || recEnd <= recStart) {
        throw new Error("该录像片段时间无效，无法拉取");
      }
      let startMs = recStart;
      let endMs = recEnd;
      const q = state.nvrQuery;
      if (q && q.channelId === channel.channelId) {
        const qStart = Date.parse(q.startIso);
        const qEnd = Date.parse(q.endIso);
        const interStart = Math.max(recStart, qStart);
        const interEnd = Math.min(recEnd, qEnd);
        if (Number.isFinite(interStart) && Number.isFinite(interEnd) && interEnd > interStart) {
          startMs = interStart;
          endMs = interEnd;
        }
      }
      startIso = new Date(startMs).toISOString();
      endIso = new Date(endMs).toISOString();
      mode = $("nvrMode").value;
    } catch (err) {
      toast(err.message, "error");
      return;
    }
    if (button) button.disabled = true;
    const modeLabel = mode === "download" ? "下载" : "回放";
    hideNvrFallback();
    setNvrResult(
      `正在提交 NVR 历史录像拉取任务：${esc(channel.label)}（${esc(fmtIso(startIso))} ~ ${esc(fmtIso(endIso))}，${esc(modeLabel)}）…`,
      "info"
    );
    try {
      const payload = Object.assign({}, options, {
        start: startIso,
        end: endIso,
        mode: mode,
        auto_analyze: $("nvrAutoAnalyze").checked,
      });
      const data = await api(
        `/api/gb28181/channels/${encodeURIComponent(channel.channelId)}/records/fetch`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        }
      );
      toast("NVR 历史录像拉取任务已提交", "ok");
      setNvrResult(
        `已提交 NVR 历史录像${esc(modeLabel)}任务：${esc(channel.label)}。单路拉取结束后会自动下载导入并进入现有人形检测流水线，进度见下方“任务状态与结果”。` +
          "若设备侧 0 帧/BYE 或超时，会自动停止拉取并给出明确错误与手动兜底。",
        "info"
      );
      watchTask(data.task_id, `NVR 历史录像：${channel.label}`, (task) => {
        loadVideos();
        loadTasks();
        loadHealth();
        loadGbRecords();
        if (task.status === "succeeded") {
          const result = task.result || {};
          const videos = result.videos || [];
          const errors = result.errors || [];
          const first = videos.find((item) => item.analysis_id) || videos[0] || {};
          let detail = `NVR 历史录像${modeLabel}完成：生成 ${videos.length} 个视频片段`;
          if (result.fetch_clamped) {
            detail += `（请求范围超过单次上限，实际拉取 ${fmtIso(result.fetch_start)} ~ ${fmtIso(result.fetch_end)}）`;
          }
          if (errors.length) {
            detail += `；失败 ${errors.length} 项（${errors[0].message || "未知错误"}）`;
          }
          if (first.analysis_id && first.video_id) {
            setNvrResult(
              `${esc(detail)}。已展示视频 #${esc(first.video_id)} 的检测结果。`,
              errors.length ? "error" : "ok"
            );
            toast("NVR 历史录像拉取与人形分析完成", "ok");
            loadResults(first.video_id, $("onlyPerson").checked);
          } else if (first.video_id) {
            setNvrResult(
              `${esc(detail)}。视频 #${esc(first.video_id)} 已导入（未自动分析），可在视频列表点击“分析”。`,
              errors.length ? "error" : "ok"
            );
            toast("NVR 历史录像已拉取并导入", "ok");
          } else {
            setNvrResult(esc(detail), "ok");
          }
        } else {
          const message = task.error || task.message || "未知错误";
          const shown = message.startsWith("NVR 历史录像")
            ? message
            : `NVR 历史录像${modeLabel}失败：${message}`;
          setNvrResult(esc(shown), "error");
          showNvrFallback(message);
          toast("NVR 历史录像拉取失败：" + message, "error");
        }
      });
    } catch (err) {
      setNvrResult(`提交 NVR 历史录像拉取失败：${esc(err.message)}`, "error");
      showNvrFallback(err.message);
      toast("提交 NVR 历史录像拉取失败：" + err.message, "error");
    } finally {
      if (button) button.disabled = false;
    }
  }

  function gbDurationValue() {
    const raw = Number($("gbDuration").value);
    const maxSeconds = Number((state.config && state.config.gb28181 && state.config.gb28181.max_record_seconds) || 300);
    if (!Number.isInteger(raw) || raw < 1 || raw > maxSeconds) {
      throw new Error(`录制时长必须是 1 到 ${maxSeconds} 之间的整数秒`);
    }
    return raw;
  }

  async function startGbCapture() {
    let channel;
    let duration;
    let options;
    try {
      channel = selectedGbChannel();
      duration = gbDurationValue();
      options = analysisOptions();
    } catch (err) {
      toast(err.message, "error");
      return;
    }
    const button = $("gbCapture");
    button.disabled = true;
    try {
      const payload = Object.assign({}, options, {
        duration_sec: duration,
        auto_analyze: $("gbAutoAnalyze").checked,
      });
      const data = await api(
        `/api/gb28181/channels/${encodeURIComponent(channel.channelId)}/capture`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        }
      );
      toast("国标录制任务已提交", "ok");
      setGbResult(
        `已提交单路录制任务：${esc(channel.label)}，录制 ${esc(duration)} 秒；完成后自动 BYE、恢复录制关闭、下载导入并分析。进度见下方“任务状态与结果”。`,
        "info"
      );
      watchTask(data.task_id, `国标录制：${channel.label}（${duration}s）`, (task) => {
        loadVideos();
        loadTasks();
        loadHealth();
        loadGbRecords();
        if (task.status === "succeeded") {
          const result = task.result || {};
          const videos = result.videos || [];
          const errors = result.errors || [];
          const first = videos.find((item) => item.analysis_id) || videos[0] || {};
          let detail = `录制并处理完成：生成 ${videos.length} 个视频片段`;
          if (errors.length) detail += `，失败 ${errors.length} 项（${errors[0].message || "未知错误"}）`;
          if (first.analysis_id && first.video_id) {
            setGbResult(
              `${esc(detail)}。已展示视频 #${esc(first.video_id)} 的检测结果。`,
              errors.length ? "error" : "ok"
            );
            toast("国标录制与人形分析完成", "ok");
            loadResults(first.video_id, $("onlyPerson").checked);
          } else if (first.video_id) {
            setGbResult(
              `${esc(detail)}。视频 #${esc(first.video_id)} 已导入（未自动分析），可在视频列表点击“分析”。`,
              errors.length ? "error" : "ok"
            );
            toast("国标录像已下载并导入", "ok");
          } else {
            setGbResult(esc(detail), "ok");
          }
        } else {
          const message = task.error || task.message || "未知错误";
          setGbResult(`国标录制失败：${esc(message)}`, "error");
          toast("国标录制失败：" + message, "error");
        }
      });
    } catch (err) {
      setGbResult(`提交国标录制失败：${esc(err.message)}`, "error");
      toast("提交国标录制失败：" + err.message, "error");
    } finally {
      button.disabled = false;
    }
  }

  async function manualGbInvite() {
    let channel;
    try {
      channel = selectedGbChannel();
    } catch (err) {
      toast(err.message, "error");
      return;
    }
    const button = $("gbInvite");
    button.disabled = true;
    try {
      const data = await api(
        `/api/gb28181/channels/${encodeURIComponent(channel.channelId)}/invite`,
        { method: "POST" }
      );
      setGbResult(
        `已发送手动 INVITE（单路）：${esc(channel.label)}，状态 ${esc(data.status || "invite_sent")}。` +
          "若不再需要，请立即点击“手动 BYE”停止取流。",
        "info"
      );
      toast("已发送单路 INVITE", "ok");
    } catch (err) {
      setGbResult(`发送 INVITE 失败：${esc(err.message)}`, "error");
      toast("发送 INVITE 失败：" + err.message, "error");
    } finally {
      button.disabled = false;
    }
  }

  async function manualGbBye() {
    let channel;
    try {
      channel = selectedGbChannel();
    } catch (err) {
      toast(err.message, "error");
      return;
    }
    const button = $("gbBye");
    button.disabled = true;
    try {
      const data = await api(
        `/api/gb28181/channels/${encodeURIComponent(channel.channelId)}/bye`,
        { method: "POST" }
      );
      setGbResult(
        `已发送 BYE：${esc(channel.label)}，状态 ${esc(data.status || "bye_sent")}。`,
        "ok"
      );
      toast("已发送 BYE", "ok");
      loadGbRecords();
    } catch (err) {
      setGbResult(`发送 BYE 失败：${esc(err.message)}`, "error");
      toast("发送 BYE 失败：" + err.message, "error");
    } finally {
      button.disabled = false;
    }
  }

  async function importGbRecording(recordingId, button) {
    let channel;
    let options;
    try {
      channel = selectedGbChannel();
      options = analysisOptions();
    } catch (err) {
      toast(err.message, "error");
      return;
    }
    if (button) button.disabled = true;
    try {
      const payload = Object.assign({}, options, {
        auto_analyze: $("gbAutoAnalyze").checked,
      });
      const data = await api(
        `/api/gb28181/channels/${encodeURIComponent(channel.channelId)}/recordings/${encodeURIComponent(recordingId)}/import`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        }
      );
      toast("录像下载导入任务已提交", "ok");
      setGbResult(
        `已提交录制片段下载导入：${esc(recordingId)}，下载后自动进入分析流水线…`,
        "info"
      );
      watchTask(data.task_id, `国标录像导入：${String(recordingId).slice(-10)}`, (task) => {
        loadVideos();
        loadTasks();
        loadGbRecords();
        if (task.status === "succeeded") {
          const result = task.result || {};
          const first = (result.videos || [])[0] || {};
          if (first.analysis_id && first.video_id) {
            setGbResult(
              `下载并分析完成：视频 #${esc(first.video_id)}，分析 #${esc(first.analysis_id)}。`,
              "ok"
            );
            toast("国标录像下载并分析完成", "ok");
            loadResults(first.video_id, $("onlyPerson").checked);
          } else if (first.video_id) {
            setGbResult(`下载并导入完成：视频 #${esc(first.video_id)}（未自动分析）。`, "ok");
          } else {
            setGbResult("任务完成但未返回视频信息。", "error");
          }
        } else {
          const message = task.error || task.message || "未知错误";
          setGbResult(`下载导入失败：${esc(message)}`, "error");
          toast("下载导入失败：" + message, "error");
        }
      });
    } catch (err) {
      setGbResult(`提交下载导入失败：${esc(err.message)}`, "error");
      toast("提交下载导入失败：" + err.message, "error");
    } finally {
      if (button) button.disabled = false;
    }
  }

  // ---------------- 人形活动索引 / 播放 / 下载 ----------------

  function toIsoFromInput(id, label) {
    const raw = $(id).value;
    if (!raw) throw new Error(`${label}不能为空`);
    const date = new Date(raw);
    if (Number.isNaN(date.getTime())) throw new Error(`${label}格式无效`);
    return date.toISOString();
  }

  function actLimits() {
    const cfg = (state.config && state.config.activity) || state.activity || {};
    return {
      sampleFps: Number(cfg.sample_fps ?? 1),
      mergeGap: Number(cfg.merge_gap_sec ?? 30),
      chunkSec: Number(cfg.chunk_sec ?? 60),
      scanMaxHours: Number(cfg.scan_max_hours ?? 24),
      scanMaxSec: Number(cfg.scan_max_sec ?? (cfg.scan_max_hours ?? 24) * 3600),
      playbackMaxSec: Number(cfg.playback_max_sec ?? 600),
      playbackTtlSec: Number(cfg.playback_ttl_sec ?? 300),
      downloadMaxSec: Number(cfg.download_max_sec ?? 600),
      downloadMaxMb: Number(cfg.download_max_mb ?? 200),
      downloadTtlSec: Number(cfg.download_ttl_sec ?? 600),
    };
  }

  function renderActivityConfig(config) {
    if (!$("actBanner")) return;
    const cfg = (config && config.activity) || {};
    state.activity = cfg;
    const lim = actLimits();
    const gb = (config && config.gb28181) || {};
    const banner = $("actBanner");
    if (gb.configured === false) {
      banner.className = "alert alert-error";
      banner.textContent =
        "未配置 MiBeeNvr 国标接口：无法扫描/播放/下载。请在本机 .env 配置 MIBEENVR_* 后重启服务（所有视频流量只走 VPS MiBeeNvr 国标平台，不调用乐橙云）。";
    } else {
      banner.className = "alert alert-ok";
      banner.textContent =
        `MiBeeNvr 国标接口已配置（${gb.base_url || "http://127.0.0.1:19090"}）；` +
        "所有视频流量只走 VPS 47.116.199.150 的 MiBeeNvr 国标平台（SSH 隧道 127.0.0.1:19090），不调用乐橙云。";
    }
    if ($("actLimitsHint")) {
      $("actLimitsHint").textContent =
        `单次扫描最多 ${lim.scanMaxHours} 小时；固定 ${lim.sampleFps} fps 采样，相邻检出 ≤${lim.mergeGap} 秒合并；` +
        `按 ≤${lim.chunkSec} 秒分块串行拉流；已完成分块复用缓存，可断点续扫。`;
    }
    if ($("actDlLimits")) {
      $("actDlLimits").textContent =
        `单次播放/下载最长 ${Math.round(lim.playbackMaxSec / 60)} 分钟（${lim.playbackMaxSec} 秒），文件大小上限 ${lim.downloadMaxMb} MB；` +
        `原始 MP4（H.265）不转码；临时文件闲置 ${lim.playbackTtlSec}/${lim.downloadTtlSec} 秒自动清理；超出上限会给出中文错误提示。`;
    }
    if ($("actTrafficNote")) {
      $("actTrafficNote").textContent =
        `所有视频流量只经 VPS 47.116.199.150 的 MiBeeNvr 国标平台（SSH 隧道 127.0.0.1:19090），不调用乐橙云；` +
        `固定 ${lim.sampleFps} fps 采样，相邻检出 ≤${lim.mergeGap} 秒合并为同一段。`;
    }
  }

  function resetActivityScanRange() {
    const end = new Date();
    end.setMilliseconds(0);
    const start = new Date(end.getTime() - 3600 * 1000);
    $("actStart").value = toLocalInputValue(start);
    $("actEnd").value = toLocalInputValue(end);
  }

  function resetActivityDownloadRange() {
    const end = new Date();
    end.setMilliseconds(0);
    const start = new Date(end.getTime() - 600 * 1000);
    $("actDlStart").value = toLocalInputValue(start);
    $("actDlEnd").value = toLocalInputValue(end);
  }

  function initActivityDefaults() {
    if (!$("actStart").value || !$("actEnd").value) resetActivityScanRange();
    if (!$("actDlStart").value || !$("actDlEnd").value) resetActivityDownloadRange();
  }

  function syncActivityChannels() {
    const select = $("actChannel");
    if (!select) return;
    const previous = select.value;
    if (!state.gbChannels.length) {
      select.innerHTML = `<option value="">未获取到通道（请先在上方刷新设备与通道）</option>`;
      return;
    }
    select.innerHTML = state.gbChannels
      .map((ch) => `<option value="${esc(ch.id)}">${esc(ch.name || ch.id)}（${esc(ch.id)}）</option>`)
      .join("");
    if (previous && state.gbChannels.some((ch) => String(ch.id) === String(previous))) {
      select.value = previous;
    }
  }

  function selectedActivityChannel() {
    const select = $("actChannel");
    const channelId = select.value;
    if (!channelId) throw new Error("请先在上方刷新设备与通道，并在本区块选择通道");
    const channel = state.gbChannels.find((item) => String(item.id) === String(channelId));
    return {
      channelId,
      label: channel ? `${channel.name || channel.id}（${channel.id}）` : channelId,
    };
  }

  function showActAlert(id, text, kind) {
    const box = $(id);
    if (!box) return;
    box.className =
      "alert " + (kind === "ok" ? "alert-ok" : kind === "error" ? "alert-error" : "alert-info");
    box.textContent = text;
    box.classList.remove("hidden");
  }

  function setActProgress(percent, text) {
    const wrap = $("actProgressWrap");
    if (!wrap) return;
    wrap.classList.remove("hidden");
    const value = Math.max(0, Math.min(100, Number(percent || 0)));
    $("actProgressBar").style.width = value.toFixed(1) + "%";
    $("actProgressText").textContent = text || "";
  }

  function stopActScanPoll() {
    if (state.actScanTimer) {
      clearTimeout(state.actScanTimer);
      state.actScanTimer = null;
    }
  }

  async function startActivityScan() {
    let channel;
    let startIso;
    let endIso;
    try {
      channel = selectedActivityChannel();
      startIso = toIsoFromInput("actStart", "扫描开始时间");
      endIso = toIsoFromInput("actEnd", "扫描结束时间");
      const duration = (Date.parse(endIso) - Date.parse(startIso)) / 1000;
      if (!(duration > 0)) throw new Error("扫描结束时间必须晚于开始时间");
      const lim = actLimits();
      if (duration > lim.scanMaxSec) {
        throw new Error(
          `单次扫描最多 ${lim.scanMaxHours} 小时（当前 ${(duration / 3600).toFixed(1)} 小时），请缩小时间范围后分多次扫描`
        );
      }
    } catch (err) {
      showActAlert("actScanStatus", err.message, "error");
      toast(err.message, "error");
      return;
    }
    stopActScanPoll();
    state.actScanSeq += 1;
    const seq = state.actScanSeq;
    const button = $("actScan");
    button.disabled = true;
    $("actScanCancel").classList.remove("hidden");
    $("actSegmentsWrap").classList.add("hidden");
    setActProgress(1, "正在提交扫描任务…");
    showActAlert("actScanStatus", `正在扫描：${channel.label}（${fmtIso(startIso)} ~ ${fmtIso(endIso)}）…`, "info");
    try {
      const data = await api("/api/activity/scans", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ channel_id: channel.channelId, start: startIso, end: endIso }),
      });
      if (seq !== state.actScanSeq) return;
      state.actScanTaskId = data.task_id;
      setActProgress(Number(data.task && data.task.progress) || 0, "扫描任务已提交，等待开始…");
      pollActivityScan(data.task_id, seq);
    } catch (err) {
      if (seq !== state.actScanSeq) return;
      state.actScanTaskId = null;
      button.disabled = false;
      $("actScanCancel").classList.add("hidden");
      showActAlert("actScanStatus", `提交扫描失败：${err.message}`, "error");
      toast("提交扫描失败：" + err.message, "error");
    }
  }

  async function pollActivityScan(taskId, seq) {
    if (seq !== state.actScanSeq || state.actScanTaskId !== taskId) return;
    try {
      const data = await api(`/api/activity/scans/${encodeURIComponent(taskId)}`);
      if (seq !== state.actScanSeq) return;
      const task = data.task || {};
      const progress = Math.max(0, Math.min(100, Number(data.progress ?? task.progress ?? 0)));
      const chunks = data.chunks || [];
      const done = chunks.filter((c) => ["succeeded", "failed", "cancelled"].includes(c.status)).length;
      const reused = chunks.filter((c) => c.reused).length;
      const cov = data.coverage
        ? `；覆盖 ${data.coverage.covered_percent}%（${fmtSeconds(data.coverage.covered_seconds)}）`
        : "";
      setActProgress(
        progress,
        `${task.message || "扫描中…"}（分块已完成 ${done}/${chunks.length || "?"}，复用 ${reused}${cov}）`
      );
      if (["succeeded", "failed", "cancelled"].includes(task.status)) {
        finishActivityScan(task, data);
        return;
      }
      state.actScanTimer = setTimeout(() => pollActivityScan(taskId, seq), 1000);
    } catch (err) {
      if (seq !== state.actScanSeq) return;
      finishActivityScan({ status: "failed", error: err.message, message: err.message }, null);
    }
  }

  function finishActivityScan(task, data) {
    stopActScanPoll();
    state.actScanTaskId = null;
    if ($("actScanCancel")) $("actScanCancel").classList.add("hidden");
    if ($("actScan")) $("actScan").disabled = false;
    if (task.status === "succeeded") {
      showActAlert("actScanStatus", `扫描完成：${task.message || ""}`, "ok");
      if (data && data.coverage) {
        setActProgress(
          100,
          `已扫描覆盖 ${data.coverage.covered_percent}%（${fmtSeconds(data.coverage.covered_seconds)} / ${fmtSeconds(data.coverage.total_seconds)}）`
        );
      }
      loadActivitySegments();
    } else if (task.status === "cancelled") {
      showActAlert("actScanStatus", `扫描已取消：${task.message || task.error || "用户取消"}`, "info");
      loadActivitySegments();
    } else {
      const message = task.error || task.message || "未知错误";
      showActAlert("actScanStatus", `扫描失败：${message}`, "error");
      toast("人形活动扫描失败：" + message, "error");
      loadActivitySegments();
    }
  }

  async function cancelActivityScan() {
    const taskId = state.actScanTaskId;
    if (!taskId) {
      toast("当前没有进行中的扫描任务", "error");
      return;
    }
    try {
      const data = await api(`/api/activity/scans/${encodeURIComponent(taskId)}/cancel`, {
        method: "POST",
      });
      showActAlert("actScanStatus", data.message || "已请求取消扫描…", "info");
    } catch (err) {
      showActAlert("actScanStatus", `取消扫描失败：${err.message}`, "error");
    }
  }

  function renderActivitySegments(data, channel) {
    const segments = Array.isArray(data.segments) ? data.segments : [];
    state.actSegments = segments;
    const wrap = $("actSegmentsWrap");
    const body = $("actSegmentsBody");
    wrap.classList.remove("hidden");
    const cov = data.coverage || {};
    $("actSegmentsCount").textContent =
      `共 ${data.count ?? segments.length} 段 · ${channel.label} · ${fmtIso(data.start)} ~ ${fmtIso(data.end)}` +
      ` · 已覆盖 ${cov.covered_percent ?? 0}%（${fmtSeconds(cov.covered_seconds ?? 0)}）`;
    if (!segments.length) {
      body.innerHTML = `<tr><td colspan="9" class="hint">该时间范围内没有已索引的人形活动时间段。可点击“扫描所选时间段人形活动”生成索引；扫描按需拉取 NVR 录像并复用已完成分块。</td></tr>`;
      return;
    }
    body.innerHTML = segments
      .map((seg, index) => {
        return `<tr>
          <td>${esc(fmtIso(seg.start_time))}</td>
          <td>${esc(fmtIso(seg.end_time))}</td>
          <td>${esc(fmtSeconds(seg.duration_sec))}</td>
          <td>${esc(seg.max_persons)}</td>
          <td>${esc(fmtNum(seg.avg_persons, 1))}</td>
          <td>${esc(fmtNum(seg.max_confidence, 2))}</td>
          <td>${esc(seg.samples)} 帧 @${esc(seg.sample_fps)}fps</td>
          <td>${seg.reused ? '<span class="pill pill-info">复用缓存</span>' : '<span class="pill pill-muted">新检出</span>'}</td>
          <td>
            <div class="actions">
              <button class="btn btn-sm btn-primary" type="button" data-act="play" data-index="${index}">播放</button>
              <button class="btn btn-sm" type="button" data-act="download-seg" data-index="${index}">填入下载</button>
            </div>
          </td>
        </tr>`;
      })
      .join("");
  }

  async function loadActivitySegments() {
    let channel;
    let startIso;
    let endIso;
    try {
      channel = selectedActivityChannel();
      startIso = toIsoFromInput("actStart", "查询开始时间");
      endIso = toIsoFromInput("actEnd", "查询结束时间");
      if (!(Date.parse(endIso) > Date.parse(startIso))) {
        throw new Error("查询结束时间必须晚于开始时间");
      }
    } catch (err) {
      showActAlert("actScanStatus", `查询活动时间段失败：${err.message}`, "error");
      return;
    }
    try {
      const params = new URLSearchParams({
        channel_id: channel.channelId,
        start: startIso,
        end: endIso,
      });
      const data = await api(`/api/activity/segments?${params.toString()}`);
      renderActivitySegments(data, channel);
    } catch (err) {
      showActAlert("actScanStatus", `查询活动时间段失败：${err.message}`, "error");
      toast("查询活动时间段失败：" + err.message, "error");
    }
  }

  function stopActPlaybackPoll() {
    if (state.actPlaybackTimer) {
      clearTimeout(state.actPlaybackTimer);
      state.actPlaybackTimer = null;
    }
  }

  function showPlayerError(message) {
    const box = $("actPlayerError");
    box.textContent = message;
    box.classList.remove("hidden");
  }

  function videoErrorMessage(video) {
    const err = video.error;
    if (!err) return "视频无法播放";
    if (err.code === 1) return "视频加载被中止";
    if (err.code === 2) return "网络错误，视频加载失败";
    if (err.code === 3) {
      return "浏览器无法解码该视频（活动片段为原始 H.265/HEVC 时不支持）。请点击“下载该文件（原始 MP4，不转码）”用本地播放器（VLC / PotPlayer 等）打开。";
    }
    if (err.code === 4) {
      return "浏览器不支持该视频格式（活动片段为原始 H.265/HEVC 时不支持）。请点击“下载该文件（原始 MP4，不转码）”用本地播放器（VLC / PotPlayer 等）打开。";
    }
    return "视频播放失败";
  }

  async function deletePlaybackTemp(playbackId) {
    if (!playbackId) return;
    try {
      await api(`/api/activity/play/${encodeURIComponent(playbackId)}`, { method: "DELETE" });
    } catch (err) {
      // 文件可能已被 TTL 清理；忽略
    }
  }

  async function closeActivityPlayback() {
    state.actPlaybackSeq += 1;
    stopActPlaybackPoll();
    const playbackId = state.actPlaybackId;
    state.actPlaybackId = null;
    state.actPlaybackTaskId = null;
    const video = $("actPlayer");
    if (video) {
      try {
        video.pause();
      } catch (err) {
        // ignore
      }
      video.removeAttribute("src");
      try {
        video.load();
      } catch (err) {
        // ignore
      }
    }
    const link = $("actPlayerDownloadLink");
    if (link) {
      link.classList.add("hidden");
      link.setAttribute("href", "#");
    }
    if ($("actPlayerError")) $("actPlayerError").classList.add("hidden");
    if (playbackId) await deletePlaybackTemp(playbackId);
  }

  async function closeActivityPlaybackPanel() {
    await closeActivityPlayback();
    $("actPlayerWrap").classList.add("hidden");
    $("actPlayerInfo").textContent = "";
  }

  async function startActivityPlayback(segment) {
    let channel;
    try {
      channel = selectedActivityChannel();
    } catch (err) {
      toast(err.message, "error");
      return;
    }
    await closeActivityPlayback();
    state.actPlaybackSeq += 1;
    const seq = state.actPlaybackSeq;
    $("actPlayerWrap").classList.remove("hidden");
    $("actPlayerError").classList.add("hidden");
    $("actPlayerDownloadLink").classList.add("hidden");
    $("actPlayerInfo").textContent =
      `正在拉取活动片段：${channel.label} ${fmtIso(segment.start_time)} ~ ${fmtIso(segment.end_time)}（原始 MP4，不转码）…`;
    try {
      const data = await api("/api/activity/play", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          channel_id: channel.channelId,
          start: segment.start_time,
          end: segment.end_time,
        }),
      });
      if (seq !== state.actPlaybackSeq) return;
      state.actPlaybackTaskId = data.task_id;
      if (data.notice) showActAlert("actScanStatus", data.notice, "info");
      pollActivityPlayback(data.task_id, seq, channel, segment);
    } catch (err) {
      if (seq !== state.actPlaybackSeq) return;
      $("actPlayerInfo").textContent = "拉取活动片段失败";
      showPlayerError(err.message);
      toast("拉取活动片段失败：" + err.message, "error");
    }
  }

  async function pollActivityPlayback(taskId, seq, channel, segment) {
    if (seq !== state.actPlaybackSeq) return;
    try {
      const task = await api(`/api/tasks/${encodeURIComponent(taskId)}`);
      if (seq !== state.actPlaybackSeq) return;
      if (task.status === "queued" || task.status === "running") {
        $("actPlayerInfo").textContent = `正在拉取原始 MP4（不转码）：${task.message || "处理中…"}`;
        state.actPlaybackTimer = setTimeout(
          () => pollActivityPlayback(taskId, seq, channel, segment),
          1000
        );
        return;
      }
      if (task.status !== "succeeded") {
        $("actPlayerInfo").textContent = "拉取活动片段失败";
        showPlayerError(task.error || task.message || "未知错误");
        toast("拉取活动片段失败：" + (task.error || task.message || "未知错误"), "error");
        return;
      }
      const result = task.result || {};
      state.actPlaybackId = result.playback_id || null;
      const source = result.file_url || "";
      if (!source) {
        showPlayerError("任务完成但未返回播放地址");
        return;
      }
      const link = $("actPlayerDownloadLink");
      link.href = result.download_url || source;
      link.setAttribute("download", result.filename || "playback.mp4");
      link.classList.remove("hidden");
      $("actPlayerInfo").textContent =
        `片段：${channel.label} · ${fmtIso(result.start)} ~ ${fmtIso(result.end)} · 时长 ${fmtSeconds(result.duration_sec)}` +
        ` · 原始 ${result.video_codec || "MP4"}（未转码） · ${fmtSize(result.size_bytes)}` +
        `${result.clamped ? " · 已按时长上限截断" : ""} · 临时文件有效至 ${fmtIso(result.expires_at)}（闲置自动清理）`;
      if (result.notice) showActAlert("actScanStatus", result.notice, "info");
      $("actPlayerError").classList.add("hidden");
      const video = $("actPlayer");
      video.src = source;
      video.load();
      const playPromise = video.play();
      if (playPromise && typeof playPromise.catch === "function") {
        playPromise.catch(() => {
          // 自动播放可能被浏览器策略拦截；用户可点击播放器播放
        });
      }
    } catch (err) {
      if (seq !== state.actPlaybackSeq) return;
      $("actPlayerInfo").textContent = "查询播放任务失败";
      showPlayerError(err.message);
    }
  }

  function stopActDownloadPoll() {
    if (state.actDownloadTimer) {
      clearTimeout(state.actDownloadTimer);
      state.actDownloadTimer = null;
    }
  }

  async function startActivityDownload() {
    let channel;
    let startIso;
    let endIso;
    try {
      channel = selectedActivityChannel();
      startIso = toIsoFromInput("actDlStart", "下载开始时间");
      endIso = toIsoFromInput("actDlEnd", "下载结束时间");
      const duration = (Date.parse(endIso) - Date.parse(startIso)) / 1000;
      if (!(duration > 0)) throw new Error("下载结束时间必须晚于开始时间");
      const lim = actLimits();
      if (duration > lim.downloadMaxSec) {
        throw new Error(
          `下载时长 ${duration.toFixed(0)} 秒超过单次上限 ${lim.downloadMaxSec} 秒（10 分钟），请缩短时间段后重试`
        );
      }
    } catch (err) {
      showActAlert("actDlStatus", err.message, "error");
      toast(err.message, "error");
      return;
    }
    stopActDownloadPoll();
    state.actDownloadSeq += 1;
    const seq = state.actDownloadSeq;
    const button = $("actDlBtn");
    button.disabled = true;
    const link = $("actDlLink");
    link.classList.add("hidden");
    link.setAttribute("href", "#");
    const lim = actLimits();
    showActAlert(
      "actDlStatus",
      `已提交下载任务：${channel.label}（${fmtIso(startIso)} ~ ${fmtIso(endIso)}，原始 MP4 不转码，大小上限 ${lim.downloadMaxMb} MB）…`,
      "info"
    );
    try {
      const data = await api(
        `/api/gb28181/channels/${encodeURIComponent(channel.channelId)}/download`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ start: startIso, end: endIso }),
        }
      );
      if (seq !== state.actDownloadSeq) return;
      state.actDownloadTaskId = data.task_id;
      pollActivityDownload(data.task_id, seq);
    } catch (err) {
      if (seq !== state.actDownloadSeq) return;
      button.disabled = false;
      showActAlert("actDlStatus", `提交下载失败：${err.message}`, "error");
      toast("提交下载失败：" + err.message, "error");
    }
  }

  async function pollActivityDownload(taskId, seq) {
    if (seq !== state.actDownloadSeq) return;
    try {
      const task = await api(`/api/tasks/${encodeURIComponent(taskId)}`);
      if (seq !== state.actDownloadSeq) return;
      if (task.status === "queued" || task.status === "running") {
        showActAlert("actDlStatus", `下载任务进行中：${task.message || "处理中…"}`, "info");
        state.actDownloadTimer = setTimeout(() => pollActivityDownload(taskId, seq), 1000);
        return;
      }
      const button = $("actDlBtn");
      if (button) button.disabled = false;
      if (task.status !== "succeeded") {
        const message = task.error || task.message || "未知错误";
        showActAlert("actDlStatus", `下载失败：${message}`, "error");
        toast("下载失败：" + message, "error");
        return;
      }
      const result = task.result || {};
      const link = $("actDlLink");
      link.href = result.download_url || "#";
      link.setAttribute("download", result.filename || "nvr.mp4");
      link.classList.remove("hidden");
      showActAlert(
        "actDlStatus",
        `录像已就绪：${result.filename || "nvr.mp4"} · ${fmtSize(result.size_bytes)} · ${fmtSeconds(result.duration_sec)}` +
          ` · 原始 ${result.video_codec || "MP4"}（未转码）；已开始保存到本机，也可点击下方按钮重试；` +
          "服务端临时文件会在下载完成/过期后自动清理。",
        "ok"
      );
      try {
        link.click();
      } catch (err) {
        // 浏览器可能拦截自动触发；保留下载链接供手动点击
      }
    } catch (err) {
      if (seq !== state.actDownloadSeq) return;
      const button = $("actDlBtn");
      if (button) button.disabled = false;
      showActAlert("actDlStatus", `查询下载任务失败：${err.message}`, "error");
    }
  }

  function handleActivitySegmentsClick(event) {
    const button = event.target.closest("button[data-act]");
    if (!button) return;
    const segment = state.actSegments[Number(button.dataset.index)];
    if (!segment) return;
    if (button.dataset.act === "play") {
      startActivityPlayback(segment);
    } else if (button.dataset.act === "download-seg") {
      $("actDlStart").value = toLocalInputValue(new Date(segment.start_time));
      $("actDlEnd").value = toLocalInputValue(new Date(segment.end_time));
      showActAlert(
        "actDlStatus",
        `已填入活动时间段（${fmtIso(segment.start_time)} ~ ${fmtIso(segment.end_time)}），点击“下载所选时间段”开始下载原始 MP4。`,
        "info"
      );
      $("actDownloadWrap").scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }

  // ---------------- 视频列表 / 分析 ----------------

  function analysisOptions() {
    const fps = Number($("optFps").value);
    const conf = Number($("optConf").value);
    const maxFrames = Number($("optMaxFrames").value);
    const inputSize = Number($("optInputSize").value);
    if (!Number.isFinite(fps) || fps <= 0) throw new Error("抽帧帧率必须是大于 0 的数字");
    if (!Number.isFinite(conf) || conf <= 0 || conf > 1) throw new Error("置信度阈值必须在 0 到 1 之间");
    if (!Number.isInteger(maxFrames) || maxFrames < 1) throw new Error("最大帧数必须是正整数");
    return {
      frame_fps: fps,
      confidence_threshold: conf,
      max_frames: maxFrames,
      input_size: inputSize,
    };
  }

  async function loadVideos() {
    if (state.videosLoading) return;
    state.videosLoading = true;
    try {
      const data = await api("/api/videos?limit=100&offset=0");
      state.videos = data.items || [];
      $("videosCount").textContent = state.videos.length ? `共 ${data.total} 个视频` : "";
      const signature = JSON.stringify(state.videos);
      if (signature !== state.videosSignature) {
        state.videosSignature = signature;
        renderVideos();
      }
      syncResultsWithVideos();
      loadStorage();
    } catch (err) {
      toast("加载视频列表失败：" + err.message, "error");
    } finally {
      state.videosLoading = false;
    }
  }

  function syncResultsWithVideos() {
    if (state.currentVideoId === null) {
      if (!state.autoSelected) {
        state.autoSelected = true;
        // 首次加载自动展示最新已分析视频的检测汇总，无需点击“查看结果”。
        const analyzed = state.videos.find(
          (video) => video.latest_analysis && video.latest_analysis.status === "succeeded"
        );
        if (analyzed) loadResults(analyzed.id, $("onlyPerson").checked);
      }
      return;
    }
    const current = state.videos.find((video) => Number(video.id) === state.currentVideoId);
    const latest = current && current.latest_analysis;
    const rendered = state.currentResults && state.currentResults.analysis;
    const latestKey = latest ? `${latest.id}:${latest.status}` : "";
    const renderedKey = rendered ? `${rendered.id}:${rendered.status}` : "";
    if (latestKey && latestKey !== renderedKey && latestKey !== state.resultsRetryKey) {
      state.resultsRetryKey = latestKey;
      loadResults(state.currentVideoId, $("onlyPerson").checked);
    }
  }

  function renderVideos() {
    const grid = $("videosGrid");
    const empty = $("videosEmpty");
    if (!state.videos.length) {
      grid.innerHTML = "";
      empty.classList.remove("hidden");
      return;
    }
    empty.classList.add("hidden");
    grid.innerHTML = state.videos
      .map((video) => {
        const a = video.latest_analysis;
        const thumb = video.thumbnail_url
          ? `<img src="${esc(video.thumbnail_url)}" alt="${esc(video.original_name)} 缩略图" loading="lazy">`
          : `<div class="no-thumb">暂无缩略图</div>`;
        let summaryHtml = `<span class="pill">尚未分析</span>`;
        if (a) {
          if (a.status === "failed") {
            summaryHtml = `<span class="pill pill-err">分析失败</span> <span>${esc(a.error || "未知错误")}</span>`;
          } else if (a.status === "running") {
            summaryHtml = `<span class="pill pill-info">分析中</span>`;
          } else {
            summaryHtml =
              `检测到人形 <strong>${esc(a.frames_with_person)}</strong> / ${esc(a.frames_total)} 帧 · ` +
              `单帧最多 <strong>${esc(a.max_persons)}</strong> 人 · 检测框 <strong>${esc(a.total_detections)}</strong> 个` +
              (a.avg_inference_ms !== null && a.avg_inference_ms !== undefined
                ? ` · 平均推理 <strong>${fmtNum(a.avg_inference_ms, 1)}</strong> ms`
                : "");
          }
        }
        const fileMissing = video.file_available === false || !video.file_url;
        const analyzeDisabled = fileMissing || (a && (a.status === "running" || a.status === "queued")) ? " disabled" : "";
        const resultsDisabled = !a ? " disabled" : "";
        const fileAction = fileMissing
          ? `<span class="pill pill-muted" title="分析完成后源视频已自动删除；检测结果、缩略图、抽帧与标注图仍保留">源视频已删除</span>`
          : `<a class="btn btn-sm btn-ghost" href="${esc(video.file_url)}" target="_blank" rel="noopener">原文件</a>`;
        return `
          <article class="video-card" data-video-id="${esc(video.id)}">
            <div class="video-thumb">
              ${thumb}
              <span class="duration-tag">${esc(fmtDuration(video.duration_sec))}</span>
            </div>
            <div class="video-body">
              <div class="video-title">
                <div class="name" title="${esc(video.original_name)}">${esc(video.original_name)}</div>
                <span class="pill ${statusClass(video.status)}">${esc(statusLabel(video.status))}</span>
              </div>
              <div class="video-meta">
                <span>${esc(sourceLabel(video.source))}</span>
                <span>${esc(video.width)}×${esc(video.height)}</span>
                <span>${fmtSize(video.size_bytes)}</span>
                <span>${esc(fmtIso(video.imported_at))}</span>
              </div>
              <div class="video-summary">${summaryHtml}</div>
              <div class="video-actions">
                <button class="btn btn-primary btn-sm" type="button" data-action="analyze"${analyzeDisabled}>分析</button>
                <button class="btn btn-sm" type="button" data-action="results"${resultsDisabled}>查看结果</button>
                ${fileAction}
              </div>
            </div>
          </article>`;
      })
      .join("");
  }

  async function analyzeVideo(videoId) {
    let options;
    try {
      options = analysisOptions();
    } catch (err) {
      toast(err.message, "error");
      return;
    }
    try {
      const data = await api(`/api/videos/${encodeURIComponent(videoId)}/analyze`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(options),
      });
      toast("分析任务已提交", "ok");
      const label = `视频 #${videoId} 人形分析`;
      watchTask(data.task_id, label, (task) => {
        loadVideos();
        loadTasks();
        if (task.status === "succeeded") {
          toast("分析完成，已加载检测结果", "ok");
          loadResults(videoId, $("onlyPerson").checked);
        } else {
          toast("分析失败：" + (task.error || task.message || "未知错误"), "error");
        }
      });
    } catch (err) {
      toast("提交分析失败：" + err.message, "error");
    }
  }

  // ---------------- 检测结果 ----------------

  async function loadResults(videoId, onlyPerson) {
    const requestKey = `${videoId}:${onlyPerson ? "true" : "false"}`;
    if (state.resultsLoadingKey === requestKey) return;
    state.resultsLoadingKey = requestKey;
    try {
      const data = await api(
        `/api/videos/${encodeURIComponent(videoId)}/results?only_with_person=${onlyPerson ? "true" : "false"}`
      );
      state.currentVideoId = Number(videoId);
      state.currentResults = data;
      state.resultsRetryKey = "";
      renderResults(data, Boolean(onlyPerson));
    } catch (err) {
      toast("加载检测结果失败：" + err.message, "error");
    } finally {
      state.resultsLoadingKey = null;
    }
  }

  function summaryItem(label, value, extraClass, small) {
    return `
      <div class="summary-item ${extraClass || ""}">
        <div class="label">${esc(label)}</div>
        <div class="value ${small ? "small" : ""}">${esc(value)}</div>
      </div>`;
  }

  function renderResults(data, onlyPerson) {
    const section = $("resultsSection");
    const analysis = data.analysis || {};
    const video = data.video || {};
    section.classList.remove("hidden");
    $("resultsTitle").textContent = `检测结果 · ${video.original_name || "视频 #" + video.id}`;
    $("resultsSubtitle").textContent =
      `分析 #${analysis.id || "-"} · ${statusLabel(analysis.status)} · 模型 ${analysis.model_name || "-"}`;
    const alertBox = $("resultsAlert");
    if (analysis.status === "failed") {
      alertBox.textContent = "该次分析失败：" + (analysis.error || "未知错误");
      alertBox.classList.remove("hidden");
    } else {
      alertBox.classList.add("hidden");
      alertBox.textContent = "";
    }

    const summary = [
      summaryItem("抽帧总数", analysis.frames_total ?? 0),
      summaryItem("检测到人形的帧", analysis.frames_with_person ?? 0, (analysis.frames_with_person || 0) > 0 ? "highlight" : ""),
      summaryItem("检测框总数", analysis.total_detections ?? 0),
      summaryItem("单帧最大人数", analysis.max_persons ?? 0, (analysis.max_persons || 0) > 0 ? "highlight" : ""),
      summaryItem("首次出现", analysis.first_seen_sec === null || analysis.first_seen_sec === undefined ? "-" : fmtClock(analysis.first_seen_sec)),
      summaryItem("末次出现", analysis.last_seen_sec === null || analysis.last_seen_sec === undefined ? "-" : fmtClock(analysis.last_seen_sec)),
      summaryItem("平均推理耗时", analysis.avg_inference_ms === null || analysis.avg_inference_ms === undefined ? "-" : fmtNum(analysis.avg_inference_ms, 1) + " ms"),
      summaryItem("分析总耗时", analysis.total_elapsed_ms === null || analysis.total_elapsed_ms === undefined ? "-" : fmtNum(analysis.total_elapsed_ms / 1000, 2) + " s"),
      summaryItem("抽帧 / 阈值", `${analysis.frame_fps ?? "-"} fps · ${analysis.confidence_threshold ?? "-"}`, "", true),
    ];
    $("resultsSummary").innerHTML = summary.join("");

    const frames = data.frames || [];
    $("resultsHint").textContent =
      `时间相对视频起点；框为 COCO person；IoU 阈值 ${analysis.iou_threshold ?? "-"}，` +
      `每帧 ${analysis.input_size ?? "-"}×${analysis.input_size ?? "-"} 输入，帧数 ${frames.length}` +
      (onlyPerson ? "（仅显示有人形的帧）" : "");
    $("onlyPerson").checked = onlyPerson;

    const grid = $("framesGrid");
    const empty = $("framesEmpty");
    if (!frames.length) {
      grid.innerHTML = "";
      empty.classList.remove("hidden");
      empty.textContent = analysis.status === "failed" ? "分析失败，没有可显示的检测帧。" : "没有符合条件的帧。";
      return;
    }
    empty.classList.add("hidden");
    grid.innerHTML = frames
      .map((frame) => {
        const imgUrl = frame.annotated_url || frame.image_url;
        const dets = frame.detections || [];
        const detHtml = dets.length
          ? dets
              .map(
                (d, idx) =>
                  `<div class="det-row"><span>${esc(d.class_name || "person")} #${idx + 1}</span>` +
                  `<span><span class="conf">${(Number(d.confidence) * 100).toFixed(1)}%</span> · ` +
                  `[${Math.round(d.x1)},${Math.round(d.y1)}→${Math.round(d.x2)},${Math.round(d.y2)}]</span></div>`
              )
              .join("")
          : `<div class="hint">本帧未检测到人形</div>`;
        return `
          <article class="frame-card">
            <div class="frame-media">
              <img src="${esc(imgUrl)}" alt="第 ${esc(frame.frame_index)} 帧 ${esc(frame.person_count)} 人" loading="lazy" data-zoom="${esc(imgUrl)}">
              <span class="time-badge">${esc(fmtClock(frame.timestamp_sec))}</span>
              <span class="count-badge">${esc(frame.person_count)} 人</span>
            </div>
            <div class="frame-info">
              <div class="meta"><span>帧 #${esc(frame.frame_index)}</span><span>推理 ${fmtNum(frame.inference_ms, 1)} ms</span></div>
              ${detHtml}
            </div>
          </article>`;
      })
      .join("");
  }

  function exportResults(format) {
    const data = state.currentResults;
    if (!data || !data.analysis) {
      toast("请先查看某个分析结果再导出", "error");
      return;
    }
    const only = $("onlyPerson").checked ? "true" : "false";
    const url = `/api/videos/${encodeURIComponent(data.video.id)}/export?format=${encodeURIComponent(format)}` +
      `&analysis_id=${encodeURIComponent(data.analysis.id)}&only_with_person=${only}`;
    window.location.href = url;
  }

  // ---------------- 任务轮询 ----------------

  function watchTask(taskId, label, onDone) {
    if (!taskId) return;
    state.watched.set(taskId, { label, onDone, task: null });
    renderActiveTasks();
    scheduleAutoRefresh();
    if (!state.polling && !state.pollTimer) {
      pollLoop();
    }
  }

  async function pollLoop() {
    if (state.polling) return;
    state.pollTimer = null;
    state.polling = true;
    try {
      for (const [taskId, info] of Array.from(state.watched.entries())) {
        try {
          const task = await api(`/api/tasks/${encodeURIComponent(taskId)}`);
          info.task = task;
          if (task.status === "succeeded" || task.status === "failed") {
            state.watched.delete(taskId);
            if (typeof info.onDone === "function") {
              try {
                info.onDone(task);
              } catch (err) {
                toast("任务完成处理异常：" + err.message, "error");
              }
            }
          }
        } catch (err) {
          state.watched.delete(taskId);
          toast("查询任务状态失败：" + err.message, "error");
        }
      }
    } finally {
      state.polling = false;
      renderActiveTasks();
      if (state.watched.size > 0) {
        state.pollTimer = setTimeout(pollLoop, 1000);
      } else {
        loadVideos();
        loadTasks();
      }
    }
  }

  function renderActiveTasks() {
    const box = $("activeTasks");
    if (!state.watched.size) {
      box.innerHTML = "";
      return;
    }
    box.innerHTML = Array.from(state.watched.entries())
      .map(([taskId, info]) => {
        const task = info.task || { status: "queued", progress: 0, message: "等待后台开始…" };
        const progress = Math.max(0, Math.min(100, Number(task.progress || 0)));
        const message = task.error || task.message || "等待后台开始…";
        return `
          <div class="task-item ${esc(task.status || "queued")}">
            <div class="task-top">
              <span class="task-title">${esc(info.label)} <span class="task-meta">· ${esc(String(taskId).slice(0, 8))}</span></span>
              <span class="pill ${statusClass(task.status)}">${esc(statusLabel(task.status))} ${progress}%</span>
            </div>
            <div class="progress"><span style="width:${progress}%"></span></div>
            <div class="task-message${task.status === "failed" ? " error" : ""}">${esc(message)}</div>
          </div>`;
      })
      .join("");
  }

  async function loadTasks() {
    if (state.tasksLoading) return;
    state.tasksLoading = true;
    try {
      const data = await api("/api/tasks?limit=20");
      const tasks = data.items || [];
      state.tasks = tasks;
      const signature = JSON.stringify(tasks);
      if (signature === state.tasksSignature) return;
      state.tasksSignature = signature;
      const box = $("tasksList");
      if (!tasks.length) {
        box.innerHTML = `<div class="hint">暂无任务记录。</div>`;
        return;
      }
      box.innerHTML = tasks
        .map((task) => {
          const typeText = {
            analysis: "视频分析",
            gb28181_capture: "国标录制取流",
            gb28181_import: "国标录像下载导入",
            gb28181_history: "NVR 已保存录像拉取",
            activity_scan: "人形活动扫描",
            activity_playback: "活动片段播放拉取",
            nvr_download: "NVR 时间段下载",
          }[task.type] || task.type || "任务";
          const timeText = fmtIso(task.finished_at || task.started_at || task.created_at);
          let extra = "";
          if (
            task.type === "gb28181_capture" ||
            task.type === "gb28181_import" ||
            task.type === "gb28181_history"
          ) {
            const result = task.result || {};
            if (Array.isArray(result.videos) && result.videos.length) {
              extra = " · 视频 " + result.videos.map((v) => "#" + v.video_id).join(" ");
              const analyzed = result.videos.filter((v) => v.analysis_id).length;
              if (analyzed) extra += ` · 已分析 ${analyzed}`;
            }
            if (Array.isArray(result.errors) && result.errors.length) {
              extra += ` · 失败 ${result.errors.length} 项`;
            }
          } else if (task.type === "analysis" && task.result && task.result.analysis_id) {
            extra = ` · 分析 #${task.result.analysis_id}`;
          } else if (task.type === "activity_scan" && task.result && typeof task.result === "object") {
            const r = task.result;
            if (r.chunks_total) {
              extra = ` · 分块 ${r.chunks_scanned || 0} 新扫 / ${r.chunks_reused || 0} 复用 · 活动段 ${r.segments_found ?? 0} 个`;
            }
          } else if (task.result && typeof task.result === "object" && task.result.size_bytes) {
            extra = ` · ${fmtSize(task.result.size_bytes)} · ${fmtSeconds(task.result.duration_sec || 0)}`;
          }
          const message = task.error || task.message || "";
          return `
            <div class="task-item ${esc(task.status)}">
              <div class="task-top">
                <span class="task-title">${esc(typeText)} <span class="task-meta">· ${esc(String(task.id).slice(0, 8))}${task.video_id ? " · 视频 #" + esc(task.video_id) : ""} · ${esc(timeText)}</span></span>
                <span class="pill ${statusClass(task.status)}">${esc(statusLabel(task.status))}</span>
              </div>
              <div class="task-message${task.status === "failed" ? " error" : ""}">${esc(message + extra)}</div>
            </div>`;
        })
        .join("");
    } catch (err) {
      $("tasksList").innerHTML = `<div class="hint">加载任务失败：${esc(err.message)}</div>`;
    } finally {
      state.tasksLoading = false;
    }
  }

  // ---------------- 自动轮询 ----------------

  function hasActiveWork() {
    if (state.watched.size > 0) return true;
    if (
      state.videos.some(
        (video) =>
          video.status === "analyzing" ||
          (video.latest_analysis &&
            ["queued", "running"].includes(video.latest_analysis.status))
      )
    ) {
      return true;
    }
    return state.tasks.some((task) => task.status === "queued" || task.status === "running");
  }

  function scheduleAutoRefresh() {
    if (state.autoRefreshTimer) {
      clearTimeout(state.autoRefreshTimer);
      state.autoRefreshTimer = null;
    }
    const delay = hasActiveWork() ? AUTO_REFRESH_ACTIVE_MS : AUTO_REFRESH_IDLE_MS;
    state.autoRefreshTimer = setTimeout(() => {
      state.autoRefreshTimer = null;
      if (!document.hidden) refreshLiveData();
    }, delay);
  }

  async function refreshLiveData() {
    if (state.refreshInFlight) return;
    state.refreshInFlight = true;
    try {
      await Promise.all([loadVideos(), loadTasks()]);
    } finally {
      state.refreshInFlight = false;
      scheduleAutoRefresh();
    }
  }

  // ---------------- 本地导入 ----------------

  async function handleUpload(event) {
    event.preventDefault();
    const fileInput = $("uploadFile");
    if (!fileInput.files || !fileInput.files.length) {
      toast("请先选择视频文件", "error");
      return;
    }
    const button = $("uploadBtn");
    button.disabled = true;
    try {
      const form = new FormData();
      form.append("file", fileInput.files[0]);
      form.append("auto_analyze", $("uploadAuto").checked ? "true" : "false");
      const data = await api("/api/videos/upload", { method: "POST", body: form });
      fileInput.value = "";
      toast(`已导入：${data.video.original_name}（${fmtDuration(data.video.duration_sec)}，${data.video.width}×${data.video.height}）`, "ok");
      loadVideos();
      loadHealth();
      if (data.task) {
        watchTask(data.task.id, `导入后分析：${data.video.original_name}`, (task) => {
          loadVideos();
          loadTasks();
          if (task.status === "succeeded") {
            toast("后台分析完成", "ok");
            loadResults(data.video.id, $("onlyPerson").checked);
          } else {
            toast("后台分析失败：" + (task.error || "未知错误"), "error");
          }
        });
      }
    } catch (err) {
      toast("上传导入失败：" + err.message, "error");
    } finally {
      button.disabled = false;
    }
  }

  async function handleLocalImport(event) {
    event.preventDefault();
    const path = $("localPath").value.trim();
    if (!path) {
      toast("请输入允许目录内的本地路径", "error");
      return;
    }
    const button = event.submitter || event.target.querySelector("button[type=submit]");
    if (button) button.disabled = true;
    try {
      const data = await api("/api/videos/import-local", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path, auto_analyze: $("localAuto").checked }),
      });
      $("localPath").value = "";
      toast(`已导入本地视频：${data.video.original_name}`, "ok");
      loadVideos();
      loadHealth();
      if (data.task) {
        watchTask(data.task.id, `导入后分析：${data.video.original_name}`, (task) => {
          loadVideos();
          loadTasks();
          if (task.status === "succeeded") {
            toast("后台分析完成", "ok");
            loadResults(data.video.id, $("onlyPerson").checked);
          } else {
            toast("后台分析失败：" + (task.error || "未知错误"), "error");
          }
        });
      }
    } catch (err) {
      toast("本地导入失败：" + err.message, "error");
    } finally {
      if (button) button.disabled = false;
    }
  }

  // ---------------- 事件绑定 ----------------

  function bindEvents() {
    $("uploadForm").addEventListener("submit", handleUpload);
    $("localForm").addEventListener("submit", handleLocalImport);
    $("refreshVideos").addEventListener("click", loadVideos);
    $("refreshTasks").addEventListener("click", loadTasks);
    $("refreshGbStatus").addEventListener("click", refreshGbStatus);
    $("loadGbChannels").addEventListener("click", loadGbChannels);
    $("gbChannel").addEventListener("change", () => {
      resetNvrResults();
      loadGbRecords();
    });
    $("gbRefreshRecords").addEventListener("click", loadGbRecords);
    $("nvrQuery").addEventListener("click", queryNvrRecords);
    $("nvrUseLast24h").addEventListener("click", () => {
      resetNvrRange();
      toast("已重置为近 24 小时", "ok");
    });
    $("nvrGoImport").addEventListener("click", () => {
      $("localImportCard").scrollIntoView({ behavior: "smooth", block: "start" });
      $("uploadFile").focus();
      toast("请在上方“导入本地视频”上传或填写本地路径，并勾选“导入后自动分析”", "ok");
    });
    $("nvrRecordsBody").addEventListener("click", (event) => {
      const button = event.target.closest('button[data-action="fetch-nvr"]');
      if (!button) return;
      fetchNvrRecord(Number(button.dataset.index), button);
    });
    $("gbCapture").addEventListener("click", startGbCapture);
    $("gbInvite").addEventListener("click", manualGbInvite);
    $("gbBye").addEventListener("click", manualGbBye);
    $("gbRecordsBody").addEventListener("click", (event) => {
      const button = event.target.closest('button[data-action="import-recording"]');
      if (!button) return;
      importGbRecording(button.dataset.recordingId, button);
    });
    $("exportCsv").addEventListener("click", () => exportResults("csv"));
    $("exportJson").addEventListener("click", () => exportResults("json"));
    $("closeResults").addEventListener("click", () => {
      state.currentVideoId = null;
      state.currentResults = null;
      state.resultsRetryKey = "";
      $("resultsSection").classList.add("hidden");
    });
    $("onlyPerson").addEventListener("change", () => {
      if (state.currentVideoId !== null) {
        loadResults(state.currentVideoId, $("onlyPerson").checked);
      }
    });
    $("videosGrid").addEventListener("click", (event) => {
      const button = event.target.closest("button[data-action]");
      if (!button) return;
      const card = button.closest("[data-video-id]");
      if (!card) return;
      const videoId = Number(card.dataset.videoId);
      if (button.dataset.action === "analyze") {
        analyzeVideo(videoId);
      } else if (button.dataset.action === "results") {
        loadResults(videoId, $("onlyPerson").checked);
        $("resultsSection").scrollIntoView({ behavior: "smooth", block: "start" });
      }
    });
    $("framesGrid").addEventListener("click", (event) => {
      const img = event.target.closest("img[data-zoom]");
      if (!img) return;
      window.open(img.dataset.zoom, "_blank", "noopener");
    });

    // 人形活动索引 / 播放 / 下载
    $("actScan").addEventListener("click", startActivityScan);
    $("actLoadSegments").addEventListener("click", loadActivitySegments);
    $("actScanCancel").addEventListener("click", cancelActivityScan);
    $("actUseLastHour").addEventListener("click", () => {
      resetActivityScanRange();
      showActAlert("actScanStatus", "已将扫描/查询范围重置为最近 1 小时（本地时间）。", "info");
    });
    $("actRefreshConfig").addEventListener("click", async () => {
      try {
        await loadConfig();
        toast("活动索引/播放/下载限制已刷新", "ok");
      } catch (err) {
        toast("刷新限制失败：" + err.message, "error");
      }
    });
    $("actSegmentsBody").addEventListener("click", handleActivitySegmentsClick);
    $("actPlayerClose").addEventListener("click", closeActivityPlaybackPanel);
    $("actDlBtn").addEventListener("click", startActivityDownload);
    $("actPlayer").addEventListener("error", () => {
      const video = $("actPlayer");
      if (!video.getAttribute("src")) return;
      showPlayerError(videoErrorMessage(video));
    });
    $("actPlayer").addEventListener("ended", async () => {
      const playbackId = state.actPlaybackId;
      state.actPlaybackId = null;
      state.actPlaybackTaskId = null;
      $("actPlayerInfo").textContent = "播放结束，临时播放文件已自动清理。";
      $("actPlayerDownloadLink").classList.add("hidden");
      $("actPlayerError").classList.add("hidden");
      if (playbackId) await deletePlaybackTemp(playbackId);
    });
  }

  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      if (state.autoRefreshTimer) {
        clearTimeout(state.autoRefreshTimer);
        state.autoRefreshTimer = null;
      }
      return;
    }
    refreshLiveData();
  });

  document.addEventListener("DOMContentLoaded", async () => {
    bindEvents();
    initNvrHistoryDefaults();
    initActivityDefaults();
    try {
      await loadConfig();
    } catch (err) {
      showTopError("加载配置失败：" + err.message);
      toast("加载配置失败：" + err.message, "error");
    }
    await Promise.all([loadHealth(), loadVideos(), loadTasks(), loadStorage()]);
    if (state.config && state.config.gb28181 && state.config.gb28181.configured) {
      await loadGbChannels();
    }
    scheduleAutoRefresh();
  });
})();
