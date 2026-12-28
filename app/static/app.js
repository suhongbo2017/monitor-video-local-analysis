/* 乐橙视频分析前端：原生 JS，无外部依赖。所有动态文本都经过 esc() 转义。 */
(function () {
  "use strict";

  const state = {
    config: null,
    health: null,
    videos: [],
    tasks: [],
    devices: [],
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
  };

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

  function fmtLocalInput(date) {
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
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
    }[status] || status || "未知";
  }

  function statusClass(status) {
    if (status === "succeeded" || status === "analyzed") return "pill-ok";
    if (status === "running" || status === "analyzing" || status === "queued") return "pill-info";
    if (status === "failed") return "pill-err";
    return "";
  }

  function sourceLabel(source) {
    return {
      upload: "上传",
      local_path: "本地路径",
      cloud_record: "云录像",
      local_record: "设备本地录像",
      nvr_direct: "NVR 直连",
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

  function clearTopError() {
    const el = $("globalAlert");
    el.textContent = "";
    el.classList.add("hidden");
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
        cls: health.imou && health.imou.configured ? "ok" : "warn",
        text: health.imou && health.imou.configured ? "乐橙凭据已配置" : "乐橙凭据未配置",
        title: health.imou && health.imou.message ? health.imou.message : "",
      });
      badges.push({
        cls: health.nvr && health.nvr.configured ? "ok" : "warn",
        text: health.nvr && health.nvr.configured ? "NVR 直连已配置" : "NVR 直连未配置",
        title:
          health.nvr && health.nvr.message
            ? health.nvr.message
            : health.nvr && health.nvr.host
              ? `NVR ${health.nvr.host}（HTTP ${health.nvr.http_port}，RTSP ${health.nvr.rtsp_port}）`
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

  function renderCloudStatus(info) {
    const banner = $("cloudBanner");
    const panel = $("cloudConfigured");
    if (info && info.configured) {
      banner.className = "alert alert-ok";
      banner.textContent = "乐橙凭据已配置。未开通云存储的 NVR 请选择“设备本地录像”；可获取设备与通道，查询并拉取所选时间段的录像到本地分析。";
      panel.classList.remove("hidden");
    } else {
      banner.className = "alert";
      banner.textContent = (info && info.message) || "未配置乐橙凭据（IMOU_APP_ID / IMOU_APP_SECRET）：请在 .env 中设置后重启服务。本地视频分析不受影响。";
      panel.classList.add("hidden");
    }
  }

  function currentRecordType() {
    return $("cloudRecordType").value === "local" ? "local" : "cloud";
  }

  function recordTypeLabel(type) {
    return type === "local" ? "设备本地录像" : "云录像";
  }

  function syncRecordTypeUi() {
    const local = currentRecordType() === "local";
    $("cloudMethodField").classList.toggle("hidden", local);
    $("queryCloud").textContent = local ? "查询本地录像片段" : "查询云录像片段";
    $("pullCloud").textContent = local ? "拉取本地录像并分析" : "拉取并分析";
    $("cloudModeHint").textContent = local
      ? "设备本地录像固定走 queryLocalRecords；片段会裁剪到所选时间段（例如 20–30 秒）后再拉取；优先 createDeviceFlvLive(recordType=localRecord)，同一天失败时回退 createDeviceRecordHls。"
      : "超过 24 小时自动拆段；优先 createDeviceFlvLive(recordType=cloudRecord)，同一天失败时回退 createDeviceRecordHls。";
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
        `官方模型的输入尺寸是动态的，可选 320 / 416 / 512 / 640（640 精度更高，320 更快）。`;
      state.initialized = true;
    }
    const roots = (config.import_allowed_roots || []).join("、");
    $("importHint").textContent = `允许的本地导入目录：${roots}。上传/导入会把文件复制到 data/videos；单文件上限 ${d.max_upload_mb} MB。`;
    const cloud = config.cloud || {};
    $("cloudConfigInfo").textContent =
      `服务端 API：${(config.imou && config.imou.api_base) || "-"} · 单次最多拉取 ${cloud.pull_max_records} 条 · 查询/回放时间上限 ${cloud.max_query_days} 天`;
    $("cloudMaxRecords").max = String(cloud.pull_max_records || 3);
    if (!$("cloudMaxRecords").value || Number($("cloudMaxRecords").value) > Number(cloud.pull_max_records || 3)) {
      $("cloudMaxRecords").value = "1";
    }
    if (!$("cloudBegin").value && !$("cloudEnd").value) {
      const end = new Date();
      const begin = new Date(end.getTime() - 24 * 3600 * 1000);
      $("cloudBegin").value = fmtLocalInput(begin);
      $("cloudEnd").value = fmtLocalInput(end);
    }
    renderCloudStatus(config.imou);
    syncRecordTypeUi();
    const nvr = config.nvr || {};
    $("nvrConfigInfo").textContent =
      `单次最大跨度 ${nvr.max_clip_minutes ?? 30} 分钟 · 连接/读写超时 ${nvr.timeout_sec ?? 30} 秒 · 直连大华 NVR RTSP 回放`;
    if (!$("nvrBegin").value && !$("nvrEnd").value) {
      const end = new Date();
      const begin = new Date(end.getTime() - 5 * 60 * 1000);
      $("nvrBegin").value = fmtLocalInput(begin);
      $("nvrEnd").value = fmtLocalInput(end);
    }
    renderNvrStatus(nvr);
  }

  function renderNvrStatus(info) {
    const banner = $("nvrBanner");
    const panel = $("nvrConfigured");
    if (info && info.configured) {
      banner.className = "alert alert-ok";
      banner.textContent =
        `已配置 NVR 直连：${info.host}（HTTP 端口 ${info.http_port}，RTSP 端口 ${info.rtsp_port}，默认通道 ${info.default_channel}）。` +
        "录像从 NVR 本地硬盘通过局域网/VPN 直连拉取，不经过乐橙云、不消耗云带宽；密码不会显示在页面或日志中。";
      panel.classList.remove("hidden");
      if (info.default_channel) $("nvrChannel").value = String(info.default_channel);
    } else {
      const missing =
        info && Array.isArray(info.missing) && info.missing.length
          ? `（缺少：${info.missing.join(" / ")}）`
          : "";
      banner.className = "alert";
      banner.textContent =
        `未配置 NVR 直连${missing}：请在项目根目录 .env 中设置 NVR_HOST（NVR 局域网 IP，或现场常驻电脑的 WireGuard 地址）、NVR_USERNAME、NVR_PASSWORD，` +
        "并确认本机已通过 WireGuard/VPN 或局域网可访问 NVR 后重启服务。密码只保存在本机 .env，不会写入日志或接口响应。";
      panel.classList.add("hidden");
    }
  }

  async function loadNvrStatus() {
    try {
      const info = await api("/api/nvr/status");
      state.nvrStatus = info;
      if (state.config) state.config.nvr = Object.assign({}, state.config.nvr, info);
      renderNvrStatus(info);
    } catch (err) {
      toast("加载 NVR 状态失败：" + err.message, "error");
    }
  }

  async function refreshNvrStatus() {
    await loadNvrStatus();
    await loadHealth();
    toast("NVR 直连状态已刷新", "ok");
  }

  function setNvrResult(html, isError) {
    const box = $("nvrResult");
    box.className = "alert " + (isError ? "alert-error" : "alert-ok");
    box.innerHTML = html;
    box.classList.remove("hidden");
  }

  function nvrParams() {
    const channel = Number($("nvrChannel").value);
    if (!Number.isInteger(channel) || channel < 1) {
      throw new Error("通道号必须是不小于 1 的整数（NVR 通道从 1 开始）");
    }
    const begin = $("nvrBegin").value;
    const end = $("nvrEnd").value;
    if (!begin || !end) throw new Error("请选择开始时间和结束时间");
    const beginDate = new Date(begin);
    const endDate = new Date(end);
    if (Number.isNaN(beginDate.getTime()) || Number.isNaN(endDate.getTime())) {
      throw new Error("时间格式无效");
    }
    if (beginDate >= endDate) throw new Error("开始时间必须早于结束时间");
    const maxMinutes = Number((state.config && state.config.nvr && state.config.nvr.max_clip_minutes) || 30);
    if (endDate.getTime() - beginDate.getTime() > maxMinutes * 60000) {
      throw new Error(`单次拉取时间段不能超过 ${maxMinutes} 分钟，请缩短范围`);
    }
    return { channel, begin_time: begin, end_time: end };
  }

  function openNvrResults(videoId) {
    if (!videoId) return;
    loadResults(videoId, $("onlyPerson").checked);
    $("resultsSection").scrollIntoView({ behavior: "smooth", block: "start" });
  }

  async function pullNvr() {
    let params;
    let options;
    try {
      params = nvrParams();
      options = analysisOptions();
    } catch (err) {
      toast(err.message, "error");
      return;
    }
    const button = $("pullNvr");
    button.disabled = true;
    $("nvrResultsLink").classList.add("hidden");
    try {
      const payload = Object.assign({}, params, options, {
        auto_analyze: $("nvrAutoAnalyze").checked,
      });
      const data = await api("/api/nvr/pull", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      toast("NVR 直连拉取任务已提交", "ok");
      setNvrResult(`已提交 NVR 直连拉取任务：通道 ${esc(params.channel)}，${esc(params.begin_time)} ~ ${esc(params.end_time)}…`, false);
      watchTask(data.task_id, `NVR 直连拉取：通道 ${params.channel}`, (task) => {
        loadVideos();
        loadTasks();
        loadHealth();
        if (task.status === "succeeded") {
          const result = task.result || {};
          const videos = result.videos || [];
          const first = videos[0] || {};
          const videoId = first.video_id || result.video_id;
          const analysisId = first.analysis_id || result.analysis_id;
          const range =
            result.begin_time && result.end_time
              ? `，${result.begin_time} ~ ${result.end_time}`
              : "";
          if (analysisId && videoId) {
            $("nvrResultsLink").dataset.videoId = String(videoId);
            $("nvrResultsLink").classList.remove("hidden");
            setNvrResult(
              `拉取并人形分析完成：视频 #${esc(videoId)}（通道 ${esc(result.channel ?? params.channel)}${esc(range)}）。` +
                `<a href="#resultsSection" data-nvr-results="${esc(videoId)}">查看分析结果</a>`,
              false
            );
            toast("NVR 录像拉取与人形分析完成", "ok");
            loadResults(videoId, $("onlyPerson").checked);
          } else if (videoId) {
            setNvrResult(
              `拉取完成：视频 #${esc(videoId)} 已登记（未自动分析），可在上方视频列表点击“分析”。`,
              false
            );
            toast("NVR 录像已拉取并登记", "ok");
          } else {
            setNvrResult("NVR 拉取任务完成，但未返回视频信息。", true);
          }
        } else {
          setNvrResult(`NVR 直连拉取失败：${esc(task.error || task.message || "未知错误")}`, true);
          toast("NVR 直连拉取失败：" + (task.error || task.message || "未知错误"), "error");
        }
      });
    } catch (err) {
      setNvrResult(`提交 NVR 直连拉取失败：${esc(err.message)}`, true);
      toast("提交 NVR 直连拉取失败：" + err.message, "error");
    } finally {
      button.disabled = false;
    }
  }

  async function refreshCloudStatus() {
    try {
      const info = await api("/api/cloud/status");
      if (state.config) state.config.imou = info;
      renderCloudStatus(info);
      await loadHealth();
    } catch (err) {
      toast(err.message, "error");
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
        const analyzeDisabled = a && (a.status === "running" || a.status === "queued") ? " disabled" : "";
        const resultsDisabled = !a ? " disabled" : "";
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
                <a class="btn btn-sm btn-ghost" href="${esc(video.file_url)}" target="_blank" rel="noopener">原文件</a>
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
          const isLocalPull =
            task.type === "cloud_pull" && task.params && task.params.record_type === "local";
          const typeText =
            task.type === "cloud_pull"
              ? isLocalPull
                ? "设备本地录像拉取"
                : "云录像拉取"
              : task.type === "nvr_pull"
                ? "NVR 直连拉取"
                : "视频分析";
          const timeText = fmtIso(task.finished_at || task.started_at || task.created_at);
          let extra = "";
          if (task.type === "cloud_pull" && task.result && Array.isArray(task.result.videos)) {
            extra = ` · 成功 ${task.result.videos.length} 个片段` +
              (task.result.errors && task.result.errors.length ? `，失败 ${task.result.errors.length} 项` : "");
          } else if (task.type === "nvr_pull") {
            const nvrVideoId = (task.result && task.result.video_id) || task.video_id;
            extra = nvrVideoId ? ` · 视频 #${nvrVideoId}` : "";
            if (task.result && task.result.analysis_id) extra += " · 已分析";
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
          (video.latest_analysis && ["queued", "running"].includes(video.latest_analysis.status))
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

  // ---------------- 导入 ----------------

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

  // ---------------- 云录像 ----------------

  function populateChannels(deviceId) {
    const device = state.devices.find((d) => String(d.deviceId) === String(deviceId));
    const select = $("cloudChannel");
    const channels = device && Array.isArray(device.channels) ? device.channels : [];
    if (!channels.length) {
      select.innerHTML = `<option value="">无通道信息</option>`;
      return;
    }
    select.innerHTML = channels
      .map((ch) => {
        const status = ch.channelStatus ? ` · ${ch.channelStatus}` : "";
        const cs = ch.csStatus ? ` · 云存 ${ch.csStatus}` : "";
        return `<option value="${esc(ch.channelId)}">${esc(ch.channelName || "通道 " + ch.channelId)}（${esc(ch.channelId)}）${esc(status + cs)}</option>`;
      })
      .join("");
    $("cloudChannelId").value = String(channels[0].channelId);
  }

  async function loadDevices() {
    const button = $("loadDevices");
    button.disabled = true;
    $("cloudDevicesHint").textContent = "正在调用乐橙设备分页接口…";
    try {
      const data = await api("/api/cloud/devices?fetch_all=true&page_size=50");
      state.devices = data.devices || [];
      const deviceSelect = $("cloudDevice");
      if (!state.devices.length) {
        deviceSelect.innerHTML = `<option value="">未获取到设备，可手动填写设备序列号</option>`;
        $("cloudChannel").innerHTML = `<option value="">无通道</option>`;
        $("cloudDevicesHint").textContent = "接口返回 0 台设备，请检查应用下是否已绑定或分享设备。";
        return;
      }
      deviceSelect.innerHTML = state.devices
        .map((dev) => {
          const status = dev.deviceStatus ? ` · ${dev.deviceStatus}` : "";
          return `<option value="${esc(dev.deviceId)}">${esc(dev.deviceName || dev.deviceId)}（${esc(dev.deviceId)}）${esc(status)}</option>`;
        })
        .join("");
      $("cloudDeviceId").value = String(state.devices[0].deviceId);
      populateChannels(state.devices[0].deviceId);
      const channelCount = state.devices.reduce((acc, dev) => acc + ((dev.channels && dev.channels.length) || 0), 0);
      $("cloudDevicesHint").textContent =
        `已获取 ${state.devices.length} 台设备、${channelCount} 个通道，共请求 ${data.fetched_pages} 页` +
        (data.complete ? "。" : "（达到翻页上限，列表可能不完整，可手动填写序列号）。");
      toast("设备与通道已更新", "ok");
    } catch (err) {
      $("cloudDevicesHint").textContent = "获取设备失败：" + err.message;
      toast("获取设备失败：" + err.message, "error");
      const banner = $("cloudBanner");
      if (banner) {
        banner.className = "alert alert-error";
        banner.textContent = "获取云设备失败：" + err.message;
      }
    } finally {
      button.disabled = false;
    }
  }

  function cloudParams() {
    const deviceId = $("cloudDeviceId").value.trim();
    const channelId = $("cloudChannelId").value.trim() || "0";
    if (!deviceId) throw new Error("请填写或选择设备序列号（deviceId）");
    if (!channelId) throw new Error("请填写通道号（channelId）");
    const begin = $("cloudBegin").value;
    const end = $("cloudEnd").value;
    if (!begin || !end) throw new Error("请选择开始时间和结束时间");
    return {
      device_id: deviceId,
      channel_id: channelId,
      begin_time: begin,
      end_time: end,
      record_type: currentRecordType(),
    };
  }

  function renderCloudRecords(data) {
    const wrap = $("cloudRecordsWrap");
    const body = $("cloudRecordsBody");
    const records = data.records || [];
    const recordType = data.record_type || "cloud";
    const label = recordTypeLabel(recordType);
    $("cloudRecordsCount").textContent = `共 ${records.length} 条（${data.method}）`;
    wrap.classList.remove("hidden");
    if (!records.length) {
      body.innerHTML = `<tr><td colspan="6" class="hint">该时间段内未查询到${esc(label)}片段。</td></tr>`;
      return;
    }
    const cloudTypeLabels = {
      "1000": "事件云录像",
      "2000": "连续云录像",
      "2001": "人形检测",
      "2002": "宠物检测",
      "2003": "包裹检测",
      "2004": "车检测",
    };
    const localTypeLabels = {
      normal: "普通录像",
      event: "事件录像",
      alarm: "告警录像",
    };
    const typeLabels = recordType === "local" ? localTypeLabels : cloudTypeLabels;
    body.innerHTML = records
      .map((rec) => {
        const typeText = typeLabels[String(rec.type)] || (rec.type ? `类型 ${rec.type}` : "-");
        const encrypt = rec.encrypt_mode === 0 ? "默认" : rec.encrypt_mode === 1 ? "用户加密" : "-";
        return `<tr>
          <td>${esc(rec.record_id)}</td>
          <td>${esc(rec.begin_time)}</td>
          <td>${esc(rec.end_time)}</td>
          <td>${esc(typeText)}</td>
          <td>${rec.size !== null && rec.size !== undefined ? esc(fmtSize(rec.size)) : "-"}</td>
          <td>${esc(encrypt)}</td>
        </tr>`;
      })
      .join("");
  }

  async function queryCloudRecords() {
    let params;
    try {
      params = cloudParams();
    } catch (err) {
      toast(err.message, "error");
      return;
    }
    const label = recordTypeLabel(params.record_type);
    if (params.record_type === "local") {
      delete params.method;
    } else {
      params.method = $("cloudMethod").value;
    }
    const button = $("queryCloud");
    button.disabled = true;
    try {
      const query = new URLSearchParams(params).toString();
      const data = await api("/api/cloud/records?" + query);
      renderCloudRecords(data);
      const banner = $("cloudBanner");
      banner.className = "alert alert-ok";
      banner.textContent = `查询成功：${params.begin_time} ~ ${params.end_time} 共 ${data.count} 条${label}片段。`;
      if (!data.records.length) toast(`该时间段内没有${label}片段`, "");
    } catch (err) {
      toast(`查询${label}失败：` + err.message, "error");
      $("cloudRecordsWrap").classList.add("hidden");
      const banner = $("cloudBanner");
      banner.className = "alert alert-error";
      banner.textContent = `查询${label}失败：` + err.message;
    } finally {
      button.disabled = false;
    }
  }

  async function pullCloud() {
    let params;
    let options;
    try {
      params = cloudParams();
      options = analysisOptions();
    } catch (err) {
      toast(err.message, "error");
      return;
    }
    const label = recordTypeLabel(params.record_type);
    const payload = Object.assign({}, params, options, {
      method:
        params.record_type === "local" ? "queryLocalRecords" : $("cloudMethod").value,
      max_records: Number($("cloudMaxRecords").value) || 1,
      analyze: $("cloudAnalyze").checked,
    });
    const button = $("pullCloud");
    button.disabled = true;
    try {
      const data = await api("/api/cloud/pull", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      toast(`${label}拉取任务已提交`, "ok");
      watchTask(data.task_id, `${label}拉取：${params.device_id} 通道 ${params.channel_id}`, (task) => {
        loadVideos();
        loadTasks();
        if (task.status === "succeeded") {
          const result = task.result || {};
          const videos = result.videos || [];
          const errors = result.errors || [];
          toast(`拉取完成：成功 ${videos.length} 个片段` + (errors.length ? `，失败 ${errors.length} 项` : ""), "ok");
          if (errors.length) {
            toast("部分失败：" + (errors[0].message || "未知错误"), "error");
          }
          if (videos.length && videos[0].analysis_id) {
            loadResults(videos[0].video_id, false);
          }
        } else {
          toast(`${label}拉取失败：` + (task.error || task.message || "未知错误"), "error");
        }
      });
    } catch (err) {
      toast(`提交${label}拉取失败：` + err.message, "error");
    } finally {
      button.disabled = false;
    }
  }

  // ---------------- 事件绑定 ----------------

  function bindEvents() {
    $("uploadForm").addEventListener("submit", handleUpload);
    $("localForm").addEventListener("submit", handleLocalImport);
    $("refreshVideos").addEventListener("click", loadVideos);
    $("refreshTasks").addEventListener("click", loadTasks);
    $("refreshCloudStatus").addEventListener("click", refreshCloudStatus);
    $("refreshNvrStatus").addEventListener("click", refreshNvrStatus);
    $("pullNvr").addEventListener("click", pullNvr);
    $("nvrResultsLink").addEventListener("click", (event) => {
      event.preventDefault();
      openNvrResults(Number($("nvrResultsLink").dataset.videoId));
    });
    $("nvrResult").addEventListener("click", (event) => {
      const link = event.target.closest("a[data-nvr-results]");
      if (!link) return;
      event.preventDefault();
      openNvrResults(Number(link.dataset.nvrResults));
    });
    $("loadDevices").addEventListener("click", loadDevices);
    $("queryCloud").addEventListener("click", queryCloudRecords);
    $("pullCloud").addEventListener("click", pullCloud);
    $("cloudRecordType").addEventListener("change", syncRecordTypeUi);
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
    $("cloudDevice").addEventListener("change", (event) => {
      const id = event.target.value;
      if (!id) return;
      $("cloudDeviceId").value = id;
      populateChannels(id);
    });
    $("cloudChannel").addEventListener("change", (event) => {
      if (event.target.value !== "") $("cloudChannelId").value = event.target.value;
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
    try {
      await loadConfig();
    } catch (err) {
      showTopError("加载配置失败：" + err.message);
      toast("加载配置失败：" + err.message, "error");
    }
    await Promise.all([loadHealth(), loadVideos(), loadTasks(), loadNvrStatus()]);
    scheduleAutoRefresh();
  });
})();
