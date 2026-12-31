/* 监控视频分析 · 现代视频运营中台（原生 JS，无构建链、无外部依赖；所有动态文本均经 esc() 转义） */
(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));

  const AUTO_REFRESH_IDLE_MS = 5000;
  const AUTO_REFRESH_ACTIVE_MS = 2000;
  const DL_EST_BYTES_PER_SEC = 250000; /* 按 2 Mbps 估算原始 MP4 */
  const UI_HIDDEN_VIEWS = new Set(
    Array.isArray(window.__UI_HIDDEN_VIEWS__) ? window.__UI_HIDDEN_VIEWS__ : []
  );
  function isViewHidden(view) { return UI_HIDDEN_VIEWS.has(view); }
  function hasLegacyViewsVisible() {
    return !isViewHidden("gb") || !isViewHidden("nvr") || !isViewHidden("activity");
  }

  const NVR_FALLBACK_TEXT =
    "拉取失败时的手动兜底：在 MiBeeNvr 管理界面或客户端导出该时段录像文件，" +
    "再使用「导入检测」上传/填写本地路径并勾选「导入后自动分析」；" +
    "也可在「国标录制」的录制片段列表尝试已有片段的「下载并分析」。";

  const VIEW_META = {
    overview: { title: "概览", sub: "运行状态、本地存储占用与快捷工作流入口", apis: ["GET /api/health", "GET /api/storage", "GET /api/videos", "GET /api/tasks"] },
    import: { title: "导入与检测", sub: "本地上传 / 受控路径导入 + 本次分析设置，四个检测入口共用", apis: ["POST /api/videos/upload", "POST /api/videos/import-local", "GET /api/config"] },
    library: { title: "视频库", sub: "卡片网格 + 详情抽屉：搜索/来源/状态/排序、查看结果、分析、导出、重命名与删除", apis: ["GET /api/videos", "PATCH /api/videos/{id}", "DELETE /api/videos/{id}"] },
    results: { title: "检测结果", sub: "分析摘要 + 前端筛选/分页 + 时间轴式逐帧结果 + 帧详情抽屉", apis: ["GET /api/videos/{id}/results", "GET /api/videos/{id}/export"] },
    gb: { title: "国标取流录制", sub: "单路 INVITE / 定时录制 / 手动 BYE / 录制片段下载导入", apis: ["POST /api/gb28181/channels/{id}/capture", "GET /api/gb28181/channels"] },
    dahua: { title: "大华直连", sub: "局域网 NVR NetSDK 直连：浏览通道、按时间查询录像并快速下载转封装分析", apis: ["GET /api/dahua/status", "GET /api/dahua/channels", "GET /api/dahua/records", "POST /api/dahua/download"] },
    preview: { title: "通道预览", sub: "刷新时通过大华 NetSDK 对所选录像机全部通道各截取一帧 JPEG（非实时视频），一次只截取一台录像机", apis: ["POST /api/dahua/preview/capture", "GET /api/dahua/preview/jobs/{job_id}", "GET /api/dahua/preview/latest", "GET /api/dahua/preview/image/{nvr_id}/{channel}"] },
    nvr: { title: "NVR 已保存录像", sub: "查询设备侧录像索引并拉取（回放/下载）分析，单次最多 120 秒", apis: ["GET /api/gb28181/channels/{id}/records", "POST /api/gb28181/channels/{id}/records/fetch"] },
    activity: { title: "活动回放", sub: "按需扫描有人活动的时间段（1 fps · ≤24h · 相邻 ≤30s 已合并）· 原始 MP4 页内播放 / 任意时间段下载（不进入视频库）", apis: ["GET /api/activity/segments", "POST /api/activity/scans", "POST /api/activity/play", "POST /api/gb28181/channels/{id}/download"] },
    config: { title: "配置", sub: "大华 NVR 连接配置与通道映射：页面保存自动写入项目根目录 .env 并热加载生效（密码不回显）", apis: ["GET /api/dahua/config", "PUT /api/dahua/config", "GET /api/dahua/mappings", "POST /api/dahua/mappings/auto", "PUT /api/dahua/mappings"] },
    tasks: { title: "任务中心", sub: "进行中任务与历史任务（自动轮询：空闲 5s / 活跃 2s）", apis: ["GET /api/tasks", "GET /api/tasks/{task_id}"] },
  };

  function actPlaybackIdle(seq) {
    return {
      status: "idle", seq: seq || 0, segId: null, taskId: null, timer: null,
      playbackId: null, fileUrl: null, downloadUrl: null, deleteUrl: null, filename: null,
      expiresAt: null, ttlSec: null, durationSec: 0, sizeBytes: 0, codec: "", clamped: false,
      notice: "", message: "", progress: 0, error: null, decodeFailed: false, deleteReason: null,
    };
  }
  function actDownloadIdle(seq) {
    return {
      status: "idle", seq: seq || 0, taskId: null, timer: null, progress: 0, message: "",
      downloadId: null, downloadUrl: null, deleteUrl: null, filename: null, sizeBytes: 0,
      durationSec: 0, expiresAt: null, ttlSec: null, codec: "", deleteReason: null, saved: false, error: null,
    };
  }

  const state = {
    view: "overview",
    config: null,
    health: null,
    storage: null,
    videos: [],
    tasks: [],
    channels: [],
    watched: new Map(),
    pollTimer: null,
    polling: false,
    initialized: false,
    autoRefreshTimer: null,
    refreshInFlight: false,
    videosLoading: false,
    videosReloadQueued: false,
    tasksLoading: false,
    videosSignature: "",
    tasksSignature: "",
    channelSignature: "",
    channelsError: "",
    lib: { search: "", source: "", status: "", sort: "newest", menuOpenId: null, drawerVideoId: null },
    result: {
      videoId: null, data: null, loadingKey: null, retryKey: "", onlyPerson: false,
      minConf: 0, timeStart: "", timeEnd: "", sort: "time-asc", pageSize: 6, page: 1,
      summaryCollapsed: false, drawerFrameIndex: null, autoSelected: false,
    },
    gb: { records: null },
    dahua: { status: null, nvrId: "", channels: [], records: [], query: null, loading: false, channelsLoading: false, channelsLoadedFor: "" },
    preview: { nvrId: "", streamType: "main", jobId: null, timer: null, data: null, loading: false, loadingFor: "", uploadedAt: "" },
    configEditor: { loading: false, loaded: false, error: "", data: null, rows: [] },
    mapping: { nvrId: "", loading: false, error: "", data: null },
    auth: { status: null, gateMode: "", submitting: false },
    access: { loading: false, loaded: false, error: "", data: null },
    appStarted: false,
    nvr: { records: [], query: null, loading: false },
    act: {
      range: "lastHour", customStart: "", customEnd: "",
      scanning: false, scanTaskId: null, scanTimer: null, scanSeq: 0, scanCancelReq: false,
      scanStartedAt: 0, scanStatus: "idle", scanData: null, scanError: null, scanEta: null,
      segments: [], segmentsMeta: null, selectedSegId: null,
      playbackSeq: 0, downloadSeq: 0, playerNotice: "",
      playback: actPlaybackIdle(0),
      download: actDownloadIdle(0),
      dlStart: "", dlEnd: "",
    },
    taskTypeFilter: "",
    modal: { open: false, busy: false, confirmDisabled: false },
    modalLastFocus: null,
    drawerLastFocus: null,
  };

  // ---------------- 基础工具 ----------------

  function esc(value) {
    return String(value === null || value === undefined ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }
  function pad(num) { return String(num).padStart(2, "0"); }
  function fmtSize(bytes) {
    const n = Number(bytes || 0);
    if (n >= 1024 * 1024 * 1024) return (n / (1024 * 1024 * 1024)).toFixed(2) + " GB";
    if (n >= 1024 * 1024) return (n / (1024 * 1024)).toFixed(1) + " MB";
    if (n >= 1024) return (n / 1024).toFixed(1) + " KB";
    return Math.round(n) + " B";
  }
  function fmtDuration(sec) {
    const s = Math.max(0, Math.round(Number(sec) || 0));
    const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
    return h > 0 ? `${h}:${pad(m)}:${pad(r)}` : `${pad(m)}:${pad(r)}`;
  }
  function fmtSeconds(sec) {
    const n = Number(sec);
    if (!Number.isFinite(n)) return "-";
    return n.toFixed(1) + " 秒";
  }
  function fmtClock(sec) {
    const s = Math.max(0, Number(sec) || 0);
    const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
    const secText = r.toFixed(1).padStart(4, "0");
    return h > 0 ? `${h}:${pad(m)}:${secText}` : `${pad(m)}:${secText}`;
  }
  function fmtIso(iso) {
    if (!iso) return "-";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  }
  function fmtShort(iso) {
    if (!iso) return "-";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }
  function fmtDateKey(iso) {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso || "-").slice(0, 10);
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  }
  function fmtNum(value, digits) {
    const n = Number(value);
    if (!Number.isFinite(n)) return "-";
    return n.toFixed(digits === undefined ? 1 : digits);
  }
  function fmtLocalInput(date) {
    const d = date instanceof Date ? date : new Date(date);
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  }
  function parseLocalInput(value) {
    if (!value) return null;
    const d = new Date(value);
    return Number.isNaN(d.getTime()) ? null : d;
  }
  function sourceLabel(source) {
    return { upload: "本地上传", local_path: "本地路径", gb28181: "国标录制 / NVR", dahua_netsdk: "大华局域网直连" }[source] || source || "-";
  }
  function statusLabel(status) {
    return {
      imported: "待分析", analyzing: "分析中", analyzed: "已分析", failed: "分析失败",
      queued: "排队中", running: "运行中", succeeded: "已完成", cancelled: "已取消",
    }[status] || status || "未知";
  }
  function taskTypeLabel(type) {
    return {
      analysis: "视频分析", gb28181_capture: "国标录制取流", gb28181_import: "国标录像下载导入",
      gb28181_history: "NVR 已保存录像拉取", dahua_download: "大华 NetSDK 直连下载",
      activity_scan: "人形活动扫描",
      activity_playback: "活动片段播放拉取", nvr_download: "NVR 时间段下载",
    }[type] || type || "任务";
  }
  function statusClass(status) {
    if (status === "succeeded" || status === "analyzed") return "ok";
    if (status === "running" || status === "analyzing" || status === "queued") return "info";
    if (status === "failed") return "err";
    if (status === "cancelled") return "warn";
    return "muted";
  }

  function toast(message, kind) {
    const box = $("toasts");
    if (!box) return;
    const el = document.createElement("div");
    el.className = "toast" + (kind ? " " + kind : "");
    el.textContent = String(message || "");
    box.appendChild(el);
    setTimeout(() => el.remove(), kind === "err" ? 7000 : 4500);
  }
  function showGlobalError(message) {
    const el = $("globalAlert");
    if (!el) return;
    el.textContent = message;
    el.classList.remove("hidden");
  }
  function clearGlobalError() {
    const el = $("globalAlert");
    if (!el) return;
    el.classList.add("hidden");
    el.textContent = "";
  }

  function localServiceHint() {
    const host = (typeof location !== "undefined" && location.host) ? location.host : "127.0.0.1:8000";
    return `无法连接本地服务（${host}）：服务可能未启动或已退出，请确认 8000 常驻进程正常运行后重试`;
  }

  async function api(url, options) {
    const opts = Object.assign({}, options || {});
    let resp;
    try {
      resp = await fetch(url, opts);
    } catch (err) {
      if (err && err.name === "AbortError") {
        throw new Error("请求超时，请稍后重试");
      }
      const netErr = new Error(localServiceHint());
      netErr.network = true;
      netErr.cause = err;
      throw netErr;
    }
    const contentType = resp.headers.get("content-type") || "";
    let data = null;
    if (resp.status === 204) {
      data = null;
    } else if (contentType.includes("application/json")) {
      data = await resp.json().catch(() => null);
    } else {
      data = await resp.text().catch(() => null);
    }
    if (resp.status === 401) {
      clearTimeout(state.autoRefreshTimer);
      state.autoRefreshTimer = null;
      try { sessionStorage.setItem("monitorAuthMessage", "登录状态已失效，请重新登录"); } catch (err) { /* ignore */ }
      window.location.reload();
      const authErr = new Error((data && data.detail) || "请先登录管理员账号");
      authErr.status = 401;
      throw authErr;
    }
    if (!resp.ok) {
      let detail = data && typeof data === "object" ? data.detail : data;
      if (Array.isArray(detail)) {
        detail = detail.map((item) => (item && item.msg) || JSON.stringify(item)).join("；");
      } else if (detail && typeof detail === "object") {
        detail = JSON.stringify(detail);
      }
      if (resp.status === 502 && !String(url || "").startsWith("/api/dahua") && /MiBeeNvr|连接|超时|上游/.test(String(detail || ""))) {
        detail = `${detail}（请检查本机 SSH 隧道 127.0.0.1:19090 与 VPS MiBeeNvr；应用会自动重连隧道，稍后可重试）`;
      }
      const err = new Error(detail || `请求失败（HTTP ${resp.status}）`);
      err.status = resp.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  // ---------------- 弹窗 / 抽屉 ----------------

  function openModal(opts) {
    const root = $("modalRoot");
    if (!root) return;
    if (!state.modal.open) state.modalLastFocus = document.activeElement;
    state.modal.open = true;
    state.modal.busy = false;
    state.modal.confirmDisabled = Boolean(opts.confirmDisabled);
    const kv = Array.isArray(opts.kv) && opts.kv.length
      ? `<dl class="modal-kv">${opts.kv.map((k) => `<dt>${esc(k[0])}</dt><dd>${k[1]}</dd>`).join("")}</dl>`
      : "";
    root.innerHTML = `<div class="modal-backdrop" data-act="modal-backdrop">
      <div class="modal ${opts.wide ? "wide" : ""}" role="dialog" aria-modal="true" aria-label="${esc(opts.title || "对话框")}">
        <div class="modal-head"><h3>${esc(opts.title || "")}</h3><button class="btn btn-ghost btn-icon" type="button" data-act="modal-cancel" aria-label="关闭">✕</button></div>
        <div class="modal-body">${opts.body || ""}${kv}</div>
        ${opts.api ? `<div class="api-strip"><code class="api">${esc(opts.api)}</code></div>` : ""}
        <div id="modalError" class="modal-error hidden" role="alert"></div>
        <div class="modal-foot">
          ${opts.hideCancel ? "" : `<button class="btn" type="button" data-act="modal-cancel">${esc(opts.cancelText || "取消")}</button>`}
          ${opts.hideConfirm ? "" : `<button class="btn ${opts.danger ? "btn-danger" : "btn-primary"}" type="button" data-act="modal-confirm" id="modalConfirmBtn" ${opts.confirmDisabled ? "disabled" : ""}>${esc(opts.confirmText || "确认")}</button>`}
        </div>
      </div>
    </div>`;
    state.modal.onConfirm = typeof opts.onConfirm === "function" ? opts.onConfirm : null;
    let target = null;
    if (opts.focusSelector) target = root.querySelector(opts.focusSelector);
    if (!target) target = root.querySelector("#modalConfirmBtn") || root.querySelector('[data-act="modal-cancel"]');
    if (target && typeof target.focus === "function") target.focus();
    if (target && opts.selectText && typeof target.select === "function") target.select();
  }

  function setModalError(message) {
    const err = $("modalError");
    if (!err) return;
    err.textContent = String(message || "");
    err.classList.toggle("hidden", !message);
  }

  function closeModal() {
    const root = $("modalRoot");
    if (root) root.innerHTML = "";
    state.modal.open = false;
    state.modal.onConfirm = null;
    state.modal.confirmDisabled = false;
    const prev = state.modalLastFocus;
    state.modalLastFocus = null;
    if (prev && prev.isConnected && typeof prev.focus === "function") {
      try { prev.focus(); } catch (err) { /* ignore */ }
    }
  }

  async function handleModalConfirm() {
    if (state.modal.busy || state.modal.confirmDisabled) return;
    const fn = state.modal.onConfirm;
    if (!fn) { closeModal(); return; }
    const btn = $("modalConfirmBtn");
    state.modal.busy = true;
    setModalError("");
    if (btn) btn.disabled = true;
    try {
      await fn();
    } catch (err) {
      setModalError(err && err.message ? err.message : "操作失败");
    } finally {
      state.modal.busy = false;
      const alive = $("modalConfirmBtn");
      if (alive && !state.modal.confirmDisabled) alive.disabled = false;
    }
  }

  function showDrawer() {
    const drawer = $("frameDrawer");
    const backdrop = $("drawerBackdrop");
    if (backdrop) backdrop.classList.remove("hidden");
    if (drawer) drawer.classList.remove("hidden");
  }
  function hideDrawer() {
    const drawer = $("frameDrawer");
    const backdrop = $("drawerBackdrop");
    if (backdrop) backdrop.classList.add("hidden");
    if (drawer) drawer.classList.add("hidden");
  }
  function closeDrawer() {
    const wasOpen = Boolean(
      (state.lib.drawerVideoId !== null || state.result.drawerFrameIndex !== null) &&
      $("frameDrawer") && !$("frameDrawer").classList.contains("hidden")
    );
    state.lib.drawerVideoId = null;
    state.result.drawerFrameIndex = null;
    hideDrawer();
    const prev = state.drawerLastFocus;
    state.drawerLastFocus = null;
    if (wasOpen && prev && prev.isConnected && typeof prev.focus === "function") {
      try { prev.focus(); } catch (err) { /* ignore */ }
    }
  }
  function openDrawerShell() {
    const drawer = $("frameDrawer");
    if (drawer && drawer.classList.contains("hidden")) {
      state.drawerLastFocus = document.activeElement;
    }
    showDrawer();
    const closeBtn = $("drawerCloseBtn");
    if (closeBtn && typeof closeBtn.focus === "function") {
      try { closeBtn.focus(); } catch (err) { /* ignore */ }
    }
  }

  // ---------------- 导航 / 顶部状态 ----------------

  function applyUiVisibility() {
    $$("[data-go]").forEach((el) => {
      if (isViewHidden(el.dataset.go)) el.classList.add("hidden");
    });
    $$(".view").forEach((el) => {
      const view = el.id.replace(/^view-/, "");
      if (isViewHidden(view)) el.classList.add("hidden");
    });
    $$("#taskTypeFilter option[data-view]").forEach((opt) => {
      if (isViewHidden(opt.dataset.view)) {
        opt.hidden = true;
        opt.disabled = true;
      }
    });
    if (state.taskTypeFilter) {
      const selected = document.querySelector(`#taskTypeFilter option[value="${CSS.escape(state.taskTypeFilter)}"]`);
      if (!selected || selected.disabled) state.taskTypeFilter = "";
    }
    const legacy = hasLegacyViewsVisible();
    if ($("topNoticeTraffic")) {
      $("topNoticeTraffic").textContent = legacy
        ? "流量走大华局域网 SDK / VPS 国标平台，不走乐橙"
        : "流量只走大华局域网 SDK + 本地分析，不走乐橙";
      $("topNoticeTraffic").title = legacy
        ? "局域网 NVR 走大华 NetSDK 直连；其余走自建 VPS 国标平台；均不调用乐橙云"
        : "本地视频分析 + 大华 NetSDK 局域网直连，不调用乐橙云";
    }
    if ($("policy1Title") && $("policy1Desc")) {
      $("policy1Title").textContent = legacy
        ? "局域网 NVR 优先大华 NetSDK 直连，其余走 VPS 国标平台，不调用乐橙云"
        : "本地视频分析 + 大华 NetSDK 局域网直连，不调用乐橙云";
      $("policy1Desc").textContent = legacy
        ? "局域网录像机通过官方 dhnetsdk.dll 直接查询/快速下载回放（绕过 VPS/SSH 与实时回放）；其他取流/录制/回放仍走自建 VPS 国标平台（MiBeeNvr），不产生乐橙云流量。"
        : "局域网录像机通过官方 dhnetsdk.dll 直接查询/快速下载回放（无需 VPS/SSH），下载 DAV 无损转封装 MP4 后进入本地人形检测流水线。";
    }
    if ($("policy3Title") && $("policy3Desc")) {
      $("policy3Title").textContent = "用完即删";
      $("policy3Desc").textContent = legacy
        ? "活动回放播放临时文件用完即删；下载临时文件位于 data/downloads/，完整下载后立即删除（TTL 600 秒兜底）；VPS 本次拉取录像立即删除并复核。"
        : "大华直连下载临时文件位于 data/，转封装与任务结束后自动清理；本地分析成功后立即删除源视频，仅保留检测结果、缩略图、抽帧与标注图。";
    }
    if ($("taskHint")) {
      $("taskHint").textContent = legacy
        ? "活动扫描可在「活动回放」中取消（POST /api/activity/scans/{task_id}/cancel，保留已完成分块与已发现片段）；任务中心展示 activity_scan / activity_playback / nvr_download / gb28181_* 等类型及 queued / running / succeeded / failed / cancelled 状态。"
        : "任务中心展示 analysis / dahua_download 等类型及 queued / running / succeeded / failed / cancelled 状态。";
    }
  }

  function go(view) {
    if (!VIEW_META[view] || isViewHidden(view)) view = "overview";
    if (state.view === "activity" && view !== "activity") {
      closePlayback(true);
    }
    state.view = view;
    state.lib.menuOpenId = null;
    if (state.modal.open) { state.modal.busy = false; closeModal(); }
    closeDrawer();
    $$(".view").forEach((el) => el.classList.toggle("active", el.id === "view-" + view));
    $$(".tab[data-go]").forEach((el) => el.classList.toggle("active", el.dataset.go === view));
    const meta = VIEW_META[view];
    if ($("pageTitle")) $("pageTitle").textContent = meta.title;
    if ($("pageSub")) $("pageSub").textContent = meta.sub;
    if ($("pageApiHints")) {
      $("pageApiHints").innerHTML = meta.apis.map((t) => `<code class="api">${esc(t)}</code>`).join("");
    }
    try { window.scrollTo(0, 0); } catch (err) { /* ignore */ }
    renderActiveView();
    if (view === "dahua") {
      initDahuaDefaults();
      ensureDahuaChannels();
    }
    if (view === "preview") ensurePreviewLoaded();
    if (view === "config") { loadDahuaConfigEditor(); loadDahuaMapping(); }
    if (view === "config") loadAccessConfig();
    if (view === "activity") updateDownloadEstimate();
  }

  function renderActiveView() {
    renderTopStatus();
    if (state.view === "overview") { renderOverview(); return; }
    if (state.view === "config") { renderDahuaConfigEditor(); renderDahuaMapping(); return; }
    if (state.view === "preview") { renderPreviewState(); return; }
    renderLibrary();
    if (state.view === "results") renderResults();
    if (state.view === "gb") renderGbStatus((state.config && state.config.gb28181) || {});
    if (state.view === "dahua") renderDahuaState();
    if (state.view === "nvr") renderNvrState();
    if (state.view === "activity") {
      renderActivityConfig();
      renderScanPanel();
      renderActivitySegments();
      renderPlayer();
      renderDownloadProgress();
      renderDownloadResult();
      updateDownloadEstimate();
    }
    if (state.view === "tasks") renderTasks();
  }

  function renderTopStatus() {
    const count = $("navVideoCount");
    if (count) count.textContent = String(state.videos.length);
    const active = state.tasks.some((t) => t.status === "queued" || t.status === "running");
    const dot = $("navTaskDot");
    if (dot) dot.style.display = active ? "inline-block" : "none";
    const el = $("topStorageMini");
    if (!el) return;
    const healthOk = state.health && state.health.status === "ok";
    const storage = state.storage;
    if (!healthOk && !storage) {
      el.textContent = state.health ? "服务异常" : "检查中…";
      el.title = "GET /api/health · GET /api/storage";
      return;
    }
    let text = healthOk ? "服务正常" : "服务降级";
    if (storage) {
      const pct = Number(storage.usage_percent || 0).toFixed(1);
      text += ` · 存储 ${pct}%`;
    }
    el.textContent = text;
    el.title = storage
      ? `GET /api/health · GET /api/storage · 已用 ${fmtSize(storage.used_bytes)} / ${fmtSize(storage.limit_bytes)}（上限 ${storage.limit_mb ?? 1024} MB，${Number(storage.usage_percent || 0).toFixed(1)}%）· 剩余 ${fmtSize(storage.remaining_bytes)} · 源视频文件 ${storage.video_files} 个`
      : "GET /api/health · GET /api/storage";
  }

  // ---------------- 配置 / 健康 / 存储 ----------------

  function renderGbStatus(info) {
    const configured = Boolean(info && info.configured);
    const banner = $("gbBanner");
    if (banner) {
      if (configured) {
        banner.className = "alert ok";
        banner.innerHTML =
          `<strong>国标接口已配置：</strong>${esc(info.base_url || "-")}。默认录制 ${esc(info.default_record_seconds ?? 30)} 秒（最长 ${esc(info.max_record_seconds ?? 300)} 秒，落盘等待 ${esc(info.recording_wait_sec ?? 30)} 秒）；NVR 已保存录像单次最多拉取 ${esc(info.history_max_fetch_sec ?? 120)} 秒。凭据只从本机 .env 读取，页面不展示。流量只走 VPS 国标平台，不走乐橙。`;
      } else {
        const missing = info && Array.isArray(info.missing) && info.missing.length ? `（缺少：${esc(info.missing.join(" / "))}）` : "";
        banner.className = "alert";
        banner.innerHTML = esc((info && info.message) || `未配置 MiBeeNvr 接口${missing}：请在项目根目录 .env 中设置 MIBEENVR_BASE_URL / MIBEENVR_USERNAME / MIBEENVR_PASSWORD 后重启服务。本地视频导入/分析不受影响。`);
      }
    }
    const maxSeconds = Number((info && info.max_record_seconds) || 300);
    if ($("gbDuration")) {
      $("gbDuration").max = String(maxSeconds);
      if (!$("gbDuration").value || Number($("gbDuration").value) > maxSeconds) {
        $("gbDuration").value = String((info && info.default_record_seconds) || 30);
      }
    }
    if ($("nvrLimitHint")) {
      const maxFetch = Number((info && info.history_max_fetch_sec) || 120);
      $("nvrLimitHint").textContent =
        `单次最多拉取所选开始时间起 ${maxFetch} 秒（超出自动截断）；单路操作，任务结束、0 帧/BYE 或超时后后端自动停止拉取，避免 VPS 长流。不修改 VPS 配置、不开启连续录像。流量只走 VPS 国标平台，不走乐橙。`;
    }
  }

  function renderActivityConfig() {
    const lim = actLimits();
    const gb = (state.config && state.config.gb28181) || {};
    const banner = $("actBanner");
    if (banner) {
      if (gb.configured === false) {
        banner.className = "alert err";
        banner.textContent = "未配置 MiBeeNvr 国标接口：无法扫描/播放/下载。请在本机 .env 配置 MIBEENVR_* 后重启服务（所有视频流量只走 VPS MiBeeNvr 国标平台，不调用乐橙云）。";
      } else {
        banner.className = "alert ok";
        banner.textContent =
          `MiBeeNvr 国标接口已配置（${gb.base_url || "http://127.0.0.1:19090"}）；所有视频流量只走 VPS MiBeeNvr 国标平台（SSH 隧道 127.0.0.1:19090），不调用乐橙云；固定 ${lim.sampleFps} fps 采样，相邻检出 ≤${lim.mergeGap} 秒合并为同一段。`;
      }
    }
    if ($("actLimitsHint")) {
      $("actLimitsHint").innerHTML =
        `扫描说明：仅点击「开始扫描（按需）」后调用 <code class="mono">POST /api/activity/scans</code>（固定 ${esc(lim.sampleFps)} fps、分块 ${esc(lim.chunkSec)} 秒串行、单次范围最多 ${esc(lim.scanMaxHours)} 小时、相邻检出间隔 ≤${esc(lim.mergeGap)} 秒自动合并）；进度/分块/覆盖通过 <code class="mono">GET /api/activity/scans/{task_id}</code> 轮询；<code class="mono">POST /api/activity/scans/{task_id}/cancel</code> 可取消（已完成分块与已发现片段保留，再次扫描复用已覆盖分块）；已有运行中扫描任务时返回 409。扫描只写活动索引，不写入视频库。`;
    }
    if ($("actDlInfo")) {
      $("actDlInfo").innerHTML =
        `任选起止时间段下载该通道的原始 MP4（H.265/HEVC，不转码）：单次最长 ${Math.round(lim.downloadMaxSec / 60)} 分钟（${esc(lim.downloadMaxSec)} 秒）且原始文件 ≤${esc(lim.downloadMaxMb)} MB，超过会禁用并提示（后端返回 400，不截断）；下载文件位于 <code>data/downloads/</code> 临时目录，完整下载后立即删除（TTL ${esc(lim.downloadTtlSec)} 秒兜底），不进入视频库、不新增 videos 记录、不占用 1GB 视频库配额；VPS 录像下载后立即删除并复核。流量只走 VPS 国标平台，不走乐橙。`;
    }
    if ($("actPlayerInfo") && state.act.playback.status === "idle" && !state.act.playerNotice && !state.act.playback.error) {
      $("actPlayerInfo").innerHTML = playerIdleInfo();
    }
  }

  function playerIdleInfo() {
    const lim = actLimits();
    return `播放临时文件位于 <code>data/playback/</code>，用完即删：关闭、切换片段、播放结束（ended）调用 <code>DELETE /api/activity/play/{playback_id}</code>；服务端 TTL ${esc(lim.playbackTtlSec)} 秒兜底清理。浏览器无法解码 H.265/HEVC（error.code=3/4）时给出中文提示，并提供 <code>/download</code> 下载原始 MP4 兜底；服务端不转码，播放文件不进入视频库。`;
  }

  async function loadConfig() {
    const config = await api("/api/config");
    state.config = config;
    const d = config.defaults || {};
    if (!state.initialized) {
      if ($("optFps")) $("optFps").value = d.frame_fps;
      if ($("optConf")) $("optConf").value = d.confidence_threshold;
      if ($("optMaxFrames")) $("optMaxFrames").value = d.max_frames;
      if ($("optIou")) $("optIou").value = d.iou_threshold;
      if ($("optInputSize")) {
        const sizes = config.allowed_model_input_sizes || [640];
        $("optInputSize").innerHTML = sizes
          .map((size) => `<option value="${esc(size)}"${Number(size) === Number(d.model_input_size) ? " selected" : ""}>${esc(size)} × ${esc(size)}</option>`)
          .join("");
      }
      const gb = config.gb28181 || {};
      if ($("gbDuration")) $("gbDuration").value = String(gb.default_record_seconds ?? 30);
      state.initialized = true;
    }
    const roots = (config.import_allowed_roots || []).join("、");
    if ($("importHint")) {
      $("importHint").textContent =
        `允许的本地导入目录：${roots}。上传/导入会把文件复制到 data/videos；单文件上限 ${d.max_upload_mb} MB；本地源视频总量上限 ${d.video_storage_max_mb ?? 1024} MB，超限时自动删除最旧的已完成分析视频源文件。`;
    }
    if ($("analysisHint")) {
      $("analysisHint").textContent =
        `默认按 ${d.frame_fps} fps 抽帧，最大 ${d.max_frames} 帧；本地 CPU 推理 YOLO11n ONNX，只保留 COCO person（人形）类别；模型输入尺寸可选 ${(config.allowed_model_input_sizes || [640]).join(" / ")}。分析成功后自动删除源视频（本地 data/videos 总量上限 ${d.video_storage_max_mb ?? 1024} MB），检测结果/缩略图/抽帧/标注图保留。`;
    }
    renderGbStatus(config.gb28181 || {});
    if (config.dahua) state.dahua.status = config.dahua;
    renderDahuaNvrs();
    renderPreviewNvrs();
    initDahuaDefaults();
    if (state.view === "dahua") renderDahuaState();
    if (state.view === "preview") renderPreviewState();
    if (!state.act.customStart || !state.act.customEnd) initActivityRanges();
    renderActivityConfig();
  }

  async function loadHealth() {
    try {
      state.health = await api("/api/health");
      clearGlobalError();
    } catch (err) {
      state.health = null;
      showGlobalError("健康检查失败：" + err.message);
    }
    renderTopStatus();
    if (state.view === "overview") renderOverviewHealth();
  }

  async function loadStorage() {
    try {
      state.storage = await api("/api/storage");
    } catch (err) {
      toast("加载存储占用失败：" + err.message, "err");
    }
    renderTopStatus();
    if (state.view === "overview") renderOverviewStorage();
  }

  // ---------------- 概览 ----------------

  function storageInfo() {
    const s = state.storage || { used_bytes: 0, limit_bytes: 0, limit_mb: 1024, remaining_bytes: 0, usage_percent: 0, video_files: 0, over_limit: false };
    const pct = s.limit_bytes ? Math.round((Number(s.used_bytes) / Number(s.limit_bytes)) * 1000) / 10 : 0;
    return {
      used: Number(s.used_bytes || 0), limit: Number(s.limit_bytes || 0), usedText: fmtSize(s.used_bytes),
      limitText: fmtSize(s.limit_bytes), pct, remaining: Math.max(0, Number(s.limit_bytes || 0) - Number(s.used_bytes || 0)),
      remainingText: fmtSize(Math.max(0, Number(s.remaining_bytes || 0))), over: Boolean(s.over_limit),
      files: Number(s.video_files || 0), limitMb: s.limit_mb ?? 1024, loaded: Boolean(state.storage),
    };
  }

  function storageCardHtml() {
    const i = storageInfo();
    if (!i.loaded) return `<div class="empty">正在读取存储占用…</div>`;
    return `<div class="row-between"><div><div style="font-size:13px;font-weight:650">已用 ${esc(i.usedText)} / ${esc(i.limitText)}</div><div class="hint">上限 ${esc(i.limitMb)} MB · ${esc(i.pct)}%${i.over ? " · 已超限" : ""}</div></div><span class="pill ${i.over ? "err" : "ok"}">${i.over ? "已超限" : "正常"}</span></div>
      <div class="storage-bar ${i.over ? "over" : ""}" style="margin-top:12px"><i style="width:${Math.min(100, i.pct)}%"></i></div>
      <div class="storage-meta"><span>已用 ${esc(i.usedText)} · 剩余 ${esc(i.remainingText)} · 源视频文件 ${esc(i.files)} 个</span><span class="mono">${esc(i.pct)}% / 1 GB</span></div>
      <div class="hint" style="margin-top:9px">策略：分析成功后立即删除本地源视频（保留检测结果、缩略图、抽帧与标注图）；总量超限时自动清理最旧已完成分析视频的源文件；待分析 / 分析中 / 分析失败的源视频不会被自动淘汰。</div>`;
  }

  function renderOverviewStorage() {
    const box = $("overviewStorage");
    if (!box) return;
    box.innerHTML = storageCardHtml();
  }

  function renderOverviewHealth() {
    const box = $("overviewHealth");
    if (!box) return;
    const h = state.health;
    if (!h) {
      box.innerHTML = `<div class="alert err">无法读取 /api/health，请检查本地服务是否运行。</div>`;
      return;
    }
    const ff = h.ffmpeg || {};
    const model = h.model || {};
    const gb = h.gb28181 || {};
    const dahua = h.dahua || {};
    const st = h.storage || {};
    const line = (label, value, ok) => `<div class="health-line"><span>${esc(label)}</span><b><span class="pill ${ok === true ? "ok" : ok === false ? "err" : "muted"}">${esc(value)}</span></b></div>`;
    const lines = [
      line("服务状态 / 版本", `${h.status || "-"} · v${h.version || "-"}`, h.status === "ok"),
      line("数据库", h.database && h.database.ok ? "正常" : "异常", Boolean(h.database && h.database.ok)),
      line("ffmpeg", ff.available ? (ff.version || "可用") : (ff.error || "不可用"), Boolean(ff.available)),
      line("人形模型", model.exists ? `${model.name || "模型"} 已就绪` : (model.auto_download ? "首次分析时下载" : "模型缺失"), Boolean(model.exists)),
    ];
    if (!isViewHidden("gb")) {
      lines.push(line("国标接口", gb.configured ? `已配置 · ${gb.base_url || ""}` : "未配置", Boolean(gb.configured)));
    }
    lines.push(
      line("大华局域网直连", dahua.ready ? `已就绪 · ${dahua.host || ""}:${dahua.port || ""}` : (dahua.configured ? "已配置凭据但缺少 SDK" : "未配置"), Boolean(dahua.ready)),
      line("存储占用", `${fmtSize(st.used_bytes)} / ${fmtSize(st.limit_bytes)} · ${Number(st.usage_percent || 0).toFixed(1)}% · 文件 ${st.video_files ?? 0}`, !st.over_limit),
    );
    box.innerHTML = lines.join("");
  }

  function analyzedList() {
    return state.videos.filter((v) => v.latest_analysis && v.latest_analysis.status === "succeeded");
  }

  function renderOverview() {
    const grid = $("overviewKpis");
    if (!grid) return;
    const analyzed = analyzedList();
    const withPerson = analyzed.filter((v) => (v.latest_analysis.frames_with_person || 0) > 0);
    const active = state.tasks.filter((t) => t.status === "queued" || t.status === "running");
    const info = storageInfo();
    const kpis = [
      { label: "视频总数", val: state.videos.length, unit: "个", hint: `已分析 ${analyzed.length} · 待分析 ${state.videos.filter((v) => v.status === "imported").length} · 失败 ${state.videos.filter((v) => v.status === "failed").length}`, api: "GET /api/videos?limit=50&offset=0", svg: `<rect x="3" y="5" width="18" height="14" rx="2.5"/><path d="M10 9.5v5l4.5-2.5L10 9.5Z"/>` },
      { label: "检出人形的视频", val: `${withPerson.length}`, unit: `/ ${analyzed.length} 已分析`, hint: `累计源视频保留 ${info.files} 个 · 结果与帧已留存`, api: "GET /api/videos · latest_analysis", svg: `<circle cx="12" cy="8" r="3.2"/><path d="M5 20c.6-4 3.2-6 7-6s6.4 2 7 6"/>` },
      { label: "活跃任务", val: active.length, unit: "个", hint: active.length ? active.map((t) => statusLabel(t.status) + " " + (t.progress || 0) + "%").join(" · ") : "当前无排队或运行中任务", api: "GET /api/tasks?limit=50", svg: `<path d="M12 7v5l3.5 2"/><circle cx="12" cy="12" r="9"/>` },
      { label: "本地视频存储", val: `${info.pct}%`, unit: `已用 ${info.usedText}`, hint: `上限 ${info.limitMb} MB · 剩余 ${info.remainingText} · ${info.files} 个源视频`, api: "GET /api/storage", svg: `<ellipse cx="12" cy="5.5" rx="7.5" ry="2.8"/><path d="M4.5 5.5v13c0 1.5 3.4 2.8 7.5 2.8s7.5-1.3 7.5-2.8v-13"/>` },
    ];
    grid.innerHTML = kpis.map((k) => `<div class="kpi"><div class="k-top"><span class="k-icon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">${k.svg}</svg></span>${esc(k.label)}</div><div class="k-val">${esc(k.val)}<small>${esc(k.unit)}</small></div><div class="k-hint">${esc(k.hint)}</div><code class="api">${esc(k.api)}</code></div>`).join("");
    renderOverviewStorage();
    renderOverviewHealth();
    if ($("overviewTasks")) {
      $("overviewTasks").innerHTML = state.tasks.slice(0, 5).map((t) => taskItemHtml(t)).join("") || `<div class="empty">暂无任务记录。</div>`;
    }
    if ($("overviewVideos")) {
      const recent = state.videos.slice(0, 3);
      $("overviewVideos").innerHTML = recent.map((v) => {
        const st = videoStatusMeta(v);
        const thumb = v.thumbnail_url
          ? `<img src="${esc(v.thumbnail_url)}" alt="${esc(v.original_name)} 缩略图" loading="lazy">`
          : `<div class="no-thumb">暂无缩略图</div>`;
        return `<div class="mini-video" data-act="video-detail" data-id="${esc(v.id)}" role="button" tabindex="0">
          <div class="mini-thumb">${thumb}</div>
          <div class="mv-body"><div class="mv-name">${esc(v.original_name)}</div><div class="mv-meta">#${esc(v.id)} · ${esc(sourceLabel(v.source))} · ${esc(fmtDuration(v.duration_sec))} · ${esc(fmtShort(v.imported_at))}</div><span class="pill ${st.cls}">${esc(st.text)}</span></div>
        </div>`;
      }).join("") || `<div class="empty" style="grid-column:1/-1">暂无视频。请先在「导入检测」上传或导入视频。</div>`;
    }
  }

  // ---------------- 任务展示 ----------------

  function taskExtra(t) {
    let extra = "";
    const r = t.result || {};
    if (t.type === "activity_scan") {
      if (r.chunks_total !== undefined && r.chunks_total !== null) extra += ` · 分块 ${r.chunks_scanned ?? 0}/${r.chunks_total}（缓存复用 ${r.chunks_reused ?? 0}）`;
      if (r.segments_found !== undefined && r.segments_found !== null) extra += ` · 片段 ${r.segments_found}`;
      if (r.cancelled) extra += " · 已保留已完成分块";
    } else if (t.type === "activity_playback") {
      if (r.playback_id) extra += ` · playback_id ${r.playback_id}`;
      if (r.transcoded === false) extra += " · 原始 H.265 不转码";
      if (r.ttl_sec) extra += ` · TTL ${r.ttl_sec}s`;
      if (r.vps_deleted) extra += " · VPS 录像已删除并复核";
    } else if (t.type === "nvr_download") {
      if (r.download_id) extra += ` · download_id ${r.download_id}`;
      if (r.duration_sec) extra += ` · ${fmtDuration(r.duration_sec)}`;
      if (r.size_bytes) extra += ` · ≈${fmtSize(r.size_bytes)}`;
      if (r.transcoded === false) extra += " · 不转码 · 不进入视频库";
    } else if (t.type === "dahua_download") {
      const d = r.download || {};
      if (d.size_bytes) extra += ` · ${fmtSize(d.size_bytes)}`;
      if (d.elapsed_sec !== undefined) extra += ` · 下载 ${fmtSeconds(d.elapsed_sec)}`;
      if (d.speed_ratio) extra += ` · ${fmtNum(d.speed_ratio, 1)}× 实时`;
      if (r.summary) extra += ` · 检出人形帧 ${r.summary.frames_with_person ?? 0}/${r.summary.frames_total ?? 0}`;
    } else if (["gb28181_capture", "gb28181_import", "gb28181_history"].includes(t.type)) {
      if (Array.isArray(r.videos) && r.videos.length) {
        extra += " · 视频 " + r.videos.map((v) => "#" + v.video_id).join(" ");
        const an = r.videos.filter((v) => v.analysis_id).length;
        if (an) extra += ` · 已分析 ${an}`;
      }
      if (Array.isArray(r.errors) && r.errors.length) extra += ` · 失败 ${r.errors.length} 项`;
    } else if (t.type === "analysis" && r.analysis_id) {
      extra += ` · 分析 #${r.analysis_id}`;
    }
    return extra;
  }

  function taskItemHtml(t) {
    const active = t.status === "running" || t.status === "queued";
    const p = Math.max(0, Math.min(100, Number(t.progress || 0)));
    return `<div class="task ${esc(t.status)}">
      <div class="t-body">
        <div class="t-top"><span class="t-title">${esc(taskTypeLabel(t.type))} <span class="t-meta">· ${esc(String(t.id || "").slice(0, 8))}${t.video_id ? ` · 视频 #${esc(t.video_id)}` : ""} · ${esc(fmtShort(t.finished_at || t.started_at || t.created_at))}</span></span><span class="pill ${statusClass(t.status)}">${esc(statusLabel(t.status))}${active ? " " + p + "%" : ""}</span></div>
        ${active ? `<div class="progress"><i style="width:${p}%"></i></div>` : ""}
        <div class="t-msg ${t.status === "failed" ? "err" : ""}">${esc(t.error || t.message || "")}${esc(taskExtra(t))}</div>
      </div></div>`;
  }

  function renderTasks() {
    const active = state.tasks.filter((t) => t.status === "queued" || t.status === "running");
    if ($("activeTasksHint")) $("activeTasksHint").textContent = active.length ? `${active.length} 个进行中` : "暂无进行中任务";
    if ($("activeTasks")) {
      $("activeTasks").innerHTML = active.length ? active.map((t) => taskItemHtml(t)).join("") : `<div class="empty">当前没有排队或运行中的任务。</div>`;
    }
    if ($("taskTypeFilter")) $("taskTypeFilter").value = state.taskTypeFilter;
    const hist = state.tasks.filter((t) => !state.taskTypeFilter || t.type === state.taskTypeFilter);
    if ($("taskHistory")) {
      $("taskHistory").innerHTML = hist.length ? hist.map((t) => taskItemHtml(t)).join("") : `<div class="empty">该类型下暂无历史任务。</div>`;
    }
    if ($("overviewTasks") && state.view === "overview") {
      $("overviewTasks").innerHTML = state.tasks.slice(0, 5).map((t) => taskItemHtml(t)).join("") || `<div class="empty">暂无任务记录。</div>`;
    }
  }

  // ---------------- 视频库 / 抽屉 / 重命名 / 删除 ----------------

  function isAnalyzingVideo(v) {
    const a = v && v.latest_analysis;
    return Boolean(v && (v.status === "analyzing" || (a && (a.status === "running" || a.status === "queued"))));
  }
  function videoStatusMeta(v) {
    const a = v && v.latest_analysis;
    if (a && a.status === "succeeded") return { cls: "ok", text: "已分析" };
    if (isAnalyzingVideo(v)) return { cls: "info", text: "分析中" };
    if ((a && a.status === "failed") || v.status === "failed") return { cls: "err", text: "分析失败" };
    if (v.status === "analyzed") return { cls: "ok", text: "已分析" };
    return { cls: "warn", text: "待分析" };
  }

  function videoSummaryHtml(v) {
    const a = v.latest_analysis;
    if (!a) return `<span class="pill warn">尚未分析</span><span class="muted">源文件可用，可提交人形分析</span>`;
    if (a.status === "failed") return `<span class="pill err">分析失败</span><span class="fail">${esc(a.error || "未知错误")}</span>`;
    if (a.status === "running" || a.status === "queued") {
      const task = state.tasks.find((t) => Number(t.video_id) === Number(v.id) && (t.status === "running" || t.status === "queued"));
      const p = task ? task.progress || 0 : 0;
      return `<span class="pill info">分析中 ${esc(p)}%</span><span class="muted">${esc((task && task.message) || "等待后台开始…")}</span>`;
    }
    return `<span>有人形 <strong>${esc(a.frames_with_person)}</strong> / ${esc(a.frames_total)} 帧</span><span>单帧最多 <strong>${esc(a.max_persons)}</strong> 人</span><span>检测框 <strong>${esc(a.total_detections)}</strong> 个</span><span>推理 <strong>${esc(fmtNum(a.avg_inference_ms, 1))}</strong> ms</span>`;
  }

  function libFiltered() {
    const q = state.lib.search.trim().toLowerCase();
    let list = state.videos.slice();
    if (q) {
      list = list.filter((v) => {
        const ref = v.source_ref || {};
        const hay = `${v.original_name} #${v.id} ${sourceLabel(v.source)} ${ref.channel_name || ""} ${ref.recording_id || ""} ${ref.import_path || ""}`.toLowerCase();
        return hay.includes(q);
      });
    }
    if (state.lib.source) list = list.filter((v) => v.source === state.lib.source);
    if (state.lib.status) {
      list = list.filter((v) => {
        if (state.lib.status === "analyzed") return (v.latest_analysis && v.latest_analysis.status === "succeeded") || v.status === "analyzed";
        if (state.lib.status === "analyzing") return isAnalyzingVideo(v);
        return v.status === state.lib.status;
      });
    }
    const sort = state.lib.sort;
    list.sort((a, b) => {
      if (sort === "oldest") return Date.parse(a.imported_at) - Date.parse(b.imported_at);
      if (sort === "name") return String(a.original_name).localeCompare(String(b.original_name), "zh-Hans-CN");
      if (sort === "persons") {
        const av = (a.latest_analysis && a.latest_analysis.frames_with_person) || 0;
        const bv = (b.latest_analysis && b.latest_analysis.frames_with_person) || 0;
        return bv - av || Date.parse(b.imported_at) - Date.parse(a.imported_at);
      }
      return Date.parse(b.imported_at) - Date.parse(a.imported_at) || Number(b.id) - Number(a.id);
    });
    return list;
  }

  function positionCardMenu() {
    const card = document.querySelector(".vcard.menu-open");
    if (!card) return;
    const menu = card.querySelector(".menu");
    const wrap = card.querySelector(".menu-wrap");
    if (!menu || !wrap) return;
    const vw = window.innerWidth || document.documentElement.clientWidth;
    const vh = window.innerHeight || document.documentElement.clientHeight;
    const margin = 8;
    menu.style.position = "fixed";
    menu.style.left = "0px";
    menu.style.top = "0px";
    menu.style.right = "auto";
    menu.style.bottom = "auto";
    const mr = menu.getBoundingClientRect();
    const tr = wrap.getBoundingClientRect();
    let left = tr.right - mr.width;
    if (left < margin) left = tr.left;
    if (left + mr.width > vw - margin) left = vw - margin - mr.width;
    if (left < margin) left = margin;
    let top = tr.top - mr.height - 6;
    if (top < margin) {
      const below = tr.bottom + 6;
      if (below + mr.height <= vh - margin) top = below;
      else {
        const aboveSpace = tr.top - margin;
        const belowSpace = vh - tr.bottom - margin;
        if (aboveSpace >= belowSpace) top = tr.top - 6 - mr.height;
        else top = tr.bottom + 6;
      }
    }
    if (top + mr.height > vh - margin) top = vh - margin - mr.height;
    if (top < margin) top = margin;
    menu.style.left = Math.round(left) + "px";
    menu.style.top = Math.round(top) + "px";
  }

  function menuHtmlForVideo(v) {
    const a = v.latest_analysis;
    const analyzed = Boolean(a && a.status === "succeeded");
    const running = isAnalyzingVideo(v);
    const canAnalyze = Boolean(v.file_available) && !running;
    const analyzeLabel = analyzed ? "重新分析" : v.status === "failed" ? "重试分析" : "开始分析";
    const disabled = (flag) => (flag ? " disabled" : "");
    const title = (flag, text) => (flag ? ` title="${esc(text)}"` : "");
    const items = [];
    if (analyzed) items.push(`<button type="button" data-act="open-results" data-id="${esc(v.id)}"><span>查看结果</span><code class="api">GET .../results</code></button>`);
    items.push(`<button type="button" data-act="analyze" data-id="${esc(v.id)}"${disabled(!canAnalyze)}${title(!canAnalyze, !v.file_available ? "源视频已删除（分析完成或超限淘汰），无法重新分析，请重新导入" : "分析进行中")}><span>${esc(analyzeLabel)}</span><code class="api">POST .../analyze</code></button>`);
    items.push(`<button type="button" data-act="export-card" data-id="${esc(v.id)}" data-format="csv"${disabled(!analyzed)}><span>导出 CSV（整次分析）</span><code class="api">GET .../export</code></button>`);
    items.push(`<button type="button" data-act="export-card" data-id="${esc(v.id)}" data-format="json"${disabled(!analyzed)}><span>导出 JSON（整次分析）</span><code class="api">GET .../export</code></button>`);
    if (v.file_available) items.push(`<button type="button" data-act="open-source" data-id="${esc(v.id)}"><span>打开源文件</span><code class="api">GET /media/...</code></button>`);
    else items.push(`<button type="button" disabled><span>源文件已删除（file_available=false）</span></button>`);
    items.push(`<button type="button" data-act="copy-id" data-id="${esc(v.id)}"><span>复制视频 ID</span><code class="api">本地操作</code></button>`);
    items.push(`<div class="sep"></div>`);
    items.push(`<button type="button" data-act="rename-video" data-id="${esc(v.id)}"><span>重命名视频</span><code class="api">PATCH /api/videos/{id}</code></button>`);
    items.push(`<button type="button" data-act="delete-video" data-id="${esc(v.id)}"${disabled(running)}${title(running, "视频正在分析中，请等待任务结束后再删除")}><span>删除视频</span><code class="api">DELETE /api/videos/{id}</code></button>`);
    items.push(`<div class="menu-note">重命名仅改展示名称 original_name，不移动磁盘文件；删除会移除源文件（仍在时）、缩略图、抽帧/标注图、检测结果与任务记录，不可恢复${running ? "；分析中不可删除（409）" : ""}。<button class="btn btn-sm btn-ghost" type="button" data-act="api-boundary">接口边界</button></div>`);
    return `<div class="menu" role="menu">${items.join("")}</div>`;
  }

  function renderLibrary() {
    const grid = $("libraryGrid");
    if (!grid) return;
    const list = libFiltered();
    if ($("libraryCount")) {
      $("libraryCount").textContent = `${list.length === state.videos.length ? `共 ${state.videos.length} 个视频` : `显示 ${list.length} / ${state.videos.length} 个视频`} · 已分析 ${analyzedList().length} 个`;
    }
    const setVal = (id, val) => { const el = $(id); if (el && document.activeElement !== el) el.value = val; };
    setVal("libSearch", state.lib.search);
    setVal("libSource", state.lib.source);
    setVal("libStatus", state.lib.status);
    setVal("libSort", state.lib.sort);
    if (!list.length) {
      grid.innerHTML = `<div class="empty" style="grid-column:1/-1">${state.videos.length ? "没有符合筛选条件的视频，可调整搜索词或筛选条件。" : "还没有视频。请在「导入检测」上传文件、从允许的本地目录导入，或通过国标录制/NVR 拉取后开始分析。"}</div>`;
      return;
    }
    grid.innerHTML = list.map((v) => {
      const st = videoStatusMeta(v);
      const a = v.latest_analysis;
      const analyzed = Boolean(a && a.status === "succeeded");
      const running = isAnalyzingVideo(v);
      const canAnalyze = Boolean(v.file_available) && !running;
      const analyzeLabel = analyzed ? "重新分析" : v.status === "failed" ? "重试分析" : "开始分析";
      const analyzeBtn = `<button class="btn btn-sm ${analyzed ? "" : "btn-primary"}" type="button" data-act="analyze" data-id="${esc(v.id)}"${canAnalyze ? "" : " disabled"} title="${esc(!v.file_available ? "源视频已删除（分析完成或超限淘汰），无法重新分析，请重新导入" : running ? "分析进行中" : `POST /api/videos/${v.id}/analyze`)}">${esc(analyzeLabel)}</button>`;
      const primary = analyzed
        ? `<button class="btn btn-primary btn-sm" type="button" data-act="open-results" data-id="${esc(v.id)}">查看结果</button>`
        : running
          ? `<button class="btn btn-primary btn-sm" type="button" data-go="tasks">查看进度</button>`
          : `<button class="btn btn-primary btn-sm" type="button" data-act="analyze" data-id="${esc(v.id)}"${canAnalyze ? "" : " disabled"} title="${esc(!v.file_available ? "源视频已删除，无法分析" : "POST /api/videos/" + v.id + "/analyze")}">${esc(analyzeLabel)}</button>`;
      const thumb = v.thumbnail_url
        ? `<img src="${esc(v.thumbnail_url)}" alt="${esc(v.original_name)} 缩略图" loading="lazy">`
        : `<div class="no-thumb">暂无缩略图</div>`;
      const ref = v.source_ref || {};
      const ch = ref.channel_name ? `<span>${esc(ref.channel_name)}</span>` : "";
      const menuOpen = Number(state.lib.menuOpenId) === Number(v.id);
      const menuHtml = menuOpen ? menuHtmlForVideo(v) : "";
      const vapi = `<code class="api">GET /api/videos/${esc(v.id)}/results</code><code class="api">POST /api/videos/${esc(v.id)}/analyze</code><code class="api">PATCH /api/videos/${esc(v.id)}</code><code class="api">DELETE /api/videos/${esc(v.id)}</code>`;
      return `<article class="vcard ${menuOpen ? "menu-open" : ""}" data-video-id="${esc(v.id)}">
        <div class="vthumb" data-act="video-detail" data-id="${esc(v.id)}" role="button" tabindex="0" title="点击封面打开右侧视频详情抽屉">
          ${thumb}
          <span class="src">${esc(sourceLabel(v.source))}</span>
          <span class="state"><span class="pill ${st.cls}">${esc(st.text)}</span></span>
          <span class="dur">${esc(fmtDuration(v.duration_sec))}</span>
          <span class="view-hint">点击封面打开详情抽屉</span>
        </div>
        <div class="vbody">
          <div class="vtitle"><div><div class="name" title="${esc(v.original_name)}">${esc(v.original_name)}</div><div class="vid mono">#${esc(v.id)} · ${esc(fmtShort(v.imported_at))} · ${esc(analyzed ? `分析 #${a.id}` : "未完成分析")}</div></div></div>
          <div class="vmeta"><span>${esc(v.width)}×${esc(v.height)}</span><span>${esc(fmtSize(v.size_bytes))}</span><span>${v.file_available ? "源文件保留中" : "源视频已删除"}</span>${ch}</div>
          <div class="vsummary">${videoSummaryHtml(v)}</div>
          <div class="vactions">
            ${primary}
            <button class="btn btn-sm" type="button" data-act="video-detail" data-id="${esc(v.id)}" title="在右侧抽屉查看视频详情与操作">详情</button>
            ${analyzed ? analyzeBtn : ""}
            ${analyzed ? `<button class="btn btn-sm" type="button" data-act="export-card" data-id="${esc(v.id)}" data-format="csv">导出 CSV</button>` : ""}
            <span class="menu-wrap">
              <button class="btn btn-sm btn-ghost" type="button" data-act="card-menu" data-id="${esc(v.id)}" aria-expanded="${menuOpen}" aria-haspopup="menu" title="更多管理操作">⋯</button>
              ${menuHtml}
            </span>
          </div>
          <div class="vapi">${vapi}</div>
        </div>
      </article>`;
    }).join("");
    positionCardMenu();
  }

  function findVideo(id) {
    return state.videos.find((v) => Number(v.id) === Number(id)) || null;
  }

  function openSource(id) {
    const v = findVideo(id);
    if (!v) return;
    if (!v.file_available || !v.file_url) {
      toast("源文件已删除（file_available=false），无法打开；检测结果与缩略图仍保留", "err");
      return;
    }
    window.open(v.file_url, "_blank", "noopener");
  }

  function exportCard(format, id) {
    const v = findVideo(id);
    if (!v) return;
    const a = v.latest_analysis;
    if (!a || a.status !== "succeeded") {
      toast("该视频尚未完成分析，无法导出", "err");
      return;
    }
    const url = `/api/videos/${encodeURIComponent(v.id)}/export?format=${encodeURIComponent(format)}&analysis_id=${encodeURIComponent(a.id)}`;
    window.location.href = url;
    toast(`已触发导出 #${v.id} 的整次分析结果（${format.toUpperCase()}）`, "ok");
  }

  function copyVideoId(id) {
    const text = String(id);
    const done = () => toast(`已复制视频 ID：#${text}`, "ok");
    const fallback = () => {
      try {
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.setAttribute("readonly", "readonly");
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        ta.remove();
        done();
      } catch (err) {
        toast(`复制失败，请手动复制视频 ID：#${text}`, "err");
      }
    };
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      navigator.clipboard.writeText(text).then(done).catch(fallback);
    } else {
      fallback();
    }
  }

  function videoDrawerHtml(v) {
    const st = videoStatusMeta(v);
    const a = v.latest_analysis;
    const analyzed = Boolean(a && a.status === "succeeded");
    const running = isAnalyzingVideo(v);
    const canAnalyze = Boolean(v.file_available) && !running;
    const analyzeLabel = analyzed ? "重新分析" : v.status === "failed" ? "重试分析" : "开始分析";
    const ref = v.source_ref || {};
    let analysisHtml = "";
    if (!a) analysisHtml = `<div class="alert info">尚未提交分析。源文件${v.file_available ? "保留中（file_available=true），可点击「" + esc(analyzeLabel) + "」提交人形分析任务" : "已删除（file_available=false）"}。</div>`;
    else if (a.status === "failed") analysisHtml = `<div class="alert err"><strong>分析失败：</strong>${esc(a.error || "未知错误")}${v.file_available ? "；源视频已保留，可重试分析。" : "。"}</div>`;
    else if (a.status === "running" || a.status === "queued") analysisHtml = `<div class="alert info"><strong>分析中（${esc(a.status)}）：</strong>任务 ${esc(a.task_id || "-")}，可在「任务」页查看进度（GET /api/tasks/{task_id}）。</div>`;
    else analysisHtml = `<div class="alert ok"><strong>分析 #${esc(a.id)} 已完成（${esc(a.model_name || "-")}）：</strong>抽帧 ${esc(a.frames_total)} 帧，有人形 ${esc(a.frames_with_person)} 帧（${a.frames_total ? Math.round((Number(a.frames_with_person) / Number(a.frames_total)) * 100) : 0}%），检测框 ${esc(a.total_detections)} 个，单帧最多 ${esc(a.max_persons)} 人；首次出现 ${a.first_seen_sec === null || a.first_seen_sec === undefined ? "-" : esc(fmtClock(a.first_seen_sec))}，末次出现 ${a.last_seen_sec === null || a.last_seen_sec === undefined ? "-" : esc(fmtClock(a.last_seen_sec))}。</div>`;
    const refText = ref.recording_id || ref.import_path
      ? `<div class="hint">来源引用：<span class="mono">${esc(ref.recording_id || ref.import_path || "")}</span>${ref.fetch_start ? ` · 拉取时段 ${esc(fmtIso(ref.fetch_start))} ~ ${esc(fmtIso(ref.fetch_end || ref.fetch_start))}` : ""}${ref.channel_name ? ` · 通道 ${esc(ref.channel_name)}` : ""}</div>`
      : "";
    const thumb = v.thumbnail_url ? `<img src="${esc(v.thumbnail_url)}" alt="${esc(v.original_name)} 缩略图">` : `<div class="no-thumb">暂无缩略图</div>`;
    return `<div class="drawer-head"><div><h3>${esc(v.original_name)}</h3><div class="hint">视频 #${esc(v.id)} · ${esc(sourceLabel(v.source))} · <span class="pill ${st.cls}">${esc(st.text)}</span></div></div><button class="btn btn-ghost btn-icon" type="button" id="drawerCloseBtn" data-act="close-drawer" aria-label="关闭抽屉">✕</button></div>
      <div class="drawer-body">
        <div class="drawer-media">${thumb}</div>
        <div class="vd-meta">
          <div class="vd-cell"><div class="k">视频 ID</div><div class="v mono">#${esc(v.id)}</div></div>
          <div class="vd-cell"><div class="k">来源</div><div class="v">${esc(sourceLabel(v.source))}${ref.channel_name ? ` · ${esc(ref.channel_name)}` : ""}</div></div>
          <div class="vd-cell"><div class="k">时长 / 分辨率 / 大小</div><div class="v">${esc(fmtDuration(v.duration_sec))} · ${esc(v.width)}×${esc(v.height)} · ${esc(fmtSize(v.size_bytes))}</div></div>
          <div class="vd-cell"><div class="k">导入时间</div><div class="v">${esc(fmtIso(v.imported_at))}</div></div>
          <div class="vd-cell"><div class="k">本地源文件</div><div class="v">${v.file_available ? "保留中（file_available=true）" : `已删除（用完即删：${esc(v.file_deleted_reason || "analysis_completed")}）`}</div></div>
          <div class="vd-cell"><div class="k">最近分析</div><div class="v">${a ? `#${esc(a.id)} · ${esc(statusLabel(a.status))}` : "无"}</div></div>
        </div>
        ${refText}
        ${analysisHtml}
        <div class="card" style="padding:11px 12px">
          <div class="card-head" style="margin-bottom:7px"><h3 style="font-size:13.5px">视频管理操作</h3><button class="btn btn-sm btn-ghost" type="button" data-act="api-boundary">接口边界</button></div>
          <div class="row">
            ${analyzed ? `<button class="btn btn-primary btn-sm" type="button" data-act="open-results" data-id="${esc(v.id)}">查看结果</button>` : ""}
            ${running ? `<button class="btn btn-sm" type="button" data-go="tasks">查看任务进度</button>` : ""}
            <button class="btn btn-sm ${analyzed ? "" : "btn-primary"}" type="button" data-act="analyze" data-id="${esc(v.id)}"${canAnalyze ? "" : " disabled"} title="${esc(!v.file_available ? "源视频已删除（分析成功后自动删除），无法重新分析；请重新导入" : running ? "分析进行中" : "POST /api/videos/" + v.id + "/analyze")}">${esc(analyzeLabel)}</button>
            ${analyzed ? `<button class="btn btn-sm" type="button" data-act="export-card" data-id="${esc(v.id)}" data-format="csv">导出 CSV</button><button class="btn btn-sm" type="button" data-act="export-card" data-id="${esc(v.id)}" data-format="json">导出 JSON</button>` : ""}
            ${v.file_available ? `<button class="btn btn-sm" type="button" data-act="open-source" data-id="${esc(v.id)}">打开源文件</button>` : `<button class="btn btn-sm" type="button" disabled title="file_available=false">源文件已删除</button>`}
            <button class="btn btn-sm btn-ghost" type="button" data-act="copy-id" data-id="${esc(v.id)}">复制 ID</button>
            <button class="btn btn-sm" type="button" data-act="rename-video" data-id="${esc(v.id)}">重命名</button>
            <button class="btn btn-sm btn-danger" type="button" data-act="delete-video" data-id="${esc(v.id)}"${running ? " disabled" : ""} title="${running ? "视频正在分析中，请等待任务结束后再删除" : "DELETE /api/videos/" + v.id}">删除</button>
          </div>
          <div class="hint" style="margin-top:8px">重命名调用 <code class="mono">PATCH /api/videos/{id}</code>（body: <code class="mono">{name}</code>）：只改展示名称 original_name，不移动磁盘文件、不改路径/哈希/分析结果。删除调用 <code class="mono">DELETE /api/videos/{id}</code>：移除源文件（仍在时）、缩略图、抽帧/标注图、检测结果与任务记录，不可恢复；分析中返回 409。导出为整次分析，不受结果页筛选影响。</div>
        </div>
        <div class="api-strip"><code class="api">GET /api/videos/${esc(v.id)}</code><code class="api">GET /api/videos/${esc(v.id)}/results</code><code class="api">POST /api/videos/${esc(v.id)}/analyze</code><code class="api">GET /api/videos/${esc(v.id)}/export</code>${v.file_available ? `<code class="api">GET /media/...</code>` : ""}<code class="api">PATCH /api/videos/${esc(v.id)}</code><code class="api">DELETE /api/videos/${esc(v.id)}</code></div>
      </div>`;
  }

  function renderVideoDrawer() {
    if (state.lib.drawerVideoId === null) return;
    const v = findVideo(state.lib.drawerVideoId);
    if (!v) { closeDrawer(); return; }
    const drawer = $("frameDrawer");
    if (!drawer) return;
    drawer.innerHTML = videoDrawerHtml(v);
    showDrawer();
  }

  function openVideoDrawer(id) {
    const v = findVideo(id);
    if (!v) return;
    state.lib.menuOpenId = null;
    state.result.drawerFrameIndex = null;
    state.lib.drawerVideoId = Number(id);
    if ($("frameDrawer") && $("frameDrawer").classList.contains("hidden")) {
      state.drawerLastFocus = document.activeElement;
    }
    renderVideoDrawer();
    const btn = $("drawerCloseBtn");
    if (btn && typeof btn.focus === "function") { try { btn.focus(); } catch (err) { /* ignore */ } }
  }

  function openRenameVideo(videoId) {
    const v = findVideo(videoId);
    if (!v) return;
    const id = Number(videoId);
    const oldName = v.original_name;
    openModal({
      title: `重命名视频 #${id}`,
      body: `<label class="field"><span class="lbl">新名称（1–120 字符，去除首尾空白后非空，禁止控制字符）</span><input id="renameInput" type="text" maxlength="120" value="${esc(oldName)}" autocomplete="off"></label>
        <p class="hint" style="margin-top:8px">当前名称：<strong>${esc(oldName)}</strong>。重命名只更新展示名称 <code class="mono">original_name</code>，不移动/重命名磁盘文件，不改变源文件路径/哈希、分析结果与存储占用。</p>`,
      api: `PATCH /api/videos/${id}（body: {name}）`,
      confirmText: "保存名称",
      focusSelector: "#renameInput",
      selectText: true,
      onConfirm: async () => {
        const input = $("renameInput");
        const raw = input ? input.value : "";
        if (/[\x00-\x1f\x7f]/.test(raw)) throw new Error("视频名称不能包含控制字符");
        const name = raw.trim();
        if (!name) throw new Error("视频名称不能为空");
        if (name.length > 120) throw new Error("视频名称长度不能超过 120 个字符");
        let data;
        try {
          data = await api(`/api/videos/${encodeURIComponent(id)}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ name }),
          });
        } catch (err) {
          if (err.status === 404) {
            closeModal();
            toast(`视频 #${id} 已不存在（可能已在其它页面删除），已刷新视频列表与存储统计`, "err");
            await Promise.all([loadVideos(true), loadStorage(), loadTasks()]);
            return;
          }
          toast(`重命名视频失败：${err.message}`, "err");
          throw err;
        }
        const updated = (data && data.video) || {};
        closeModal();
        const local = findVideo(id);
        if (local) local.original_name = updated.original_name || name;
        toast(`已重命名视频 #${id}：「${oldName}」→「${updated.original_name || name}」`, "ok");
        await Promise.all([loadVideos(true), loadStorage()]);
        if (state.result.data && Number(state.result.data.video && state.result.data.video.id) === id) {
          state.result.data.video.original_name = updated.original_name || name;
          renderResults();
        }
        if (!$("frameDrawer").classList.contains("hidden")) renderDrawer();
      },
    });
  }

  function openDeleteVideo(videoId) {
    const v = findVideo(videoId);
    if (!v) return;
    const id = Number(videoId);
    const a = v.latest_analysis;
    const running = isAnalyzingVideo(v);
    const name = v.original_name;
    const sourceState = v.file_available
      ? `保留中（file_available=true，将删除源文件）`
      : `已删除（file_available=false；仍将清理缩略图/抽帧/标注图/检测结果）`;
    const kv = [
      ["视频 ID", `#${esc(id)}`],
      ["名称", esc(name)],
      ["来源 / 状态", `${esc(sourceLabel(v.source))} · ${esc(videoStatusMeta(v).text)}`],
      ["源文件状态", esc(sourceState)],
      ["占用空间", `${esc(fmtSize(v.size_bytes))}（${esc(v.size_bytes)} 字节）`],
      ["最近分析", a ? `#${esc(a.id)} · ${esc(statusLabel(a.status))} · 抽帧 ${esc(a.frames_total)} 帧` : "无"],
    ];
    openModal({
      title: `删除视频 #${id}`,
      danger: true,
      confirmText: "确认删除（不可恢复）",
      confirmDisabled: running,
      body: `<div class="alert err"><strong>危险操作 · 不可恢复：</strong>将删除该视频的源文件（若仍在）、缩略图、抽帧图、标注图、全部检测结果与相关任务记录。${running ? "<br><strong>该视频正在分析中，请等待任务结束后再删除（后端返回 409）。</strong>" : ""}</div>
        <p class="hint" style="margin-top:8px">只删除属于该视频的文件与记录，不影响其它视频与数据。取消 / Esc / 点击遮罩不会发送删除请求。</p>`,
      kv,
      api: `DELETE /api/videos/${id}`,
      onConfirm: async () => {
        let alreadyGone = false;
        try {
          await api(`/api/videos/${encodeURIComponent(id)}`, { method: "DELETE" });
        } catch (err) {
          if (err.status === 404) {
            alreadyGone = true;
          } else {
            toast(`删除视频失败：${err.message}`, "err");
            if (err.status === 409) await Promise.all([loadVideos(true), loadTasks()]);
            throw err;
          }
        }
        closeModal();
        if (Number(state.lib.drawerVideoId) === id) closeDrawer();
        if (Number(state.result.videoId) === id) {
          state.result.videoId = null;
          state.result.data = null;
          state.result.drawerFrameIndex = null;
          state.result.autoSelected = false;
        }
        state.videos = state.videos.filter((x) => Number(x.id) !== id);
        state.videosSignature = "";
        renderLibrary();
        renderOverview();
        toast(
          alreadyGone
            ? `视频 #${id} 已不存在（可能已在其它页面删除），已刷新视频列表与存储统计`
            : `已删除视频 #${id}「${name}」及其媒体文件、检测结果与任务记录`,
          alreadyGone ? "info" : "ok"
        );
        const loaded = await Promise.allSettled([loadVideos(true), loadStorage(), loadTasks(), loadHealth()]);
        if (loaded[0] && loaded[0].status === "rejected") toast("刷新视频列表失败：" + (loaded[0].reason && loaded[0].reason.message || "未知错误"), "err");
        renderTopStatus();
        if (state.view === "results") renderResults();
        if (state.view === "overview") renderOverview();
        if (state.view === "library") renderLibrary();
      },
    });
  }

  function openApiBoundary() {
    openModal({
      title: "接口边界与能力说明",
      wide: true,
      hideCancel: true,
      confirmText: "知道了",
      body: `<p><strong>当前后端真实接口：</strong></p>
        <p><strong>视频管理：</strong>查看结果 <code class="mono">GET /api/videos/{id}/results</code>；开始/重新分析 <code class="mono">POST /api/videos/{id}/analyze</code>（仅 <code class="mono">file_available=true</code> 且不在分析中；分析成功后源视频已删除，不能重新分析）；导出 CSV/JSON <code class="mono">GET /api/videos/{id}/export</code>（整次分析，可选 <code class="mono">only_with_person</code>，不受前端置信度/时间筛选影响）；打开源文件 <code class="mono">GET /media/{rel_path}</code>（仅源文件未删除时）；复制视频 ID；查看任务进度 <code class="mono">GET /api/tasks/{task_id}</code>。</p>
        <div class="alert ok" style="margin-top:10px"><strong>重命名视频：</strong><code class="mono">PATCH /api/videos/{video_id}</code>，请求 JSON <code class="mono">{"name": "新名称"}</code>；校验 1–120 字符、trim 后非空、拒绝控制字符；404 视频不存在 / 400 校验失败；只改展示名称 <code class="mono">original_name</code>，不移动/重命名磁盘文件、不改源文件路径/哈希/分析结果/存储占用；返回更新后的视频对象 <code class="mono">{"video": {...}}</code>。</div>
        <div class="alert" style="margin-top:8px"><strong>删除视频：</strong><code class="mono">DELETE /api/videos/{video_id}</code>；删除该视频源文件（若仍在）、缩略图、抽帧图、标注图及 DB 中视频/分析/帧/检测/任务记录；同步维护 <code class="mono">GET /api/storage</code> 统计；<code class="mono">file_available=false</code> 也可删除；路径越界/不属于该视频的文件不会被删除；该视频有进行中任务或分析中返回 <code class="mono">409</code> 中文错误（等待任务结束后重试）；404 视频不存在；返回 200 JSON 含 <code class="mono">deleted_files / records / storage</code>，前端随后刷新列表与存储。操作不可恢复。</div>
        <div class="alert info" style="margin-top:8px"><strong>检测结果：</strong><code class="mono">GET /api/videos/{id}/results</code> 一次返回全部帧，仅支持 <code class="mono">analysis_id</code> 与 <code class="mono">only_with_person</code>；最低置信度、时间范围、排序、分页均为前端计算。</div>`,
    });
  }

  // ---------------- 视频加载 / 分析 / 导入 ----------------

  function analysisOptions() {
    const fps = Number($("optFps").value);
    const conf = Number($("optConf").value);
    const maxFrames = Number($("optMaxFrames").value);
    const inputSize = Number($("optInputSize").value);
    const iouRaw = $("optIou") ? $("optIou").value : "";
    if (!Number.isFinite(fps) || fps < 0.05 || fps > 10) throw new Error("抽帧帧率必须在 0.05 到 10 之间");
    if (!Number.isFinite(conf) || conf <= 0 || conf > 1) throw new Error("置信度阈值必须在 0 到 1 之间");
    if (!Number.isInteger(maxFrames) || maxFrames < 1 || maxFrames > 10000) throw new Error("最大帧数必须是 1 到 10000 之间的整数");
    if (!Number.isFinite(inputSize) || inputSize <= 0) throw new Error("模型输入尺寸无效");
    const opts = { frame_fps: fps, confidence_threshold: conf, max_frames: maxFrames, input_size: inputSize };
    if (iouRaw !== "") {
      const iou = Number(iouRaw);
      if (!Number.isFinite(iou) || iou <= 0 || iou > 1) throw new Error("IoU 阈值必须在 0 到 1 之间");
      opts.iou_threshold = iou;
    }
    return opts;
  }

  async function loadVideos(force) {
    if (state.videosLoading) {
      if (force) state.videosReloadQueued = true;
      return;
    }
    state.videosLoading = true;
    try {
      const data = await api("/api/videos?limit=100&offset=0");
      const items = data.items || [];
      state.videos = items;
      const signature = JSON.stringify(items);
      if (signature !== state.videosSignature) {
        state.videosSignature = signature;
        renderLibrary();
        if (state.view === "overview") renderOverview();
        await loadStorage();
      }
      renderTopStatus();
      syncResultsWithVideos();
      if ($("frameDrawer") && !$("frameDrawer").classList.contains("hidden")) renderDrawer();
    } catch (err) {
      toast("加载视频列表失败：" + err.message, "err");
    } finally {
      state.videosLoading = false;
      if (state.videosReloadQueued) {
        state.videosReloadQueued = false;
        await loadVideos();
      }
    }
  }

  function syncResultsWithVideos() {
    const analyzed = analyzedList();
    if (state.result.videoId !== null) {
      const current = findVideo(state.result.videoId);
      if (!current || !current.latest_analysis || current.latest_analysis.status !== "succeeded") {
        state.result.videoId = null;
        state.result.data = null;
        state.result.drawerFrameIndex = null;
        state.result.retryKey = "";
        state.result.autoSelected = false;
      } else {
        const a = current.latest_analysis;
        const cur = state.result.data;
        const curA = cur && cur.analysis;
        const mismatch = !curA || Number(curA.id) !== Number(a.id) || curA.status !== a.status ||
          (cur.video && cur.video.original_name !== current.original_name);
        if (mismatch) {
          const key = `${current.id}:${a.id}:${a.status}:${current.original_name}`;
          if (key !== state.result.retryKey && !state.result.loadingKey) {
            state.result.retryKey = key;
            loadResults(current.id);
          }
        }
      }
    }
    if (state.result.videoId === null && !state.result.autoSelected) {
      state.result.autoSelected = true;
      if (analyzed.length) loadResults(analyzed[0].id);
      else if (state.view === "results") renderResults();
    }
  }

  async function analyzeVideo(videoId) {
    const v = findVideo(videoId);
    if (!v) return;
    if (isAnalyzingVideo(v)) { toast("视频正在分析中，请稍候", "err"); return; }
    if (!v.file_available) {
      toast("源视频已删除（分析完成后自动清理或超过存储上限已淘汰），无法重新分析；请重新导入视频", "err");
      return;
    }
    let options;
    try { options = analysisOptions(); } catch (err) { toast(err.message, "err"); return; }
    try {
      const data = await api(`/api/videos/${encodeURIComponent(videoId)}/analyze`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(options),
      });
      toast("分析任务已提交", "ok");
      loadTasks();
      watchTask(data.task_id, `视频 #${videoId} 人形分析`, (task) => {
        loadVideos();
        loadTasks();
        if (task.status === "succeeded") {
          toast("分析完成，已加载检测结果", "ok");
          loadResults(videoId);
        } else {
          toast("分析失败：" + (task.error || task.message || "未知错误"), "err");
        }
      });
    } catch (err) {
      toast("提交分析失败：" + err.message, "err");
    }
  }

  async function handleUpload(event) {
    event.preventDefault();
    const fileInput = $("uploadFile");
    if (!fileInput || !fileInput.files || !fileInput.files.length) {
      toast("请先选择视频文件", "err");
      return;
    }
    const button = $("uploadBtn");
    if (button) button.disabled = true;
    try {
      const form = new FormData();
      form.append("file", fileInput.files[0]);
      form.append("auto_analyze", $("uploadAuto") && $("uploadAuto").checked ? "true" : "false");
      const data = await api("/api/videos/upload", { method: "POST", body: form });
      fileInput.value = "";
      toast(`已导入：${data.video.original_name}（${fmtDuration(data.video.duration_sec)}，${data.video.width}×${data.video.height}）`, "ok");
      loadVideos();
      loadTasks();
      loadHealth();
      if (data.task) {
        watchTask(data.task.id, `导入后分析：${data.video.original_name}`, (task) => {
          loadVideos();
          loadTasks();
          if (task.status === "succeeded") {
            toast("后台分析完成", "ok");
            loadResults(data.video.id);
          } else {
            toast("后台分析失败：" + (task.error || task.message || "未知错误"), "err");
          }
        });
      }
    } catch (err) {
      toast("上传导入失败：" + err.message, "err");
    } finally {
      if (button) button.disabled = false;
    }
  }

  async function handleLocalImport(event) {
    event.preventDefault();
    const input = $("localPath");
    const path = input ? input.value.trim() : "";
    if (!path) { toast("请输入允许目录内的本地路径", "err"); return; }
    const button = event.submitter || (event.target && event.target.querySelector("button[type=submit]"));
    if (button) button.disabled = true;
    try {
      const data = await api("/api/videos/import-local", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path, auto_analyze: $("localAuto") && $("localAuto").checked }),
      });
      if (input) input.value = "";
      toast(`已导入本地视频：${data.video.original_name}`, "ok");
      loadVideos();
      loadTasks();
      loadHealth();
      if (data.task) {
        watchTask(data.task.id, `导入后分析：${data.video.original_name}`, (task) => {
          loadVideos();
          loadTasks();
          if (task.status === "succeeded") {
            toast("后台分析完成", "ok");
            loadResults(data.video.id);
          } else {
            toast("后台分析失败：" + (task.error || task.message || "未知错误"), "err");
          }
        });
      }
    } catch (err) {
      toast("本地导入失败：" + err.message, "err");
    } finally {
      if (button) button.disabled = false;
    }
  }

  // ---------------- 检测结果 ----------------

  async function loadResults(videoId) {
    const id = Number(videoId);
    if (!id) return;
    const key = String(id);
    if (state.result.loadingKey === key) return;
    state.result.loadingKey = key;
    try {
      const data = await api(`/api/videos/${id}/results`);
      state.result.videoId = id;
      state.result.data = data;
      state.result.retryKey = "";
      state.result.loadingKey = null;
      if (state.result.drawerFrameIndex !== null) {
        const frames = getFilteredFrames(data);
        if (!frames.some((f) => f.frame_index === state.result.drawerFrameIndex)) {
          state.result.drawerFrameIndex = null;
          if (!$("frameDrawer").classList.contains("hidden")) closeDrawer();
        }
      }
      const alertBox = $("resultsAlert");
      if (alertBox) { alertBox.classList.add("hidden"); alertBox.textContent = ""; }
      renderResults();
      if (!$("frameDrawer").classList.contains("hidden")) renderDrawer();
    } catch (err) {
      if (state.result.loadingKey === key) state.result.loadingKey = null;
      if (err.status === 404) {
        state.result.data = null;
        state.result.videoId = null;
      }
      const box = $("resultsAlert");
      if (box) { box.textContent = "加载检测结果失败：" + err.message; box.classList.remove("hidden"); }
      toast("加载检测结果失败：" + err.message, "err");
      renderResults();
    } finally {
      if (state.result.loadingKey === key) state.result.loadingKey = null;
    }
  }

  function selectResultVideo(videoId) {
    const id = Number(videoId);
    state.result.videoId = id || null;
    state.result.data = null;
    state.result.page = 1;
    state.result.drawerFrameIndex = null;
    state.result.retryKey = "";
    state.result.autoSelected = true;
    renderResults();
    if (id) loadResults(id);
  }

  function currentResultVideo() {
    if (state.result.videoId === null) return null;
    return findVideo(state.result.videoId);
  }

  function frameMaxConf(frame) {
    return (frame.detections || []).reduce((m, d) => Math.max(m, Number(d.confidence) || 0), 0);
  }

  function getFilteredFrames(data) {
    if (!data || !Array.isArray(data.frames)) return [];
    const r = state.result;
    const minC = Number(r.minConf) || 0;
    const tsRaw = r.timeStart;
    const teRaw = r.timeEnd;
    const ts = tsRaw === "" || tsRaw === null || tsRaw === undefined ? null : Number(tsRaw);
    const te = teRaw === "" || teRaw === null || teRaw === undefined ? null : Number(teRaw);
    let frames = data.frames.filter((f) => {
      if (r.onlyPerson && Number(f.person_count) <= 0) return false;
      if (minC > 0 && !(f.detections || []).some((d) => Number(d.confidence) >= minC)) return false;
      if (ts !== null && Number.isFinite(ts) && Number(f.timestamp_sec) < ts) return false;
      if (te !== null && Number.isFinite(te) && Number(f.timestamp_sec) > te) return false;
      return true;
    });
    const sort = r.sort;
    if (sort === "time-desc") frames = frames.slice().sort((a, b) => Number(b.timestamp_sec) - Number(a.timestamp_sec));
    else if (sort === "conf-desc") frames = frames.slice().sort((a, b) => frameMaxConf(b) - frameMaxConf(a) || Number(a.timestamp_sec) - Number(b.timestamp_sec));
    else if (sort === "persons-desc") {
      frames = frames.slice().sort((a, b) =>
        Number(b.person_count) - Number(a.person_count) ||
        frameMaxConf(b) - frameMaxConf(a) ||
        Number(a.timestamp_sec) - Number(b.timestamp_sec));
    } else frames = frames.slice().sort((a, b) => Number(a.timestamp_sec) - Number(b.timestamp_sec));
    return frames;
  }

  function renderResults() {
    const alertBox = $("resultsAlert");
    const sel = $("resultVideoSelect");
    if (!sel) return;
    const list = analyzedList();
    sel.innerHTML = list.length
      ? list.map((x) => `<option value="${esc(x.id)}">#${esc(x.id)} · ${esc(x.original_name)} · ${esc(sourceLabel(x.source))}</option>`).join("")
      : `<option value="">暂无已分析视频</option>`;
    if (state.result.videoId !== null && list.some((x) => Number(x.id) === Number(state.result.videoId))) {
      sel.value = String(state.result.videoId);
    }
    const r = state.result;
    const setIfIdle = (id, val) => { const el = $(id); if (el && document.activeElement !== el) el.value = val; };
    if ($("fltOnlyPerson")) $("fltOnlyPerson").checked = Boolean(r.onlyPerson);
    setIfIdle("fltMinConf", String(r.minConf));
    setIfIdle("fltTimeStart", r.timeStart);
    setIfIdle("fltTimeEnd", r.timeEnd);
    setIfIdle("fltSort", r.sort);
    setIfIdle("fltPageSize", String(r.pageSize));
    if ($("resultSummaryBody")) $("resultSummaryBody").classList.toggle("hidden", Boolean(r.summaryCollapsed));
    if ($("summaryToggle")) {
      $("summaryToggle").textContent = r.summaryCollapsed ? "展开摘要 ▾" : "收起摘要 ▴";
      $("summaryToggle").setAttribute("aria-expanded", String(!r.summaryCollapsed));
    }
    const data = r.data;
    if (!data) {
      if (alertBox) alertBox.classList.add("hidden");
      if ($("resultMeta")) $("resultMeta").innerHTML = "";
      if ($("summaryHint")) $("summaryHint").textContent = "";
      if ($("resultSummaryBody")) $("resultSummaryBody").innerHTML = `<div class="empty">${r.loadingKey ? "正在加载检测结果…" : "暂无已完成的检测结果。请先导入视频并完成分析。"}</div>`;
      if ($("framesGrid")) $("framesGrid").innerHTML = "";
      if ($("pagination")) $("pagination").innerHTML = "";
      if ($("resultsCount")) $("resultsCount").textContent = r.loadingKey ? "加载中…" : "";
      if ($("resultsEmpty")) {
        $("resultsEmpty").classList.remove("hidden");
        $("resultsEmpty").textContent = r.loadingKey ? "正在加载检测结果…" : "暂无已完成的检测结果。";
      }
      return;
    }
    const analysis = data.analysis || {};
    const video = data.video || {};
    if (alertBox) {
      if (analysis.status === "failed") {
        alertBox.textContent = "该次分析失败：" + (analysis.error || "未知错误");
        alertBox.classList.remove("hidden");
      } else {
        alertBox.classList.add("hidden");
        alertBox.textContent = "";
      }
    }
    if ($("resultMeta")) {
      $("resultMeta").innerHTML = `<span class="pill ${statusClass(analysis.status)}">分析 #${esc(analysis.id)} · ${esc(statusLabel(analysis.status))}</span><span>模型 ${esc(analysis.model_name || "-")}</span><span>完成于 ${esc(fmtIso(analysis.finished_at))}</span><span>视频 #${esc(video.id)} · ${esc(video.original_name || "-")}</span>`;
    }
    if ($("summaryHint")) $("summaryHint").textContent = `分析 #${analysis.id} · 时间相对视频起点 · 完整明细见下方分页列表`;
    const sumItems = [
      ["抽帧总数", analysis.frames_total ?? 0, ""],
      ["检出人形帧", analysis.frames_with_person ?? 0, (analysis.frames_with_person || 0) > 0 ? "hl" : ""],
      ["检测框总数", analysis.total_detections ?? 0, ""],
      ["单帧最多人数", analysis.max_persons ?? 0, (analysis.max_persons || 0) > 0 ? "hl" : ""],
      ["首次出现", analysis.first_seen_sec === null || analysis.first_seen_sec === undefined ? "-" : fmtClock(analysis.first_seen_sec), ""],
      ["末次出现", analysis.last_seen_sec === null || analysis.last_seen_sec === undefined ? "-" : fmtClock(analysis.last_seen_sec), ""],
      ["平均推理耗时", analysis.avg_inference_ms === null || analysis.avg_inference_ms === undefined ? "-" : fmtNum(analysis.avg_inference_ms, 1) + " ms", ""],
      ["分析总耗时", analysis.total_elapsed_ms === null || analysis.total_elapsed_ms === undefined ? "-" : fmtNum(analysis.total_elapsed_ms / 1000, 2) + " s", ""],
    ];
    if ($("resultSummaryBody")) {
      $("resultSummaryBody").innerHTML = `<div class="summary-grid">${sumItems.map((it) => `<div class="sum-item ${it[2]}"><div class="label">${esc(it[0])}</div><div class="value">${esc(it[1])}</div></div>`).join("")}</div>
        <div class="summary-config"><span>抽帧帧率 <b>${esc(analysis.frame_fps)} fps</b></span><span>置信度阈值 <b>${esc(analysis.confidence_threshold)}</b></span><span>IoU <b>${esc(analysis.iou_threshold)}</b></span><span>输入尺寸 <b>${esc(analysis.input_size)}×${esc(analysis.input_size)}</b></span><span>最大帧数 <b>${esc(analysis.max_frames)}</b></span><span>模型 <b>${esc(analysis.model_name || "-")}</b></span><span>分析 ID <b>#${esc(analysis.id)}</b></span></div>`;
    }
    const allFrames = Array.isArray(data.frames) ? data.frames : [];
    const filtered = getFilteredFrames(data);
    const pageSize = Number(r.pageSize) || 6;
    const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize));
    if (r.page > totalPages) r.page = totalPages;
    if (r.page < 1) r.page = 1;
    const page = r.page;
    const start = (page - 1) * pageSize;
    const pageFrames = filtered.slice(start, start + pageSize);
    const minC = Number(r.minConf) || 0;
    if ($("resultsCount")) {
      $("resultsCount").innerHTML = `命中 <strong>${esc(filtered.length)}</strong> / ${esc(allFrames.length)} 帧 · 第 <strong>${esc(page)}</strong> / ${esc(totalPages)} 页${filtered.length ? ` · 本页 ${esc(start + 1)}–${esc(Math.min(start + pageSize, filtered.length))} 帧` : ""}`;
    }
    const grid = $("framesGrid");
    if (!filtered.length) {
      if (grid) grid.innerHTML = "";
      if ($("resultsEmpty")) {
        $("resultsEmpty").classList.remove("hidden");
        $("resultsEmpty").textContent = "没有符合当前筛选条件的帧，试试放宽置信度、时间范围或取消「只看检测到人形的帧」。";
      }
    } else {
      if ($("resultsEmpty")) $("resultsEmpty").classList.add("hidden");
      if (grid) {
        grid.innerHTML = pageFrames.map((f) => {
          const detsAll = f.detections || [];
          const shown = minC > 0 ? detsAll.filter((d) => Number(d.confidence) >= minC) : detsAll;
          const maxConf = frameMaxConf(f);
          const imgUrl = f.annotated_url || f.image_url || "";
          const detHtml = shown.length
            ? shown.map((d, i) => `<div class="fdet"><span>${esc(d.class_name || "person")} #${i + 1}</span><span><span class="conf">${(Number(d.confidence) * 100).toFixed(1)}%</span> · [${Math.round(Number(d.x1))},${Math.round(Number(d.y1))}→${Math.round(Number(d.x2))},${Math.round(Number(d.y2))}]</span></div>`).join("")
            : `<div class="fdet muted">${detsAll.length ? `有 ${detsAll.length} 个检测框低于 ${minC.toFixed(2)} 阈值` : "本帧未检测到人形（COCO person）"}</div>`;
          return `<article class="tl-item ${Number(f.person_count) ? "" : "zero"}" data-frame-index="${esc(f.frame_index)}">
            <div class="tl-time"><b>${esc(fmtClock(f.timestamp_sec))}</b>帧 #${esc(f.frame_index)}</div>
            <div class="tl-card">
              <div class="tl-media" data-act="open-frame" data-idx="${esc(f.frame_index)}" role="button" tabindex="0" title="点击打开帧详情抽屉">
                ${imgUrl ? `<img src="${esc(imgUrl)}" alt="第 ${esc(f.frame_index)} 帧 · ${esc(f.person_count)} 人" loading="lazy">` : `<div class="no-thumb">暂无标注图</div>`}
                <span class="tb">${esc(fmtClock(f.timestamp_sec))}</span>
                <span class="pb ${Number(f.person_count) ? "" : "zero"}">${esc(f.person_count)} 人</span>
                <span class="zoom">点击查看详情</span>
              </div>
              <div class="tl-body">
                <div class="tl-head"><strong>t = ${Number(f.timestamp_sec).toFixed(2)} 秒 · 推理 ${esc(fmtNum(f.inference_ms, 1))} ms</strong><span>${Number(f.person_count) ? `最高置信度 ${(maxConf * 100).toFixed(0)}%` : "无人形"}</span></div>
                <div class="fdets">${detHtml}</div>
                <div class="factions"><span class="hint">${Number(f.person_count) ? `检测框 ${detsAll.length} 个` : "本帧未检测到人形"}</span><button class="btn btn-sm" type="button" data-act="open-frame" data-idx="${esc(f.frame_index)}">帧详情 ›</button></div>
              </div>
            </div>
          </article>`;
        }).join("");
      }
    }
    const pag = $("pagination");
    if (!pag) return;
    if (!filtered.length) { pag.innerHTML = ""; return; }
    const pages = [];
    for (let p = 1; p <= totalPages; p += 1) {
      if (p === 1 || p === totalPages || Math.abs(p - page) <= 1) pages.push(p);
    }
    let pageBtns = "";
    let prevP = 0;
    pages.forEach((p) => {
      if (prevP && p - prevP > 1) pageBtns += `<span class="hint" style="padding:0 2px">…</span>`;
      pageBtns += `<button type="button" data-act="page" data-page="${p}" class="${p === page ? "active" : ""}" aria-current="${p === page ? "page" : "false"}">${p}</button>`;
      prevP = p;
    });
    pag.innerHTML = `<span class="page-info">每页 ${esc(pageSize)} 帧 · 共 ${esc(totalPages)} 页 · 后端一次返回全部 ${esc(allFrames.length)} 帧，前端筛选/分页</span>
      <div class="pager">
        <button type="button" data-act="page" data-page="${page - 1}" ${page <= 1 ? "disabled" : ""}>‹ 上一页</button>
        ${pageBtns}
        <button type="button" data-act="page" data-page="${page + 1}" ${page >= totalPages ? "disabled" : ""}>下一页 ›</button>
      </div>
      <code class="api">GET /api/videos/${esc(video.id)}/results?analysis_id=${esc(analysis.id)}</code>`;
  }

  function exportResults(format) {
    const data = state.result.data;
    if (!data || !data.analysis) { toast("请先查看某个分析结果再导出", "err"); return; }
    const only = state.result.onlyPerson ? "true" : "false";
    const url = `/api/videos/${encodeURIComponent(data.video.id)}/export?format=${encodeURIComponent(format)}` +
      `&analysis_id=${encodeURIComponent(data.analysis.id)}&only_with_person=${only}`;
    window.location.href = url;
    toast(`已触发导出整次分析（仅有人形=${only}，不受置信度/时间筛选影响）`, "ok");
  }

  function openResultsFor(videoId) {
    const v = findVideo(videoId);
    if (!v || !v.latest_analysis || v.latest_analysis.status !== "succeeded") {
      toast("该视频尚未完成分析，暂无检测结果", "err");
      return;
    }
    closeDrawer();
    state.result.autoSelected = true;
    state.result.videoId = Number(videoId);
    state.result.data = null;
    state.result.page = 1;
    state.result.drawerFrameIndex = null;
    state.result.retryKey = "";
    go("results");
    loadResults(videoId);
  }

  function renderFrameDrawer() {
    if (state.result.drawerFrameIndex === null) return;
    const data = state.result.data;
    const drawer = $("frameDrawer");
    if (!data || !drawer) { closeDrawer(); return; }
    const frames = getFilteredFrames(data);
    const idx = frames.findIndex((f) => Number(f.frame_index) === Number(state.result.drawerFrameIndex));
    if (idx < 0) { closeDrawer(); return; }
    const f = frames[idx];
    const video = data.video || {};
    const a = data.analysis || {};
    const minC = Number(state.result.minConf) || 0;
    const imgUrl = f.annotated_url || f.image_url || "";
    const rows = (f.detections || []).length
      ? f.detections.map((d, i) => `<tr><td>${esc(d.class_name || "person")} #${i + 1}</td><td><b>${(Number(d.confidence) * 100).toFixed(1)}%</b>${minC > 0 && Number(d.confidence) < minC ? ` <span class="pill muted">低于阈值</span>` : ""}</td><td class="mono">[${Math.round(Number(d.x1))}, ${Math.round(Number(d.y1))} → ${Math.round(Number(d.x2))}, ${Math.round(Number(d.y2))}]</td></tr>`).join("")
      : `<tr><td colspan="3" class="hint">本帧未检测到人形（COCO person）。</td></tr>`;
    drawer.innerHTML = `<div class="drawer-head"><div><h3>帧 #${esc(f.frame_index)} · ${esc(fmtClock(f.timestamp_sec))}</h3><div class="hint">视频 #${esc(video.id)} · ${esc(video.original_name || "")} · 分析 #${esc(a.id)}</div></div><button class="btn btn-ghost btn-icon" type="button" id="drawerCloseBtn" data-act="close-drawer" aria-label="关闭抽屉">✕</button></div>
      <div class="drawer-body">
        <div class="drawer-media">${imgUrl ? `<img src="${esc(imgUrl)}" alt="第 ${esc(f.frame_index)} 帧标注图">` : `<div class="no-thumb">暂无标注图</div>`}</div>
        <div class="row-between"><span class="pill ${Number(f.person_count) ? "ok" : ""}">${esc(f.person_count)} 人</span><span class="hint">时间戳 ${Number(f.timestamp_sec).toFixed(2)} 秒 · 推理 ${esc(fmtNum(f.inference_ms, 1))} ms · ${esc(f.width)}×${esc(f.height)}</span></div>
        <div class="row-between">
          <button class="btn btn-sm" type="button" data-act="drawer-prev" ${idx <= 0 ? "disabled" : ""}>‹ 上一帧</button>
          <span class="hint">第 ${idx + 1} / ${frames.length} 帧（当前筛选结果）</span>
          <button class="btn btn-sm" type="button" data-act="drawer-next" ${idx >= frames.length - 1 ? "disabled" : ""}>下一帧 ›</button>
        </div>
        <div class="card" style="padding:12px 13px">
          <div class="card-head" style="margin-bottom:8px"><h3 style="font-size:13.5px">检测框明细</h3><code class="api">class_name=person · IoU ${esc(a.iou_threshold)}</code></div>
          <div class="table-wrap"><table class="det-table"><thead><tr><th>类别</th><th>置信度</th><th>边界框 x1,y1→x2,y2</th></tr></thead><tbody>${rows}</tbody></table></div>
          <div class="hint" style="margin-top:8px">标注图仅在有 person 的帧生成；无人形帧显示原帧图。当前筛选最低置信度：${esc(minC)}。</div>
        </div>
        <div class="row">
          <button class="btn btn-primary" type="button" data-act="export" data-format="csv">导出 CSV（整次分析）</button>
          <button class="btn" type="button" data-act="export" data-format="json">导出 JSON</button>
          <button class="btn btn-ghost" type="button" data-act="close-drawer">关闭</button>
        </div>
        <div class="hint">导出调用 <code class="mono">GET /api/videos/${esc(video.id)}/export?format=csv|json&amp;analysis_id=${esc(a.id)}&amp;only_with_person=${state.result.onlyPerson}</code>，范围为整次分析（可选仅有人形帧），不包含页面上的置信度 / 时间筛选。</div>
      </div>`;
    showDrawer();
  }

  function openFrameDrawer(frameIndex) {
    const data = state.result.data;
    if (!data) return;
    const frames = getFilteredFrames(data);
    if (!frames.some((f) => Number(f.frame_index) === Number(frameIndex))) return;
    state.lib.drawerVideoId = null;
    state.result.drawerFrameIndex = Number(frameIndex);
    if ($("frameDrawer") && $("frameDrawer").classList.contains("hidden")) {
      state.drawerLastFocus = document.activeElement;
    }
    renderFrameDrawer();
    const btn = $("drawerCloseBtn");
    if (btn && typeof btn.focus === "function") { try { btn.focus(); } catch (err) { /* ignore */ } }
  }

  function stepFrame(delta) {
    const data = state.result.data;
    if (!data || state.result.drawerFrameIndex === null) return;
    const frames = getFilteredFrames(data);
    const idx = frames.findIndex((f) => Number(f.frame_index) === Number(state.result.drawerFrameIndex));
    const next = idx + delta;
    if (idx < 0 || next < 0 || next >= frames.length) return;
    state.result.drawerFrameIndex = Number(frames[next].frame_index);
    renderFrameDrawer();
    const btn = $("drawerCloseBtn");
    if (btn && typeof btn.focus === "function") { try { btn.focus(); } catch (err) { /* ignore */ } }
  }

  function renderDrawer() {
    if (state.result.drawerFrameIndex !== null) renderFrameDrawer();
    else if (state.lib.drawerVideoId !== null) renderVideoDrawer();
  }

  // ---------------- 设备/通道 / 国标录制 ----------------

  function selectedChannel(selectId, label) {
    const select = $(selectId);
    const channelId = select ? select.value : "";
    if (!channelId) {
      const suffix = state.channelsError ? `（获取通道失败：${state.channelsError}）` : "";
      throw new Error(`请先点击「刷新设备与通道」并选择通道${suffix}`);
    }
    const channel = state.channels.find((item) => String(item.id) === String(channelId));
    return {
      channelId,
      label: channel
        ? `${channel.name || channel.id}（${channel.id}${channel.device_name ? "，" + channel.device_name : ""}）`
        : channelId,
      channel: channel || null,
    };
  }
  function selectedGbChannel() { return selectedChannel("gbChannel", "国标通道"); }
  function selectedNvrChannel() { return selectedChannel("nvrChannel", "NVR 通道"); }
  function selectedActivityChannel() { return selectedChannel("actChannel", "活动通道"); }

  function channelOptionHtml(ch, withStatus) {
    const device = ch.device_name || ch.device_id || "设备";
    const status = withStatus && ch.status ? ` · ${ch.status}` : "";
    return `<option value="${esc(ch.id)}">${esc(ch.name || ch.id)}（${esc(ch.id)}）· ${esc(device)}${esc(status)}</option>`;
  }

  function renderChannelOptions() {
    const ids = ["gbChannel", "nvrChannel", "actChannel"];
    const prev = {};
    ids.forEach((id) => { const el = $(id); prev[id] = el ? el.value : ""; });
    const nvrHint = $("nvrChannelsHint");
    if (nvrHint && !nvrHint.textContent) nvrHint.textContent = state.channelsError ? "获取失败" : "";
    if (!state.channels.length) {
      const empty = `<option value="">未获取到通道（请点击「刷新设备与通道」重试）</option>`;
      ids.forEach((id) => { const el = $(id); if (el) el.innerHTML = empty; });
      return;
    }
    ids.forEach((id) => {
      const el = $(id);
      if (!el) return;
      el.innerHTML = state.channels.map((ch) => channelOptionHtml(ch, id === "gbChannel")).join("");
      if (prev[id] && state.channels.some((ch) => String(ch.id) === String(prev[id]))) el.value = prev[id];
    });
  }

  async function loadGbChannels() {
    const button = $("loadGbChannels");
    const nvrButton = $("nvrLoadChannels");
    const hint = $("gbChannelsHint");
    const nvrHint = $("nvrChannelsHint");
    if (button) button.disabled = true;
    if (nvrButton) nvrButton.disabled = true;
    if (hint) hint.textContent = "正在读取 MiBeeNvr 设备与通道列表…";
    if (nvrHint) nvrHint.textContent = "正在读取…";
    try {
      const data = await api("/api/gb28181/channels");
      state.channels = data.channels || [];
      state.channelsError = "";
      renderChannelOptions();
      const count = state.channels.length;
      const deviceCount = (data.devices || []).length;
      if (nvrHint) nvrHint.textContent = `已获取 ${count} 个通道`;
      if (!count) {
        if (hint) hint.textContent = "MiBeeNvr 返回 0 个通道，请确认设备已注册在线。";
        if ($("gbRecordsBody")) $("gbRecordsBody").innerHTML = `<tr><td colspan="7" class="hint" style="text-align:center;padding:16px">未获取到通道。</td></tr>`;
        return;
      }
      if (hint) hint.textContent = `已获取 ${deviceCount} 台设备、${count} 个通道。默认只单路 INVITE，录完立即 BYE。`;
      hideNvrFallback();
      if (state.view === "nvr") setNvrResult(`已重新获取 ${count} 个通道，请选择通道与时间后点击「查询 NVR 录像」。`, "info");
      await loadGbRecords();
      if (state.view === "activity") loadActivitySegments();
    } catch (err) {
      state.channels = [];
      state.channelsError = err.message;
      renderChannelOptions();
      if (hint) hint.textContent = "获取通道失败：" + err.message;
      if (nvrHint) nvrHint.textContent = "获取失败：" + err.message;
      setGbResult(`获取设备/通道失败：${esc(err.message)}`, "err");
      if (state.view === "nvr") {
        setNvrResult(`获取通道失败：${esc(err.message)}。请确认 127.0.0.1:19090 SSH 隧道与 VPS MiBeeNvr 可用后点击「刷新设备与通道」重试。`, "err");
        showNvrFallback(err.message);
      }
      toast("获取国标通道失败：" + err.message, "err");
    } finally {
      if (button) button.disabled = false;
      if (nvrButton) nvrButton.disabled = false;
    }
  }

  function setGbResult(html, kind) {
    const box = $("gbResult");
    if (!box) return;
    box.className = "alert " + (kind === "ok" ? "ok" : kind === "err" ? "err" : "info");
    box.innerHTML = html;
    box.classList.remove("hidden");
  }

  function renderGbRecords(data) {
    const body = $("gbRecordsBody");
    const records = (data && data.recordings) || [];
    if ($("gbRecordsMeta")) {
      $("gbRecordsMeta").textContent = `共 ${data.total ?? records.length} 条` + ((data.channel_name || data.channel_id) ? ` · ${data.channel_name || data.channel_id}` : "");
    }
    if (!body) return;
    if (!records.length) {
      body.innerHTML = `<tr><td colspan="7" class="hint" style="text-align:center;padding:16px">该通道暂无录制片段。可使用「录制并分析」生成新片段。</td></tr>`;
      return;
    }
    body.innerHTML = records.map((rec) => `<tr>
      <td class="mono">${esc(rec.id)}</td>
      <td>${esc(fmtIso(rec.started_at))}</td>
      <td>${esc(fmtIso(rec.ended_at))}</td>
      <td>${esc(fmtSeconds(rec.duration))}</td>
      <td>${esc(fmtSize(rec.file_size))}</td>
      <td>${esc(rec.format || "-")} · ${esc(rec.merge_status || "-")}</td>
      <td class="actions-cell"><button class="btn btn-sm btn-primary" type="button" data-act="gb-import" data-rid="${esc(rec.id)}">下载并分析</button></td>
    </tr>`).join("");
  }

  async function loadGbRecords() {
    let channel;
    try { channel = selectedGbChannel(); } catch (err) {
      if ($("gbRecordsBody")) $("gbRecordsBody").innerHTML = `<tr><td colspan="7" class="hint" style="text-align:center;padding:16px">请选择通道后查看录制片段。</td></tr>`;
      return;
    }
    const button = $("gbRefreshRecords");
    if (button) button.disabled = true;
    try {
      const data = await api(`/api/gb28181/channels/${encodeURIComponent(channel.channelId)}/recordings?limit=20`);
      renderGbRecords(data);
    } catch (err) {
      setGbResult(`查询录制列表失败：${esc(err.message)}`, "err");
      toast("查询录制列表失败：" + err.message, "err");
    } finally {
      if (button) button.disabled = false;
    }
  }

  async function refreshGbStatus() {
    try {
      const info = await api("/api/gb28181/status");
      if (state.config) state.config.gb28181 = info;
      renderGbStatus(info);
      await loadHealth();
      if (info.configured) await loadGbChannels();
      toast("国标接口状态已刷新", "ok");
    } catch (err) {
      toast("刷新国标状态失败：" + err.message, "err");
    }
  }

  function gbDurationValue() {
    const raw = Number($("gbDuration") ? $("gbDuration").value : 0);
    const maxSeconds = Number((state.config && state.config.gb28181 && state.config.gb28181.max_record_seconds) || 300);
    if (!Number.isInteger(raw) || raw < 1 || raw > maxSeconds) throw new Error(`录制时长必须是 1 到 ${maxSeconds} 之间的整数秒`);
    return raw;
  }

  async function startGbCapture() {
    let channel, duration, options;
    try {
      channel = selectedGbChannel();
      duration = gbDurationValue();
      options = analysisOptions();
    } catch (err) { toast(err.message, "err"); return; }
    const button = $("gbCapture");
    if (button) button.disabled = true;
    try {
      const payload = Object.assign({}, options, {
        duration_sec: duration,
        auto_analyze: $("gbAutoAnalyze") ? $("gbAutoAnalyze").checked : true,
      });
      const data = await api(`/api/gb28181/channels/${encodeURIComponent(channel.channelId)}/capture`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      toast("国标录制任务已提交", "ok");
      setGbResult(`已提交单路录制任务：${esc(channel.label)}，录制 ${esc(duration)} 秒；完成后自动 BYE、恢复录制关闭、下载导入并分析。进度见任务中心。`, "info");
      loadTasks();
      watchTask(data.task_id, `国标录制：${channel.label}（${duration}s）`, (task) => {
        loadVideos(); loadTasks(); loadHealth(); loadGbRecords();
        if (task.status === "succeeded") {
          const result = task.result || {};
          const videos = result.videos || [];
          const errors = result.errors || [];
          const first = videos.find((item) => item.analysis_id) || videos[0] || {};
          let detail = `录制并处理完成：生成 ${videos.length} 个视频片段`;
          if (errors.length) detail += `，失败 ${errors.length} 项（${errors[0].message || "未知错误"}）`;
          if (first.analysis_id && first.video_id) {
            setGbResult(`${esc(detail)}。已加载视频 #${esc(first.video_id)} 的检测结果。`, errors.length ? "err" : "ok");
            toast("国标录制与人形分析完成", "ok");
            loadResults(first.video_id);
          } else if (first.video_id) {
            setGbResult(`${esc(detail)}。视频 #${esc(first.video_id)} 已导入（未自动分析），可在视频库点击「开始分析」。`, errors.length ? "err" : "ok");
            toast("国标录像已下载并导入", "ok");
          } else setGbResult(esc(detail), "ok");
        } else {
          const message = task.error || task.message || "未知错误";
          setGbResult(`国标录制失败：${esc(message)}`, "err");
          toast("国标录制失败：" + message, "err");
        }
      });
    } catch (err) {
      setGbResult(`提交国标录制失败：${esc(err.message)}`, "err");
      toast("提交国标录制失败：" + err.message, "err");
    } finally {
      if (button) button.disabled = false;
    }
  }

  async function manualGbInvite() {
    let channel;
    try { channel = selectedGbChannel(); } catch (err) { toast(err.message, "err"); return; }
    const button = $("gbInvite");
    if (button) button.disabled = true;
    try {
      const data = await api(`/api/gb28181/channels/${encodeURIComponent(channel.channelId)}/invite`, { method: "POST" });
      setGbResult(`已发送手动 INVITE（单路）：${esc(channel.label)}，状态 ${esc(data.status || "invite_sent")}。若不再需要，请立即点击「手动 BYE」停止取流。`, "info");
      toast("已发送单路 INVITE", "ok");
    } catch (err) {
      setGbResult(`发送 INVITE 失败：${esc(err.message)}`, "err");
      toast("发送 INVITE 失败：" + err.message, "err");
    } finally { if (button) button.disabled = false; }
  }

  async function manualGbBye() {
    let channel;
    try { channel = selectedGbChannel(); } catch (err) { toast(err.message, "err"); return; }
    const button = $("gbBye");
    if (button) button.disabled = true;
    try {
      const data = await api(`/api/gb28181/channels/${encodeURIComponent(channel.channelId)}/bye`, { method: "POST" });
      setGbResult(`已发送 BYE：${esc(channel.label)}，状态 ${esc(data.status || "bye_sent")}。`, "ok");
      toast("已发送 BYE", "ok");
      loadGbRecords();
    } catch (err) {
      setGbResult(`发送 BYE 失败：${esc(err.message)}`, "err");
      toast("发送 BYE 失败：" + err.message, "err");
    } finally { if (button) button.disabled = false; }
  }

  async function importGbRecording(recordingId, button) {
    let channel, options;
    try {
      channel = selectedGbChannel();
      options = analysisOptions();
    } catch (err) { toast(err.message, "err"); return; }
    if (button) button.disabled = true;
    try {
      const payload = Object.assign({}, options, {
        auto_analyze: $("gbAutoAnalyze") ? $("gbAutoAnalyze").checked : true,
      });
      const data = await api(`/api/gb28181/channels/${encodeURIComponent(channel.channelId)}/recordings/${encodeURIComponent(recordingId)}/import`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      toast("录像下载导入任务已提交", "ok");
      setGbResult(`已提交录制片段下载导入：${esc(recordingId)}，下载后自动进入分析流水线…`, "info");
      loadTasks();
      watchTask(data.task_id, `国标录像导入：${String(recordingId).slice(-10)}`, (task) => {
        loadVideos(); loadTasks(); loadGbRecords();
        if (task.status === "succeeded") {
          const first = ((task.result || {}).videos || [])[0] || {};
          if (first.analysis_id && first.video_id) {
            setGbResult(`下载并分析完成：视频 #${esc(first.video_id)}，分析 #${esc(first.analysis_id)}。`, "ok");
            toast("国标录像下载并分析完成", "ok");
            loadResults(first.video_id);
          } else if (first.video_id) {
            setGbResult(`下载并导入完成：视频 #${esc(first.video_id)}（未自动分析）。`, "ok");
          } else setGbResult("任务完成但未返回视频信息。", "err");
        } else {
          const message = task.error || task.message || "未知错误";
          setGbResult(`下载导入失败：${esc(message)}`, "err");
          toast("下载导入失败：" + message, "err");
        }
      });
    } catch (err) {
      setGbResult(`提交下载导入失败：${esc(err.message)}`, "err");
      toast("提交下载导入失败：" + err.message, "err");
    } finally { if (button) button.disabled = false; }
  }

  // ---------------- 大华 NetSDK 局域网直连 ----------------

  function dahuaStatus() {
    return state.dahua.status || (state.config && state.config.dahua) || {};
  }
  function dahuaNvrList() {
    const st = dahuaStatus();
    if (Array.isArray(st.nvrs) && st.nvrs.length) return st.nvrs;
    if (st.nvr_id || st.host) {
      return [Object.assign({ nvr_id: st.nvr_id || "default", nvr_name: st.nvr_name || "大华 NVR" }, st)];
    }
    return [];
  }
  function dahuaNvrStatus(nvrId) {
    const list = dahuaNvrList();
    const id = String(nvrId || "").trim().toLowerCase();
    return list.find((n) => String(n.nvr_id || "").toLowerCase() === id) || list[0] || {};
  }
  function currentDahuaNvrId() {
    const sel = $("dahuaNvr");
    if (sel && sel.value) return sel.value;
    return state.dahua.nvrId || "";
  }
  function dahuaNvrLabel(n) {
    const name = n.nvr_name || n.name || n.nvr_id || "大华 NVR";
    const addr = `${n.host || "-"}:${n.port || 37777}`;
    if (n.ready) return `${name}（${addr}）`;
    if (n.configured) return `${name}（${addr} · 缺 NetSDK/配置错误）`;
    return `${name}（${addr} · 未配置）`;
  }
  function dahuaLimits() {
    const st = dahuaStatus();
    const cur = dahuaNvrStatus(currentDahuaNvrId());
    const use = cur && cur.host ? cur : st;
    return {
      maxSec: Number(use.download_max_sec || st.download_max_sec || 1800),
      maxMb: Number(use.download_max_mb || st.download_max_mb || 1024),
      timeoutSec: Number(use.download_timeout_sec || st.download_timeout_sec || 600),
      tzOffset: use.tz_offset || st.tz_offset || "+08:00",
    };
  }
  function renderActivityNvrPicker() {
    const sel = $("actDahuaNvr");
    if (!sel) return;
    const list = dahuaNvrList();
    const prev = sel.value;
    if (!list.length) {
      sel.innerHTML = `<option value="">未配置大华 NVR</option>`;
    } else {
      sel.innerHTML = list.map((n) => `<option value="${esc(n.nvr_id)}">${esc(dahuaNvrLabel(n))}</option>`).join("");
      if (prev && list.some((n) => String(n.nvr_id) === prev)) sel.value = prev;
      else {
        const ready = list.find((n) => n.ready);
        sel.value = ready ? ready.nvr_id : list[0].nvr_id;
      }
    }
    const wrap = $("actDahuaNvrWrap");
    const channelWrap = $("actDahuaChannelWrap");
    const source = $("actSource") ? $("actSource").value : "auto";
    if (wrap) wrap.style.display = source === "mibeenvr" ? "none" : "";
    if (channelWrap) channelWrap.style.display = source === "mibeenvr" ? "none" : "";
  }
  function renderDahuaNvrs() {
    const sel = $("dahuaNvr");
    const list = dahuaNvrList();
    if (sel) {
      const prev = sel.value || state.dahua.nvrId;
      if (!list.length) {
        sel.innerHTML = `<option value="">未配置大华 NVR</option>`;
        state.dahua.nvrId = "";
      } else {
        sel.innerHTML = list.map((n) => `<option value="${esc(n.nvr_id)}">${esc(dahuaNvrLabel(n))}</option>`).join("");
        if (prev && list.some((n) => String(n.nvr_id) === prev)) sel.value = prev;
        else {
          const ready = list.find((n) => n.ready);
          sel.value = ready ? ready.nvr_id : list[0].nvr_id;
        }
        state.dahua.nvrId = sel.value;
      }
    }
    renderActivityNvrPicker();
  }
  function setDahuaResult(html, kind) {
    const box = $("dahuaResult");
    if (!box) return;
    box.className = "alert " + (kind === "ok" ? "ok" : kind === "err" ? "err" : "info");
    box.innerHTML = html;
    box.classList.remove("hidden");
  }
  function toLocalInputValue(date) {
    return fmtLocalInput(date);
  }
  function resetDahuaRange() {
    const end = new Date();
    end.setMilliseconds(0);
    const start = new Date(end.getTime() - 3600 * 1000);
    if ($("dahuaStart")) $("dahuaStart").value = toLocalInputValue(start);
    if ($("dahuaEnd")) $("dahuaEnd").value = toLocalInputValue(end);
  }
  function initDahuaDefaults() {
    if (!$("dahuaStart") || !$("dahuaStart").value || !$("dahuaEnd") || !$("dahuaEnd").value) resetDahuaRange();
    const aggregate = dahuaStatus();
    const cur = dahuaNvrStatus(currentDahuaNvrId());
    const st = cur && cur.host ? cur : aggregate;
    const streamType = st.stream_type || aggregate.stream_type;
    if ($("dahuaStream") && streamType) $("dahuaStream").value = streamType === "sub" ? "sub" : "main";
  }
  function dahuaIsoFromInput(id, label) {
    const raw = $(id) ? $(id).value : "";
    if (!raw) throw new Error(`${label}不能为空`);
    const date = new Date(raw);
    if (Number.isNaN(date.getTime())) throw new Error(`${label}格式无效`);
    return date.toISOString();
  }
  function renderDahuaState() {
    renderDahuaNvrs();
    const st = dahuaStatus();
    const list = dahuaNvrList();
    const cur = dahuaNvrStatus(currentDahuaNvrId());
    const readyList = list.filter((n) => n.ready);
    const configuredAny = list.some((n) => n.configured) || Boolean(st.configured);
    const readyAny = readyList.length > 0 || (!list.length && st.ready);
    const pill = $("dahuaSdkPill");
    if (pill) {
      const cls = readyAny ? "ok" : (configuredAny ? "err" : "warn");
      pill.className = "pill " + cls;
      pill.textContent = readyAny ? "直连已就绪" : (configuredAny ? "缺少 NetSDK" : "未配置直连");
    }
    const banner = $("dahuaBanner");
    if (banner) {
      if (!list.length && !st.configured) {
        const missing = (st.missing || ["DAHUA_NVR_HOST", "DAHUA_NVR_USERNAME", "DAHUA_NVR_PASSWORD"]).join(" / ");
        banner.className = "alert err";
        banner.innerHTML = `未配置大华 NVR 直连：<strong>${esc(missing)}</strong>。请在项目根目录 <code>.env</code> 设置 NVR 地址、账号与密码，并安装官方大华 NetSDK（<code>dhnetsdk.dll</code>）后重启服务；未配置不影响原有本地视频与 VPS 国标功能。`;
      } else if (!cur.ready) {
        if (cur.configured || configuredAny) {
          banner.className = "alert err";
          const prefix = list.length > 1 ? `当前录像机 ${esc(dahuaNvrLabel(cur))} 未就绪：` : "大华直连未就绪：";
          banner.innerHTML = `${prefix}${esc(cur.message || st.message || "未找到大华 NetSDK（dhnetsdk.dll）")}。请按 README 安装官方 General_NetSDK_*_Win64 的 libs 目录到 <code>${esc(cur.sdk_dir || st.sdk_dir || ".cache/dahua_sdk/sdk/libs")}</code>，或修正对应 <code>DAHUA_NVR_&lt;ID&gt;_HOST / _USERNAME / _PASSWORD</code> 后重启服务。`;
        } else {
          const missing = (cur.missing || st.missing || ["DAHUA_NVR_HOST", "DAHUA_NVR_USERNAME", "DAHUA_NVR_PASSWORD"]).join(" / ");
          banner.className = "alert err";
          banner.innerHTML = `未配置大华 NVR 直连：<strong>${esc(missing)}</strong>。请在项目根目录 <code>.env</code> 设置 NVR 地址、账号与密码，并安装官方大华 NetSDK（<code>dhnetsdk.dll</code>）后重启服务；未配置不影响原有本地视频与 VPS 国标功能。`;
        }
      } else {
        banner.className = "alert ok";
        const maps = Object.keys(cur.channel_map || {}).length;
        if (list.length > 1) {
          const readyNames = readyList.map((n) => `${n.nvr_name || n.nvr_id}（${n.host || "-"}:${n.port || 37777}）`).join("、");
          banner.innerHTML = `大华直连已就绪：共 <strong>${readyList.length}/${list.length}</strong> 台录像机（${esc(readyNames)}）· 当前 <strong>${esc(cur.nvr_name || cur.nvr_id)}（${esc(cur.host || "-")}:${esc(cur.port || 37777)}）</strong> · 时区 ${esc(cur.tz_offset || "+08:00")} · 已映射通道 ${maps} 个。直连查询/下载不经过 VPS/SSH 与 GB28181 实时回放。`;
        } else {
          banner.innerHTML = `大华直连已就绪：<strong>${esc(cur.host || "-")}:${esc(cur.port || "-")}</strong> · 时区 ${esc(cur.tz_offset || "+08:00")} · 单次上限 ${esc(dahuaLimits().maxSec)} 秒 / ${esc(dahuaLimits().maxMb)} MB · 已映射通道 ${maps} 个。直连查询/下载不经过 VPS/SSH 与 GB28181 实时回放。`;
        }
      }
    }
    const lim = dahuaLimits();
    if ($("dahuLimitHint")) {
      $("dahuLimitHint").textContent =
        `大华直连通过官方 dhnetsdk.dll（NetSDK）直接登录局域网 NVR：CLIENT_QueryRecordFile 查询录像、CLIENT_DownloadByTimeEx 按时间下载 .dav，再由 ffmpeg 无损转封装 MP4 并进入本地人形检测；不经过 VPS/SSH 与 GB28181 实时回放。单次下载上限 ${lim.maxSec} 秒 / ${lim.maxMb} MB，超时 ${lim.timeoutSec} 秒；NVR 本地时间按 ${lim.tzOffset} 转换。`;
    }
    renderDahuaChannels();
    renderDahuaRecords();
  }
  function renderDahuaChannels() {
    const sel = $("dahuaChannel");
    if (!sel) return;
    const channels = state.dahua.channels || [];
    const prev = sel.value;
    if (!channels.length) {
      sel.innerHTML = `<option value="">请先连接 NVR 获取通道</option>`;
      if ($("dahuaChannelHint")) $("dahuaChannelHint").textContent = "";
      return;
    }
    sel.innerHTML = channels.map((c) => {
      const name = c.name || `通道 ${c.channel}`;
      const mapped = c.channel_id ? ` · ${c.channel_id}` : "";
      return `<option value="${esc(c.channel)}">${esc(name + mapped)}</option>`;
    }).join("");
    if (prev !== "" && channels.some((c) => String(c.channel) === String(prev))) sel.value = prev;
    if ($("dahuaChannelHint")) $("dahuaChannelHint").textContent = `共 ${channels.length} 个通道`;
  }
  function renderDahuaRecords() {
    const body = $("dahuaRecordsBody");
    if (!body) return;
    if (state.dahua.loading) {
      if ($("dahuaRecordsCount")) $("dahuaRecordsCount").textContent = "";
      body.innerHTML = `<tr><td colspan="7" class="hint" style="text-align:center;padding:18px">正在通过大华 NetSDK 查询 NVR 录像文件…</td></tr>`;
      return;
    }
    const q = state.dahua.query;
    const records = state.dahua.records || [];
    if (!q) {
      if ($("dahuaRecordsCount")) $("dahuaRecordsCount").textContent = "";
      body.innerHTML = `<tr><td colspan="7" class="hint" style="text-align:center;padding:18px">点击「连接 NVR / 刷新通道」并查询直连录像。</td></tr>`;
      return;
    }
    if ($("dahuaRecordsCount")) {
      const nvrPrefix = q.nvrName ? `${q.nvrName} / ` : "";
      $("dahuaRecordsCount").textContent = `共 ${records.length} 段 · ${nvrPrefix}${q.label || ("通道 " + q.channel)} · ${fmtIso(q.start)} ~ ${fmtIso(q.end)}`;
    }
    if (!records.length) {
      body.innerHTML = `<tr><td colspan="7" class="hint" style="text-align:center;padding:18px">该时间范围内未查询到 NVR 录像文件（可尝试调整时间或码流类型）。</td></tr>`;
      return;
    }
    body.innerHTML = records.map((rec, i) => `<tr>
      <td>${i + 1}</td>
      <td class="mono">${esc(rec.name || "-")}</td>
      <td>${esc(fmtIso(rec.start_time))}</td>
      <td>${esc(fmtIso(rec.end_time))}</td>
      <td>${esc(fmtSeconds(rec.duration_sec))}</td>
      <td>${esc(fmtSize(rec.file_size || (Number(rec.file_size_kb || 0) * 1024)))}</td>
      <td class="actions-cell"><button class="btn btn-sm btn-primary" type="button" data-act="dahua-download" data-index="${i}">快速拉取并分析</button></td>
    </tr>`).join("");
  }
  async function loadDahuaStatus() {
    try {
      const status = await api("/api/dahua/status");
      state.dahua.status = status;
      if (state.config) state.config.dahua = status;
      renderDahuaNvrs();
      renderPreviewNvrs();
      renderDahuaState();
      if (state.view === "preview") renderPreviewState();
      return status;
    } catch (err) {
      const box = $("dahuaBanner");
      if (box) {
        box.className = "alert err";
        box.textContent = "读取大华直连状态失败：" + err.message;
      }
      return null;
    }
  }
  async function loadDahuaChannels() {
    const status = state.dahua.status || await loadDahuaStatus();
    const nvrId = currentDahuaNvrId();
    const cur = dahuaNvrStatus(nvrId);
    if (!cur || !cur.ready) {
      const message = cur && cur.message ? cur.message
        : ((status && status.message) || "大华 NVR 直连未就绪，请先配置凭据并安装 NetSDK");
      renderDahuaState();
      setDahuaResult(esc(message), "err");
      return;
    }
    if (state.dahua.channelsLoading && state.dahua.channelsLoadingFor === nvrId) return;
    state.dahua.channelsLoading = true;
    state.dahua.channelsLoadingFor = nvrId;
    const button = $("dahuaLoadChannels");
    const originalText = "连接 NVR / 刷新通道";
    if (button) { button.disabled = true; button.textContent = "连接中…"; }
    try {
      const queryStr = nvrId ? `?nvr_id=${encodeURIComponent(nvrId)}` : "";
      const data = await api("/api/dahua/channels" + queryStr);
      if (nvrId && currentDahuaNvrId() !== nvrId) return;
      state.dahua.nvrId = data.nvr_id || nvrId;
      state.dahua.channels = Array.isArray(data.channels) ? data.channels : [];
      state.dahua.channelsLoadedFor = `${state.dahua.nvrId}:${data.host || cur.host}:${data.port || cur.port}`;
      renderDahuaChannels();
      setDahuaResult(`已连接大华 NVR「${esc(data.nvr_name || data.nvr_id || cur.nvr_name || nvrId)}」：共 ${esc(data.channel_count ?? state.dahua.channels.length)} 个通道（耗时 ${esc(fmtNum(data.elapsed_ms, 1))} ms）。选择通道与时间段后点击「查询直连录像」。`, "ok");
    } catch (err) {
      setDahuaResult(`连接大华 NVR 失败：${esc(err.message)}`, "err");
      toast("连接大华 NVR 失败：" + err.message, "err");
    } finally {
      if (state.dahua.channelsLoadingFor === nvrId) {
        state.dahua.channelsLoading = false;
        state.dahua.channelsLoadingFor = "";
        if (button) { button.disabled = false; button.textContent = originalText; }
      }
    }
  }
  async function ensureDahuaChannels() {
    const status = state.dahua.status || await loadDahuaStatus();
    const nvrId = currentDahuaNvrId();
    const cur = dahuaNvrStatus(nvrId);
    if (!cur || !cur.ready) { renderDahuaState(); return; }
    const key = `${nvrId}:${cur.host}:${cur.port}`;
    if ((state.dahua.channels || []).length && state.dahua.channelsLoadedFor === key) return;
    await loadDahuaChannels();
  }

  // ---------------- 大华通道画面预览（每次刷新截取全部通道一帧） ----------------

  function previewNvrStatus(nvrId) {
    return dahuaNvrStatus(nvrId || state.preview.nvrId);
  }
  function renderPreviewNvrs() {
    const sel = $("previewNvr");
    if (!sel) return;
    const list = dahuaNvrList();
    const prev = sel.value || state.preview.nvrId;
    if (!list.length) {
      sel.innerHTML = `<option value="">未配置大华 NVR</option>`;
      state.preview.nvrId = "";
      return;
    }
    sel.innerHTML = list.map((n) => `<option value="${esc(n.nvr_id)}">${esc(dahuaNvrLabel(n))}</option>`).join("");
    if (prev && list.some((n) => String(n.nvr_id) === String(prev))) sel.value = prev;
    else {
      const ready = list.find((n) => n.ready);
      sel.value = ready ? ready.nvr_id : list[0].nvr_id;
    }
    const changed = state.preview.nvrId !== sel.value;
    state.preview.nvrId = sel.value;
    if (changed && $("previewStream")) {
      const cur = previewNvrStatus(sel.value);
      $("previewStream").value = cur && cur.stream_type === "sub" ? "sub" : "main";
      state.preview.streamType = $("previewStream").value;
    }
  }
  function previewCardHtml(c) {
    const status = c.status || "pending";
    const name = c.name || `通道 ${c.channel}`;
    const nvrId = state.preview.data && state.preview.data.nvr_id ? state.preview.data.nvr_id : state.preview.nvrId;
    const thumb = (status === "ok" && c.image_url)
      ? `<img src="${esc(c.image_url)}" alt="${esc(name)}" loading="lazy" draggable="false">`
      : `<div class="preview-placeholder">${status === "error" ? "截取失败" : "等待截取…"}</div>`;
    let timeText = "排队中";
    if (status === "ok") {
      timeText = (c.captured_at ? fmtIso(c.captured_at) : "已截取") + (c.elapsed_ms != null ? ` · ${fmtNum(c.elapsed_ms, 0)} ms` : "");
    } else if (status === "error") {
      timeText = c.error || "截取失败";
    }
    const idText = c.channel_id || `SDK 通道 ${c.channel}`;
    return `<div class="preview-thumb">${thumb}<span class="preview-ch">#${esc(c.channel)}</span>${status === "ok" ? '<span class="preview-zoom-hint">点击放大</span>' : ""}</div>
      <div class="preview-meta"><strong class="preview-name" title="${esc(name)}">${esc(name)}</strong><span class="preview-id" title="${esc(idText)}">${esc(idText)}</span><span class="preview-time">${esc(timeText)}</span></div>`;
  }
  function renderPreviewProgress() {
    const data = state.preview.data;
    const wrap = $("previewProgressWrap");
    if (!wrap) return;
    if (!data || data.status !== "running") {
      wrap.classList.add("hidden");
      return;
    }
    wrap.classList.remove("hidden");
    const total = Number(data.total || 0);
    const done = Number(data.completed || 0);
    const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0;
    if ($("previewProgressBar")) $("previewProgressBar").style.width = `${pct}%`;
    if ($("previewProgressText")) {
      const cur = data.current_channel != null ? ` · 当前通道 #${data.current_channel}` : "";
      $("previewProgressText").textContent = `正在截取：${done}/${total}（成功 ${Number(data.succeeded || 0)}，失败 ${Number(data.failed || 0)}）${cur}`;
    }
  }
  function setPreviewSummary(html, kind) {
    const box = $("previewSummary");
    if (!box) return;
    if (!html) { box.className = "alert hidden"; box.innerHTML = ""; return; }
    box.className = "alert " + (kind === "ok" ? "ok" : kind === "err" ? "err" : "info");
    box.innerHTML = html;
  }
  function renderPreviewSummary() {
    const data = state.preview.data;
    if (!data) { setPreviewSummary("", ""); return; }
    const nvrName = data.nvr_name || data.nvr_id || state.preview.nvrId || "大华 NVR";
    if (data.status === "running") {
      setPreviewSummary(`正在截取「${esc(nvrName)}」全部通道画面，请稍候；一次只允许一台录像机截取。`, "info");
    } else if (data.status === "completed") {
      setPreviewSummary(`已完成「${esc(nvrName)}」画面刷新：成功 ${esc(data.succeeded ?? 0)} / ${esc(data.total ?? 0)} 个通道${Number(data.failed || 0) ? `，失败 ${esc(data.failed)} 个` : ""}${data.elapsed_ms != null ? `，耗时 ${esc(fmtNum(data.elapsed_ms, 0))} ms` : ""}${data.captured_at ? ` · ${esc(fmtIso(data.captured_at))}` : ""}。`, "ok");
    } else if (data.status === "failed") {
      setPreviewSummary(`「${esc(nvrName)}」画面刷新失败：${esc(data.error || "所有通道均截取失败")}`, "err");
    } else {
      setPreviewSummary("", "");
    }
  }
  function renderPreviewGrid() {
    const grid = $("previewGrid");
    if (!grid) return;
    const data = state.preview.data;
    const nvrId = state.preview.nvrId || "";
    if (!data || (data.nvr_id && nvrId && String(data.nvr_id) !== String(nvrId))) {
      grid.innerHTML = `<div class="hint preview-empty">选择录像机后点击「刷新画面（截取全部通道）」。</div>`;
      grid.dataset.previewNvr = nvrId;
      if ($("previewCountHint")) $("previewCountHint").textContent = "";
      return;
    }
    const channels = Array.isArray(data.channels) ? data.channels : [];
    if (!channels.length) {
      grid.innerHTML = `<div class="hint preview-empty">${data.status === "running" ? "正在读取通道列表…" : "尚未截取画面。点击「刷新画面（截取全部通道）」开始。"}</div>`;
      if ($("previewCountHint")) $("previewCountHint").textContent = "";
      return;
    }
    if (grid.dataset.previewNvr !== nvrId) {
      grid.innerHTML = "";
      grid.dataset.previewNvr = nvrId;
    }
    grid.querySelectorAll(".preview-empty").forEach((el) => el.remove());
    const seen = new Set();
    channels.forEach((c) => {
      seen.add(String(c.channel));
      const sig = `${c.status || "pending"}|${c.image_url || ""}|${c.error || ""}|${c.captured_at || ""}`;
      let card = grid.querySelector(`[data-preview-card="${c.channel}"]`);
      if (!card) {
        card = document.createElement("article");
        card.className = "preview-card";
        card.dataset.previewCard = String(c.channel);
        grid.appendChild(card);
      }
      if (card.dataset.sig === sig) return;
      card.dataset.sig = sig;
      card.dataset.status = c.status || "pending";
      card.innerHTML = previewCardHtml(c);
    });
    Array.from(grid.children).forEach((el) => {
      if (el.dataset && el.dataset.previewCard && !seen.has(el.dataset.previewCard)) el.remove();
    });
    if ($("previewCountHint")) {
      const total = Number(data.total || channels.length);
      const succeeded = Number(data.succeeded ?? channels.filter((c) => c.status === "ok").length);
      $("previewCountHint").textContent = `共 ${total} 个通道 · 已截取 ${succeeded} 个${data.elapsed_ms != null && data.status !== "running" ? ` · 耗时 ${fmtNum(data.elapsed_ms, 0)} ms` : ""}`;
    }
  }
  function renderPreviewState() {
    renderPreviewNvrs();
    const cur = previewNvrStatus(state.preview.nvrId);
    const list = dahuaNvrList();
    const ready = Boolean(cur && cur.ready);
    const pill = $("previewPill");
    const data = state.preview.data;
    if (pill) {
      if (state.preview.loading || (data && data.status === "running")) {
        pill.className = "pill info";
        pill.textContent = "截取中";
      } else if (data && data.status === "completed") {
        pill.className = "pill ok";
        pill.textContent = `已截取 ${data.succeeded ?? 0}/${data.total ?? 0}`;
      } else if (data && data.status === "failed") {
        pill.className = "pill err";
        pill.textContent = "截取失败";
      } else {
        pill.className = "pill";
        pill.textContent = "未截取";
      }
    }
    const banner = $("previewBanner");
    if (banner) {
      if (!list.length || !cur) {
        banner.className = "alert err";
        banner.textContent = "未配置大华 NVR：请在「配置」页新增录像机并保存（自动写入 .env），或按 README 配置 DAHUA_NVR_* 后重启服务。";
      } else if (!ready) {
        banner.className = "alert err";
        banner.textContent = `当前录像机「${cur.nvr_name || cur.nvr_id}」未就绪：${cur.message || "请检查 NVR 地址/账号密码与官方 NetSDK 是否已安装。"}`;
      } else {
        banner.className = "alert ok";
        banner.innerHTML = `已就绪：<strong>${esc(cur.nvr_name || cur.nvr_id)}（${esc(cur.host || "-")}:${esc(cur.port || 37777)}）</strong> · 点击「刷新画面（截取全部通道）」将依次截取全部通道的一帧图片；同一时间只允许一台录像机截取。`;
      }
    }
    const capBtn = $("previewCapture");
    const busy = Boolean(state.preview.loading) || Boolean(data && data.status === "running" && state.preview.jobId);
    if (capBtn) {
      capBtn.disabled = !ready || busy;
      capBtn.textContent = busy ? "截取中…" : "刷新画面（截取全部通道）";
    }
    const nvrSel = $("previewNvr");
    if (nvrSel) nvrSel.disabled = busy;
    const streamSel = $("previewStream");
    if (streamSel) streamSel.disabled = busy;
    renderPreviewProgress();
    renderPreviewSummary();
    renderPreviewGrid();
  }
  async function loadPreviewLatest(nvrId) {
    if (!nvrId) return;
    try {
      const data = await api(`/api/dahua/preview/latest?nvr_id=${encodeURIComponent(nvrId)}`);
      if (state.preview.nvrId !== nvrId) return;
      state.preview.data = data && data.nvr_id ? data : null;
      const cur = previewNvrStatus(nvrId);
      state.preview.loadedFor = cur ? `${nvrId}:${cur.host}:${cur.port}` : nvrId;
      renderPreviewState();
    } catch (err) {
      if (state.preview.nvrId !== nvrId) return;
      setPreviewSummary(`读取预览失败：${esc(err.message)}`, "err");
    }
  }
  async function ensurePreviewLoaded() {
    if (!state.dahua.status) await loadDahuaStatus();
    renderPreviewNvrs();
    renderPreviewState();
    const cur = previewNvrStatus(state.preview.nvrId);
    if (!cur || !cur.ready) return;
    if (state.preview.jobId || state.preview.loading) return;
    const key = `${state.preview.nvrId}:${cur.host}:${cur.port}`;
    if (state.preview.loadedFor === key) return;
    await loadPreviewLatest(state.preview.nvrId);
  }
  function clearPreviewTimer() {
    if (state.preview.timer) {
      clearTimeout(state.preview.timer);
      state.preview.timer = null;
    }
  }
  async function startPreviewCapture() {
    if (state.preview.loading || state.preview.jobId) return;
    const nvrId = state.preview.nvrId;
    const cur = previewNvrStatus(nvrId);
    if (!cur || !cur.ready) { toast("大华 NVR 未就绪，请先在「配置」页完成配置", "err"); return; }
    const stream = $("previewStream") ? $("previewStream").value : "main";
    state.preview.streamType = stream;
    state.preview.loading = true;
    clearPreviewTimer();
    setPreviewSummary(`正在提交截取任务（${esc(cur.nvr_name || nvrId)} 全部通道）…`, "info");
    renderPreviewState();
    try {
      const res = await api("/api/dahua/preview/capture", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ nvr_id: nvrId, stream_type: stream }),
      });
      const job = res.job || {};
      state.preview.jobId = res.job_id || job.job_id || null;
      state.preview.data = job;
      renderPreviewState();
      if (state.preview.jobId) pollPreviewJob(state.preview.jobId, nvrId);
      else { state.preview.loading = false; renderPreviewState(); }
    } catch (err) {
      state.preview.loading = false;
      state.preview.jobId = null;
      setPreviewSummary(`刷新画面失败：${esc(err.message)}`, "err");
      toast("刷新画面失败：" + err.message, "err");
      renderPreviewState();
    }
  }
  async function pollPreviewJob(jobId, nvrId) {
    if (state.preview.jobId !== jobId) return;
    try {
      const res = await api(`/api/dahua/preview/jobs/${encodeURIComponent(jobId)}`);
      if (state.preview.jobId !== jobId) return;
      const job = res.job || {};
      state.preview.data = job;
      renderPreviewState();
      if (job.status === "running") {
        state.preview.timer = setTimeout(() => pollPreviewJob(jobId, nvrId), 500);
        return;
      }
      state.preview.jobId = null;
      state.preview.loading = false;
      clearPreviewTimer();
      const ok = job.status === "completed";
      toast(
        ok
          ? `画面截取完成：成功 ${job.succeeded ?? 0}/${job.total ?? 0} 个通道${job.failed ? `，失败 ${job.failed} 个` : ""}`
          : `画面截取失败：${job.error || "所有通道均截取失败"}`,
        ok ? "ok" : "err"
      );
      renderPreviewState();
      if (state.preview.nvrId === nvrId) loadPreviewLatest(nvrId);
    } catch (err) {
      if (state.preview.jobId !== jobId) return;
      state.preview.jobId = null;
      state.preview.loading = false;
      clearPreviewTimer();
      setPreviewSummary(`获取截取进度失败：${esc(err.message)}`, "err");
      toast("获取截取进度失败：" + err.message, "err");
      renderPreviewState();
    }
  }
  function openPreviewLightbox(channel) {
    const data = state.preview.data;
    const channels = (data && Array.isArray(data.channels)) ? data.channels : [];
    const item = channels.find((c) => Number(c.channel) === Number(channel));
    if (!item || item.status !== "ok" || !item.image_url) return;
    const box = $("previewLightbox");
    if (!box) return;
    const name = item.name || `通道 ${item.channel}`;
    if ($("previewLightboxTitle")) $("previewLightboxTitle").textContent = `${name} · 通道 #${item.channel}`;
    if ($("previewLightboxSub")) {
      $("previewLightboxSub").textContent = [
        data.nvr_name || data.nvr_id || "",
        item.channel_id || `SDK 通道 ${item.channel}`,
        item.captured_at ? fmtIso(item.captured_at) : "",
      ].filter(Boolean).join(" · ");
    }
    if ($("previewLightboxImg")) $("previewLightboxImg").src = item.image_url;
    if ($("previewLightboxOpen")) $("previewLightboxOpen").href = item.image_url;
    box.classList.remove("hidden");
    if ($("previewLightboxClose")) { try { $("previewLightboxClose").focus(); } catch (err) { /* ignore */ } }
  }
  function closePreviewLightbox() {
    const box = $("previewLightbox");
    if (!box) return;
    box.classList.add("hidden");
    if ($("previewLightboxImg")) $("previewLightboxImg").removeAttribute("src");
    if ($("previewLightboxOpen")) $("previewLightboxOpen").href = "#";
  }
  async function queryDahuaRecords() {
    let channel, startIso, endIso, streamType, nvrId, nvrName;
    try {
      nvrId = currentDahuaNvrId();
      const cur = dahuaNvrStatus(nvrId);
      if (!cur || !cur.ready) throw new Error("请先选择就绪的大华 NVR 并连接通道");
      nvrId = cur.nvr_id || nvrId;
      nvrName = cur.nvr_name || cur.name || nvrId;
      const rawChannel = $("dahuaChannel") ? $("dahuaChannel").value : "";
      if (rawChannel === "") throw new Error("请先连接 NVR 并选择通道");
      channel = Number(rawChannel);
      if (!Number.isInteger(channel) || channel < 0) throw new Error("NVR 通道号无效");
      startIso = dahuaIsoFromInput("dahuaStart", "开始时间");
      endIso = dahuaIsoFromInput("dahuaEnd", "结束时间");
      const startMs = Date.parse(startIso), endMs = Date.parse(endIso);
      if (endMs <= startMs) throw new Error("结束时间必须晚于开始时间");
      if (endMs - startMs > 31 * 24 * 3600 * 1000) throw new Error("查询时间范围不能超过 31 天");
      streamType = $("dahuaStream") ? $("dahuaStream").value : "main";
    } catch (err) {
      setDahuaResult(`查询参数错误：${esc(err.message)}`, "err");
      toast(err.message, "err");
      return;
    }
    const button = $("dahuaQueryRecords");
    const originalText = button ? button.textContent : "";
    if (button) { button.disabled = true; button.textContent = "查询中…"; }
    state.dahua.loading = true;
    state.dahua.records = [];
    state.dahua.query = null;
    renderDahuaRecords();
    setDahuaResult(`正在通过大华 NetSDK 查询 NVR 录像：${esc(nvrName)} / 通道 ${esc(channel)}，${esc(fmtIso(startIso))} ~ ${esc(fmtIso(endIso))}…`, "info");
    try {
      const data = await api(`/api/dahua/records?nvr_id=${encodeURIComponent(nvrId)}&channel=${encodeURIComponent(channel)}&start=${encodeURIComponent(startIso)}&end=${encodeURIComponent(endIso)}&stream_type=${encodeURIComponent(streamType)}`);
      state.dahua.records = Array.isArray(data.records) ? data.records : [];
      const sel = $("dahuaChannel");
      const label = sel && sel.selectedOptions && sel.selectedOptions[0] ? sel.selectedOptions[0].textContent : `通道 ${channel}`;
      state.dahua.query = { nvrId: data.nvr_id || nvrId, nvrName: data.nvr_name || nvrName, channel: data.channel ?? channel, label, start: data.start, end: data.end, streamType: data.stream_type || streamType };
      state.dahua.loading = false;
      renderDahuaRecords();
      const limit = dahuaLimits().maxSec;
      if (!state.dahua.records.length) {
        setDahuaResult(`直连查询成功但该时间段没有录像文件（耗时 ${esc(fmtNum(data.elapsed_ms, 1))} ms）。可调整时间范围或码流类型后重试。`, "info");
      } else {
        setDahuaResult(`直连查询成功：共 ${esc(data.count ?? state.dahua.records.length)} 个录像文件（耗时 ${esc(fmtNum(data.elapsed_ms, 1))} ms）。点击「快速拉取并分析」将直连下载 .dav → 无损转封装 MP4 → 本地人形检测；单次最多 ${esc(limit)} 秒，超出会截取前 ${esc(limit)} 秒。`, "ok");
      }
    } catch (err) {
      state.dahua.loading = false;
      state.dahua.records = [];
      state.dahua.query = null;
      renderDahuaRecords();
      setDahuaResult(`大华直连查询失败：${esc(err.message)}`, "err");
      toast("大华直连查询失败：" + err.message, "err");
    } finally {
      state.dahua.loading = false;
      if (button) { button.disabled = false; button.textContent = originalText; }
    }
  }
  async function startDahuaDownload(index, button) {
    const rec = (state.dahua.records || [])[Number(index)];
    const q = state.dahua.query;
    if (!rec || !q) { toast("请先查询大华 NVR 录像并选择一段", "err"); return; }
    let channel, startIso, endIso, options, streamType;
    try {
      channel = Number(q.channel);
      if (!Number.isInteger(channel) || channel < 0) throw new Error("NVR 通道号无效");
      options = analysisOptions();
      streamType = q.streamType || ($("dahuaStream") ? $("dahuaStream").value : "main");
      const recStart = Date.parse(rec.start_time), recEnd = Date.parse(rec.end_time);
      if (!Number.isFinite(recStart) || !Number.isFinite(recEnd) || recEnd <= recStart) throw new Error("该录像片段时间无效");
      const qStart = Date.parse(q.start), qEnd = Date.parse(q.end);
      let startMs = recStart, endMs = recEnd;
      if (Number.isFinite(qStart) && Number.isFinite(qEnd) && qEnd > qStart) {
        const interStart = Math.max(recStart, qStart), interEnd = Math.min(recEnd, qEnd);
        if (interEnd > interStart) { startMs = interStart; endMs = interEnd; }
      }
      const maxSec = dahuaLimits().maxSec;
      let clamped = false;
      if (endMs - startMs > maxSec * 1000) {
        endMs = startMs + maxSec * 1000;
        clamped = true;
      }
      startIso = new Date(startMs).toISOString();
      endIso = new Date(endMs).toISOString();
      const payload = Object.assign({}, options, {
        nvr_id: q.nvrId || "",
        channel,
        start: startIso,
        end: endIso,
        stream_type: streamType,
        auto_analyze: $("dahuaAutoAnalyze") ? $("dahuaAutoAnalyze").checked : true,
      });
      if (button) button.disabled = true;
      setDahuaResult(`正在提交大华直连下载任务：${esc(q.nvrName || q.nvrId || "大华 NVR")} / 通道 ${esc(channel)}（${esc(fmtIso(startIso))} ~ ${esc(fmtIso(endIso))}）${clamped ? `，已按单次上限截取前 ${esc(maxSec)} 秒` : ""}…`, "info");
      const data = await api("/api/dahua/download", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      toast("大华直连下载任务已提交", "ok");
      setDahuaResult(`已提交大华直连下载任务：${esc(q.nvrName || q.nvrId || "大华 NVR")} / 通道 ${esc(channel)}（${esc(fmtIso(startIso))} ~ ${esc(fmtIso(endIso))}）。后台将直接读取 NVR 回放并转封装分析，进度见任务中心。`, "info");
      loadTasks();
      watchTask(data.task_id, `大华直连下载：${q.nvrName || q.nvrId || "大华 NVR"} / 通道 ${channel}`, (task) => {
        loadVideos(); loadTasks(); loadHealth();
        if (task.status === "succeeded") {
          const r = task.result || {};
          const d = r.download || {};
          const parts = [
            `大华直连下载并导入完成：视频 #${esc(r.video_id)}`,
            d.size_bytes ? `文件 ${esc(fmtSize(d.size_bytes))}` : "",
            d.elapsed_sec !== undefined ? `下载 ${esc(fmtSeconds(d.elapsed_sec))}` : "",
            d.speed_ratio ? `约 ${esc(fmtNum(d.speed_ratio, 2))}× 实时` : "",
            r.remux_elapsed_sec !== undefined ? `转封装 ${esc(fmtSeconds(r.remux_elapsed_sec))}` : "",
          ].filter(Boolean).join(" · ");
          const s = r.summary || null;
          const analysisText = s ? ` · 人形检测：${esc(s.frames_with_person)}/${esc(s.frames_total)} 帧有人形（单帧最多 ${esc(s.max_persons)} 人）` : "（未自动分析）";
          setDahuaResult(`${parts}${analysisText}。${r.analysis_id ? `分析 #${esc(r.analysis_id)} 可在「检测结果」查看。` : "可在视频库点击「开始分析」。"}`, "ok");
          toast("大华直连下载完成", "ok");
          if (r.video_id && r.analysis_id) loadResults(r.video_id);
        } else {
          const message = task.error || task.message || "未知错误";
          setDahuaResult(`大华直连下载失败：${esc(message)}`, "err");
          toast("大华直连下载失败：" + message, "err");
        }
      });
    } catch (err) {
      setDahuaResult(`提交大华直连下载失败：${esc(err.message)}`, "err");
      toast("提交大华直连下载失败：" + err.message, "err");
    } finally {
      if (button) button.disabled = false;
    }
  }

  // ---------------- 管理员认证与访问配置 ----------------

  const AUTH_MIN_PASSWORD = 8;

  function showAuthError(message) {
    const el = $("authError");
    if (!el) return;
    el.textContent = String(message || "");
    el.classList.toggle("hidden", !message);
  }

  function hideAuthError() { showAuthError(""); }

  async function fetchAuthStatus() {
    const resp = await fetch("/api/auth/status", { credentials: "same-origin", cache: "no-store" });
    if (!resp.ok) throw new Error(`读取登录状态失败（HTTP ${resp.status}）`);
    return resp.json();
  }

  async function postAuthJson(url, payload) {
    const resp = await fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload || {}),
    });
    let data = null;
    try { data = await resp.json(); } catch (err) { data = null; }
    if (!resp.ok) {
      let detail = data && typeof data === "object" ? data.detail : data;
      if (detail && typeof detail === "object") detail = JSON.stringify(detail);
      const err = new Error(detail || `请求失败（HTTP ${resp.status}）`);
      err.status = resp.status;
      throw err;
    }
    return data;
  }

  function showAuthGate(status) {
    const gate = $("authGate");
    if (!gate) return;
    state.auth.status = status || null;
    const info = status || {};
    const form = $("authForm");
    const title = $("authTitle");
    const sub = $("authSub");
    const locked = $("authLocked");
    const foot = $("authFoot");
    const confirmWrap = $("authConfirmWrap");
    const pwInput = $("authPassword");
    const confirmInput = $("authConfirm");
    const submit = $("authSubmit");
    gate.classList.remove("hidden");
    document.body.classList.add("auth-gate-open");
    hideAuthError();
    if (pwInput) pwInput.value = "";
    if (confirmInput) confirmInput.value = "";
    let mode = "locked";
    if (info.login_required) mode = "login";
    else if (!info.initialized && info.can_setup) mode = "setup";
    state.auth.gateMode = mode;
    state.auth.submitting = false;
    if (mode === "login" || mode === "setup") {
      form.classList.remove("hidden");
      locked.classList.add("hidden");
      if (confirmWrap) confirmWrap.classList.toggle("hidden", mode !== "setup");
      if (title) title.textContent = mode === "setup" ? "设置管理员访问密码" : "管理员登录";
      if (sub) sub.textContent = mode === "setup"
        ? "首次使用请设置管理员访问密码（至少 8 个字符）。保存后所有局域网客户端均需登录访问。"
        : "请输入管理员访问密码后继续。所有登录用户共享同一套视频库、任务与大华 NVR 配置。";
      if ($("authPasswordLabel")) $("authPasswordLabel").textContent = mode === "setup" ? "管理员密码（至少 8 个字符）" : "管理员密码";
      if (pwInput) pwInput.autocomplete = mode === "setup" ? "new-password" : "current-password";
      if (submit) {
        submit.textContent = mode === "setup" ? "设置并登录" : "登录";
        submit.disabled = false;
      }
      if (foot) {
        const ttlH = Number(info.session_ttl_hours || 168);
        const ttlText = ttlH % 24 === 0 ? `${ttlH / 24} 天` : `${ttlH} 小时`;
        foot.textContent = mode === "setup"
          ? "仅服务器本机可完成初始化；密码只保存加盐哈希，不保存明文。"
          : `会话有效期 ${ttlText}；重启服务、重置密码或修改密码后旧会话失效。`;
      }
      setTimeout(() => { if (pwInput) { try { pwInput.focus(); } catch (err) { /* ignore */ } } }, 30);
    } else {
      form.classList.add("hidden");
      locked.classList.remove("hidden");
      if (title) title.textContent = "访问受限";
      if (sub) sub.textContent = "";
      const localUrl = info.local_url || "http://127.0.0.1:8000/";
      locked.textContent = info.locked_reason === "network"
        ? "无法读取登录状态，请检查服务是否运行后刷新页面。"
        : `服务器尚未设置管理员访问密码。请在服务器本机打开 ${localUrl} 设置管理员密码，完成后刷新本页。`;
      if (foot) foot.textContent = "为保护录像、NVR 凭据与配置，初始化前局域网客户端保持锁定。";
    }
  }

  function hideAuthGate() {
    const gate = $("authGate");
    if (gate) gate.classList.add("hidden");
    document.body.classList.remove("auth-gate-open");
    state.auth.gateMode = "";
  }

  function renderAuthUi() {
    const st = state.auth.status || {};
    const btn = $("authUserBtn");
    if (btn) {
      if (!st.initialized) btn.textContent = "设置访问密码";
      else if (st.authenticated) btn.textContent = "管理员";
      else btn.textContent = "登录";
      btn.title = !st.initialized
        ? "尚未设置管理员访问密码"
        : (st.authenticated ? "管理员账户：修改密码或退出登录" : "管理员登录");
    }
    const banner = $("authSetupBanner");
    if (!banner) return;
    if (st.access_granted && !st.initialized) {
      banner.className = "alert";
      const tail = st.lan_mode
        ? "局域网客户端当前已锁定，设置后其它电脑才能登录访问。"
        : "当前为仅本机模式；如需局域网共享，请先设置管理员密码。";
      banner.innerHTML = `<strong>尚未设置管理员访问密码：</strong>${esc(tail)} <button class="btn btn-sm" type="button" data-act="auth-setup-or-change">设置访问密码</button>`;
      banner.classList.remove("hidden");
    } else {
      banner.classList.add("hidden");
    }
  }

  function openAuthAccountModal() {
    const st = state.auth.status || {};
    if (!st.initialized) { openSetupPasswordModal(); return; }
    if (!st.authenticated) { showAuthGate(st); return; }
    const ttlH = Number(st.session_ttl_hours || 168);
    openModal({
      title: "管理员访问",
      hideConfirm: true,
      cancelText: "关闭",
      body: `<p>当前已登录管理员。客户端浏览器只负责显示与操作，录像查询/下载、YOLO 推理与数据存储均在本服务端完成。</p>
        <dl class="modal-kv">
          <dt>访问方式</dt><dd>${st.lan_mode ? "局域网（其它电脑可用浏览器访问）" : "仅本机"}</dd>
          <dt>会话有效期</dt><dd>${ttlH} 小时</dd>
          <dt>数据范围</dt><dd>所有登录用户共享同一套视频库、任务与 NVR 配置</dd>
        </dl>
        <div class="row">
          <button class="btn" type="button" data-act="auth-change-password">修改管理员密码</button>
          <button class="btn btn-danger" type="button" data-act="auth-logout">退出登录</button>
        </div>`,
    });
  }

  function openSetupPasswordModal() {
    const st = state.auth.status || {};
    if (!st.can_setup) {
      toast("仅服务器本机可初始化管理员密码；请到服务器本机页面操作", "err");
      return;
    }
    openModal({
      title: "设置管理员访问密码",
      focusSelector: "#authSetupPassword",
      api: "POST /api/auth/setup",
      body: `<p>设置后所有访问（包括本机与局域网客户端）都需要登录管理员账户；密码只保存加盐哈希，不保存明文。</p>
        <div class="stack">
          <label class="field"><span class="lbl">管理员密码（至少 ${AUTH_MIN_PASSWORD} 个字符）</span><input id="authSetupPassword" type="password" autocomplete="new-password" maxlength="128"></label>
          <label class="field"><span class="lbl">确认密码</span><input id="authSetupConfirm" type="password" autocomplete="new-password" maxlength="128"></label>
        </div>`,
      confirmText: "设置密码",
      onConfirm: async () => {
        const pw = ($("authSetupPassword") && $("authSetupPassword").value) || "";
        const confirm = ($("authSetupConfirm") && $("authSetupConfirm").value) || "";
        if (pw.length < AUTH_MIN_PASSWORD) throw new Error(`管理员密码至少需要 ${AUTH_MIN_PASSWORD} 个字符`);
        if (pw !== confirm) throw new Error("两次输入的密码不一致");
        await postAuthJson("/api/auth/setup", { password: pw });
        closeModal();
        toast("管理员访问密码已设置，正在刷新…", "ok");
        window.location.reload();
      },
    });
  }

  function openChangePasswordModal() {
    openModal({
      title: "修改管理员密码",
      focusSelector: "#authCurrentPassword",
      api: "POST /api/auth/change-password",
      body: `<p>修改成功后其它已登录浏览器会立即失效；当前浏览器保持登录。</p>
        <div class="stack">
          <label class="field"><span class="lbl">当前密码</span><input id="authCurrentPassword" type="password" autocomplete="current-password" maxlength="128"></label>
          <label class="field"><span class="lbl">新密码（至少 ${AUTH_MIN_PASSWORD} 个字符）</span><input id="authNewPassword" type="password" autocomplete="new-password" maxlength="128"></label>
          <label class="field"><span class="lbl">确认新密码</span><input id="authNewConfirm" type="password" autocomplete="new-password" maxlength="128"></label>
        </div>`,
      confirmText: "修改密码",
      onConfirm: async () => {
        const current = ($("authCurrentPassword") && $("authCurrentPassword").value) || "";
        const next = ($("authNewPassword") && $("authNewPassword").value) || "";
        const confirm = ($("authNewConfirm") && $("authNewConfirm").value) || "";
        if (!current) throw new Error("请输入当前密码");
        if (next.length < AUTH_MIN_PASSWORD) throw new Error(`新密码至少需要 ${AUTH_MIN_PASSWORD} 个字符`);
        if (next !== confirm) throw new Error("两次输入的新密码不一致");
        await postAuthJson("/api/auth/change-password", { current_password: current, new_password: next });
        closeModal();
        toast("管理员密码已修改，其它登录会话已失效", "ok");
      },
    });
  }

  async function logoutAuth() {
    try {
      const resp = await fetch("/api/auth/logout", { method: "POST", credentials: "same-origin" });
      if (!resp.ok && resp.status !== 401) throw new Error(`退出失败（HTTP ${resp.status}）`);
    } catch (err) {
      toast("退出登录失败：" + err.message, "err");
      return;
    }
    closeModal();
    window.location.reload();
  }

  async function handleAuthFormSubmit(ev) {
    ev.preventDefault();
    if (state.auth.submitting) return;
    const mode = state.auth.gateMode;
    if (mode !== "login" && mode !== "setup") return;
    const pw = ($("authPassword") && $("authPassword").value) || "";
    const confirm = ($("authConfirm") && $("authConfirm").value) || "";
    if (!pw) { showAuthError("请输入管理员密码"); return; }
    if (mode === "setup") {
      if (pw.length < AUTH_MIN_PASSWORD) { showAuthError(`管理员密码至少需要 ${AUTH_MIN_PASSWORD} 个字符`); return; }
      if (pw !== confirm) { showAuthError("两次输入的密码不一致"); return; }
    }
    const submit = $("authSubmit");
    state.auth.submitting = true;
    if (submit) { submit.disabled = true; submit.textContent = "请稍候…"; }
    hideAuthError();
    try {
      await postAuthJson(mode === "setup" ? "/api/auth/setup" : "/api/auth/login", { password: pw });
      window.location.reload();
    } catch (err) {
      showAuthError(err.message || "操作失败");
      state.auth.submitting = false;
      if (submit) {
        submit.disabled = false;
        submit.textContent = mode === "setup" ? "设置并登录" : "登录";
      }
    }
  }

  function setAccessResult(html, kind) {
    const box = $("accessResult");
    if (!box) return;
    if (!html) { box.className = "alert hidden"; box.innerHTML = ""; return; }
    const cls = kind === "ok" ? "ok" : kind === "err" ? "err" : kind === "info" ? "info" : "";
    box.className = "alert" + (cls ? " " + cls : "");
    box.innerHTML = html;
  }

  function renderAccessConfig() {
    const pill = $("accessModePill");
    const banner = $("accessBanner");
    const modeSel = $("accessMode");
    const d = state.access.data;
    const st = state.auth.status || {};
    if (pill) {
      if (state.access.loading && !d) { pill.className = "pill info"; pill.textContent = "读取中"; }
      else if (state.access.error) { pill.className = "pill err"; pill.textContent = "读取失败"; }
      else if (d) {
        pill.className = "pill " + (d.active_mode === "lan" ? "ok" : "muted");
        pill.textContent = d.active_mode === "lan" ? "局域网已监听" : "仅本机监听";
      }
    }
    if (banner) {
      if (state.access.loading && !d) {
        banner.className = "alert info";
        banner.textContent = "正在读取访问配置…";
      } else if (state.access.error) {
        banner.className = "alert err";
        banner.textContent = `读取访问配置失败：${state.access.error}`;
      } else if (d) {
        const modeText = d.active_mode === "lan" ? "局域网" : "仅本机";
        if (d.restart_required) {
          banner.className = "alert";
          banner.textContent = `已保存监听配置 ${d.configured_host}（${d.configured_mode === "lan" ? "局域网" : "仅本机"}），与当前生效 ${d.active_host} 不同；请重启服务后生效（start.cmd -Stop 后重新 start.cmd）。`;
        } else {
          banner.className = "alert info";
          banner.textContent = `当前监听 ${d.active_host}:${d.port}（${modeText}）；修改访问方式会写入 ${d.env_file}，需重启服务后生效。`;
        }
      } else {
        banner.className = "alert info";
        banner.textContent = "点击「重新读取」加载访问配置。";
      }
    }
    if ($("accessEnvHint")) $("accessEnvHint").textContent = d && d.env_file ? `→ ${d.env_file}` : "";
    if (modeSel && d) modeSel.value = d.configured_mode === "lan" ? "lan" : "local";
    if ($("accessActive")) $("accessActive").value = d ? `${d.active_host}:${d.port} · ${d.active_mode === "lan" ? "局域网" : "仅本机"}` : "读取中…";
    if ($("accessAuth")) $("accessAuth").value = st.initialized ? "已设置（登录保护已启用）" : "未设置（请先设置管理员密码）";
    if ($("accessUrls")) {
      const urls = d && Array.isArray(d.urls) ? d.urls : [];
      const savedUrls = d && d.configured_mode === "lan" && d.restart_required && Array.isArray(d.saved_urls) ? d.saved_urls : [];
      const all = Array.from(new Set([...urls, ...savedUrls]));
      $("accessUrls").innerHTML = all.length
        ? all.map((u) => `<code class="api">${esc(u)}</code>`).join("")
        : `<span class="hint">暂无访问地址</span>`;
    }
  }

  async function loadAccessConfig() {
    if (state.access.loading) return;
    if (state.access.loaded) { renderAccessConfig(); return; }
    state.access.loading = true;
    state.access.error = "";
    renderAccessConfig();
    try {
      const [net, authStatus] = await Promise.all([api("/api/network/config"), fetchAuthStatus()]);
      state.access.data = net;
      state.auth.status = authStatus;
      state.access.loaded = true;
      renderAuthUi();
    } catch (err) {
      state.access.error = err.message || "未知错误";
    } finally {
      state.access.loading = false;
      renderAccessConfig();
    }
  }

  async function saveAccessConfig() {
    const sel = $("accessMode");
    const mode = sel && sel.value === "local" ? "local" : "lan";
    const btn = document.querySelector('[data-act="access-save"]');
    if (btn) btn.disabled = true;
    setAccessResult("正在保存访问方式并写入 .env…", "info");
    try {
      const data = await api("/api/network/config", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode }),
      });
      state.access.data = data;
      state.access.loaded = true;
      renderAccessConfig();
      const label = mode === "lan" ? "局域网（0.0.0.0）" : "仅本机（127.0.0.1）";
      const msg = data.restart_required
        ? `已保存 ${esc(data.env_file || ".env")}：访问方式改为 ${esc(label)}。需重启服务后生效：先执行 <code>start.cmd -Stop</code>，再执行 <code>start.cmd</code>。`
        : `已保存 ${esc(data.env_file || ".env")}：访问方式为 ${esc(label)}，当前已生效。`;
      setAccessResult(msg, data.restart_required ? "warn" : "ok");
      toast(data.restart_required ? "访问方式已保存，重启服务后生效" : "访问方式已保存", "ok");
    } catch (err) {
      setAccessResult(`保存失败：${esc(err.message)}`, "err");
      toast("保存访问方式失败：" + err.message, "err");
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  // ---------------- 配置（大华 NVR → .env） ----------------

  function setConfigResult(html, kind) {
    const box = $("configResult");
    if (!box) return;
    if (!html) { box.className = "alert hidden"; box.innerHTML = ""; return; }
    box.className = "alert " + (kind === "ok" ? "ok" : kind === "err" ? "err" : "info");
    box.innerHTML = html;
  }
  function setDahuaConfigRows(data) {
    state.configEditor.data = data || null;
    const nvrs = Array.isArray(data && data.nvrs) ? data.nvrs : [];
    state.configEditor.rows = nvrs.map((n) => ({
      existing: true,
      legacy: Boolean(n.legacy),
      nvr_id: n.nvr_id || "",
      name: n.name || "",
      host: n.host || "",
      port: n.port || 37777,
      username: n.username || "",
      password: "",
      password_set: Boolean(n.password_set),
      channel_map: n.channel_map || "",
      tz_offset: n.tz_offset || "+08:00",
      stream_type: n.stream_type || "main",
      configured: Boolean(n.configured),
      ready: Boolean(n.ready),
      missing: Array.isArray(n.missing) ? n.missing : [],
      message: n.message || "",
    }));
  }
  function syncDahuaConfigRowsFromDom() {
    const cards = $$("#configNvrList .config-nvr-card");
    if (!cards.length) return;
    cards.forEach((card) => {
      const index = Number(card.dataset.index);
      const row = state.configEditor.rows[index];
      if (!row) return;
      const val = (field) => {
        const el = card.querySelector(`[data-cfg-field="${field}"]`);
        return el ? String(el.value || "") : "";
      };
      row.nvr_id = val("nvr_id").trim();
      row.name = val("name").trim();
      row.host = val("host").trim();
      row.port = val("port").trim();
      row.username = val("username").trim();
      row.password = val("password");
      row.channel_map = val("channel_map").trim();
      row.tz_offset = val("tz_offset").trim();
      row.stream_type = val("stream_type") || "main";
    });
  }
  function renderDahuaConfigEditor() {
    const list = $("configNvrList");
    const banner = $("configBanner");
    const pill = $("configStatusPill");
    if (!list) return;
    const ce = state.configEditor;
    if (pill) {
      if (ce.loading) { pill.className = "pill info"; pill.textContent = "读取中"; }
      else if (ce.error) { pill.className = "pill err"; pill.textContent = "读取失败"; }
      else {
        const ready = ce.rows.filter((r) => r.existing && r.ready).length;
        const configured = ce.rows.filter((r) => r.existing && r.configured).length;
        pill.className = "pill " + (ready ? "ok" : (configured ? "warn" : "muted"));
        pill.textContent = `${ready} 就绪 / ${ce.rows.length} 台`;
      }
    }
    if ($("configEnvHint")) {
      $("configEnvHint").textContent = ce.data && ce.data.env_file ? `→ ${ce.data.env_file}` : "";
    }
    if (banner) {
      if (ce.loading && !ce.rows.length) {
        banner.className = "alert info";
        banner.textContent = "正在读取大华 NVR 配置…";
      } else if (ce.error) {
        banner.className = "alert err";
        banner.textContent = `读取大华 NVR 配置失败：${ce.error}`;
      } else {
        const envFile = (ce.data && ce.data.env_file) || ".env";
        banner.className = "alert info";
        banner.textContent = ce.rows.length
          ? `共 ${ce.rows.length} 台录像机配置，保存在 ${envFile}。修改后点击「保存并应用」：自动写入 .env 并立即热加载生效。`
          : `尚未配置大华 NVR。点击右上角「新增录像机」添加；保存后自动写入 ${envFile} 并立即生效。`;
      }
    }
    if (!ce.rows.length) {
      list.innerHTML = ce.loading ? "" : `<div class="hint">尚未配置大华 NVR。点击右上角「新增录像机」添加。</div>`;
      return;
    }
    list.innerHTML = ce.rows.map((row, index) => {
      const statusCls = row.existing ? (row.ready ? "ok" : row.configured ? "warn" : "muted") : "info";
      const statusText = row.existing ? (row.ready ? "就绪" : row.configured ? "已配置/未就绪" : "未配置") : "新增";
      const idReadonly = row.existing ? " readonly" : "";
      const pwPlaceholder = row.existing
        ? (row.password_set ? "已设置，留空保持原密码" : "请输入密码")
        : "请输入密码";
      const name = row.existing
        ? `${row.name || row.nvr_id}（${row.nvr_id}）`
        : "新增大华 NVR";
      const note = row.message ? `<div class="hint" style="margin-top:6px">${esc(row.message)}</div>` : "";
      return `<div class="card config-nvr-card" data-index="${index}">
        <div class="card-head">
          <h3>${esc(name)} <span class="pill ${statusCls}">${statusText}</span>${row.legacy ? ' <span class="pill muted">旧单台配置 default</span>' : ""}</h3>
          <button class="btn btn-sm btn-danger" type="button" data-act="config-remove" data-index="${index}">移除</button>
        </div>
        <div class="form-grid" style="grid-template-columns:repeat(auto-fit,minmax(190px,1fr))">
          <label class="field"><span class="lbl">NVR ID（小写字母/数字）</span><input data-cfg-field="nvr_id" value="${esc(row.nvr_id)}" placeholder="如 nvr1"${idReadonly} autocomplete="off"></label>
          <label class="field"><span class="lbl">显示名称</span><input data-cfg-field="name" value="${esc(row.name)}" placeholder="如 一号厂房录像机" autocomplete="off"></label>
          <label class="field"><span class="lbl">主机（IP/主机名）</span><input data-cfg-field="host" value="${esc(row.host)}" placeholder="192.168.1.50" autocomplete="off"></label>
          <label class="field"><span class="lbl">端口</span><input data-cfg-field="port" type="number" min="1" max="65535" value="${esc(row.port)}"></label>
          <label class="field"><span class="lbl">用户名</span><input data-cfg-field="username" value="${esc(row.username)}" placeholder="admin" autocomplete="off"></label>
          <label class="field"><span class="lbl">密码（不回显）</span><input data-cfg-field="password" type="password" value="${esc(row.password || "")}" placeholder="${esc(pwPlaceholder)}" autocomplete="new-password"></label>
          <label class="field field-wide"><span class="lbl">通道映射（可选）</span><input data-cfg-field="channel_map" value="${esc(row.channel_map)}" placeholder="GB通道ID=0,GB通道ID2=1" autocomplete="off"></label>
          <label class="field"><span class="lbl">时区</span><input data-cfg-field="tz_offset" value="${esc(row.tz_offset)}" placeholder="+08:00" autocomplete="off"></label>
          <label class="field"><span class="lbl">码流</span><select data-cfg-field="stream_type"><option value="main"${row.stream_type === "sub" ? "" : " selected"}>主码流（main）</option><option value="sub"${row.stream_type === "sub" ? " selected" : ""}>辅码流（sub）</option></select></label>
        </div>${note}
      </div>`;
    }).join("");
  }
  async function loadDahuaConfigEditor() {
    if (state.configEditor.loading) return;
    state.configEditor.loading = true;
    state.configEditor.error = "";
    renderDahuaConfigEditor();
    try {
      const data = await api("/api/dahua/config");
      setDahuaConfigRows(data);
      state.configEditor.loaded = true;
    } catch (err) {
      state.configEditor.error = err.message || "未知错误";
    } finally {
      state.configEditor.loading = false;
      renderDahuaConfigEditor();
    }
  }
  async function saveDahuaConfig() {
    syncDahuaConfigRowsFromDom();
    const entries = state.configEditor.rows.filter((row) => {
      if (row.existing) {
        if (row.legacy && !row.host && !row.username && !row.password_set && !row.channel_map && !row.password) return false;
        return true;
      }
      return Boolean(row.nvr_id || row.host || row.username || row.password || row.channel_map);
    }).map((row) => ({
      nvr_id: row.nvr_id,
      name: row.name,
      host: row.host,
      port: Number(row.port),
      username: row.username,
      password: row.password || "",
      channel_map: row.channel_map,
      tz_offset: row.tz_offset || "+08:00",
      stream_type: row.stream_type || "main",
    }));
    const btn = document.querySelector('[data-act="config-save"]');
    if (btn) btn.disabled = true;
    setConfigResult("正在保存并写入 .env…", "info");
    try {
      const data = await api("/api/dahua/config", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ nvrs: entries }),
      });
      setDahuaConfigRows(data);
      state.configEditor.loaded = true;
      state.configEditor.error = "";
      try {
        const status = await api("/api/dahua/status");
        state.dahua.status = status;
        if (state.config) state.config.dahua = status;
        state.dahua.nvrId = "";
        state.dahua.channels = [];
        state.dahua.channelsLoadedFor = "";
        state.dahua.records = [];
        state.dahua.query = null;
        renderDahuaNvrs();
        renderPreviewNvrs();
      } catch (_) { /* 状态刷新失败不影响已保存结果 */ }
      renderDahuaConfigEditor();
      setConfigResult(`已保存并写入 <code>${esc(data.env_file || ".env")}</code>，已热加载生效：共 ${esc((data.nvrs || []).length)} 台录像机。`, "ok");
      toast("大华 NVR 配置已保存并生效", "ok");
    } catch (err) {
      setConfigResult(`保存失败：${esc(err.message)}`, "err");
      toast("保存大华 NVR 配置失败：" + err.message, "err");
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  // ---------------- 大华 NVR 通道映射 ----------------

  function ensureMappingNvrSelect() {
    const sel = $("mappingNvr");
    if (!sel) return;
    const list = dahuaNvrList();
    const prev = sel.value || state.mapping.nvrId;
    if (!list.length) {
      sel.innerHTML = `<option value="">未配置大华 NVR</option>`;
      state.mapping.nvrId = "";
      return;
    }
    sel.innerHTML = list.map((n) => `<option value="${esc(n.nvr_id)}">${esc(dahuaNvrLabel(n))}</option>`).join("");
    if (prev && list.some((n) => String(n.nvr_id) === prev)) sel.value = prev;
    else {
      const ready = list.find((n) => n.ready);
      sel.value = ready ? ready.nvr_id : list[0].nvr_id;
    }
    state.mapping.nvrId = sel.value;
  }

  function renderDahuaMapping() {
    const banner = $("mappingBanner");
    const summary = $("mappingSummary");
    const warningsBox = $("mappingWarnings");
    const tableWrap = $("mappingTableWrap");
    const hint = $("mappingHint");
    ensureMappingNvrSelect();
    if (hint) hint.textContent = state.mapping.nvrId ? `→ ${state.mapping.nvrId}` : "";
    const m = state.mapping;
    if (!m.nvrId) {
      if (banner) { banner.className = "alert info"; banner.textContent = "未配置大华 NVR：请先在上方新增并保存录像机配置。"; }
      if (summary) summary.textContent = "";
      if (warningsBox) warningsBox.innerHTML = "";
      if (tableWrap) tableWrap.innerHTML = "";
      return;
    }
    if (m.loading) {
      if (banner) { banner.className = "alert info"; banner.textContent = "正在读取 GB28181 通道与大华 NVR 通道列表…"; }
      return;
    }
    if (m.error) {
      if (banner) { banner.className = "alert err"; banner.textContent = `读取通道映射失败：${m.error}`; }
      if (summary) summary.textContent = "";
      if (warningsBox) warningsBox.innerHTML = "";
      if (tableWrap) tableWrap.innerHTML = "";
      return;
    }
    const data = m.data;
    if (!data) return;
    const counts = data.counts || {};
    if (banner) {
      banner.className = "alert " + (data.saved ? "ok" : "info");
      banner.innerHTML = `<strong>${esc(data.nvr_name || data.nvr_id)}</strong>（${esc(data.channel_map_env || "")}）：
        已映射 <strong>${esc(counts.gb_mapped ?? 0)}</strong> / ${esc(counts.gb_total ?? 0)} 个 GB28181 通道；
        NVR 共 ${esc(counts.nvr_total ?? 0)} 个通道（未映射 ${esc(counts.nvr_unmapped ?? 0)} 个）。
        ${data.saved ? "已写入 .env 并热加载生效。" : ""}`;
    }
    if (summary) {
      const parts = [`NVR 通道映射：${Object.keys(data.channel_map || {}).length} 项`];
      if (counts.added_by_name !== undefined) parts.push(`按名称补齐 ${counts.added_by_name} 个`);
      if (counts.kept_existing !== undefined) parts.push(`保留已有 ${counts.kept_existing} 个`);
      summary.textContent = parts.join(" · ");
    }
    if (warningsBox) {
      const warnings = Array.isArray(data.warnings) ? data.warnings : [];
      const unmatched = Array.isArray(data.unmatched_gb) ? data.unmatched_gb : [];
      const duplicateNames = Array.isArray(data.duplicate_names) ? data.duplicate_names : [];
      const blocks = [];
      if (unmatched.length) {
        blocks.push(`<div class="hint">未映射 GB 通道（${unmatched.length} 个）：${unmatched.map((u) => `${esc(u.name || "(空名称)")}（${esc(u.channel_id)}）`).join("、")}</div>`);
      }
      if (duplicateNames.length) {
        blocks.push(`<div class="hint">重名通道（${duplicateNames.length} 组，按通道顺序对齐）：${duplicateNames.map((d) => `${esc(d.name)}：GB ${esc(d.gb_count)} / NVR ${esc(d.nvr_count)}，匹配 ${esc(d.matched)}`).join("；")}</div>`);
      }
      const other = warnings.filter((w) => !/^同名通道|^未匹配 GB 通道/.test(String(w)));
      if (other.length) blocks.push(`<div class="hint">${other.map((w) => esc(w)).join("<br>")}</div>`);
      warningsBox.innerHTML = blocks.join("");
    }
    if (!tableWrap) return;
    const nvrChannels = Array.isArray(data.nvr_channels) ? data.nvr_channels : [];
    const currentMap = data.channel_map || {};
    const rows = (Array.isArray(data.gb_channels) ? data.gb_channels : []).map((g, i) => {
      const mapped = currentMap[g.channel_id];
      const selected = mapped === undefined || mapped === null ? "" : String(mapped);
      const options = [`<option value="">未映射</option>`].concat(nvrChannels.map((c) => {
        const idx = String(c.channel);
        return `<option value="${esc(idx)}"${idx === selected ? " selected" : ""}>通道 ${esc(c.channel)} · ${esc(c.name)}</option>`;
      })).join("");
      return `<tr>
        <td>${i + 1}</td>
        <td>${esc(g.name || "(空名称)")}</td>
        <td class="mono">${esc(g.channel_id)}</td>
        <td><select data-map-cid="${esc(g.channel_id)}" aria-label="映射 ${esc(g.channel_id)}">${options}</select></td>
        <td>${selected !== "" ? `<span class="pill ok">已映射</span>` : `<span class="pill warn">未映射</span>`}</td>
      </tr>`;
    }).join("");
    tableWrap.innerHTML = rows
      ? `<table><thead><tr><th>#</th><th>GB28181 通道名</th><th>GB 通道 ID</th><th>映射到 NVR 通道</th><th>状态</th></tr></thead><tbody>${rows}</tbody></table>`
      : `<div class="hint">未读取到 GB28181 通道。</div>`;
  }

  async function loadDahuaMapping() {
    ensureMappingNvrSelect();
    const nvrId = state.mapping.nvrId;
    if (!nvrId) { state.mapping.data = null; renderDahuaMapping(); return; }
    state.mapping.loading = true;
    state.mapping.error = "";
    renderDahuaMapping();
    try {
      const data = await api(`/api/dahua/mappings?nvr_id=${encodeURIComponent(nvrId)}`);
      if (state.mapping.nvrId !== nvrId) return;
      state.mapping.data = data;
    } catch (err) {
      state.mapping.error = err.message || "未知错误";
    } finally {
      state.mapping.loading = false;
      renderDahuaMapping();
    }
  }

  async function autoMapDahua() {
    ensureMappingNvrSelect();
    const nvrId = state.mapping.nvrId;
    if (!nvrId) { toast("未选择大华录像机", "err"); return; }
    state.mapping.loading = true;
    state.mapping.error = "";
    renderDahuaMapping();
    try {
      const data = await api("/api/dahua/mappings/auto", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ nvr_id: nvrId, overwrite: false }),
      });
      state.mapping.data = data;
      state.mapping.loading = false;
      renderDahuaMapping();
      const counts = data.counts || {};
      toast(`已按 NVR 通道名补齐并保存：映射 ${counts.gb_mapped ?? 0}/${counts.gb_total ?? 0}`, "ok");
    } catch (err) {
      state.mapping.loading = false;
      state.mapping.error = err.message || "未知错误";
      renderDahuaMapping();
      toast("按名称补齐失败：" + err.message, "err");
    }
  }

  async function saveDahuaMapping() {
    const data = state.mapping.data;
    if (!data) { toast("请先读取通道映射", "err"); return; }
    const entries = [];
    const used = new Map();
    let duplicate = "";
    $$("#mappingTableWrap [data-map-cid]").forEach((sel) => {
      if (sel.value === "") return;
      const idx = Number(sel.value);
      const cid = sel.dataset.mapCid;
      if (used.has(idx)) duplicate = `NVR 通道 ${idx} 被重复映射：${used.get(idx)} 与 ${cid}`;
      used.set(idx, cid);
      entries.push(`${cid}=${idx}`);
    });
    if (duplicate) { toast(duplicate, "err"); return; }
    state.mapping.loading = true;
    state.mapping.error = "";
    renderDahuaMapping();
    try {
      const saved = await api("/api/dahua/mappings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ nvr_id: state.mapping.nvrId, channel_map: entries.join(",") }),
      });
      state.mapping.data = saved;
      state.mapping.loading = false;
      renderDahuaMapping();
      try {
        const status = await api("/api/dahua/status");
        state.dahua.status = status;
        if (state.config) state.config.dahua = status;
        state.dahua.channels = [];
        state.dahua.channelsLoadedFor = "";
        renderDahuaNvrs();
        renderPreviewNvrs();
      } catch (_) { /* 状态刷新失败不影响保存结果 */ }
      toast("通道映射已保存并热加载生效", "ok");
    } catch (err) {
      state.mapping.loading = false;
      state.mapping.error = err.message || "未知错误";
      renderDahuaMapping();
      toast("保存通道映射失败：" + err.message, "err");
    }
  }

  // ---------------- NVR 已保存录像 ----------------

  function toLocalInputValue(date) {
    const d = date instanceof Date ? date : new Date(date);
    return fmtLocalInput(d);
  }
  function resetNvrRange() {
    const end = new Date();
    end.setMilliseconds(0);
    const start = new Date(end.getTime() - 24 * 3600 * 1000);
    if ($("nvrStart")) $("nvrStart").value = toLocalInputValue(start);
    if ($("nvrEnd")) $("nvrEnd").value = toLocalInputValue(end);
  }
  function initNvrHistoryDefaults() {
    if (!$("nvrStart") || !$("nvrStart").value || !$("nvrEnd") || !$("nvrEnd").value) resetNvrRange();
    if ($("nvrFallbackText")) $("nvrFallbackText").textContent = NVR_FALLBACK_TEXT;
  }
  function nvrIsoFromInput(id, label) {
    const raw = $(id) ? $(id).value : "";
    if (!raw) throw new Error(`${label}不能为空`);
    const date = new Date(raw);
    if (Number.isNaN(date.getTime())) throw new Error(`${label}格式无效`);
    return date.toISOString();
  }
  function setNvrResult(html, kind) {
    const box = $("nvrResult");
    if (!box) return;
    box.className = "alert " + (kind === "ok" ? "ok" : kind === "err" ? "err" : "info");
    box.innerHTML = html;
    box.classList.remove("hidden");
  }
  function showNvrFallback(detail) {
    const box = $("nvrFallback");
    const text = $("nvrFallbackText");
    if (!box || !text) return;
    if (detail) {
      const reason = String(detail).replace(/如需继续分析[\s\S]*$/, "").trim();
      text.innerHTML = `拉取失败：<strong>${esc(reason || detail)}</strong><br>${esc(NVR_FALLBACK_TEXT)}`;
    } else text.textContent = NVR_FALLBACK_TEXT;
    box.classList.remove("hidden");
  }
  function hideNvrFallback() {
    const box = $("nvrFallback");
    if (box) box.classList.add("hidden");
    if ($("nvrFallbackText")) $("nvrFallbackText").textContent = NVR_FALLBACK_TEXT;
  }
  function resetNvrResults() {
    state.nvr.records = [];
    state.nvr.query = null;
    state.nvr.loading = false;
    if ($("nvrRecordsBody")) $("nvrRecordsBody").innerHTML = `<tr><td colspan="6" class="hint" style="text-align:center;padding:18px">点击「查询 NVR 录像」查看该通道在该时段的可拉取录像。</td></tr>`;
    if ($("nvrRecordsCount")) $("nvrRecordsCount").textContent = "";
    if ($("nvrResult")) { $("nvrResult").classList.add("hidden"); $("nvrResult").innerHTML = ""; }
    hideNvrFallback();
  }
  function renderNvrState() {
    const r = state.nvr;
    if ($("nvrResult")) {
      if (r.loading) {
        $("nvrResult").className = "alert info";
        $("nvrResult").textContent = "正在查询 NVR 已保存录像（只读 RecordInfo）…";
        $("nvrResult").classList.remove("hidden");
      }
    }
    if ($("nvrChannelsHint") && state.channelsError) $("nvrChannelsHint").textContent = "获取失败：" + state.channelsError;
    if (!r.query) {
      if (state.channelsError && !r.loading) {
        setNvrResult(`获取通道失败：${esc(state.channelsError)}。请确认 127.0.0.1:19090 SSH 隧道与 VPS MiBeeNvr 可用后点击「刷新设备与通道」重试。`, "err");
        showNvrFallback(state.channelsError);
      }
      return;
    }
    const q = r.query;
    const records = r.records || [];
    if ($("nvrRecordsCount")) $("nvrRecordsCount").textContent = `共 ${records.length} 段 · ${q.channelName || q.channelId} · ${fmtIso(q.start)} ~ ${fmtIso(q.end)}`;
    if ($("nvrRecordsBody")) {
      if (!records.length) $("nvrRecordsBody").innerHTML = `<tr><td colspan="6" class="hint" style="text-align:center;padding:18px">该时间范围内未查询到 NVR 已保存录像。</td></tr>`;
      else {
        $("nvrRecordsBody").innerHTML = records.map((rec, i) => `<tr>
          <td>${i + 1}</td><td class="mono">${esc(rec.name || "-")}</td>
          <td>${esc(fmtIso(rec.start_time))}</td><td>${esc(fmtIso(rec.end_time))}</td>
          <td>${esc(fmtSeconds(rec.duration_sec))}</td>
          <td class="actions-cell"><button class="btn btn-sm btn-primary" type="button" data-act="nvr-fetch" data-index="${i}">拉取并分析</button></td></tr>`).join("");
      }
    }
  }

  async function queryNvrRecords() {
    let channel, startIso, endIso;
    try {
      channel = selectedNvrChannel();
      startIso = nvrIsoFromInput("nvrStart", "开始时间");
      endIso = nvrIsoFromInput("nvrEnd", "结束时间");
      const startMs = Date.parse(startIso), endMs = Date.parse(endIso);
      if (endMs <= startMs) throw new Error("结束时间必须晚于开始时间");
      if (endMs - startMs > 7 * 24 * 3600 * 1000) throw new Error("查询时间范围不能超过 7 天");
    } catch (err) {
      const extra = state.channelsError ? `（最近一次获取通道失败：${state.channelsError}；请确认 127.0.0.1:19090 SSH 隧道与 VPS MiBeeNvr 可用后点击「刷新设备与通道」重试）` : "";
      setNvrResult(`查询参数错误：${esc(err.message)}${esc(extra)}`, "err");
      toast(err.message, "err");
      return;
    }
    const button = $("nvrQuery");
    const originalText = button ? button.textContent : "";
    if (button) { button.disabled = true; button.textContent = "查询中…"; }
    hideNvrFallback();
    state.nvr.loading = true;
    state.nvr.records = [];
    state.nvr.query = null;
    setNvrResult(`正在查询 NVR 已保存录像：${esc(channel.label)}…`, "info");
    try {
      const data = await api(`/api/gb28181/channels/${encodeURIComponent(channel.channelId)}/records?start=${encodeURIComponent(startIso)}&end=${encodeURIComponent(endIso)}`);
      state.nvr.loading = false;
      state.nvr.records = Array.isArray(data.records) ? data.records : [];
      state.nvr.query = { channelId: channel.channelId, channelName: data.channel_name || channel.label, start: data.start, end: data.end };
      renderNvrState();
      if (!state.nvr.records.length) {
        setNvrResult(`该时间范围内未查询到 NVR 录像：${esc(channel.label)}（${esc(fmtIso(data.start))} ~ ${esc(fmtIso(data.end))}）。可能设备未在该时段录像，请调整时间重试；也可从 MiBeeNvr 或客户端导出后使用「导入检测」。`, "info");
      } else {
        setNvrResult(`查询成功：共 ${esc(data.count ?? state.nvr.records.length)} 段 NVR 录像（${esc(fmtIso(data.start))} ~ ${esc(fmtIso(data.end))}）。选择一段点击「拉取并分析」。`, "ok");
      }
    } catch (err) {
      state.nvr.loading = false;
      state.nvr.records = [];
      state.nvr.query = null;
      renderNvrState();
      setNvrResult(`查询 NVR 已保存录像失败：${esc(err.message)}`, "err");
      showNvrFallback(err.message);
      toast("查询 NVR 录像失败：" + err.message, "err");
    } finally {
      if (button) { button.disabled = false; button.textContent = originalText; }
    }
  }

  async function fetchNvrRecord(index, button) {
    const rec = (state.nvr.records || [])[Number(index)];
    if (!rec) { toast("请先查询 NVR 录像并选择一段", "err"); return; }
    let channel, options, startIso, endIso, mode;
    try {
      const q = state.nvr.query || {};
      channel = q.channelId
        ? { channelId: q.channelId, label: q.channelName || q.channelId }
        : selectedNvrChannel();
      options = analysisOptions();
      const recStart = Date.parse(rec.start_time), recEnd = Date.parse(rec.end_time);
      if (!Number.isFinite(recStart) || !Number.isFinite(recEnd) || recEnd <= recStart) throw new Error("该录像片段时间无效，无法拉取");
      let startMs = recStart, endMs = recEnd;
      if (q.channelId === channel.channelId) {
        const qStart = Date.parse(q.start), qEnd = Date.parse(q.end);
        const interStart = Math.max(recStart, qStart), interEnd = Math.min(recEnd, qEnd);
        if (Number.isFinite(interStart) && Number.isFinite(interEnd) && interEnd > interStart) {
          startMs = interStart; endMs = interEnd;
        }
      }
      startIso = new Date(startMs).toISOString();
      endIso = new Date(endMs).toISOString();
      mode = $("nvrMode") ? $("nvrMode").value : "playback";
    } catch (err) { toast(err.message, "err"); return; }
    if (button) button.disabled = true;
    const modeLabel = mode === "download" ? "下载" : "回放";
    hideNvrFallback();
    setNvrResult(`正在提交 NVR 历史录像拉取任务：${esc(channel.label)}（${esc(fmtIso(startIso))} ~ ${esc(fmtIso(endIso))}，${esc(modeLabel)}）…`, "info");
    try {
      const payload = Object.assign({}, options, {
        start: startIso, end: endIso, mode,
        auto_analyze: $("nvrAutoAnalyze") ? $("nvrAutoAnalyze").checked : true,
      });
      const data = await api(`/api/gb28181/channels/${encodeURIComponent(channel.channelId)}/records/fetch`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
      });
      toast("NVR 历史录像拉取任务已提交", "ok");
      setNvrResult(`已提交 NVR 历史录像${esc(modeLabel)}任务：${esc(channel.label)}。单路拉取结束后会自动下载导入并进入人形检测流水线，进度见任务中心。若设备侧 0 帧/BYE 或超时，会自动停止拉取并给出明确错误与手动兜底。`, "info");
      loadTasks();
      watchTask(data.task_id, `NVR 历史录像：${channel.label}`, (task) => {
        loadVideos(); loadTasks(); loadHealth(); loadGbRecords();
        if (task.status === "succeeded") {
          const result = task.result || {};
          const videos = result.videos || [];
          const errors = result.errors || [];
          const first = videos.find((item) => item.analysis_id) || videos[0] || {};
          let detail = `NVR 历史录像${modeLabel}完成：生成 ${videos.length} 个视频片段`;
          if (result.fetch_clamped) detail += `（请求范围超过单次上限，实际拉取 ${fmtIso(result.fetch_start)} ~ ${fmtIso(result.fetch_end)}）`;
          if (errors.length) detail += `；失败 ${errors.length} 项（${errors[0].message || "未知错误"}）`;
          if (first.analysis_id && first.video_id) {
            setNvrResult(`${esc(detail)}。已加载视频 #${esc(first.video_id)} 的检测结果。`, errors.length ? "err" : "ok");
            toast("NVR 历史录像拉取与人形分析完成", "ok");
            loadResults(first.video_id);
          } else if (first.video_id) {
            setNvrResult(`${esc(detail)}。视频 #${esc(first.video_id)} 已导入（未自动分析），可在视频库点击「开始分析」。`, errors.length ? "err" : "ok");
            toast("NVR 历史录像已拉取并导入", "ok");
          } else setNvrResult(esc(detail), "ok");
        } else {
          const message = task.error || task.message || "未知错误";
          setNvrResult(esc(message.startsWith("NVR 历史录像") ? message : `NVR 历史录像${modeLabel}失败：${message}`), "err");
          showNvrFallback(message);
          toast("NVR 历史录像拉取失败：" + message, "err");
        }
      });
    } catch (err) {
      setNvrResult(`提交 NVR 历史录像拉取失败：${esc(err.message)}`, "err");
      showNvrFallback(err.message);
      toast("提交 NVR 历史录像拉取失败：" + err.message, "err");
    } finally {
      if (button) button.disabled = false;
    }
  }

  // ---------------- 活动回放：限制 / 范围 / 扫描 / 活动段 ----------------

  function actLimits() {
    const cfg = (state.config && state.config.activity) || {};
    const scanHours = Number(cfg.scan_max_hours ?? 24);
    const dlMb = Number(cfg.download_max_mb ?? 200);
    return {
      sampleFps: Number(cfg.sample_fps ?? 1),
      mergeGap: Number(cfg.merge_gap_sec ?? 30),
      chunkSec: Number(cfg.chunk_sec ?? 300),
      scanMaxHours: scanHours,
      scanMaxSec: Number(cfg.scan_max_sec ?? scanHours * 3600),
      playbackMaxSec: Number(cfg.playback_max_sec ?? 600),
      playbackTtlSec: Number(cfg.playback_ttl_sec ?? 300),
      downloadMaxSec: Number(cfg.download_max_sec ?? 600),
      downloadMaxMb: dlMb,
      downloadMaxBytes: Number(cfg.download_max_bytes ?? dlMb * 1024 * 1024),
      downloadTtlSec: Number(cfg.download_ttl_sec ?? 600),
    };
  }

  function initActivityRanges() {
    const now = new Date();
    now.setMilliseconds(0);
    const start = new Date(now.getTime() - 3600 * 1000);
    state.act.range = "lastHour";
    state.act.customStart = fmtLocalInput(start);
    state.act.customEnd = fmtLocalInput(now);
    if ($("actCustomStart")) $("actCustomStart").value = state.act.customStart;
    if ($("actCustomEnd")) $("actCustomEnd").value = state.act.customEnd;
    const dlEnd = new Date(now.getTime());
    const dlStart = new Date(now.getTime() - 5 * 60 * 1000);
    state.act.dlStart = fmtLocalInput(dlStart);
    state.act.dlEnd = fmtLocalInput(dlEnd);
    if ($("actDlStart")) $("actDlStart").value = state.act.dlStart;
    if ($("actDlEnd")) $("actDlEnd").value = state.act.dlEnd;
    syncActRangeButtons();
  }

  function syncActRangeButtons() {
    $$('[data-act="act-range"]').forEach((btn) => {
      const on = btn.dataset.range === state.act.range;
      btn.classList.toggle("btn-primary", on);
      btn.setAttribute("aria-pressed", String(on));
    });
  }

  function applyActPreset(range) {
    if (!["lastHour", "today", "yesterday", "custom"].includes(range)) return;
    if (range !== "custom") {
      const now = new Date();
      now.setMilliseconds(0);
      let start, end;
      if (range === "today") {
        start = new Date(now.getFullYear(), now.getMonth(), now.getDate(), 0, 0, 0);
        end = now;
      } else if (range === "yesterday") {
        const y = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1, 0, 0, 0);
        start = y;
        end = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1, 23, 59, 59);
      } else {
        end = now;
        start = new Date(now.getTime() - 3600 * 1000);
      }
      state.act.customStart = fmtLocalInput(start);
      state.act.customEnd = fmtLocalInput(end);
      if ($("actCustomStart")) $("actCustomStart").value = state.act.customStart;
      if ($("actCustomEnd")) $("actCustomEnd").value = state.act.customEnd;
    }
    state.act.range = range;
    state.act.scanError = null;
    syncActRangeButtons();
    updateScanStatus("", "");
    renderScanPanel();
    loadActivitySegments();
  }

  function readActRangeInputs() {
    if ($("actCustomStart")) state.act.customStart = $("actCustomStart").value;
    if ($("actCustomEnd")) state.act.customEnd = $("actCustomEnd").value;
  }

  function actRange() {
    readActRangeInputs();
    const lim = actLimits();
    const sRaw = state.act.customStart, eRaw = state.act.customEnd;
    if (!sRaw || !eRaw) return { valid: false, error: "请填写开始与结束时间。" };
    const sd = parseLocalInput(sRaw), ed = parseLocalInput(eRaw);
    if (!sd || !ed) return { valid: false, error: "开始/结束时间格式无效，请重新选择。" };
    if (ed <= sd) return { valid: false, error: "结束时间必须晚于开始时间。" };
    const durationSec = (ed.getTime() - sd.getTime()) / 1000;
    if (durationSec > lim.scanMaxSec) {
      return {
        valid: false,
        error: `单次扫描时间范围不能超过 ${lim.scanMaxHours} 小时（当前 ${(durationSec / 3600).toFixed(1)} 小时），请缩小时间范围后分多次扫描。`,
      };
    }
    return {
      valid: true,
      startDate: sd, endDate: ed, startIso: sd.toISOString(), endIso: ed.toISOString(), durationSec,
      label: `${fmtIso(sd.toISOString())} ~ ${fmtIso(ed.toISOString())}（跨度 ${(durationSec / 3600).toFixed(2)} 小时）`,
    };
  }

  function updateScanStatus(text, kind) {
    const box = $("actScanStatus");
    if (!box) return;
    if (!text) {
      box.classList.add("hidden");
      box.textContent = "";
      return;
    }
    box.className = "alert " + (kind === "ok" ? "ok" : kind === "err" ? "err" : "info");
    box.textContent = text;
    box.classList.remove("hidden");
  }

  function scanChunkStats() {
    const data = state.act.scanData || {};
    const chunks = Array.isArray(data.chunks) ? data.chunks : [];
    const total = chunks.length;
    const succeeded = chunks.filter((c) => c.status === "succeeded").length;
    const reused = chunks.filter((c) => c.reused).length;
    const failed = chunks.filter((c) => c.status === "failed").length;
    const cancelled = chunks.filter((c) => c.status === "cancelled").length;
    const done = succeeded + failed + cancelled;
    const coverage = data.coverage || {};
    return { total, succeeded, reused, failed, cancelled, done, coverage };
  }

  function renderScanPanel() {
    const panel = $("scanPanel");
    if (!panel) return;
    const a = state.act;
    const scanBtn = $("actScan");
    if (scanBtn) {
      scanBtn.disabled = Boolean(a.scanning);
      scanBtn.textContent = a.scanning ? "扫描中…" : ((a.segments.length || ["done", "cancelled"].includes(a.scanStatus)) ? "重新扫描（按需）" : "开始扫描（按需）");
    }
    const chSelect = $("actChannel");
    const awaitable = (() => {
      try {
        if (!chSelect || !chSelect.value) return { channelId: "", label: "未选择通道" };
        return selectedActivityChannel();
      } catch (err) { return { channelId: "", label: "未选择通道" }; }
    })();
    const range = actRange();
    const stats = scanChunkStats();
    const data = a.scanData || {};
    const task = data.task || {};
    const totalSec = range.valid ? Math.round((range.endDate.getTime() - range.startDate.getTime()) / 1000) : 0;
    if (a.scanning) {
      const progress = Math.max(0, Math.min(100, Number(data.progress ?? task.progress ?? (stats.total ? (stats.done / stats.total) * 100 : 0))));
      const chunkInfo = stats.total
        ? `分块 ${stats.succeeded}/${stats.total} 已完成（复用 ${stats.reused}）`
        : "正在准备分块…";
      const cov = stats.coverage && stats.coverage.covered_percent !== undefined
        ? ` · 覆盖 ${stats.coverage.covered_percent}%（${fmtSeconds(stats.coverage.covered_seconds)} / ${fmtSeconds(stats.coverage.total_seconds)}）`
        : "";
      const etaText = a.scanEta ? ` · 预计剩余约 ${a.scanEta} 秒` : "";
      panel.innerHTML = `<div class="scan-line"><span><strong>后台扫描中（按需触发）…</strong> ${esc(awaitable.label)} · ${esc(range.valid ? range.label : "自定时段")}</span><span class="row"><span class="mono">${progress.toFixed(0)}%</span><button class="btn btn-sm btn-danger" type="button" data-act="act-scan-cancel" id="actScanCancel" ${a.scanCancelReq ? "disabled" : ""}>${a.scanCancelReq ? "取消请求中…" : "取消扫描"}</button></span></div>
        <div class="progress" id="actProgressWrap" role="progressbar" aria-valuenow="${progress.toFixed(0)}" aria-valuemin="0" aria-valuemax="100"><i id="actProgressBar" style="width:${progress.toFixed(1)}%"></i></div>
        <div class="scan-line" id="actProgressText"><span>${esc(task.message || "正在扫描（1 fps）…")} · ${esc(chunkInfo)}${esc(cov)}${esc(etaText)}</span><span class="row"><code class="api ok">GET /api/activity/scans/${esc(a.scanTaskId || "{task_id}")}</code></span></div>
        ${a.scanCancelReq ? `<div class="alert info" id="actScanCancelNote"><strong>已请求取消：</strong>将在当前分块/拉取安全停止后结束（当前与未开始分块标记 cancelled，已完成分块与已发现片段保留；再次扫描同一范围只补扫未覆盖区间）。</div>` : ""}`;
      return;
    }
    if (a.scanStatus === "failed" || a.scanError) {
      panel.innerHTML = `<div class="alert err"><strong>扫描失败：</strong>${esc(a.scanError || task.error || task.message || "未知错误")}</div>
        <div class="scan-line"><span class="hint">可调整通道/时间范围后重试；同一时刻只允许 1 个扫描任务（已有运行中任务时返回 409）。</span><span class="row"><code class="api ok">POST /api/activity/scans</code></span></div>`;
      return;
    }
    if (a.scanStatus === "cancelled") {
      panel.innerHTML = `<div class="scan-line"><span><strong>扫描已取消</strong> · ${esc(awaitable.label)} · ${esc(range.valid ? range.label : "")}</span><span class="row"><span class="pill err">已取消</span><span class="pill">${esc(a.segments.length)} 段已发现</span><code class="api ok">GET /api/activity/scans/${esc(a.scanTaskId || "{task_id}")}</code></span></div>
        <div class="scan-line"><span>任务状态 <code class="mono">cancelled</code>${task.error ? ` · error=${esc(task.error)}` : ""} · 已完成分块 ${esc(stats.succeeded)}/${esc(stats.total || 0)}（复用 ${esc(stats.reused)}）${stats.coverage && stats.coverage.covered_percent !== undefined ? ` · 覆盖 ${esc(stats.coverage.covered_percent)}%` : ""}，已发现片段保留；未完成分块标记 cancelled，重新扫描同一范围只补扫未覆盖区间（已覆盖分块复用缓存）。</span></div>`;
      return;
    }
    if (a.scanStatus === "done" && data.task) {
      const cov = stats.coverage && stats.coverage.covered_percent !== undefined ? stats.coverage.covered_percent : 0;
      const totalDur = a.segments.reduce((n, s) => n + Number(s.duration_sec || 0), 0);
      const maxP = a.segments.reduce((m, s) => Math.max(m, Number(s.max_persons || 0)), 0);
      const samples = a.segments.reduce((n, s) => n + Number(s.samples || 0), 0);
      panel.innerHTML = `<div class="scan-line"><span><strong>扫描完成</strong> · ${esc(awaitable.label)} · ${esc(range.valid ? range.label : "")}</span><span class="row"><span class="pill ${a.segments.length ? "ok" : "muted"}">${esc(a.segments.length)} 段活动</span><code class="api ok">GET /api/activity/scans/${esc(a.scanTaskId || "{task_id}")}</code></span></div>
        <div class="scan-line"><span>${esc(task.message || "扫描完成")} · 分块 ${esc(stats.succeeded)}/${esc(stats.total || 0)}（复用 ${esc(stats.reused)}）· 覆盖 ${esc(cov)}% · 共 ${esc(a.segments.length)} 段 · 累计 ${esc(fmtDuration(totalDur))} · 单段最多 ${esc(maxP)} 人 · 检出采样帧 ${esc(samples)} 帧 · 相邻 ≤${esc(actLimits().mergeGap)} 秒已由后端合并</span></div>`;
      return;
    }
    if (!range.valid) {
      panel.innerHTML = `<div class="alert err"><strong>无法扫描（400）：</strong>${esc(range.error)}</div>
        <div class="scan-line"><span class="hint">单次扫描范围最多 ${esc(actLimits().scanMaxHours)} 小时；请缩短自定义起止时间或改用预设范围后重新点击「开始扫描（按需）」。同一时刻只允许 1 个扫描任务（已有运行中任务时返回 409）。</span></div>`;
      return;
    }
    panel.innerHTML = `<div class="scan-line"><span><strong>${a.segments.length ? "已加载已有活动段" : "尚未扫描"}</strong> · 已选 ${esc(awaitable.label)} · ${esc(range.label)}</span><span class="row"><span class="pill">等待按需触发</span><code class="api ok">POST /api/activity/scans</code><code class="api ok">GET /api/activity/config</code></span></div>
      <div class="scan-line"><span class="hint">本模块不会自动全量扫描：点击「开始扫描（按需）」后调用 POST /api/activity/scans（202），固定 ${esc(actLimits().sampleFps)} fps、分块 ${esc(actLimits().chunkSec)} 秒串行拉取（单次范围 ≤${esc(actLimits().scanMaxHours)} 小时），进度/预计剩余时间/分块通过 GET /api/activity/scans/{task_id} 轮询；相邻间隔 ≤${esc(actLimits().mergeGap)} 秒的活动段由后端自动合并为一段。扫描只写活动索引，不写入视频库、不产生 video 记录。</span></div>`;
  }

  async function startActivityScan() {
    const a = state.act;
    if (a.scanning) { toast("已有扫描任务正在进行（409）：请等待完成或先取消当前扫描", "err"); return; }
    let channel;
    try { channel = selectedActivityChannel(); } catch (err) {
      a.scanError = err.message;
      updateScanStatus(err.message, "err");
      toast(err.message, "err");
      renderScanPanel();
      return;
    }
    const range = actRange();
    if (!range.valid) {
      a.scanStatus = "failed";
      a.scanError = range.error;
      updateScanStatus("无法扫描：" + range.error, "err");
      toast(range.error, "err");
      renderScanPanel();
      return;
    }
    const scanSource = $("actSource") ? $("actSource").value : "auto";
    let actNvrId = "";
    let actDahuaChannel = "";
    if (scanSource !== "mibeenvr") {
      const nvrSel = $("actDahuaNvr");
      actNvrId = nvrSel ? (nvrSel.value || "") : "";
      const chInput = $("actDahuaChannel");
      actDahuaChannel = chInput ? String(chInput.value || "").trim() : "";
      if (scanSource === "dahua" && !actNvrId) {
        a.scanStatus = "failed";
        a.scanError = "未选择大华录像机：请在 .env 配置 DAHUA_NVR_<ID>_HOST/_USERNAME/_PASSWORD 并重启服务";
        updateScanStatus(a.scanError, "err");
        toast(a.scanError, "err");
        renderScanPanel();
        return;
      }
    }
    if (a.download.status === "running") { toast("下载任务进行中（全局串行锁），请等待完成后再扫描", "err"); return; }
    await closePlayback(true);
    a.scanSeq += 1;
    const seq = a.scanSeq;
    a.scanning = true;
    a.scanCancelReq = false;
    a.scanError = null;
    a.scanStatus = "running";
    a.scanTaskId = null;
    a.scanData = null;
    a.scanStartedAt = Date.now();
    a.scanEta = null;
    a.segments = [];
    a.segmentsMeta = null;
    a.selectedSegId = null;
    updateScanStatus(`正在扫描：${channel.label}（${range.label}）…`, "info");
    renderScanPanel();
    renderActivitySegments();
    try {
      const scanPayload = { channel_id: channel.channelId, start: range.startIso, end: range.endIso, source: scanSource };
      if (scanSource !== "mibeenvr" && actNvrId) scanPayload.nvr_id = actNvrId;
      if (scanSource !== "mibeenvr" && actDahuaChannel !== "") scanPayload.dahua_channel = Number(actDahuaChannel);
      const data = await api("/api/activity/scans", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(scanPayload),
      });
      if (seq !== a.scanSeq) return;
      a.scanTaskId = data.task_id;
      a.scanData = { task: data.task || {}, chunks: [], coverage: null, progress: Number((data.task && data.task.progress) || 0), message: (data.task && data.task.message) || "" };
      renderScanPanel();
      loadTasks();
      scheduleScanPoll(data.task_id, seq);
    } catch (err) {
      if (seq !== a.scanSeq) return;
      a.scanning = false;
      a.scanStatus = "failed";
      a.scanError = err.message;
      updateScanStatus(`提交扫描失败${err.status === 409 ? "（409 串行锁）" : ""}：${err.message}`, "err");
      toast("提交扫描失败：" + err.message, "err");
      renderScanPanel();
    }
  }

  function stopScanPoll() {
    if (state.act.scanTimer) { clearTimeout(state.act.scanTimer); state.act.scanTimer = null; }
  }
  function scheduleScanPoll(taskId, seq) {
    stopScanPoll();
    state.act.scanTimer = setTimeout(() => pollActivityScan(taskId, seq), 1000);
  }

  async function pollActivityScan(taskId, seq) {
    const a = state.act;
    if (seq !== a.scanSeq || !a.scanning || a.scanTaskId !== taskId) return;
    try {
      const data = await api(`/api/activity/scans/${encodeURIComponent(taskId)}`);
      if (seq !== a.scanSeq || !a.scanning || a.scanTaskId !== taskId) return;
      a.scanData = data;
      const task = data.task || {};
      const chunks = data.chunks || [];
      const total = chunks.length;
      const done = chunks.filter((c) => ["succeeded", "failed", "cancelled"].includes(c.status)).length;
      const progress = Math.max(0, Math.min(100, Number(data.progress ?? task.progress ?? (total ? (done / total) * 100 : 0))));
      if (progress > 0) {
        const elapsed = (Date.now() - a.scanStartedAt) / 1000;
        a.scanEta = Math.max(1, Math.round((elapsed / progress) * (100 - progress)));
      }
      if (["succeeded", "failed", "cancelled"].includes(task.status)) {
        finishActivityScan(task, data);
        return;
      }
      renderScanPanel();
      scheduleScanPoll(taskId, seq);
    } catch (err) {
      if (seq !== a.scanSeq) return;
      const task = (a.scanData && a.scanData.task) || { status: "failed", error: err.message, message: err.message };
      finishActivityScan(task, a.scanData);
    }
  }

  function finishActivityScan(task, data) {
    const a = state.act;
    stopScanPoll();
    a.scanning = false;
    a.scanCancelReq = false;
    a.scanEta = null;
    if (data) a.scanData = data;
    const status = task.status || "failed";
    if (status === "succeeded") {
      a.scanStatus = "done";
      a.scanError = null;
      updateScanStatus(`扫描完成：${task.message || "已完成"}`, "ok");
      toast("人形活动扫描完成", "ok");
    } else if (status === "cancelled") {
      a.scanStatus = "cancelled";
      a.scanError = null;
      updateScanStatus(`扫描已取消：${task.message || task.error || "用户取消扫描"}（已完成分块与已发现片段保留）`, "info");
      toast("扫描已取消，已完成分块与已发现片段保留", "info");
    } else {
      a.scanStatus = "failed";
      a.scanError = task.error || task.message || "未知错误";
      updateScanStatus(`扫描失败：${a.scanError}`, "err");
      toast("人形活动扫描失败：" + a.scanError, "err");
    }
    renderScanPanel();
    loadTasks();
    loadActivitySegments();
  }

  async function cancelActivityScan() {
    const a = state.act;
    if (!a.scanning || !a.scanTaskId) { toast("当前没有进行中的扫描任务", "err"); return; }
    if (a.scanCancelReq) return;
    try {
      const data = await api(`/api/activity/scans/${encodeURIComponent(a.scanTaskId)}/cancel`, { method: "POST" });
      a.scanCancelReq = true;
      updateScanStatus(data.message || "已请求取消扫描，将在当前分块/拉取安全停止后结束", "info");
      renderScanPanel();
      toast(data.message || "已请求取消扫描", "info");
    } catch (err) {
      updateScanStatus(`取消扫描失败：${err.message}`, "err");
      toast("取消扫描失败：" + err.message, "err");
      renderScanPanel();
    }
  }

  async function loadActivitySegments() {
    const a = state.act;
    let channel;
    try { channel = selectedActivityChannel(); } catch (err) {
      a.segments = [];
      a.segmentsMeta = { error: "请先在上方刷新设备与通道，并选择通道" };
      renderActivitySegments();
      renderScanPanel();
      return;
    }
    const range = actRange();
    if (!range.valid) {
      a.segments = [];
      a.segmentsMeta = { error: range.error };
      renderActivitySegments();
      return;
    }
    try {
      const params = new URLSearchParams({ channel_id: channel.channelId, start: range.startIso, end: range.endIso });
      const data = await api(`/api/activity/segments?${params.toString()}`);
      a.segments = Array.isArray(data.segments) ? data.segments : [];
      a.segmentsMeta = data;
      if (a.selectedSegId && !a.segments.some((s) => s.id === a.selectedSegId)) a.selectedSegId = null;
      renderActivitySegments();
      renderScanPanel();
    } catch (err) {
      a.segments = [];
      a.segmentsMeta = { error: err.message };
      renderActivitySegments();
      toast("查询活动时间段失败：" + err.message, "err");
    }
  }

  function localTimeParts(iso) {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) {
      return { dateKey: String(iso || "-").slice(0, 10), clock: String(iso || "-").slice(11, 19), secOfDay: 0, date: d };
    }
    return {
      dateKey: `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`,
      clock: `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`,
      shortClock: `${pad(d.getHours())}:${pad(d.getMinutes())}`,
      secOfDay: d.getHours() * 3600 + d.getMinutes() * 60 + d.getSeconds(),
      date: d,
    };
  }

  function groupSegmentsByDay(segments) {
    const map = new Map();
    segments.forEach((seg, idx) => {
      const start = localTimeParts(seg.start_time);
      if (!map.has(start.dateKey)) map.set(start.dateKey, []);
      map.get(start.dateKey).push({ seg, idx, start });
    });
    const dates = Array.from(map.keys()).sort().reverse();
    return dates.map((date) => ({
      date,
      items: map.get(date).sort((x, y) => Date.parse(x.seg.start_time) - Date.parse(y.seg.start_time)),
    }));
  }

  function renderActivitySegments() {
    const a = state.act;
    const timeline = $("actTimeline");
    const wrap = $("segmentsWrap");
    const hint = $("segmentsHint");
    if (!timeline || !wrap) return;
    const segments = a.segments;
    const meta = a.segmentsMeta || {};
    const cov = meta.coverage || {};
    const covText = cov && cov.covered_percent !== undefined
      ? ` · 已覆盖 ${cov.covered_percent}%（${fmtSeconds(cov.covered_seconds)} / ${fmtSeconds(cov.total_seconds)}）`
      : "";
    if (hint) {
      hint.textContent = a.scanning && !segments.length
        ? "正在按需扫描…"
        : `共 ${segments.length} 段${covText}`;
    }
    if (meta.error) {
      timeline.innerHTML = `<div class="empty act-empty-inline">${esc(meta.error)}</div>`;
      wrap.innerHTML = "";
      return;
    }
    if (!segments.length) {
      const msg = a.scanning
        ? "正在按需扫描（1 fps）… 进度与预计剩余时间见上方进度条。"
        : "尚未发现已索引的人形活动片段。请选择通道与时间范围（跨度 ≤24 小时），点击「开始扫描（按需）」生成索引；不会自动全量扫描。";
      timeline.innerHTML = `<div class="empty act-empty-inline">${esc(msg)}</div>`;
      wrap.innerHTML = "";
      return;
    }
    const groups = groupSegmentsByDay(segments);
    const timelineHtml = [];
    const listHtml = [];
    groups.forEach((group) => {
      let ticks = "";
      for (let h = 0; h <= 24; h += 2) {
        const left = ((h / 24) * 100).toFixed(3);
        ticks += `<span class="hour-tick" style="left:${left}%"></span>`;
        if (h % 4 === 0) {
          if (h === 24) ticks += `<span class="hour-lab" style="left:auto;right:4px;transform:none">24</span>`;
          else ticks += `<span class="hour-lab" style="left:${left}%">${pad(h)}</span>`;
        }
      }
      const blocks = group.items.map(({ seg, idx, start }) => {
        const left = Math.min(99.2, (start.secOfDay / 86400) * 100);
        const width = Math.max(0.8, Math.min(100 - left, (Number(seg.duration_sec || 0) / 86400) * 100));
        const active = a.selectedSegId === seg.id;
        const title = `${start.shortClock}–${localTimeParts(seg.end_time).shortClock} · ${fmtDuration(seg.duration_sec)} · 最大 ${seg.max_persons} 人 · 最高置信度 ${(Number(seg.max_confidence || 0) * 100).toFixed(0)}% · 原始 H.265 不转码`;
        return `<button class="act-block ${active ? "active" : ""}" type="button" data-act="play-seg" data-index="${idx}" style="left:${left.toFixed(2)}%;width:${width.toFixed(2)}%" title="${esc(title)}">${esc(fmtDuration(seg.duration_sec))}</button>`;
      }).join("");
      const total = group.items.reduce((n, it) => n + Number(it.seg.duration_sec || 0), 0);
      const maxP = group.items.reduce((m, it) => Math.max(m, Number(it.seg.max_persons || 0)), 0);
      timelineHtml.push(`<div class="day-group"><div class="day-title">${esc(group.date)}<span>${group.items.length} 段 · 合计 ${esc(fmtDuration(total))} · 最大 ${esc(maxP)} 人</span></div><div class="act-track" role="group" aria-label="${esc(group.date)} 24 小时有人活动时间线">${ticks}${blocks}</div></div>`);

      listHtml.push(`<div class="day-group"><div class="day-title">${esc(group.date)}<span>${group.items.length} 段 · 合计 ${esc(fmtDuration(total))} · 最大 ${esc(maxP)} 人</span></div>`);
      group.items.forEach(({ seg, idx, start }) => {
        const end = localTimeParts(seg.end_time);
        const active = a.selectedSegId === seg.id;
        const pb = a.playback;
        const pbLoading = pb.status === "loading" && pb.segId === seg.id;
        const pbReady = pb.status === "ready" && pb.segId === seg.id;
        const confMax = (Number(seg.max_confidence || 0) * 100).toFixed(0);
        const confAvg = (Number(seg.avg_confidence || 0) * 100).toFixed(0);
        const playLabel = pbLoading ? "◌ 拉取中…" : (pbReady ? "● 已加载播放器" : "▶ 播放");
        const playableText = "可尝试页内播放：原始 MP4（H.265/HEVC，不转码）；浏览器无法解码时中文提示 + 下载兜底";
        listHtml.push(`<button class="seg ${active ? "active" : ""}" type="button" data-act="play-seg" data-index="${idx}" aria-pressed="${active}">
          <span class="time-col">${esc(start.shortClock)}<small>至 ${esc(end.shortClock)}</small><small>${esc(fmtDuration(seg.duration_sec))}</small></span>
          <span class="bar-col"></span>
          <span class="seg-body">
            <span class="seg-title">片段 #${esc(seg.id)} · ${esc(seg.model_name || "模型未知")} <span class="pill ${pbReady ? "ok" : "warn"}">原始 MP4 · H.265 · ${pbReady ? "已加载" : "可播/下载兜底"}</span>${seg.reused ? `<span class="pill info">命中缓存 reused=true</span>` : `<span class="pill">新检出 reused=false</span>`}<span class="seg-play">${esc(playLabel)}</span></span>
            <span class="seg-meta"><span>起止 <b>${esc(start.clock)}–${esc(end.clock)}</b></span><span>时长 <b>${esc(fmtDuration(seg.duration_sec))}</b>（${esc(fmtSeconds(seg.duration_sec))}）</span><span>最大人数 <b>${esc(seg.max_persons)} 人</b>（均 ${esc(fmtNum(seg.avg_persons, 1))}）</span><span>最高置信度 <b>${esc(confMax)}%</b>（均 ${esc(confAvg)}%）</span></span>
            <span class="seg-meta"><span>采样 <b>${esc(seg.samples)} 帧</b> @ ${esc(seg.sample_fps)} fps</span><span>可播性：${esc(playableText)}</span><span class="mono">start_time=${esc(seg.start_time)}</span></span>
          </span>
        </button>`);
      });
      listHtml.push(`</div>`);
    });
    timeline.innerHTML = timelineHtml.join("") + `<div class="act-legend"><span><i style="background:#4f6ff0"></i>原始 MP4 · H.265 · 点击片段拉取播放（不支持则提示 + 下载兜底）</span><span>条宽 = 时长 / 24h；相邻间隔 ≤${esc(actLimits().mergeGap)}s 已由后端合并</span></div>`;
    wrap.innerHTML = listHtml.join("") + `<div class="api-strip" style="margin-top:10px"><code class="api ok">GET /api/activity/segments?channel_id=&amp;start=&amp;end=</code><code class="api ok">POST /api/activity/play</code><code class="api ok">GET /api/tasks/{task_id}</code></div>`;
  }

  function selectedActivitySegment() {
    return state.act.segments.find((s) => s.id === state.act.selectedSegId) || null;
  }
  function findActSegment(id) {
    return state.act.segments.find((s) => s.id === id) || null;
  }

  // ---------------- 活动回放：播放器 ----------------

  function videoErrorMessage(video) {
    const err = video && video.error;
    if (!err) return "视频无法播放";
    if (err.code === 1) return "视频加载被中止";
    if (err.code === 2) return "网络错误，视频加载失败";
    if (err.code === 3) return "当前浏览器无法解码该 H.265/HEVC 原始 MP4（不转码，error.code=3 DECODE）。请点击「下载该文件（原始 MP4，不转码）」用本地播放器（VLC / PotPlayer 等）打开。";
    if (err.code === 4) return "当前浏览器不支持该 H.265/HEVC 原始 MP4（不转码，error.code=4 SRC_NOT_SUPPORTED）。请点击「下载该文件（原始 MP4，不转码）」用本地播放器（VLC / PotPlayer 等）打开。";
    return "视频播放失败";
  }

  async function closePlayback(silent) {
    const pb = state.act.playback || actPlaybackIdle();
    state.act.playbackSeq += 1;
    if (pb.timer) { clearTimeout(pb.timer); pb.timer = null; }
    const id = pb.playbackId;
    const url = pb.deleteUrl || (id ? `/api/activity/play/${encodeURIComponent(id)}` : "");
    const had = Boolean(id || pb.status === "loading" || pb.status === "ready" || pb.status === "error");
    const needDelete = Boolean(id && !pb.deleteReason);
    state.act.playback = actPlaybackIdle(state.act.playbackSeq);
    state.act.playerNotice = "";
    const video = $("actPlayer");
    if (video) {
      try { video.pause(); } catch (err) { /* ignore */ }
      video.removeAttribute("src");
      try { video.load(); } catch (err) { /* ignore */ }
    }
    if (needDelete && url) {
      try { await fetch(url, { method: "DELETE" }); } catch (err) { /* TTL 兜底 */ }
    }
    renderPlayer();
    renderActivitySegments();
    if (!silent && had) toast(id ? "已关闭播放器并清理播放临时文件（DELETE）" : "已关闭播放器", id ? "ok" : "info");
  }

  async function handlePlayerEnded() {
    const pb = state.act.playback;
    if (!pb || pb.status !== "ready" || !pb.playbackId) return;
    const id = pb.playbackId;
    const url = pb.deleteUrl || `/api/activity/play/${encodeURIComponent(id)}`;
    state.act.playbackSeq += 1;
    clearTimeout(pb.timer);
    state.act.playback = actPlaybackIdle(state.act.playbackSeq);
    state.act.playerNotice = "播放结束（ended），播放临时文件已清理（DELETE delete_url）；不进入视频库。";
    const video = $("actPlayer");
    if (video) {
      try { video.pause(); } catch (err) { /* ignore */ }
      video.removeAttribute("src");
      try { video.load(); } catch (err) { /* ignore */ }
    }
    try { await fetch(url, { method: "DELETE" }); } catch (err) { /* TTL 兜底 */ }
    renderPlayer();
    renderActivitySegments();
    toast("播放结束，已清理播放临时文件", "ok");
  }

  function handlePlayerError() {
    const video = $("actPlayer");
    const pb = state.act.playback;
    if (!video || !pb || pb.status !== "ready" || !pb.playbackId) return;
    if (!video.getAttribute("src")) return;
    const msg = videoErrorMessage(video);
    pb.decodeFailed = true;
    pb.error = msg;
    pb.message = "浏览器无法解码";
    renderPlayer();
    renderActivitySegments();
    toast("浏览器无法解码该 H.265/HEVC 原始 MP4，请使用下载兜底", "err");
  }

  function renderPlayer() {
    const pb = state.act.playback || actPlaybackIdle();
    const seg = (pb.segId && findActSegment(pb.segId)) || selectedActivitySegment();
    const sub = $("actPlayerSub");
    const pill = $("actPlayerPill");
    const overlay = $("actPlayerOverlay");
    const errBox = $("actPlayerError");
    const link = $("actPlayerDownloadLink");
    const info = $("actPlayerInfo");
    const closeBtn = $("actPlayerClose");
    if (sub) {
      sub.textContent = seg
        ? `${fmtIso(seg.start_time)} ~ ${fmtIso(seg.end_time)} · 时长 ${fmtSeconds(seg.duration_sec)} · 最大 ${seg.max_persons} 人 · 模型 ${seg.model_name || "-"}`
        : "从左侧选择一段有人活动的时间段开始播放";
    }
    if (pill) {
      if (pb.status === "loading") { pill.className = "pill info"; pill.textContent = `拉取中 ${Math.round(Number(pb.progress || 0))}%`; }
      else if (pb.status === "ready" && pb.decodeFailed) { pill.className = "pill err"; pill.textContent = "无法解码 · 可下载兜底"; }
      else if (pb.status === "ready") { pill.className = "pill ok"; pill.textContent = `播放就绪${pb.codec ? " · " + pb.codec : ""}`; }
      else if (pb.status === "error") { pill.className = "pill err"; pill.textContent = "拉取失败"; }
      else { pill.className = "pill"; pill.textContent = "未播放"; }
    }
    if (link) {
      if (pb.downloadUrl && (pb.status === "ready" || pb.status === "error")) {
        link.href = pb.downloadUrl;
        link.setAttribute("download", pb.filename || "playback.mp4");
        link.textContent = "下载该文件（原始 MP4，不转码）";
        link.classList.remove("hidden");
      } else {
        link.classList.add("hidden");
        link.setAttribute("href", "#");
        link.removeAttribute("download");
      }
    }
    if (errBox) {
      if (pb.error && (pb.status === "ready" || pb.status === "error")) {
        errBox.textContent = pb.error;
        errBox.classList.remove("hidden");
      } else {
        errBox.classList.add("hidden");
        errBox.textContent = "";
      }
    }
    if (overlay) {
      if (pb.status === "loading") {
        overlay.classList.remove("hidden");
        overlay.innerHTML = `<div class="pill info">拉取中 ${esc(Math.round(Number(pb.progress || 0)))}%</div><div class="player-overlay-note">${esc(pb.message || "正在经 VPS 国标拉取原始 MP4（不转码）…")}${pb.notice ? `<br>${esc(pb.notice)}` : ""}</div><div class="hint" style="color:#c3cede">任务 ${esc(pb.taskId || "")} · 轮询 GET /api/tasks/{task_id}</div>`;
      } else if (pb.status === "ready" && !pb.decodeFailed) {
        overlay.classList.add("hidden");
        overlay.innerHTML = "";
      } else if (pb.status === "ready" && pb.decodeFailed) {
        overlay.classList.remove("hidden");
        overlay.innerHTML = `<div class="ico">!</div><strong style="font-size:14px">当前浏览器无法解码该 H.265/HEVC 原始 MP4</strong><div class="player-overlay-note">后端按原样返回 MiBeeNvr 拉取的原始 MP4（${esc(pb.codec || "hevc")}，不转码）；浏览器 &lt;video&gt; 触发 error.code=3/4（DECODE / SRC_NOT_SUPPORTED）。请点击下方「下载该文件（原始 MP4，不转码）」用本地播放器（VLC / PotPlayer 等）打开。</div>`;
      } else if (pb.status === "error") {
        overlay.classList.remove("hidden");
        overlay.innerHTML = `<div class="ico">!</div><strong style="font-size:14px">拉取播放文件失败</strong><div class="player-overlay-note">${esc(pb.error || pb.message || "未知错误")}</div>${seg ? `<button class="btn btn-sm" type="button" data-act="play-seg" data-index="${state.act.segments.indexOf(seg)}">重试拉取</button>` : ""}`;
      } else {
        overlay.classList.remove("hidden");
        overlay.innerHTML = `<div class="player-overlay-note">${esc(state.act.playerNotice || "未选择片段：点击左侧活动段或时间线片段 → POST /api/activity/play → 轮询 GET /api/tasks/{task_id} → 页内播放原始 MP4（不转码）。")}</div>`;
      }
    }
    if (info) {
      if (pb.status === "loading") {
        info.innerHTML = `正在拉取活动片段（原始 MP4，不转码）… ${esc(pb.message || "")}${pb.notice ? ` · <strong>${esc(pb.notice)}</strong>` : ""}`;
      } else if (pb.status === "ready") {
        info.innerHTML = `<strong>片段：</strong>${esc((seg && seg.start_time) || "")} ~ ${esc((seg && seg.end_time) || "")} · 时长 ${esc(fmtSeconds(pb.durationSec))} · 原始 ${esc(pb.codec || "MP4")}（未转码） · ${esc(fmtSize(pb.sizeBytes))}${pb.clamped ? " · 已按时长上限截断" : ""}${pb.notice ? ` · ${esc(pb.notice)}` : ""}<br><strong>临时文件：</strong><code>${esc(pb.fileUrl || "")}</code> · <code>download_url=${esc(pb.downloadUrl || "")}</code> · <code>delete_url=${esc(pb.deleteUrl || "")}</code> · 有效期至 ${esc(fmtIso(pb.expiresAt))}（TTL ${esc(pb.ttlSec || actLimits().playbackTtlSec)} 秒）；关闭/切换/播放结束（ended）调用 <code>DELETE ${esc(pb.deleteUrl || "")}</code> 清理，TTL 兜底。播放文件不进入视频库。`;
      } else if (pb.status === "error") {
        info.innerHTML = `<strong>拉取失败：</strong>${esc(pb.error || pb.message || "未知错误")}。失败不会写入视频库；可重试或改用下方任意时间段下载（单次 ≤10 分钟，不进入视频库）。`;
      } else {
        info.innerHTML = state.act.playerNotice ? esc(state.act.playerNotice) : playerIdleInfo();
      }
    }
    if (closeBtn) closeBtn.disabled = pb.status === "idle" && !pb.playbackId;
  }

  async function startActivityPlayback(index) {
    const seg = state.act.segments[Number(index)];
    if (!seg) return;
    let channel;
    try { channel = selectedActivityChannel(); } catch (err) { toast(err.message, "err"); return; }
    if (state.act.download.status === "running") { toast("下载任务进行中（全局串行锁），请等待完成后再播放", "err"); return; }
    const current = state.act.playback;
    if (current.status === "ready" && current.segId === seg.id) {
      const video = $("actPlayer");
      if (video) {
        try { const p = video.play(); if (p && typeof p.catch === "function") p.catch(() => {}); } catch (err) { /* ignore */ }
      }
      return;
    }
    await closePlayback(true);
    const seq = state.act.playbackSeq + 1;
    state.act.playbackSeq = seq;
    state.act.selectedSegId = seg.id;
    state.act.playerNotice = "";
    state.act.playback = Object.assign(actPlaybackIdle(seq), {
      status: "loading", segId: seg.id, progress: 0, message: "正在提交播放拉取任务…",
    });
    renderPlayer();
    renderActivitySegments();
    try {
      const data = await api("/api/activity/play", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ channel_id: channel.channelId, start: seg.start_time, end: seg.end_time }),
      });
      const cur = state.act.playback;
      if (!cur || cur.seq !== seq || cur.status !== "loading") return;
      cur.taskId = data.task_id;
      cur.notice = data.notice || "";
      cur.clamped = Boolean(data.clamped);
      cur.message = (data.task && data.task.message) || "正在经 VPS 国标拉取原始 MP4（不转码）…";
      loadTasks();
      renderPlayer();
      pollActivityPlayback(data.task_id, seq, channel, seg);
    } catch (err) {
      const cur = state.act.playback;
      if (!cur || cur.seq !== seq) return;
      cur.status = "error";
      cur.error = err.message;
      cur.message = "拉取活动片段失败";
      renderPlayer();
      renderActivitySegments();
      toast("拉取活动片段失败：" + err.message, "err");
    }
  }

  async function pollActivityPlayback(taskId, seq, channel, seg) {
    const cur = state.act.playback;
    if (!cur || cur.seq !== seq || cur.taskId !== taskId) return;
    try {
      const task = await api(`/api/tasks/${encodeURIComponent(taskId)}`);
      const now = state.act.playback;
      if (!now || now.seq !== seq || now.taskId !== taskId) return;
      if (task.status === "queued" || task.status === "running") {
        now.status = "loading";
        now.progress = Number(task.progress || 0);
        now.message = task.message || "正在经 VPS 国标拉取原始 MP4（不转码）…";
        renderPlayer();
        now.timer = setTimeout(() => pollActivityPlayback(taskId, seq, channel, seg), 1000);
        return;
      }
      if (task.status !== "succeeded") {
        now.status = "error";
        now.error = task.error || task.message || "拉取活动片段失败";
        now.message = "拉取活动片段失败";
        renderPlayer();
        renderActivitySegments();
        toast("拉取活动片段失败：" + now.error, "err");
        loadTasks();
        return;
      }
      const result = task.result || {};
      now.playbackId = result.playback_id || null;
      now.fileUrl = result.file_url || "";
      now.downloadUrl = result.download_url || "";
      now.deleteUrl = result.delete_url || (now.playbackId ? `/api/activity/play/${encodeURIComponent(now.playbackId)}` : "");
      now.filename = result.filename || "playback.mp4";
      now.expiresAt = result.expires_at || null;
      now.ttlSec = result.ttl_sec || actLimits().playbackTtlSec;
      now.durationSec = Number(result.duration_sec || 0);
      now.sizeBytes = Number(result.size_bytes || 0);
      now.codec = result.video_codec || "";
      now.clamped = Boolean(result.clamped);
      now.notice = result.notice || now.notice || "";
      now.progress = 100;
      now.decodeFailed = false;
      now.error = null;
      now.message = "播放文件就绪";
      if (!now.fileUrl) {
        now.status = "error";
        now.error = "任务完成但未返回播放地址";
        renderPlayer();
        return;
      }
      now.status = "ready";
      loadTasks();
      renderPlayer();
      renderActivitySegments();
      const video = $("actPlayer");
      if (video) {
        video.src = now.fileUrl;
        try { video.load(); } catch (err) { /* ignore */ }
        try {
          const p = video.play();
          if (p && typeof p.catch === "function") p.catch(() => {});
        } catch (err) { /* 自动播放策略限制，用户可点击播放 */ }
      }
      toast("播放文件已就绪：原始 MP4（不转码）；关闭/切换/播放结束自动 DELETE 清理", "ok");
    } catch (err) {
      const now = state.act.playback;
      if (!now || now.seq !== seq) return;
      now.status = "error";
      now.error = err.message;
      now.message = "查询播放任务失败";
      renderPlayer();
      renderActivitySegments();
      toast("查询播放任务失败：" + err.message, "err");
    }
  }

  // ---------------- 活动回放：任意时间段下载 ----------------

  function readDownloadInputs() {
    if ($("actDlStart")) state.act.dlStart = $("actDlStart").value;
    if ($("actDlEnd")) state.act.dlEnd = $("actDlEnd").value;
  }

  function downloadCalc() {
    readDownloadInputs();
    const lim = actLimits();
    const sRaw = state.act.dlStart, eRaw = state.act.dlEnd;
    if (!sRaw || !eRaw) return { valid: false, reason: "请填写开始与结束时间。" };
    const sd = parseLocalInput(sRaw), ed = parseLocalInput(eRaw);
    if (!sd || !ed) return { valid: false, reason: "时间格式无效，请重新选择。" };
    if (ed <= sd) return { valid: false, reason: "结束时间必须晚于开始时间。" };
    const durationSec = Math.round((ed.getTime() - sd.getTime()) / 1000);
    if (durationSec <= 0) return { valid: false, reason: "结束时间必须晚于开始时间。" };
    const estBytes = Math.round(durationSec * DL_EST_BYTES_PER_SEC);
    return {
      valid: true, durationSec, estBytes,
      overLimit: durationSec > lim.downloadMaxSec,
      overSize: estBytes > lim.downloadMaxBytes,
      startIso: sd.toISOString(), endIso: ed.toISOString(),
      maxSec: lim.downloadMaxSec, maxMb: lim.downloadMaxMb, maxBytes: lim.downloadMaxBytes,
    };
  }

  function updateDownloadEstimate() {
    if (!$("actDlEstimate")) return;
    const calc = downloadCalc();
    const running = state.act.download.status === "running";
    const btn = $("actDlBtn");
    const est = $("actDlEstimate");
    const check = $("actDlCheck");
    if (!calc.valid) {
      est.innerHTML = `<div class="estimate-row"><span style="color:var(--err);font-size:12.5px">${esc(calc.reason || "请填写有效的开始/结束时间（结束时间必须晚于开始时间）")}</span></div>`;
      if (check) check.innerHTML = `<div class="hint">限制来自 <code>GET /api/activity/config</code>：单次下载 ≤ ${esc(actLimits().downloadMaxSec)} 秒（10 分钟）、原始文件 ≤ ${esc(actLimits().downloadMaxMb)} MB、不转码；不进入视频库。</div>`;
      if (btn) btn.disabled = true;
      return;
    }
    est.innerHTML = `<div class="estimate-row"><span>时段时长</span><span class="big mono">${esc(fmtDuration(calc.durationSec))} <span class="muted" style="font-size:11px;font-weight:500">（${esc(calc.durationSec)} 秒）</span></span></div>
      <div class="estimate-row"><span>原始 MP4 估算大小 <span class="muted">（不转码；按 2 Mbps 估算，实际以设备码率为准）</span></span><span class="mono" style="font-weight:700">≈ ${esc(fmtSize(calc.estBytes))}</span></div>
      <div class="estimate-row"><span>下载时段（本地时间）</span><span class="mono" style="font-size:11.5px">${esc(state.act.dlStart.replace("T", " "))} ~ ${esc(state.act.dlEnd.replace("T", " "))}</span></div>
      <div class="estimate-row"><span>单次限制（GET /api/activity/config）</span><span class="mono" style="font-size:11.5px">≤ ${esc(calc.maxSec)} 秒 / ≤ ${esc(calc.maxMb)} MB · transcode=false</span></div>`;
    if (check) {
      if (calc.overLimit) {
        check.innerHTML = `<div class="alert err" id="dlOverLimit"><strong>下载时长 ${esc(calc.durationSec)} 秒超过单次上限 ${esc(calc.maxSec)} 秒（10 分钟），请缩短时间段后重试：</strong>超出 ${esc(calc.durationSec - calc.maxSec)} 秒，下载按钮已禁用。原始 MP4 不转码，超限不会截断，后端将返回 400 拒绝。请分成多段分别下载。</div>`;
      } else if (calc.overSize) {
        check.innerHTML = `<div class="alert err" id="dlOverSize"><strong>预计原始文件大小 ≈${esc(fmtSize(calc.estBytes))} 超过单次上限 ${esc(calc.maxMb)} MB：</strong>下载按钮已禁用，请缩短时间段（实际大小以设备码率为准，后端超限会拒绝并清理 VPS 本次录像）。</div>`;
      } else {
        check.innerHTML = `<div class="alert ok"><strong>时长与大小校验通过：</strong>${esc(calc.durationSec)} 秒 / ${esc(calc.maxSec)} 秒 · 估算 ≈${esc(fmtSize(calc.estBytes))} / ${esc(calc.maxMb)} MB。下载为<strong>原始 MP4 不转码</strong>，<strong>不进入视频库</strong>（不新增 videos 记录、不写入 data/videos、不占用 1GB 视频库配额）；临时文件位于 data/downloads/，完整下载后立即删除（<code>delete_reason=download_completed</code>），TTL ${esc(actLimits().downloadTtlSec)} 秒兜底；VPS 录像下载后立即删除并复核。</div>`;
      }
    }
    if (btn) btn.disabled = Boolean(calc.overLimit || calc.overSize || running);
  }

  function renderDownloadProgress() {
    const wrap = $("actDlProgressWrap");
    if (!wrap) return;
    const d = state.act.download;
    if (d.status !== "running") { wrap.innerHTML = ""; return; }
    const p = Math.max(0, Math.min(100, Math.round(Number(d.progress || 0))));
    wrap.innerHTML = `<div class="dl-progress"><div class="prow"><strong>${esc(d.message || "正在下载原始 MP4…")}</strong><span class="mono">${p}%</span></div><div class="progress" role="progressbar" aria-valuenow="${p}" aria-valuemin="0" aria-valuemax="100"><i id="dlProgressBar" style="width:${p}%"></i></div><div class="prow"><span>任务 <code class="mono">nvr_download</code> · 原始 MP4（H.265，不转码）· ${esc(fmtDuration(d.durationSec || 0))} · 轮询 <code class="mono">GET /api/tasks/{task_id}</code></span><code class="api ok">POST /api/gb28181/channels/{channel_id}/download</code></div></div>`;
  }

  function renderDownloadResult() {
    const box = $("actDlResult");
    if (!box) return;
    const d = state.act.download;
    if (d.status === "running") { box.innerHTML = ""; return; }
    if (d.status === "error") {
      box.innerHTML = `<div class="alert err"><strong>下载失败：</strong>${esc(d.error || d.message || "未知错误")}</div>`;
      return;
    }
    if (d.status === "deleted") {
      box.innerHTML = `<div class="alert ok"><strong>下载临时文件已清理：</strong>delete_reason=${esc(d.deleteReason || "cancelled")}；未进入视频库、未占用 1GB 配额。</div>`;
      return;
    }
    if (d.status === "ready") {
      const exp = d.expiresAt ? `expires_at=${esc(d.expiresAt)}` : `TTL ${esc(d.ttlSec || actLimits().downloadTtlSec)} 秒`;
      box.innerHTML = `<div class="alert ${d.saved ? "ok" : "info"}"><strong>${d.saved ? "已触发保存（完整下载后服务端自动删除临时文件）：" : "下载文件就绪（临时链接，用完即删）："}</strong>原始 MP4（不转码，${esc(fmtSeconds(d.durationSec))} / ≈${esc(fmtSize(d.sizeBytes))}）· <code>download_id=${esc(d.downloadId || "")}</code> · ${esc(d.filename || "")}<br>${d.saved ? "完整 GET 完成后服务端立即删除本地临时文件并标记 <code>delete_reason=download_completed</code>；未进入视频库。" : "临时文件位于 <code>data/downloads/</code>：不进入视频库、不新增 videos 记录、不写入 data/videos、不占用视频库 1GB 配额；完整下载完成后服务端立即删除本地临时文件（delete_reason=download_completed），TTL " + esc(d.ttlSec || actLimits().downloadTtlSec) + " 秒兜底。VPS 本次拉取录像已删除并复核。"}</div>
        <div class="row" style="margin-top:7px">
          <a id="actDlLink" class="btn btn-sm btn-primary link-btn" href="${esc(d.downloadUrl || "#")}" download="${esc(d.filename || "nvr.mp4")}" data-act="act-dl-save">保存原始 MP4（download_url）</a>
          <button class="btn btn-sm" type="button" id="actDlDeleteBtn" data-act="act-dl-delete">删除临时文件（DELETE）</button>
          <button class="btn btn-sm btn-ghost" type="button" data-act="act-dl-info">查看临时链接</button>
        </div>
        <div class="hint" style="word-break:break-all">download_url=<code>${esc(d.downloadUrl || "")}</code> · delete_url=<code>${esc(d.deleteUrl || "")}</code> · ${exp}</div>`;
      return;
    }
    box.innerHTML = "";
  }

  function fillDownloadFromSegment() {
    const pb = state.act.playback;
    const seg = selectedActivitySegment() || (pb && pb.segId ? findActSegment(pb.segId) : null);
    if (!seg) { toast("请先选择一段活动片段", "err"); return; }
    const lim = actLimits();
    const sd = new Date(seg.start_time);
    let ed = new Date(seg.end_time);
    let truncated = false;
    if ((ed.getTime() - sd.getTime()) / 1000 > lim.downloadMaxSec) {
      ed = new Date(sd.getTime() + lim.downloadMaxSec * 1000);
      truncated = true;
    }
    state.act.dlStart = fmtLocalInput(sd);
    state.act.dlEnd = fmtLocalInput(ed);
    if ($("actDlStart")) $("actDlStart").value = state.act.dlStart;
    if ($("actDlEnd")) $("actDlEnd").value = state.act.dlEnd;
    updateDownloadEstimate();
    if (truncated) toast("片段超过单次下载上限 10 分钟：已填入前 10 分钟，可自行缩短后下载", "err");
    else toast("已带入选中片段的起止时间（原始 MP4，不转码）", "ok");
    const card = $("downloadCard");
    if (card && card.scrollIntoView) card.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  function submitDownload() {
    const calc = downloadCalc();
    updateDownloadEstimate();
    if (!calc.valid) { toast(calc.reason || "时间段无效", "err"); return; }
    if (calc.overLimit) { toast(`下载时长 ${calc.durationSec} 秒超过单次上限 ${calc.maxSec} 秒（10 分钟），请缩短时间段后重试`, "err"); return; }
    if (calc.overSize) { toast(`预计原始文件大小 ≈${fmtSize(calc.estBytes)} 超过单次上限 ${calc.maxMb} MB，请缩短时间段`, "err"); return; }
    if (state.act.download.status === "running") { toast("已有下载任务进行中", "err"); return; }
    if (state.act.scanning) { toast("扫描任务进行中（全局串行锁），请等待完成或取消后再下载", "err"); return; }
    if (state.act.playback.status === "loading") { toast("播放拉取进行中（全局串行锁），请稍候", "err"); return; }
    let channel;
    try { channel = selectedActivityChannel(); } catch (err) { toast(err.message, "err"); return; }
    const d = state.act.download;
    openModal({
      title: "确认下载原始 MP4（不转码 · 不进入视频库）",
      focusSelector: "#modalConfirmBtn",
      body: `<p>将下载通道 <strong>${esc(channel.label)}</strong> 在所选时段的<strong>原始 MP4（H.265/HEVC 编码，不转码）</strong>。单次最长 10 分钟（当前 ${esc(fmtDuration(calc.durationSec))}，符合上限）且原始文件 ≤${esc(calc.maxMb)} MB。</p>
        <p class="hint">下载文件通过临时链接直接保存：<strong>不进入视频库</strong>（不新增 videos 记录、不写入 data/videos、不占用 1GB 视频库配额）；临时文件位于 data/downloads/，完整下载后服务端立即删除（TTL ${esc(actLimits().downloadTtlSec)} 秒兜底）；VPS 本次拉取录像立即删除并复核。</p>`,
      kv: [
        ["通道", esc(channel.label)],
        ["下载时段", `${esc(state.act.dlStart.replace("T", " "))} ~ ${esc(state.act.dlEnd.replace("T", " "))}`],
        ["时长 / 上限", `${esc(fmtDuration(calc.durationSec))}（${esc(calc.durationSec)} 秒）/ ${esc(calc.maxSec)} 秒（10 分钟）`],
        ["估算大小 / 上限", `≈ ${esc(fmtSize(calc.estBytes))}（按 2 Mbps 估算）/ ${esc(calc.maxMb)} MB`],
        ["格式", "原始 MP4 · H.265/HEVC · 不转码（transcode=false）"],
        ["存储策略", `临时下载目录 data/downloads/；完整下载后立即删除（delete_reason=download_completed）；TTL ${esc(actLimits().downloadTtlSec)} 秒兜底；不进入视频库；服务端不存录像`],
        ["流量路径", "只走 VPS 国标平台（MiBeeNvr GB28181），不走乐橙"],
      ],
      api: `POST /api/gb28181/channels/${channel.channelId}/download（body: {start, end}）`,
      confirmText: "开始下载",
      onConfirm: async () => {
        closeModal();
        await startDownload(calc, channel);
      },
    });
    if (state.act.download.status === "ready") setModalError("当前已有未清理的下载临时文件；确认后将先调用 DELETE 清理旧临时文件，再提交新下载。");
  }

  async function startDownload(calc, channel) {
    const seq = state.act.downloadSeq + 1;
    state.act.downloadSeq = seq;
    const old = state.act.download;
    if (old && old.status === "ready" && old.deleteUrl) {
      try { await fetch(old.deleteUrl, { method: "DELETE" }); } catch (err) { /* ignore */ }
    }
    state.act.download = Object.assign(actDownloadIdle(seq), {
      status: "running", progress: 3, message: "正在提交下载任务…", durationSec: calc.durationSec,
    });
    const statusBox = $("actDlStatus");
    if (statusBox) {
      statusBox.className = "alert info";
      statusBox.textContent = `已提交下载任务：${channel.label}（${fmtIso(calc.startIso)} ~ ${fmtIso(calc.endIso)}，原始 MP4 不转码，大小上限 ${calc.maxMb} MB）…`;
      statusBox.classList.remove("hidden");
    }
    renderDownloadProgress();
    renderDownloadResult();
    updateDownloadEstimate();
    try {
      const data = await api(`/api/gb28181/channels/${encodeURIComponent(channel.channelId)}/download`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ start: calc.startIso, end: calc.endIso }),
      });
      const cur = state.act.download;
      if (!cur || cur.seq !== seq) return;
      cur.taskId = data.task_id;
      cur.message = (data.task && data.task.message) || "正在查询 NVR 录像范围…";
      loadTasks();
      renderDownloadProgress();
      pollActivityDownload(data.task_id, seq);
    } catch (err) {
      const cur = state.act.download;
      if (!cur || cur.seq !== seq) return;
      cur.status = "error";
      cur.error = err.message;
      cur.message = "提交下载失败：" + err.message;
      const box = $("actDlStatus");
      if (box) { box.className = "alert err"; box.textContent = cur.message; box.classList.remove("hidden"); }
      renderDownloadProgress();
      renderDownloadResult();
      updateDownloadEstimate();
      toast("提交下载失败：" + err.message, "err");
    }
  }

  async function pollActivityDownload(taskId, seq) {
    const cur = state.act.download;
    if (!cur || cur.seq !== seq || cur.status !== "running" || cur.taskId !== taskId) return;
    try {
      const task = await api(`/api/tasks/${encodeURIComponent(taskId)}`);
      const now = state.act.download;
      if (!now || now.seq !== seq || now.status !== "running") return;
      if (task.status === "queued" || task.status === "running") {
        now.progress = Number(task.progress || now.progress || 0);
        now.message = task.message || "正在经 MiBeeNvr 拉取原始 MP4（不转码）…";
        const box = $("actDlStatus");
        if (box) { box.className = "alert info"; box.textContent = `下载任务进行中：${now.message}`; box.classList.remove("hidden"); }
        renderDownloadProgress();
        now.timer = setTimeout(() => pollActivityDownload(taskId, seq), 1000);
        return;
      }
      const lim = actLimits();
      if (task.status !== "succeeded") {
        now.status = "error";
        now.error = task.error || task.message || "未知错误";
        now.message = `下载失败：${now.error}`;
        now.progress = 0;
        const box = $("actDlStatus");
        if (box) { box.className = "alert err"; box.textContent = now.message; box.classList.remove("hidden"); }
        renderDownloadProgress();
        renderDownloadResult();
        updateDownloadEstimate();
        toast("下载失败：" + now.error, "err");
        loadTasks();
        return;
      }
      const result = task.result || {};
      state.act.download = Object.assign(actDownloadIdle(seq), {
        status: "ready", progress: 100, message: "下载文件就绪", taskId,
        downloadId: result.download_id || null,
        downloadUrl: result.download_url || null,
        deleteUrl: result.delete_url || null,
        filename: result.filename || "nvr.mp4",
        sizeBytes: Number(result.size_bytes || 0),
        durationSec: Number(result.duration_sec || now.durationSec || 0),
        expiresAt: result.expires_at || null,
        ttlSec: Number(result.ttl_sec || lim.downloadTtlSec),
        codec: result.video_codec || "",
        saved: false,
      });
      const ready = state.act.download;
      const box = $("actDlStatus");
      if (box) {
        box.className = "alert ok";
        box.textContent = `录像已就绪：${ready.filename} · ${fmtSize(ready.sizeBytes)} · ${fmtSeconds(ready.durationSec)} · 原始 ${ready.codec || "MP4"}（未转码）；临时链接位于 data/downloads/，完整下载后立即删除（delete_reason=download_completed），TTL ${ready.ttlSec} 秒兜底；不进入视频库、不占用 1GB 配额。`;
        box.classList.remove("hidden");
      }
      renderDownloadProgress();
      renderDownloadResult();
      updateDownloadEstimate();
      loadTasks();
      toast("下载文件已就绪（原始 MP4，不进入视频库）", "ok");
    } catch (err) {
      const now = state.act.download;
      if (!now || now.seq !== seq) return;
      now.status = "error";
      now.error = err.message;
      now.message = "查询下载任务失败：" + err.message;
      const box = $("actDlStatus");
      if (box) { box.className = "alert err"; box.textContent = now.message; box.classList.remove("hidden"); }
      renderDownloadProgress();
      renderDownloadResult();
      updateDownloadEstimate();
      toast("查询下载任务失败：" + err.message, "err");
    }
  }

  async function deleteDownloadTemp() {
    const d = state.act.download;
    if (!d || !d.deleteUrl || !["ready", "deleted"].includes(d.status)) { toast("当前没有未清理的下载临时文件", "err"); return; }
    const url = d.deleteUrl;
    try {
      try {
        await api(url, { method: "DELETE" });
      } catch (err) {
        if (err.status !== 404) throw err;
      }
      const now = state.act.download;
      if (!now || now.seq !== d.seq) return;
      now.status = "deleted";
      now.deleteReason = "cancelled";
      now.saved = false;
      const box = $("actDlStatus");
      if (box) {
        box.className = "alert info";
        box.textContent = `已调用 DELETE ${url}：下载临时文件已清理（delete_reason=cancelled）；未进入视频库。`;
        box.classList.remove("hidden");
      }
      renderDownloadResult();
      renderDownloadProgress();
      updateDownloadEstimate();
      toast("下载临时文件已清理（delete_reason=cancelled）；未进入视频库", "ok");
    } catch (err) {
      toast("清理下载临时文件失败：" + err.message, "err");
    }
  }

  function markDownloadSaved() {
    const d = state.act.download;
    if (!d || d.status !== "ready") return;
    d.saved = true;
    renderDownloadResult();
    toast(`已触发保存 ${d.filename || "原始 MP4"}；完整下载完成后服务端自动删除临时文件（delete_reason=download_completed），不进入视频库`, "ok");
  }

  function showDownloadInfo() {
    const d = state.act.download;
    if (!d || d.status !== "ready") { toast("当前没有可查看的临时下载链接", "err"); return; }
    openModal({
      title: "下载临时链接与清理策略",
      wide: true, hideCancel: true, confirmText: "关闭",
      body: `<p><strong>原始 MP4 临时链接（不转码、不进入视频库）：</strong></p>
        <dl class="modal-kv"><dt>download_url</dt><dd><code class="mono">${esc(d.downloadUrl || "-")}</code></dd><dt>delete_url</dt><dd><code class="mono">${esc(d.deleteUrl || "-")}</code></dd><dt>expires_at</dt><dd>${esc(d.expiresAt || "-")}（TTL ${esc(d.ttlSec || actLimits().downloadTtlSec)} 秒）</dd><dt>清理语义</dt><dd>完整 GET 完成后自动删除（delete_reason=download_completed）；主动清理为 cancelled；失败/闲置由 TTL 标记 expired；VPS 录像已删除并复核 vps_deleted=true</dd></dl>
        <p class="hint">带 Range 的请求不立即删除，保留至 TTL/显式 DELETE 以支持续传；文件不存在/已清理返回 404；下载文件不进入视频库、不占用 1GB 视频库配额。</p>`,
    });
  }

  // ---------------- 任务轮询 / 自动刷新 / 事件 / 初始化 ----------------

  function watchTask(taskId, label, onDone) {
    if (!taskId) return;
    state.watched.set(taskId, { label, onDone, task: null });
    loadTasks();
    scheduleAutoRefresh();
    if (!state.polling && !state.pollTimer) pollLoop();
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
          if (task.status === "succeeded" || task.status === "failed" || task.status === "cancelled") {
            state.watched.delete(taskId);
            if (typeof info.onDone === "function") {
              try { info.onDone(task); } catch (err) { toast("任务完成处理异常：" + err.message, "err"); }
            }
          }
        } catch (err) {
          state.watched.delete(taskId);
          toast("查询任务状态失败：" + err.message, "err");
        }
      }
    } finally {
      state.polling = false;
      if (state.watched.size > 0) {
        state.pollTimer = setTimeout(pollLoop, 1000);
      } else {
        loadVideos();
        loadTasks();
      }
    }
  }

  async function loadTasks() {
    if (state.tasksLoading) return;
    state.tasksLoading = true;
    try {
      const data = await api("/api/tasks?limit=50");
      const tasks = data.items || [];
      const signature = JSON.stringify(tasks);
      if (signature !== state.tasksSignature) {
        state.tasksSignature = signature;
        state.tasks = tasks;
        renderTopStatus();
        renderTasks();
        if (state.view === "overview") renderOverview();
      }
    } catch (err) {
      if (state.view === "tasks" && $("taskHistory") && !$("taskHistory").innerHTML) {
        $("taskHistory").innerHTML = `<div class="hint">加载任务失败：${esc(err.message)}</div>`;
      }
    } finally {
      state.tasksLoading = false;
    }
  }

  function hasActiveWork() {
    if (state.watched.size > 0) return true;
    if (state.videos.some((v) => isAnalyzingVideo(v))) return true;
    if (state.tasks.some((t) => t.status === "queued" || t.status === "running")) return true;
    return false;
  }

  function scheduleAutoRefresh() {
    clearTimeout(state.autoRefreshTimer);
    state.autoRefreshTimer = null;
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

  // ---------------- 事件绑定 ----------------

  async function handleClick(ev) {
    const target = ev.target;
    if (!(target instanceof Element)) return;
    const goEl = target.closest("[data-go]");
    if (goEl && !goEl.disabled) {
      if (state.lib.menuOpenId !== null) state.lib.menuOpenId = null;
      go(goEl.dataset.go);
      return;
    }
    const el = target.closest("[data-act]");
    if (!el) {
      if (state.lib.menuOpenId !== null) {
        state.lib.menuOpenId = null;
        renderLibrary();
      }
      return;
    }
    const act = el.dataset.act;
    const id = el.dataset.id !== undefined ? Number(el.dataset.id) : null;
    if (act === "card-menu") {
      state.lib.menuOpenId = state.lib.menuOpenId === id ? null : id;
      renderLibrary();
      return;
    }
    if (state.lib.menuOpenId !== null) {
      state.lib.menuOpenId = null;
      renderLibrary();
    }
    switch (act) {
      case "refresh":
        await Promise.all([loadHealth(), loadVideos(), loadTasks(), loadStorage()]);
        if (!isViewHidden("gb") && state.config && state.config.gb28181 && state.config.gb28181.configured) loadGbChannels();
        toast("已刷新健康状态、存储、视频与任务", "ok");
        break;
      case "storage-refresh":
        await loadStorage();
        toast("已刷新存储占用（GET /api/storage）", "ok");
        break;
      case "config-reload":
        state.configEditor.loaded = false;
        await loadDahuaConfigEditor();
        setConfigResult("", "");
        toast("已重新读取大华 NVR 配置", "ok");
        break;
      case "config-add":
        syncDahuaConfigRowsFromDom();
        if (state.configEditor.rows.length >= 32) { toast("最多支持 32 台大华 NVR", "err"); break; }
        state.configEditor.rows.push({
          existing: false, legacy: false, nvr_id: "", name: "", host: "", port: 37777,
          username: "", password: "", password_set: false, channel_map: "",
          tz_offset: "+08:00", stream_type: "main", configured: false, ready: false, missing: [], message: "",
        });
        renderDahuaConfigEditor();
        break;
      case "config-remove": {
        syncDahuaConfigRowsFromDom();
        const idx = Number(el.dataset.index);
        if (Number.isInteger(idx) && idx >= 0 && idx < state.configEditor.rows.length) {
          state.configEditor.rows.splice(idx, 1);
          renderDahuaConfigEditor();
        }
        break;
      }
      case "config-save":
        await saveDahuaConfig();
        break;
      case "mapping-load":
        await loadDahuaMapping();
        toast("已重新读取通道映射", "ok");
        break;
      case "mapping-auto":
        await autoMapDahua();
        break;
      case "mapping-save":
        await saveDahuaMapping();
        break;
      case "access-reload":
        state.access.loaded = false;
        await loadAccessConfig();
        toast("已重新读取访问配置", "ok");
        break;
      case "access-save":
        await saveAccessConfig();
        break;
      case "auth-account":
        openAuthAccountModal();
        break;
      case "auth-setup-or-change":
        closeModal();
        openSetupPasswordModal();
        break;
      case "auth-change-password":
        closeModal();
        openChangePasswordModal();
        break;
      case "auth-logout":
        await logoutAuth();
        break;
      case "health-refresh":
        await loadHealth();
        toast("已刷新健康状态（GET /api/health）", "ok");
        break;
      case "tasks-refresh":
        state.tasksSignature = "";
        await loadTasks();
        toast("已刷新任务列表", "ok");
        break;
      case "video-detail": openVideoDrawer(id); break;
      case "open-results": openResultsFor(id); break;
      case "analyze": analyzeVideo(id); break;
      case "export-card": exportCard(el.dataset.format || "csv", id); break;
      case "open-source": openSource(id); break;
      case "copy-id": copyVideoId(id); break;
      case "api-boundary": openApiBoundary(); break;
      case "lib-reset":
        state.lib.search = ""; state.lib.source = ""; state.lib.status = ""; state.lib.sort = "newest";
        renderLibrary();
        break;
      case "toggle-summary":
        state.result.summaryCollapsed = !state.result.summaryCollapsed;
        renderResults();
        break;
      case "flt-reset":
        state.result.onlyPerson = false; state.result.minConf = 0;
        state.result.timeStart = ""; state.result.timeEnd = "";
        state.result.sort = "time-asc"; state.result.pageSize = 6; state.result.page = 1;
        if ($("fltOnlyPerson")) $("fltOnlyPerson").checked = false;
        if ($("fltTimeStart")) $("fltTimeStart").value = "";
        if ($("fltTimeEnd")) $("fltTimeEnd").value = "";
        renderResults();
        break;
      case "page":
        state.result.page = Number(el.dataset.page);
        renderResults();
        if ($("framesGrid")) $("framesGrid").scrollIntoView({ behavior: "smooth", block: "start" });
        break;
      case "open-frame": openFrameDrawer(Number(el.dataset.idx)); break;
      case "close-drawer": closeDrawer(); break;
      case "drawer-prev": stepFrame(-1); break;
      case "drawer-next": stepFrame(1); break;
      case "modal-cancel": if (!state.modal.busy) closeModal(); break;
      case "modal-backdrop": if (ev.target === el && !state.modal.busy) closeModal(); break;
      case "modal-confirm": await handleModalConfirm(); break;
      case "export": exportResults(el.dataset.format || "csv"); break;
      case "rename-video": openRenameVideo(id); break;
      case "delete-video": openDeleteVideo(id); break;
      case "gb-import": importGbRecording(el.dataset.rid, el); break;
      case "dahua-download": startDahuaDownload(Number(el.dataset.index), el); break;
      case "nvr-fetch": fetchNvrRecord(Number(el.dataset.index), el); break;
      case "act-range": applyActPreset(el.dataset.range); break;
      case "act-scan": startActivityScan(); break;
      case "act-scan-cancel": cancelActivityScan(); break;
      case "play-seg": startActivityPlayback(Number(el.dataset.index)); break;
      case "act-player-close": closePlayback(false); break;
      case "act-fill-download": fillDownloadFromSegment(); break;
      case "act-download-submit": submitDownload(); break;
      case "act-dl-save":
        setTimeout(() => markDownloadSaved(), 0);
        break;
      case "act-dl-delete": deleteDownloadTemp(); break;
      case "act-dl-info": showDownloadInfo(); break;
      default: break;
    }
  }

  function handleInput(ev) {
    const t = ev.target;
    if (!t || !t.id) return;
    switch (t.id) {
      case "libSearch":
        state.lib.search = t.value;
        renderLibrary();
        break;
      case "fltTimeStart":
        state.result.timeStart = t.value;
        state.result.page = 1;
        renderResults();
        break;
      case "fltTimeEnd":
        state.result.timeEnd = t.value;
        state.result.page = 1;
        renderResults();
        break;
      case "actCustomStart":
        state.act.customStart = t.value;
        state.act.range = "custom";
        state.act.scanError = null;
        syncActRangeButtons();
        renderScanPanel();
        break;
      case "actCustomEnd":
        state.act.customEnd = t.value;
        state.act.range = "custom";
        state.act.scanError = null;
        syncActRangeButtons();
        renderScanPanel();
        break;
      case "actDlStart":
        state.act.dlStart = t.value;
        updateDownloadEstimate();
        break;
      case "actDlEnd":
        state.act.dlEnd = t.value;
        updateDownloadEstimate();
        break;
      default: break;
    }
  }

  function handleChange(ev) {
    const t = ev.target;
    if (!t || !t.id) return;
    switch (t.id) {
      case "libSource": state.lib.source = t.value; renderLibrary(); break;
      case "libStatus": state.lib.status = t.value; renderLibrary(); break;
      case "libSort": state.lib.sort = t.value; renderLibrary(); break;
      case "resultVideoSelect": selectResultVideo(t.value); break;
      case "fltOnlyPerson":
        state.result.onlyPerson = t.checked;
        state.result.page = 1;
        renderResults();
        break;
      case "fltMinConf":
        state.result.minConf = Number(t.value) || 0;
        state.result.page = 1;
        renderResults();
        break;
      case "fltSort":
        state.result.sort = t.value;
        state.result.page = 1;
        renderResults();
        break;
      case "fltPageSize":
        state.result.pageSize = Number(t.value) || 6;
        state.result.page = 1;
        renderResults();
        break;
      case "taskTypeFilter":
        state.taskTypeFilter = t.value;
        renderTasks();
        break;
      case "gbChannel":
        loadGbRecords();
        break;
      case "dahuaNvr":
        state.dahua.nvrId = t.value;
        state.dahua.channels = [];
        state.dahua.channelsLoadedFor = "";
        state.dahua.records = [];
        state.dahua.query = null;
        initDahuaDefaults();
        renderDahuaState();
        ensureDahuaChannels();
        break;
      case "previewNvr":
        state.preview.nvrId = t.value;
        state.preview.data = null;
        state.preview.loadedFor = "";
        renderPreviewState();
        loadPreviewLatest(t.value);
        break;
      case "previewStream":
        state.preview.streamType = t.value;
        break;
      case "actSource":
      case "actDahuaNvr":
        renderActivityNvrPicker();
        break;
      case "mappingNvr":
        state.mapping.nvrId = t.value;
        state.mapping.data = null;
        state.mapping.error = "";
        loadDahuaMapping();
        break;
      case "actChannel":
        if (state.act.playback.status !== "idle" || state.act.playback.playbackId) closePlayback(true);
        state.act.selectedSegId = null;
        state.act.scanStatus = "idle";
        state.act.scanError = null;
        state.act.scanData = null;
        state.act.segments = [];
        state.act.segmentsMeta = null;
        updateScanStatus("", "");
        renderScanPanel();
        loadActivitySegments();
        break;
      case "actCustomStart":
      case "actCustomEnd":
        state.act.customStart = $("actCustomStart") ? $("actCustomStart").value : state.act.customStart;
        state.act.customEnd = $("actCustomEnd") ? $("actCustomEnd").value : state.act.customEnd;
        state.act.range = "custom";
        syncActRangeButtons();
        loadActivitySegments();
        renderScanPanel();
        break;
      case "actDlStart":
      case "actDlEnd":
        state.act.dlStart = $("actDlStart") ? $("actDlStart").value : state.act.dlStart;
        state.act.dlEnd = $("actDlEnd") ? $("actDlEnd").value : state.act.dlEnd;
        updateDownloadEstimate();
        break;
      default: break;
    }
  }

  function handleKeydown(ev) {
    if (ev.key !== "Escape") return;
    if ($("previewLightbox") && !$("previewLightbox").classList.contains("hidden")) {
      closePreviewLightbox();
      ev.preventDefault();
      return;
    }
    if (state.modal.open) {
      if (!state.modal.busy) { closeModal(); ev.preventDefault(); }
      return;
    }
    if ($("frameDrawer") && !$("frameDrawer").classList.contains("hidden")) {
      closeDrawer();
      ev.preventDefault();
      return;
    }
    if (state.lib.menuOpenId !== null) {
      const id = state.lib.menuOpenId;
      state.lib.menuOpenId = null;
      renderLibrary();
      const trigger = document.querySelector(`.vcard[data-video-id="${id}"] [data-act="card-menu"]`);
      if (trigger && typeof trigger.focus === "function") { try { trigger.focus(); } catch (err) { /* ignore */ } }
      ev.preventDefault();
    }
  }

  function bindEvents() {
    document.addEventListener("click", (ev) => { handleClick(ev); });
    document.addEventListener("input", handleInput);
    document.addEventListener("change", handleChange);
    document.addEventListener("keydown", handleKeydown);
    window.addEventListener("resize", positionCardMenu);
    window.addEventListener("scroll", positionCardMenu, true);
    window.addEventListener("beforeunload", () => {
      const pb = state.act.playback;
      if (pb && pb.playbackId && !pb.deleteReason) {
        const url = pb.deleteUrl || `/api/activity/play/${encodeURIComponent(pb.playbackId)}`;
        try { fetch(url, { method: "DELETE", keepalive: true }).catch(() => {}); } catch (err) { /* ignore */ }
      }
    });
    if ($("uploadForm")) $("uploadForm").addEventListener("submit", handleUpload);
    if ($("authForm")) $("authForm").addEventListener("submit", handleAuthFormSubmit);
    if ($("localForm")) $("localForm").addEventListener("submit", handleLocalImport);
    if ($("loadGbChannels")) $("loadGbChannels").addEventListener("click", loadGbChannels);
    if ($("refreshGbStatus")) $("refreshGbStatus").addEventListener("click", refreshGbStatus);
    if ($("gbCapture")) $("gbCapture").addEventListener("click", startGbCapture);
    if ($("gbInvite")) $("gbInvite").addEventListener("click", manualGbInvite);
    if ($("gbBye")) $("gbBye").addEventListener("click", manualGbBye);
    if ($("gbRefreshRecords")) $("gbRefreshRecords").addEventListener("click", loadGbRecords);
    if ($("dahuaRefreshStatus")) $("dahuaRefreshStatus").addEventListener("click", async () => {
      const status = await loadDahuaStatus();
      if (status) toast("已刷新大华直连状态", status.ready ? "ok" : "err");
    });
    if ($("dahuaLoadChannels")) $("dahuaLoadChannels").addEventListener("click", loadDahuaChannels);
    if ($("previewReload")) $("previewReload").addEventListener("click", async () => {
      await loadDahuaStatus();
      state.preview.loadedFor = "";
      await ensurePreviewLoaded();
      toast("已刷新通道预览状态", "ok");
    });
    if ($("previewCapture")) $("previewCapture").addEventListener("click", startPreviewCapture);
    if ($("previewGrid")) $("previewGrid").addEventListener("click", (ev) => {
      const target = ev.target;
      if (!(target instanceof Element)) return;
      const card = target.closest("[data-preview-card]");
      if (!card || card.dataset.status !== "ok") return;
      openPreviewLightbox(Number(card.dataset.previewCard));
    });
    if ($("previewLightbox")) {
      $("previewLightbox").addEventListener("click", (ev) => {
        if (ev.target === $("previewLightbox")) closePreviewLightbox();
      });
    }
    if ($("previewLightboxClose")) $("previewLightboxClose").addEventListener("click", closePreviewLightbox);
    if ($("dahuaQueryRecords")) $("dahuaQueryRecords").addEventListener("click", queryDahuaRecords);
    if ($("dahuaUseLastHour")) $("dahuaUseLastHour").addEventListener("click", () => {
      resetDahuaRange();
      toast("大华直连查询时间已重置为最近 1 小时", "ok");
    });
    if ($("nvrQuery")) $("nvrQuery").addEventListener("click", queryNvrRecords);
    if ($("nvrLoadChannels")) $("nvrLoadChannels").addEventListener("click", loadGbChannels);
    if ($("nvrUseLast24h")) $("nvrUseLast24h").addEventListener("click", () => {
      resetNvrRange();
      toast("已重置为近 24 小时", "ok");
    });
    if ($("nvrGoImport")) $("nvrGoImport").addEventListener("click", () => {
      go("import");
      if ($("uploadFile")) $("uploadFile").focus();
      toast("请在「导入检测」上传或填写本地路径，并勾选「导入后自动分析」", "ok");
    });
    const video = $("actPlayer");
    if (video) {
      video.addEventListener("error", handlePlayerError);
      video.addEventListener("ended", () => { handlePlayerEnded(); });
    }
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) {
        clearTimeout(state.autoRefreshTimer);
        state.autoRefreshTimer = null;
      } else {
        refreshLiveData();
      }
    });
  }

  async function startApp() {
    if (state.appStarted) return;
    state.appStarted = true;
    try {
      await loadConfig();
    } catch (err) {
      showGlobalError("加载配置失败：" + err.message);
      toast("加载配置失败：" + err.message, "err");
    }
    await loadHealth();
    await Promise.all([loadVideos(), loadTasks()]);
    await loadStorage();
    if (!isViewHidden("gb") && state.config && state.config.gb28181 && state.config.gb28181.configured) {
      await loadGbChannels();
    } else {
      renderChannelOptions();
    }
    let initial = "overview";
    try {
      const params = new URLSearchParams(window.location.search);
      const hash = window.location.hash ? window.location.hash.replace(/^#/, "") : "";
      const candidate = (hash || params.get("view") || "overview").replace(/[^a-z]/g, "");
      if (VIEW_META[candidate] && !isViewHidden(candidate)) initial = candidate;
    } catch (err) { /* ignore */ }
    go(initial);
    updateDownloadEstimate();
    if (state.view === "activity") loadActivitySegments();
    scheduleAutoRefresh();
  }

  async function init() {
    applyUiVisibility();
    bindEvents();
    initNvrHistoryDefaults();
    initDahuaDefaults();
    initActivityRanges();
    let savedMsg = "";
    try {
      savedMsg = sessionStorage.getItem("monitorAuthMessage") || "";
      sessionStorage.removeItem("monitorAuthMessage");
    } catch (err) { /* ignore */ }
    let status;
    try {
      status = await fetchAuthStatus();
    } catch (err) {
      showAuthGate({
        initialized: true,
        login_required: false,
        can_setup: false,
        access_granted: false,
        locked_reason: "network",
        local_url: `${location.origin}/`,
      });
      const locked = $("authLocked");
      if (locked) locked.textContent = `无法读取登录状态或连接服务：${err.message}。请确认服务运行后刷新本页。`;
      return;
    }
    state.auth.status = status;
    if (!status.access_granted) {
      showAuthGate(status);
      if (savedMsg) showAuthError(savedMsg);
      return;
    }
    hideAuthGate();
    renderAuthUi();
    await startApp();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", () => { init(); });
  else init();
})();
