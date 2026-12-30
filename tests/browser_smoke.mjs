/**
 * 真实 headless Chrome 前端回归脚本（无第三方依赖，Node >= 22 自带 WebSocket）。
 *
 * 运行（需要本机 127.0.0.1:8000 已启动当前代码）：
 *   node tests/browser_smoke.mjs
 *   node tests/browser_smoke.mjs http://127.0.0.1:8000 <截图输出路径.png>
 *
 * 覆盖：
 *   1. 可见模块标签切换（默认收敛 8 模块 / 恢复全部 11 模块）、概览 KPI/健康/存储真实数据、全局提示、缓存破坏版本与 Cache-Control；
 *   2. 视频库卡片“⋯”菜单视口钳制、重命名弹窗校验与真实 PATCH、XSS 转义、删除取消/确认与真实 DELETE + 存储刷新；
 *   3. 检测结果摘要/筛选/分页/帧详情抽屉/上一帧下一帧（前端筛选分页）；
 *   4. 活动回放文案与上限校验（不自动扫描）；任务中心类型选项；
 *   5. 桌面/移动端无页面横向溢出、0 console/page/log 错误、0 外部请求、自动轮询无重叠。
 * 测试视频通过上传 API 临时创建，结束后自动 DELETE 清理，不触碰既有真实视频。
 */
import { spawn, spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const SCRIPT_DIR = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = resolve(SCRIPT_DIR, "..");
const BASE_URL = (process.argv[2] || process.env.BASE_URL || "http://127.0.0.1:8000").replace(/\/+$/, "");
const DEFAULT_SHOT = resolve(REPO_ROOT, "..", "_tmp_verify", "page-after.png");
const SCREENSHOT_PATH = process.argv[3] || process.env.PAGE_SCREENSHOT || DEFAULT_SHOT;
const ADMIN_PASSWORD = process.env.MONITOR_ADMIN_PASSWORD || "";
let apiCookie = "";

async function ensureApiAuth() {
  const resp = await fetch(`${BASE_URL}/api/auth/status`);
  if (!resp.ok) throw new Error(`读取登录状态失败：HTTP ${resp.status}`);
  const st = await resp.json();
  if (st.authenticated || st.access_granted) return;
  if (!st.login_required) throw new Error("服务器未设置管理员密码且当前非本机访问，已锁定");
  if (!ADMIN_PASSWORD) {
    throw new Error("服务端已启用管理员登录：请设置环境变量 MONITOR_ADMIN_PASSWORD 后运行浏览器回归");
  }
  const login = await fetch(`${BASE_URL}/api/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ password: ADMIN_PASSWORD }),
  });
  if (!login.ok) throw new Error(`管理员登录失败：HTTP ${login.status} ${await login.text()}`);
  const setCookie = login.headers.get("set-cookie") || "";
  const pair = setCookie.split(";")[0].trim();
  if (!pair.includes("monitor_session=")) throw new Error("管理员登录未返回会话 Cookie");
  apiCookie = pair;
}

function apiFetch(path, options = {}) {
  const headers = new Headers(options.headers || {});
  if (apiCookie) headers.set("Cookie", apiCookie);
  return fetch(`${BASE_URL}${path}`, { ...options, headers });
}

function findChrome() {
  const candidates = [
    process.env.CHROME_PATH,
    "C:/Program Files/Google/Chrome/Application/chrome.exe",
    "C:/Program Files (x86)/Google/Chrome/Application/chrome.exe",
    "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
    "/usr/bin/google-chrome",
    "/usr/bin/google-chrome-stable",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
  ].filter(Boolean);
  const found = candidates.find((candidate) => existsSync(candidate));
  if (!found) throw new Error("未找到 Chrome/Edge，可通过环境变量 CHROME_PATH 指定浏览器路径");
  return found;
}

const sleep = (ms) => new Promise((resolveSleep) => setTimeout(resolveSleep, ms));
function sha256(buffer) {
  return createHash("sha256").update(buffer).digest("hex");
}
async function waitFor(fn, timeoutMs, label) {
  const deadline = Date.now() + timeoutMs;
  let last;
  while (Date.now() < deadline) {
    try {
      last = await fn();
      if (last) return last;
    } catch (err) {
      last = err;
    }
    await sleep(120);
  }
  throw new Error(`等待超时：${label}${last instanceof Error ? `（${last.message}）` : ""}`);
}

function generateSample(outPath) {
  const pyCandidates = [
    process.env.PYTHON,
    join(REPO_ROOT, ".venv", "Scripts", "python.exe"),
    join(REPO_ROOT, ".venv", "bin", "python"),
    "python",
  ].filter(Boolean);
  const py = pyCandidates.find((candidate) => candidate === "python" || existsSync(candidate));
  if (py) {
    const code =
      "import imageio_ffmpeg, subprocess, sys\n" +
      "exe = imageio_ffmpeg.get_ffmpeg_exe()\n" +
      "subprocess.run([exe, '-y', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=320x240:rate=8', '-t', '8', '-pix_fmt', 'yuv420p', '-c:v', 'libx264', '-preset', 'ultrafast', '-movflags', '+faststart', sys.argv[1]], check=True)\n";
    const proc = spawnSync(py, ["-c", code, outPath], { encoding: "utf8", timeout: 60000 });
    if (proc.status === 0 && existsSync(outPath)) return;
  }
  const ffmpeg = spawnSync("ffmpeg", [
    "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=8",
    "-t", "8", "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast", "-movflags", "+faststart", outPath,
  ], { encoding: "utf8", timeout: 60000 });
  if (ffmpeg.status !== 0 || !existsSync(outPath)) throw new Error("无法生成测试示例视频（需要 imageio-ffmpeg 或 ffmpeg）");
}

async function apiJson(path, options) {
  const resp = await apiFetch(path, options);
  const text = await resp.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = text; }
  if (!resp.ok) throw new Error(`${path} HTTP ${resp.status}: ${typeof data === "string" ? data : JSON.stringify(data)}`);
  return data;
}
async function uploadSample(filePath, name) {
  const bytes = readFileSync(filePath);
  const form = new FormData();
  form.append("file", new Blob([bytes], { type: "video/mp4" }), name);
  form.append("auto_analyze", "false");
  return apiJson("/api/videos/upload", { method: "POST", body: form });
}
async function waitTask(taskId, timeoutMs) {
  return waitFor(async () => {
    const task = await apiJson(`/api/tasks/${encodeURIComponent(taskId)}`);
    if (["succeeded", "failed", "cancelled"].includes(task.status)) return task;
    return null;
  }, timeoutMs, `任务 ${taskId}`);
}

async function main() {
  mkdirSync(dirname(SCREENSHOT_PATH), { recursive: true });
  const workDir = mkdtempSync(join(tmpdir(), "monitor-video-smoke-"));
  const samplePath = join(workDir, "ui_smoke_sample.mp4");
  const createdIds = [];
  let testVideoId = null;
  let testVideoName = "";
  let browserDidLogin = false;
  const stamp = Date.now();
  try {
    generateSample(samplePath);
    await ensureApiAuth();
    const uploaded = await uploadSample(samplePath, `ui_smoke_${stamp}.mp4`);
    testVideoId = uploaded.video.id;
    testVideoName = uploaded.video.original_name;
    createdIds.push(testVideoId);
    const initialVideos = await apiJson("/api/videos?limit=100&offset=0");
    let analyzedVideo = (initialVideos.items || []).find(
      (v) => v.latest_analysis && v.latest_analysis.status === "succeeded" && Number(v.latest_analysis.frames_total || 0) >= 1
    );
    if (!analyzedVideo) {
      // 空库兜底：把临时测试视频分析一份帧用于结果页交互
      const taskResp = await apiJson(`/api/videos/${testVideoId}/analyze`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ frame_fps: 1, max_frames: 20, confidence_threshold: 0.35, input_size: 640 }),
      });
      const task = await waitTask(taskResp.task_id, 90000);
      if (task.status !== "succeeded") throw new Error("临时测试视频分析失败：" + (task.error || task.message));
      analyzedVideo = (await apiJson(`/api/videos/${testVideoId}`)).video;
    }
    const beforeList = await apiJson("/api/videos?limit=100&offset=0");
    let expectedCards = Number(beforeList.total || (beforeList.items || []).length);

    const chromePath = findChrome();
    const profileDir = mkdtempSync(join(tmpdir(), "monitor-video-chrome-"));
    const chrome = spawn(chromePath, [
      "--headless=new", "--remote-debugging-port=0", `--user-data-dir=${profileDir}`,
      "--no-first-run", "--no-default-browser-check", "--disable-gpu", "--disable-dev-shm-usage",
      "--window-size=1440,1400", "--hide-scrollbars", "about:blank",
    ], { stdio: "ignore" });
    let ws;
    try {
      const portFile = join(profileDir, "DevToolsActivePort");
      const port = await waitFor(() => {
        if (!existsSync(portFile)) return null;
        const first = readFileSync(portFile, "utf8").split(/\r?\n/)[0].trim();
        return first ? Number(first) : null;
      }, 15000, "Chrome DevTools 端口");
      const target = await waitFor(async () => {
        const resp = await fetch(`http://127.0.0.1:${port}/json/list`);
        if (!resp.ok) return null;
        const list = await resp.json();
        return list.find((item) => item.type === "page") || null;
      }, 10000, "Chrome 页面 target");
      ws = new WebSocket(target.webSocketDebuggerUrl);
      await new Promise((resolveOpen, rejectOpen) => {
        ws.onopen = resolveOpen;
        ws.onerror = () => rejectOpen(new Error("CDP WebSocket 连接失败"));
      });
      let seq = 0;
      const pending = new Map();
      const consoleErrors = [];
      const pageErrors = [];
      const logErrors = [];
      const allRequests = [];
      const apiVideoRequests = [];
      const apiPostBodies = [];
      const activeVideoRequests = new Set();
      const mockRules = [];
      const mockFailedUrls = [];
      let maxConcurrentVideoRequests = 0;
      let mainDocumentNavigations = 0;
      let appScriptUrl = "";
      let appScriptResponse = null;
      let indexResponse = null;
      function matchMock(method, url) {
        let pathname = "";
        try { pathname = new URL(url).pathname; } catch { return null; }
        for (const rule of mockRules) {
          if (rule.method && rule.method !== method) continue;
          if (rule.path && rule.path !== pathname) continue;
          if (rule.pathRegex && !rule.pathRegex.test(pathname)) continue;
          return rule;
        }
        return null;
      }
      function addMock(rule) { mockRules.unshift(rule); return rule; }
      function removeMock(rule) { const i = mockRules.indexOf(rule); if (i >= 0) mockRules.splice(i, 1); }
      function fulfillMock(requestId, rule) {
        const body = Buffer.from(JSON.stringify(rule.body === undefined ? {} : rule.body)).toString("base64");
        return send("Fetch.fulfillRequest", {
          requestId,
          responseCode: rule.status || 200,
          responseHeaders: [{ name: "Content-Type", value: "application/json; charset=utf-8" }],
          body,
        }).catch(() => {});
      }
      function send(method, params = {}) {
        const id = ++seq;
        ws.send(JSON.stringify({ id, method, params }));
        return new Promise((resolveSend, rejectSend) => pending.set(id, { resolveSend, rejectSend }));
      }
      ws.onmessage = (event) => {
        const message = JSON.parse(event.data);
        if (message.id && pending.has(message.id)) {
          const { resolveSend, rejectSend } = pending.get(message.id);
          pending.delete(message.id);
          if (message.error) rejectSend(new Error(JSON.stringify(message.error)));
          else resolveSend(message.result);
          return;
        }
        const { method, params } = message;
        if (method === "Runtime.consoleAPICalled" && params.type === "error") {
          consoleErrors.push(params.args.map((arg) => arg.value ?? arg.description ?? arg.type).join(" "));
        } else if (method === "Runtime.exceptionThrown") {
          const details = params.exceptionDetails || {};
          pageErrors.push(`${details.text || "exception"} ${details.exception?.description || ""}`.trim());
        } else if (method === "Log.entryAdded" && params.entry?.level === "error") {
          logErrors.push(`${params.entry.source}: ${params.entry.text} ${params.entry.url || ""}`.trim());
        } else if (method === "Page.frameNavigated" && !params.frame.parentId) {
          mainDocumentNavigations += 1;
        } else if (method === "Network.requestWillBeSent") {
          const { requestId, request } = params;
          allRequests.push(request.url);
          if (request.postData) apiPostBodies.push({ url: request.url, method: request.method, postData: request.postData });
          if (request.url.includes("/api/videos?")) {
            apiVideoRequests.push({ url: request.url, at: Date.now() });
            activeVideoRequests.add(requestId);
            maxConcurrentVideoRequests = Math.max(maxConcurrentVideoRequests, activeVideoRequests.size);
          }
        } else if (method === "Fetch.requestPaused") {
          const { requestId, request } = params;
          const rule = matchMock(request.method, request.url);
          if (!rule) {
            send("Fetch.continueRequest", { requestId }).catch(() => {});
          } else if (rule.fail) {
            mockFailedUrls.push(request.url);
            send("Fetch.failRequest", { requestId, errorReason: rule.errorReason || "ConnectionRefused" }).catch(() => {});
          } else {
            if ((rule.status || 200) >= 400) mockFailedUrls.push(request.url);
            fulfillMock(requestId, rule);
          }
        } else if (method === "Network.loadingFinished" || method === "Network.loadingFailed") {
          activeVideoRequests.delete(params.requestId);
        } else if (method === "Network.responseReceived") {
          const { response } = params;
          const url = response.url;
          if (url.endsWith("/") && url.startsWith(BASE_URL)) indexResponse = response;
          if (url.includes("/static/app.js")) {
            appScriptResponse = response;
            appScriptUrl = url;
          }
        }
      };
      await send("Page.enable");
      await send("Runtime.enable");
      await send("Network.enable");
      await send("Log.enable");
      await send("Fetch.enable", {
        patterns: [
          { urlPattern: "*/api/videos/*", requestStage: "Request" },
          { urlPattern: "*/api/gb28181/*", requestStage: "Request" },
          { urlPattern: "*/api/tasks/*", requestStage: "Request" },
        ],
      });
      // 通道列表使用固定 Mock，避免外部 VPS/隧道短暂波动导致浏览器回归不稳定；
      // 真实 NVR 拉取由 NVR_REAL_E2E=1 单独执行（真实通道/录像/清理）。
      const REAL_NVR = process.env.NVR_REAL_E2E === "1";
      const mockChannelsRule = REAL_NVR ? null : addMock({
        method: "GET",
        path: "/api/gb28181/channels",
        status: 200,
        body: {
          configured: true,
          devices: [{ id: "34020000001180000001", name: "MockNVR", status: "online" }],
          channels: [
            { id: "34020000001310000001", name: "Mock成品仓2", device_id: "34020000001180000001", device_name: "MockNVR", status: "idle", camera_id: "gb-34020000001310000001" },
            { id: "34020000001310000002", name: "Mock3F仓库", device_id: "34020000001180000001", device_name: "MockNVR", status: "idle", camera_id: "gb-34020000001310000002" },
          ],
          count: 2,
        },
      });
      await send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 1400, deviceScaleFactor: 1, mobile: false });
      await send("Page.navigate", { url: `${BASE_URL}/` });
      async function evaluate(expression) {
        const result = await send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
        if (result.exceptionDetails) {
          throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text || "evaluate failed");
        }
        return result.result.value;
      }
      const failures = [];
      const assert = (condition, message) => { if (!condition) failures.push(message); };

      if (ADMIN_PASSWORD) {
        await waitFor(async () => {
          const gate = await evaluate(`(() => {
            const el = document.getElementById("authGate");
            const form = document.getElementById("authForm");
            const btn = document.getElementById("authUserBtn");
            const btnText = (btn?.textContent || "").trim();
            if (!el || el.classList.contains("hidden")) return { done: Boolean(btnText && btnText !== "访问密码"), formVisible: false };
            return { done: false, formVisible: Boolean(form && !form.classList.contains("hidden")), title: document.getElementById("authTitle")?.textContent || "" };
          })()`);
          if (gate.done) return true;
          if (gate.formVisible) {
            await evaluate(`(() => {
              const input = document.getElementById("authPassword");
              if (!input) return false;
              input.value = ${JSON.stringify(ADMIN_PASSWORD)};
              input.dispatchEvent(new Event("input", { bubbles: true }));
              document.getElementById("authSubmit")?.click();
              return true;
            })()`);
            browserDidLogin = true;
            await sleep(600);
            return false;
          }
          return false;
        }, 20000, "浏览器管理员登录");
      }

      await waitFor(async () => {
        const raw = await evaluate(`(() => {
          const cards = document.querySelectorAll("#libraryGrid .vcard").length;
          const kpis = document.querySelectorAll("#overviewKpis .kpi").length;
          const health = document.getElementById("overviewHealth")?.innerText || "";
          const storage = document.getElementById("overviewStorage")?.innerText || "";
          const channels = document.getElementById("gbChannel")?.options.length || 0;
          const results = document.getElementById("resultVideoSelect")?.options.length || 0;
          if (cards < ${expectedCards} || kpis !== 4 || !health.includes("服务状态") || !storage.includes("已用")) return null;
          if (document.getElementById("importHint").textContent.includes("加载")) return null;
          if (!(document.getElementById("actDlCheck")?.innerText || "").includes("不进入视频库")) return null;
          if (results < 1) return null;
          const gbConfigured = !document.getElementById("gbBanner").innerText.includes("未配置");
          const hidden = Array.isArray(window.__UI_HIDDEN_VIEWS__) ? window.__UI_HIDDEN_VIEWS__ : [];
          if (!hidden.includes("gb") && gbConfigured && channels < 2) return null;
          return true;
        })()`);
        return raw === true;
      }, 25000, "页面初始渲染");

      const initial = await evaluate(`(() => {
        const normalize = (t) => (t || "").replace(/\\s+/g, " ").trim();
        return {
          title: document.title,
          hiddenViews: Array.isArray(window.__UI_HIDDEN_VIEWS__) ? window.__UI_HIDDEN_VIEWS__ : [],
          tabs: Array.from(document.querySelectorAll("#mainTabs .tab")).filter((b) => !b.classList.contains("hidden")).map((b) => normalize(b.textContent)),
          notices: normalize(document.querySelector(".top-right")?.innerText),
          overviewStorage: normalize(document.getElementById("overviewStorage")?.innerText),
          overviewHealth: normalize(document.getElementById("overviewHealth")?.innerText),
          cards: document.querySelectorAll("#libraryGrid .vcard").length,
          cardIds: Array.from(document.querySelectorAll("#libraryGrid .vcard")).map((c) => c.dataset.videoId),
          gbBanner: normalize(document.getElementById("gbBanner")?.innerText),
          actTraffic: normalize(document.getElementById("actBanner")?.innerText),
          dlInfo: normalize(document.getElementById("actDlInfo")?.innerText),
          dlCheck: normalize(document.getElementById("actDlCheck")?.innerText),
          resultOptions: document.getElementById("resultVideoSelect")?.options.length || 0,
          hasPlayer: Boolean(document.querySelector("video#actPlayer[controls][preload='metadata'][playsinline]")),
          taskTypes: Array.from(document.getElementById("taskTypeFilter")?.options || []).filter((o) => !o.hidden).map((o) => o.value),
        };
      })()`);
      const hiddenViews = initial.hiddenViews || [];
      const legacyVisible = !hiddenViews.includes("gb") && !hiddenViews.includes("nvr") && !hiddenViews.includes("activity");
      const expectedTabs = legacyVisible ? 11 : 8;
      const visibleViews = legacyVisible
        ? ["overview", "import", "library", "results", "gb", "dahua", "preview", "nvr", "activity", "config", "tasks"]
        : ["overview", "import", "library", "results", "dahua", "preview", "config", "tasks"];
      assert(initial.tabs.includes("预览"), `顶部缺少通道预览标签：${JSON.stringify(initial.tabs)}`);
      assert(initial.tabs.length === expectedTabs, `可见模块标签数量应为 ${expectedTabs}，实际 ${initial.tabs.length}`);
      if (!legacyVisible) {
        assert(!initial.tabs.includes("国标录制") && !initial.tabs.includes("NVR 录像") && !initial.tabs.includes("活动回放"), `隐藏模块仍出现在顶部：${JSON.stringify(initial.tabs)}`);
        assert(initial.notices.includes("流量只走大华局域网 SDK + 本地分析，不走乐橙"), "收敛后的全局流量提示缺失");
        assert(!initial.overviewHealth.includes("国标接口"), "隐藏国标后概览仍展示国标接口");
      } else {
        assert(initial.tabs.includes("配置") && initial.tabs.includes("大华直连") && initial.tabs.includes("预览"), `恢复模式标签不完整：${JSON.stringify(initial.tabs)}`);
      }
      assert(initial.notices.includes("服务端不存录像 · 本地存储 ≤1GB · 用完即删"), "全局存储提示缺失");
      assert(initial.overviewStorage.includes("已用") && initial.overviewStorage.includes("剩余") && initial.overviewStorage.includes("源视频文件"), `概览存储卡不完整：${initial.overviewStorage}`);
      assert(initial.overviewHealth.includes("服务状态") && initial.overviewHealth.includes("数据库"), `概览健康状态不完整：${initial.overviewHealth}`);
      assert(initial.cards >= expectedCards, `视频卡片数量应至少为 ${expectedCards}，实际 ${initial.cards}`);
      expectedCards = initial.cards;
      assert(initial.cardIds.includes(String(testVideoId)), "测试视频卡片未出现");
      assert(initial.actTraffic.includes("不调用乐橙云") && initial.actTraffic.includes("MiBeeNvr"), `活动回放流量说明缺失：${initial.actTraffic}`);
      assert(initial.dlInfo.includes("不进入视频库") && initial.dlInfo.includes("10 分钟") && initial.dlInfo.includes("200 MB"), `下载限制/策略提示缺失：${initial.dlInfo}`);
      assert(initial.dlCheck.includes("不进入视频库") && initial.dlCheck.includes("TTL 600 秒"), `下载校验策略提示缺失：${initial.dlCheck}`);
      assert(initial.hasPlayer, "缺少 <video controls preload=metadata playsinline> 播放器");
      assert(initial.taskTypes.includes("dahua_download"), "任务类型筛选缺少大华任务类型");
      if (legacyVisible) {
        assert(initial.taskTypes.includes("activity_scan") && initial.taskTypes.includes("nvr_download") && initial.taskTypes.includes("activity_playback"), "任务类型筛选缺少活动/NVR 任务类型");
      } else {
        assert(!initial.taskTypes.includes("activity_scan") && !initial.taskTypes.includes("nvr_download") && !initial.taskTypes.includes("activity_playback"), "隐藏模块的任务类型仍出现在筛选框");
      }

      // 宽屏（1920）所有模块标签必须完整可见（含“配置”），不能被顶部导航裁切
      await send("Emulation.setDeviceMetricsOverride", { width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false });
      const wideTabs = await evaluate(`(() => {
        const nav = document.getElementById("mainTabs");
        const nr = nav.getBoundingClientRect();
        return Array.from(nav.querySelectorAll(".tab")).filter((el) => !el.classList.contains("hidden")).map((el) => {
          const r = el.getBoundingClientRect();
          return { text: el.textContent.replace(/\\s+/g, " ").trim(), visible: r.left >= nr.left - 1 && r.right <= nr.right + 1 && r.width > 0 };
        });
      })()`);
      assert(wideTabs.some((t) => t.text.includes("配置") && t.visible), "1920 宽屏顶部未完整显示「配置」标签");
      assert(wideTabs.every((t) => t.visible), `宽屏模块标签被裁切：${JSON.stringify(wideTabs)}`);
      await send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 1400, deviceScaleFactor: 1, mobile: false });

      // 1) 可见模块切换（每模块截图前仅验证 active）
      for (const view of visibleViews) {
        await evaluate(`document.querySelector('.tab[data-go="${view}"]').click();`);
        const active = await waitFor(async () => {
          const raw = await evaluate(`(() => ({ active: document.querySelector(".view.active")?.id, title: document.getElementById("pageTitle")?.textContent }))()`);
          return raw && raw.active === `view-${view}` ? raw : null;
        }, 5000, `切换到 ${view}`);
        assert(active.active === `view-${view}`, `模块 ${view} 未激活`);
      }
      if (!legacyVisible) {
        const guard = await evaluate(`(() => {
          const tab = document.querySelector('.tab[data-go="nvr"]');
          tab.click();
          return {
            active: document.querySelector(".view.active")?.id,
            tabHidden: tab.classList.contains("hidden"),
            sectionHidden: document.getElementById("view-nvr").classList.contains("hidden"),
            quickHidden: Array.from(document.querySelectorAll('.quick-item')).filter((el) => ["gb", "nvr", "activity"].includes(el.dataset.go)).every((el) => el.classList.contains("hidden")),
            visibleQuick: Array.from(document.querySelectorAll('.quick-item')).filter((el) => !el.classList.contains("hidden")).map((el) => el.dataset.go),
          };
        })()`);
        assert(guard.active === "view-overview", `隐藏模块入口未被拦截：${JSON.stringify(guard)}`);
        assert(guard.tabHidden && guard.sectionHidden && guard.quickHidden, `隐藏模块残留可见入口：${JSON.stringify(guard)}`);
        assert(guard.visibleQuick.includes("import") && guard.visibleQuick.includes("dahua"), `收敛后快捷工作流缺少导入/大华入口：${JSON.stringify(guard)}`);
      }

      // 2) 视频库：菜单视口、重命名（校验 + XSS）、抽屉重命名、删除取消/确认
      await evaluate(`document.querySelector('.tab[data-go="library"]').click();`);
      await evaluate(`(() => { const el = document.getElementById("libSearch"); el.value = ${JSON.stringify(testVideoName)}; el.dispatchEvent(new Event("input", { bubbles: true })); })()`);
      await waitFor(async () => (await evaluate(`document.getElementById("libraryGrid").querySelectorAll(".vcard").length`)) === 1, 5000, "搜索测试视频");
      await evaluate(`(() => { const el = document.getElementById("libSearch"); el.value = ""; el.dispatchEvent(new Event("input", { bubbles: true })); })()`);
      await waitFor(async () => (await evaluate(`document.querySelectorAll("#libraryGrid .vcard").length`)) >= expectedCards, 5000, "清空搜索");
      await evaluate(`document.querySelector('.vcard[data-video-id="${testVideoId}"] [data-act="card-menu"]').click();`);
      const menuRect = await waitFor(async () => {
        const raw = await evaluate(`(() => {
          const menu = document.querySelector(".vcard.menu-open .menu");
          if (!menu) return null;
          const r = menu.getBoundingClientRect();
          return { left: r.left, top: r.top, right: r.right, bottom: r.bottom, vw: innerWidth, vh: innerHeight, position: getComputedStyle(menu).position, text: menu.innerText.replace(/\\s+/g, " ") };
        })()`);
        return raw || null;
      }, 5000, "卡片菜单打开");
      assert(menuRect.position === "fixed", `卡片菜单应为 fixed 定位：${menuRect.position}`);
      assert(menuRect.left >= 0 && menuRect.top >= 0 && menuRect.right <= menuRect.vw && menuRect.bottom <= menuRect.vh, `卡片菜单越出视口：${JSON.stringify(menuRect)}`);
      assert(menuRect.text.includes("重命名视频") && menuRect.text.includes("删除视频"), `卡片菜单缺少重命名/删除：${menuRect.text}`);
      await evaluate(`document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));`);
      await waitFor(async () => (await evaluate(`Boolean(document.querySelector(".vcard.menu-open .menu"))`)) === false, 3000, "Esc 关闭菜单");

      // 打开重命名弹窗并测试空名校验
      await evaluate(`document.querySelector('.vcard[data-video-id="${testVideoId}"] [data-act="card-menu"]').click();`);
      await waitFor(async () => (await evaluate(`Boolean(document.querySelector(".vcard.menu-open .menu"))`)) === true, 3000, "重新打开菜单");
      await evaluate(`document.querySelector('.vcard.menu-open .menu [data-act="rename-video"]').click();`);
      await waitFor(async () => (await evaluate(`Boolean(document.querySelector("#modalRoot .modal #renameInput"))`)) === true, 3000, "重命名弹窗");
      const renamePrefill = await evaluate(`document.getElementById("renameInput").value`);
      assert(renamePrefill === testVideoName, `重命名弹窗未预填当前名称：${renamePrefill}`);
      await evaluate(`(() => { const i = document.getElementById("renameInput"); i.value = "   "; document.querySelector('[data-act="modal-confirm"]').click(); })()`);
      const emptyErr = await waitFor(async () => {
        const txt = await evaluate(`document.getElementById("modalError")?.innerText || ""`);
        return txt.includes("不能为空") ? txt : null;
      }, 3000, "重命名空名校验");
      assert(emptyErr.includes("不能为空"), "重命名空名校验提示缺失");
      // 重命名后端 500：弹窗内展示可读错误，卡片名称保持不变
      const renameErrMock = addMock({
        method: "PATCH",
        path: `/api/videos/${testVideoId}`,
        status: 500,
        body: { detail: "视频名称保存失败（模拟服务端异常），请稍后重试" },
      });
      await evaluate(`(() => { const i = document.getElementById("renameInput"); i.value = "应失败的名称.mp4"; document.querySelector('[data-act="modal-confirm"]').click(); })()`);
      const renameErrText = await waitFor(async () => {
        const txt = await evaluate(`document.getElementById("modalError")?.innerText || ""`);
        return txt.includes("视频名称保存失败") ? txt : null;
      }, 3000, "重命名错误提示");
      assert(renameErrText.includes("请稍后重试"), "重命名错误未展示后端可读信息");
      assert((await evaluate(`document.querySelector('.vcard[data-video-id="${testVideoId}"] .vtitle .name')?.textContent`)) === testVideoName, "重命名失败后卡片名称不应改变");
      removeMock(renameErrMock);
      const xssName = `<img src=x onerror="window.__xss=1">`;
      await evaluate(`(() => { const i = document.getElementById("renameInput"); i.value = ${JSON.stringify(xssName)}; document.querySelector('[data-act="modal-confirm"]').click(); })()`);
      await waitFor(async () => (await evaluate(`document.getElementById("modalRoot").innerHTML.trim() === ""`)) === true, 5000, "重命名提交关闭弹窗");
      await waitFor(async () => (await evaluate(`document.querySelector('.vcard[data-video-id="${testVideoId}"] .vtitle .name')?.textContent`)) === xssName, 5000, "卡片名称同步");
      const xssCheck = await evaluate(`(() => ({ flag: window.__xss || 0, injected: document.querySelectorAll('#libraryGrid img[src="x"], #overviewVideos img[src="x"]').length, cardHtml: document.querySelector('.vcard[data-video-id="${testVideoId}"] .vtitle .name')?.innerHTML || "" }))()`);
      assert(xssCheck.flag === 0 && xssCheck.injected === 0, `XSS 未转义：${JSON.stringify(xssCheck)}`);
      assert(xssCheck.cardHtml.includes("&lt;img"), "XSS 名称未以 HTML 转义显示");
      const serverAfterXss = await apiJson(`/api/videos/${testVideoId}`);
      assert(serverAfterXss.video.original_name === xssName, "重命名后后端名称不一致");
      await evaluate(`document.querySelector('.tab[data-go="overview"]').click();`);
      await sleep(200);
      const overviewXss = await evaluate(`document.querySelectorAll('#overviewVideos img[src="x"]').length + (window.__xss || 0)`);
      assert(overviewXss === 0, "概览最近视频存在 XSS");
      await evaluate(`document.querySelector('.tab[data-go="library"]').click();`);
      await sleep(200);

      // 卡片“详情”抽屉 → 抽屉内重命名，同步卡片/抽屉
      await evaluate(`document.querySelector('.vcard[data-video-id="${testVideoId}"] [data-act="video-detail"]').click();`);
      await waitFor(async () => (await evaluate(`(() => { const d = document.getElementById("frameDrawer"); return !d.classList.contains("hidden") && d.querySelector(".drawer-head h3")?.textContent === ${JSON.stringify(xssName)}; })()`)) === true, 5000, "视频详情抽屉");
      const drawerHasActions = await evaluate(`(() => { const t = document.getElementById("frameDrawer").innerText; return t.includes("PATCH /api/videos/${testVideoId}") && t.includes("DELETE /api/videos/${testVideoId}") && t.includes("重命名") && t.includes("删除"); })()`);
      assert(drawerHasActions, "视频详情抽屉缺少重命名/删除真实接口说明");
      await evaluate(`document.querySelector('#frameDrawer [data-act="rename-video"]').click();`);
      await waitFor(async () => (await evaluate(`Boolean(document.getElementById("renameInput"))`)) === true, 3000, "抽屉重命名弹窗");
      const safeName = `已重命名_浏览器测试_${stamp}.mp4`;
      await evaluate(`(() => { const i = document.getElementById("renameInput"); i.value = ${JSON.stringify(safeName)}; document.querySelector('[data-act="modal-confirm"]').click(); })()`);
      await waitFor(async () => (await evaluate(`document.getElementById("modalRoot").innerHTML.trim() === "" && document.querySelector('#frameDrawer .drawer-head h3')?.textContent === ${JSON.stringify(safeName)} && document.querySelector('.vcard[data-video-id="${testVideoId}"] .vtitle .name')?.textContent === ${JSON.stringify(safeName)}`)) === true, 7000, "抽屉/卡片重命名同步");
      await evaluate(`document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));`);
      await waitFor(async () => (await evaluate(`document.getElementById("frameDrawer").classList.contains("hidden")`)) === true, 3000, "Esc 关闭抽屉");

      // 删除弹窗：取消不发请求；确认后真正删除并刷新存储
      const storageBeforeDelete = await apiJson("/api/storage");
      const videoBeforeDelete = await apiJson(`/api/videos/${testVideoId}`);
      const cardCountBeforeDelete = Number((await apiJson("/api/videos?limit=1&offset=0")).total || 0);
      await evaluate(`document.querySelector('.vcard[data-video-id="${testVideoId}"] [data-act="card-menu"]').click();`);
      await waitFor(async () => (await evaluate(`Boolean(document.querySelector(".vcard.menu-open .menu"))`)) === true, 3000, "打开菜单准备删除");
      await evaluate(`document.querySelector('.vcard.menu-open .menu [data-act="delete-video"]').click();`);
      const deleteModalText = await waitFor(async () => {
        const txt = await evaluate(`document.querySelector("#modalRoot .modal")?.innerText || ""`);
        return txt.includes("不可恢复") ? txt : null;
      }, 3000, "删除确认弹窗");
      assert(deleteModalText.includes(`#${testVideoId}`) && deleteModalText.includes(safeName), "删除弹窗缺少 ID/名称");
      assert(deleteModalText.includes("源文件") && deleteModalText.includes("占用空间"), "删除弹窗缺少源文件状态/占用空间说明");
      await evaluate(`document.querySelector('#modalRoot [data-act="modal-cancel"]').click();`);
      await waitFor(async () => (await evaluate(`document.getElementById("modalRoot").innerHTML.trim() === ""`)) === true, 3000, "取消删除关闭弹窗");
      assert((await apiJson(`/api/videos/${testVideoId}`)).video.id === testVideoId, "取消删除不应请求后端");
      await evaluate(`document.querySelector('.vcard[data-video-id="${testVideoId}"] [data-act="card-menu"]').click();`);
      await waitFor(async () => (await evaluate(`Boolean(document.querySelector(".vcard.menu-open .menu"))`)) === true, 3000, "再次打开菜单");
      await evaluate(`document.querySelector('.vcard.menu-open .menu [data-act="delete-video"]').click();`);
      await waitFor(async () => (await evaluate(`Boolean(document.querySelector('#modalRoot [data-act="modal-confirm"]'))`)) === true, 3000, "再次打开删除确认");
      // 删除错误场景：409 任务进行中 / 500 文件删除失败 / 网络不可达，弹窗保留并显示可读中文错误
      const delete409Mock = addMock({
        method: "DELETE",
        path: `/api/videos/${testVideoId}`,
        status: 409,
        body: { detail: "视频正在分析中，请等待分析结束后再删除" },
      });
      await evaluate(`document.querySelector('#modalRoot [data-act="modal-confirm"]').click();`);
      const del409Text = await waitFor(async () => {
        const txt = await evaluate(`document.getElementById("modalError")?.innerText || ""`);
        return txt.includes("正在分析中") ? txt : null;
      }, 3000, "删除 409 提示");
      assert(del409Text.includes("等待分析结束后再删除"), `删除 409 提示不完整：${del409Text}`);
      assert((await evaluate(`Boolean(document.querySelector('#modalRoot .modal'))`)) === true, "删除 409 应保留弹窗供重试");
      assert((await evaluate(`Boolean(document.querySelector('.vcard[data-video-id="${testVideoId}"]'))`)) === true, "删除 409 后卡片不应消失");
      assert((await evaluate(`Array.from(document.querySelectorAll('#toasts .toast')).some((t) => t.textContent.includes('删除视频失败'))`)) === true, "删除 409 缺少 toast 提示");
      const delete409Shot = await send("Page.captureScreenshot", { format: "png" });
      writeFileSync(join(dirname(SCREENSHOT_PATH), "delete-error-409.png"), Buffer.from(delete409Shot.data, "base64"));
      removeMock(delete409Mock);

      const delete500Mock = addMock({
        method: "DELETE",
        path: `/api/videos/${testVideoId}`,
        status: 500,
        body: { detail: "视频文件正在被其它程序占用，无法删除；未修改任何数据，请关闭占用程序后重试" },
      });
      await evaluate(`document.querySelector('#modalRoot [data-act="modal-confirm"]').click();`);
      const del500Text = await waitFor(async () => {
        const txt = await evaluate(`document.getElementById("modalError")?.innerText || ""`);
        return txt.includes("占用") ? txt : null;
      }, 3000, "删除 500 提示");
      assert(del500Text.includes("未修改任何数据") && del500Text.includes("重试"), `删除 500 提示不完整：${del500Text}`);
      removeMock(delete500Mock);

      const deleteNetMock = addMock({
        method: "DELETE",
        path: `/api/videos/${testVideoId}`,
        fail: true,
        errorReason: "ConnectionRefused",
      });
      await evaluate(`document.querySelector('#modalRoot [data-act="modal-confirm"]').click();`);
      const delNetText = await waitFor(async () => {
        const txt = await evaluate(`document.getElementById("modalError")?.innerText || ""`);
        return txt.includes("无法连接本地服务") ? txt : null;
      }, 3000, "删除网络错误提示");
      assert(delNetText.includes("服务可能未启动") && delNetText.includes("常驻"), `删除网络错误提示不完整：${delNetText}`);
      removeMock(deleteNetMock);

      await evaluate(`document.querySelector('#modalRoot [data-act="modal-confirm"]').click();`);
      await waitFor(async () => (await evaluate(`document.getElementById("modalRoot").innerHTML.trim() === ""`)) === true, 8000, "确认删除关闭弹窗");
      await waitFor(async () => {
        const r = await apiFetch(`/api/videos/${testVideoId}`);
        return r.status === 404;
      }, 8000, "删除后 API 404");
      createdIds.splice(createdIds.indexOf(testVideoId), 1);
      await waitFor(async () => (await evaluate(`document.querySelectorAll('#libraryGrid .vcard[data-video-id="${testVideoId}"]').length`)) === 0, 8000, "删除后卡片移除");
      await evaluate(`document.querySelector('.tab[data-go="overview"]').click();`);
      const storageRefreshed = await waitFor(async () => {
        const st = await apiJson("/api/storage");
        const uiText = await evaluate(`document.getElementById("overviewStorage")?.innerText || ""`);
        if (uiText.includes(`源视频文件 ${st.video_files} 个`) && uiText.includes("已用")) return { st, ui: uiText };
        return null;
      }, 8000, "删除后概览存储刷新");
      const listRefreshState = await evaluate(`(() => { document.querySelector('.tab[data-go="library"]').click(); return { cards: document.querySelectorAll("#libraryGrid .vcard").length, lib: document.getElementById("libraryCount")?.textContent || "" }; })()`);
      assert(listRefreshState.lib.includes("个视频") && listRefreshState.cards >= 1, `删除后视频库列表未刷新：${JSON.stringify(listRefreshState)}`);
      const storageAfterDelete = storageRefreshed.st;
      if (videoBeforeDelete.video.file_available) {
        assert(storageAfterDelete.video_files <= storageBeforeDelete.video_files - 1 || storageAfterDelete.used_bytes <= storageBeforeDelete.used_bytes - Number(videoBeforeDelete.video.size_bytes || 0), `删除后存储统计未扣减：${JSON.stringify(storageBeforeDelete)} → ${JSON.stringify(storageAfterDelete)}`);
        assert(storageAfterDelete.used_bytes <= storageBeforeDelete.used_bytes, "删除后 used_bytes 不应增加");
      } else {
        assert(storageAfterDelete.video_files <= storageBeforeDelete.video_files, "删除后 video_files 不应增加");
        assert(storageAfterDelete.used_bytes <= storageBeforeDelete.used_bytes, "删除后 used_bytes 不应增加");
      }
      const storageUiText = storageRefreshed.ui;
      assert(storageUiText.includes("源视频文件") && storageUiText.includes("已用"), `删除后概览存储卡未刷新：${storageUiText}`);
      assert(storageUiText.includes(`源视频文件 ${storageAfterDelete.video_files} 个`), `概览存储卡源视频文件数未同步：${storageUiText} vs ${storageAfterDelete.video_files}`);
      const totalAfter = Number((await apiJson("/api/videos?limit=1&offset=0")).total || 0);
      assert(totalAfter >= cardCountBeforeDelete - 1 && (await apiFetch(`/api/videos/${testVideoId}`)).status === 404, `删除后视频总数异常：${cardCountBeforeDelete} → ${totalAfter}`);
      await evaluate(`(() => { const el = document.getElementById("libSearch"); el.value = ""; el.dispatchEvent(new Event("input", { bubbles: true })); })()`);
      await waitFor(async () => (await evaluate(`document.querySelectorAll("#libraryGrid .vcard").length`)) >= Math.max(1, expectedCards - 1), 7000, "清空搜索后视频库同步");

      // 失效卡片：另一页面/接口已删除后，前端 DELETE 收到 404 仍应清理卡片并刷新
      const staleUpload = await uploadSample(samplePath, `ui_stale_${stamp}.mp4`);
      const staleId = staleUpload.video.id;
      createdIds.push(staleId);
      await evaluate(`document.querySelector('[data-act="refresh"]').click();`);
      await waitFor(async () => (await evaluate(`Boolean(document.querySelector('.vcard[data-video-id="${staleId}"]'))`)) === true, 8000, "等待失效测试卡片出现");
      mockFailedUrls.push(`${BASE_URL}/api/videos/${staleId}`);
      await apiJson(`/api/videos/${staleId}`, { method: "DELETE" });
      createdIds.splice(createdIds.indexOf(staleId), 1);
      await evaluate(`document.querySelector('.vcard[data-video-id="${staleId}"] [data-act="card-menu"]').click();`);
      await waitFor(async () => (await evaluate(`Boolean(document.querySelector(".vcard.menu-open .menu"))`)) === true, 3000, "失效卡片菜单");
      await evaluate(`document.querySelector('.vcard.menu-open .menu [data-act="delete-video"]').click();`);
      await waitFor(async () => (await evaluate(`Boolean(document.querySelector('#modalRoot [data-act="modal-confirm"]'))`)) === true, 3000, "失效卡片删除确认");
      await evaluate(`document.querySelector('#modalRoot [data-act="modal-confirm"]').click();`);
      await waitFor(async () => (await evaluate(`document.getElementById("modalRoot").innerHTML.trim() === ""`)) === true, 5000, "失效卡片 404 关闭弹窗");
      await waitFor(async () => (await evaluate(`document.querySelectorAll('#libraryGrid .vcard[data-video-id="${staleId}"]').length`)) === 0, 8000, "失效卡片 404 后移除");
      const staleToast = await evaluate(`Array.from(document.querySelectorAll('#toasts .toast')).some((t) => t.textContent.includes('已不存在'))`);
      assert(staleToast === true, "失效卡片 404 缺少可读提示");

      // 3) 检测结果：摘要/筛选/分页/帧抽屉
      await evaluate(`document.querySelector('.tab[data-go="results"]').click();`);
      const analyzedId = analyzedVideo ? String(analyzedVideo.id) : "";
      assert(Boolean(analyzedId), "缺少可用的已分析视频");
      await waitFor(async () => (await evaluate(`Boolean(document.querySelector('#resultVideoSelect option[value="${analyzedId}"]'))`)) === true, 8000, "结果视频下拉");
      await evaluate(`(() => { const s = document.getElementById("resultVideoSelect"); s.value = "${analyzedId}"; s.dispatchEvent(new Event("change", { bubbles: true })); })()`);
      await waitFor(async () => {
        return await evaluate(`(() => { const meta = document.getElementById("resultMeta")?.innerText || ""; return meta.includes("视频 #${analyzedId}") && (document.querySelectorAll("#framesGrid .tl-item").length > 0 || !document.getElementById("resultsEmpty").classList.contains("hidden")); })()`);
      }, 10000, "检测结果加载");
      const resultState = await evaluate(`(() => {
        const normalize = (t) => (t || "").replace(/\\s+/g, " ").trim();
        return {
          summary: normalize(document.getElementById("resultSummaryBody")?.innerText),
          count: normalize(document.getElementById("resultsCount")?.innerText),
          items: document.querySelectorAll("#framesGrid .tl-item").length,
          pagerButtons: Array.from(document.querySelectorAll("#pagination .pager button[data-act='page']")).map((b) => b.textContent),
          exportNote: normalize(document.querySelector("#view-results .filter-summary .hint")?.innerText),
          pageInfo: normalize(document.getElementById("pagination")?.innerText),
        };
      })()`);
      assert(resultState.summary.includes("抽帧总数") && resultState.summary.includes("检出人形帧") && resultState.summary.includes("检测框总数"), "结果摘要缺少关键指标");
      assert(resultState.summary.includes("IoU") && resultState.summary.includes("最大帧数"), "结果摘要缺少分析配置");
      assert(resultState.exportNote.includes("整次分析"), "结果页缺少导出语义说明");
      assert(resultState.items >= 1 && resultState.items <= 6, `每页应最多 6 帧，实际 ${resultState.items}`);
      const totalFrames = Number(String(resultState.count).match(/\/\s*(\d+)\s*帧/)?.[1] || 0);
      if (totalFrames > 6) {
        assert(resultState.items === 6, `总帧数 ${totalFrames} 超过每页 6 帧时本页应 6 帧，实际 ${resultState.items}`);
        const beforePage = resultState.count;
        await evaluate(`document.querySelector('#pagination [data-act="page"][data-page="2"]').click();`);
        await waitFor(async () => {
          const c = await evaluate(`document.getElementById("resultsCount").innerText.replace(/\\s+/g, " ")`);
          return c !== beforePage && c.includes("第 2");
        }, 3000, "翻页到第 2 页");
        const page2Items = await evaluate(`document.querySelectorAll("#framesGrid .tl-item").length`);
        assert(page2Items >= 1 && page2Items <= 6, "第 2 页帧数异常");
      }
      // 仅有人形 / 最低置信度 / 时间筛选 / 重置
      await evaluate(`(() => { const el = document.getElementById("fltOnlyPerson"); el.checked = true; el.dispatchEvent(new Event("change", { bubbles: true })); })()`);
      await sleep(150);
      const onlyPersonCount = await evaluate(`document.getElementById("resultsCount").innerText.replace(/\\s+/g, " ")`);
      assert(onlyPersonCount.includes("命中"), "仅有人形筛选后计数缺失");
      await evaluate(`document.querySelector('[data-act="flt-reset"]').click();`);
      await sleep(150);
      await evaluate(`(() => { const el = document.getElementById("fltMinConf"); el.value = "0.7"; el.dispatchEvent(new Event("change", { bubbles: true })); })()`);
      await sleep(150);
      const minConfCount = await evaluate(`document.getElementById("resultsCount").innerText.replace(/\\s+/g, " ")`);
      assert(minConfCount.includes("命中"), "最低置信度筛选后计数缺失");
      await evaluate(`document.querySelector('[data-act="flt-reset"]').click();`);
      await sleep(150);
      await evaluate(`(() => { const el = document.getElementById("fltTimeStart"); el.value = "99999"; el.dispatchEvent(new Event("input", { bubbles: true })); })()`);
      await waitFor(async () => (await evaluate(`!document.getElementById("resultsEmpty").classList.contains("hidden")`)) === true, 3000, "时间筛选空结果");
      await evaluate(`document.querySelector('[data-act="flt-reset"]').click();`);
      await sleep(200);
      // 摘要折叠
      await evaluate(`document.getElementById("summaryToggle").click();`);
      await sleep(100);
      assert((await evaluate(`document.getElementById("resultSummaryBody").classList.contains("hidden")`)) === true, "摘要折叠失败");
      await evaluate(`document.getElementById("summaryToggle").click();`);
      await sleep(100);
      // 帧详情抽屉 + 上一帧/下一帧
      await waitFor(async () => (await evaluate(`document.querySelectorAll("#framesGrid .tl-item [data-act='open-frame']").length`)) > 0, 5000, "帧卡片存在");
      const firstFrameIdx = await evaluate(`document.querySelector("#framesGrid .tl-item").dataset.frameIndex`);
      await evaluate(`document.querySelector('#framesGrid .tl-item [data-act="open-frame"]').click();`);
      await waitFor(async () => (await evaluate(`(() => { const d = document.getElementById("frameDrawer"); return !d.classList.contains("hidden") && d.querySelector(".drawer-head h3")?.textContent.includes("帧 #"); })()`)) === true, 5000, "帧详情抽屉");
      const drawerFrameTitle = await evaluate(`document.querySelector('#frameDrawer .drawer-head h3').textContent`);
      assert(drawerFrameTitle.includes(`帧 #${firstFrameIdx}`), `帧抽屉帧号错误：${drawerFrameTitle}`);
      const frameDrawerInfo = await evaluate(`(() => { const d = document.getElementById("frameDrawer"); return { text: d.innerText, img: Boolean(d.querySelector(".drawer-media img")), table: Boolean(d.querySelector(".det-table")) }; })()`);
      assert(frameDrawerInfo.img && frameDrawerInfo.table, "帧抽屉缺少标注图或检测框表格");
      const nextDisabled = await evaluate(`document.querySelector('#frameDrawer [data-act="drawer-next"]')?.disabled ?? true`);
      if (totalFrames > 1 && !nextDisabled) {
        await evaluate(`document.querySelector('#frameDrawer [data-act="drawer-next"]').click();`);
        await waitFor(async () => (await evaluate(`document.querySelector('#frameDrawer .drawer-head h3').textContent`)) !== drawerFrameTitle, 3000, "下一帧切换");
        await evaluate(`document.querySelector('#frameDrawer [data-act="drawer-prev"]').click();`);
        await waitFor(async () => (await evaluate(`document.querySelector('#frameDrawer .drawer-head h3').textContent`)) === drawerFrameTitle, 3000, "上一帧切换");
      }
      await evaluate(`document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));`);
      await waitFor(async () => (await evaluate(`document.getElementById("frameDrawer").classList.contains("hidden")`)) === true, 3000, "Esc 关闭帧抽屉");

      // 3.5) NVR 录像：仅恢复显示时验证页面流程
      let nvrFlow = null;
      if (!legacyVisible) {
        nvrFlow = { mode: "hidden", hiddenViews };
      } else if (REAL_NVR) {
        await evaluate(`document.querySelector('.tab[data-go="nvr"]').click();`);
        await waitFor(async () => (await evaluate(`document.getElementById("nvrChannel")?.options.length || 0`)) >= 2, 10000, "NVR 真实通道列表");
        const realRecords = await apiJson("/api/gb28181/channels/34020000001310000001/records?start=" +
          encodeURIComponent(new Date(Date.now() - 24 * 3600 * 1000).toISOString()) +
          "&end=" + encodeURIComponent(new Date().toISOString()));
        assert(realRecords.records.length > 0, "真实 NVR 录像查询无记录，无法验证页面拉取流程");
        const latest = realRecords.records.map((r) => ({ ...r, endMs: Date.parse(r.end_time), startMs: Date.parse(r.start_time) })).sort((a, b) => b.endMs - a.endMs)[0];
        const winEnd = new Date(Math.min(latest.endMs, Date.now()) - 2000);
        const winStart = new Date(Math.max(latest.startMs, winEnd.getTime() - 10000));
        const localInput = (d) => {
          const p = (n) => String(n).padStart(2, "0");
          return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
        };
        await evaluate(`(() => {
          const ch = document.getElementById("nvrChannel"); ch.value = "34020000001310000001";
          document.getElementById("nvrStart").value = ${JSON.stringify(localInput(winStart))};
          document.getElementById("nvrEnd").value = ${JSON.stringify(localInput(winEnd))};
          document.getElementById("nvrMode").value = "playback";
          document.getElementById("nvrAutoAnalyze").checked = false;
          document.getElementById("nvrQuery").click();
        })()`);
        await waitFor(async () => (await evaluate(`Boolean(document.querySelector('#nvrRecordsBody [data-act="nvr-fetch"]'))`)) === true, 20000, "真实 NVR 窗口录像查询");
        const realQueryShot = await send("Page.captureScreenshot", { format: "png" });
        writeFileSync(join(dirname(SCREENSHOT_PATH), "nvr-real-records.png"), Buffer.from(realQueryShot.data, "base64"));
        await evaluate(`document.querySelector('#nvrRecordsBody [data-act="nvr-fetch"]').click();`);
        await waitFor(async () => {
          const txt = await evaluate(`document.getElementById("nvrResult")?.innerText || ""`);
          return txt.includes("NVR 历史录像回放完成") || txt.includes("NVR 历史录像回放失败") || txt.includes("提交 NVR 历史录像拉取失败");
        }, 150000, "真实 NVR 页面拉取任务结束");
        const realNvrText = await evaluate(`document.getElementById("nvrResult")?.innerText || ""`);
        assert(realNvrText.includes("NVR 历史录像回放完成"), `真实 NVR 页面拉取失败：${realNvrText.slice(0, 300)}`);
        const latestTasks = await apiJson("/api/tasks?type=gb28181_history&limit=1");
        const realTaskId = latestTasks.items[0]?.id;
        const realTask = await apiJson(`/api/tasks/${encodeURIComponent(realTaskId)}`);
        const realVideos = (realTask.result && realTask.result.videos) || [];
        const realVideoId = realVideos[0] && realVideos[0].video_id;
        assert(Boolean(realVideoId), "真实 NVR 拉取成功但未返回视频 ID");
        await evaluate(`document.querySelector('.tab[data-go="library"]').click();`);
        await waitFor(async () => {
          return (await evaluate(`(() => { const card = document.querySelector('.vcard[data-video-id="${realVideoId}"]'); const img = card && card.querySelector("img"); return Boolean(card) && (!img || img.complete); })()`)) === true;
        }, 10000, "真实 NVR 视频卡片出现");
        await sleep(500);
        const realNvrShot = await send("Page.captureScreenshot", { format: "png" });
        writeFileSync(join(dirname(SCREENSHOT_PATH), "nvr-real-success.png"), Buffer.from(realNvrShot.data, "base64"));
        const realDelete = await apiFetch(`/api/videos/${realVideoId}`, { method: "DELETE" });
        assert(realDelete.status === 200, `清理真实 NVR 测试视频失败：${realDelete.status}`);
        await evaluate(`document.querySelector('[data-act="refresh"]').click();`);
        await waitFor(async () => (await evaluate(`document.querySelectorAll('.vcard[data-video-id="${realVideoId}"]').length`)) === 0, 8000, "真实 NVR 测试视频卡片移除");
        nvrFlow = { mode: "real", taskId: realTaskId, videoId: realVideoId, text: realNvrText.slice(0, 200) };
      } else {
        await evaluate(`document.querySelector('.tab[data-go="nvr"]').click();`);
        await waitFor(async () => (await evaluate(`document.getElementById("nvrChannel")?.options.length || 0`)) >= 2, 5000, "NVR 通道下拉");
        // 上游/隧道不可用：502 提示包含 SSH 隧道/重连说明，展示手动兜底
        const nvrFailMock = addMock({
          method: "GET",
          pathRegex: /^\/api\/gb28181\/channels\/[^/]+\/records$/,
          status: 502,
          body: { detail: "连接 MiBeeNvr 失败（GET /api/gb28181/channels/34020000001310000001/records）：All connection attempts failed" },
        });
        await evaluate(`(() => { const ch = document.getElementById("nvrChannel"); ch.value = "34020000001310000001"; document.getElementById("nvrQuery").click(); })()`);
        const nvrErrText = await waitFor(async () => {
          const txt = await evaluate(`document.getElementById("nvrResult")?.innerText || ""`);
          return txt.includes("查询 NVR 已保存录像失败") ? txt : null;
        }, 5000, "NVR 502 错误提示");
        assert(nvrErrText.includes("SSH 隧道") && nvrErrText.includes("127.0.0.1:19090"), `NVR 上游不可用提示缺少隧道说明：${nvrErrText}`);
        assert((await evaluate(`!document.getElementById("nvrFallback").classList.contains("hidden") && document.getElementById("nvrFallback").innerText.includes("导入")`)) === true, "NVR 失败未展示手动兜底");
        removeMock(nvrFailMock);
        const nvrErrShot = await send("Page.captureScreenshot", { format: "png" });
        writeFileSync(join(dirname(SCREENSHOT_PATH), "nvr-error.png"), Buffer.from(nvrErrShot.data, "base64"));

        // 查询成功（Mock 录像索引）→ 列表展示
        const nvrRecordsMock = addMock({
          method: "GET",
          pathRegex: /^\/api\/gb28181\/channels\/[^/]+\/records$/,
          status: 200,
          body: {
            channel_id: "34020000001310000001",
            channel_name: "Mock成品仓2",
            start: "2026-12-28T03:00:00Z",
            end: "2026-12-28T03:10:00Z",
            count: 1,
            records: [{ name: "NVR", start_time: "2026-12-28T03:01:00Z", end_time: "2026-12-28T03:02:00Z", duration_sec: 60.0 }],
          },
        });
        await evaluate(`document.getElementById("nvrQuery").click();`);
        const nvrOkText = await waitFor(async () => {
          const txt = await evaluate(`document.getElementById("nvrResult")?.innerText || ""`);
          return txt.includes("查询成功") ? txt : null;
        }, 5000, "NVR 查询成功提示");
        assert(nvrOkText.includes("1 段"), `NVR 查询成功文案异常：${nvrOkText}`);
        assert((await evaluate(`document.getElementById("nvrRecordsBody").innerText.includes("拉取并分析")`)) === true, "NVR 查询结果未渲染拉取按钮");
        removeMock(nvrRecordsMock);
        const nvrRecordsShot = await send("Page.captureScreenshot", { format: "png" });
        writeFileSync(join(dirname(SCREENSHOT_PATH), "nvr-records.png"), Buffer.from(nvrRecordsShot.data, "base64"));

        // 拉取并分析（Mock 任务成功）→ 校验前端提交参数与完成文案
        const mockTaskId = "mocknvr1234567890abcdef";
        const nvrFetchMock = addMock({
          method: "POST",
          pathRegex: /^\/api\/gb28181\/channels\/[^/]+\/records\/fetch$/,
          status: 202,
          body: { task: { id: mockTaskId, type: "gb28181_history", status: "running" }, task_id: mockTaskId, status: "running" },
        });
        const nvrTaskMock = addMock({
          method: "GET",
          path: `/api/tasks/${mockTaskId}`,
          status: 200,
          body: {
            id: mockTaskId, type: "gb28181_history", status: "succeeded", progress: 100,
            message: "NVR 历史录像拉取并导入完成（未自动分析）",
            result: { channel_id: "34020000001310000001", mode: "playback", fetch_start: "2026-12-28T03:01:00Z", fetch_end: "2026-12-28T03:02:00Z", videos: [{ video_id: 99999, analysis_id: null }], errors: [] },
            error: null, video_id: null, created_at: "2026-12-28T03:00:00Z", started_at: "2026-12-28T03:00:01Z", finished_at: "2026-12-28T03:00:05Z",
          },
        });
        await evaluate(`(() => {
          document.getElementById("nvrAutoAnalyze").checked = false;
          document.getElementById("nvrMode").value = "playback";
          document.querySelector('#nvrRecordsBody [data-act="nvr-fetch"]').click();
        })()`);
        const nvrDoneText = await waitFor(async () => {
          const txt = await evaluate(`document.getElementById("nvrResult")?.innerText || ""`);
          return txt.includes("NVR 历史录像回放完成") && txt.includes("视频 #99999 已导入") ? txt : null;
        }, 10000, "NVR 拉取完成提示");
        assert(nvrDoneText.includes("生成 1 个视频片段"), `NVR 拉取完成文案异常：${nvrDoneText}`);
        const fetchPost = apiPostBodies.slice().reverse().find((b) => b.url.includes("/records/fetch"));
        assert(Boolean(fetchPost), "NVR 拉取未发送 POST /records/fetch 请求");
        const fetchPayload = JSON.parse(fetchPost.postData || "{}");
        assert(fetchPayload.mode === "playback" && fetchPayload.auto_analyze === false, `NVR 拉取请求参数异常：${fetchPost.postData}`);
        assert(fetchPayload.start === "2026-12-28T03:01:00.000Z" && fetchPayload.end === "2026-12-28T03:02:00.000Z", `NVR 拉取时间交集/ISO 参数异常：${fetchPost.postData}`);
        removeMock(nvrFetchMock);
        removeMock(nvrTaskMock);
        const nvrDoneShot = await send("Page.captureScreenshot", { format: "png" });
        writeFileSync(join(dirname(SCREENSHOT_PATH), "nvr-success.png"), Buffer.from(nvrDoneShot.data, "base64"));
        nvrFlow = { mode: "mock", queryErrorText: nvrErrText.slice(0, 160), doneText: nvrDoneText.slice(0, 160), payload: fetchPayload };
      }

      // 4) 任务中心筛选存在且切换不报错
      await evaluate(`document.querySelector('.tab[data-go="tasks"]').click();`);
      await sleep(250);
      const filterValue = legacyVisible ? "nvr_download" : "dahua_download";
      await evaluate(`(() => { const s = document.getElementById("taskTypeFilter"); s.value = "${filterValue}"; s.dispatchEvent(new Event("change", { bubbles: true })); })()`);
      await sleep(150);
      assert((await evaluate(`document.getElementById("taskTypeFilter").value`)) === filterValue, "任务类型筛选未生效");
      await evaluate(`(() => { const s = document.getElementById("taskTypeFilter"); s.value = ""; s.dispatchEvent(new Event("change", { bubbles: true })); })()`);

      // 5) 自动轮询（无整页刷新、无重叠请求）
      await evaluate(`document.querySelector('.tab[data-go="overview"]').click();`);
      const videosRequestsBefore = apiVideoRequests.length;
      await evaluate(`window.__monitorSmokeAlive = "${Date.now()}";`);
      await waitFor(() => apiVideoRequests.length > videosRequestsBefore, 12000, "页面自动轮询 /api/videos");
      assert(Boolean(await evaluate("window.__monitorSmokeAlive || ''")), "等待自动轮询期间页面发生了整页刷新");
      const expectedNavigations = browserDidLogin ? 2 : 1;
      assert(mainDocumentNavigations === expectedNavigations, `主文档导航次数应为 ${expectedNavigations}，实际 ${mainDocumentNavigations}`);
      assert(maxConcurrentVideoRequests <= 1, `轮询 /api/videos 出现重叠请求（最大并发 ${maxConcurrentVideoRequests}）`);

      // 6) 移动端 390px：可见模块无页面横向溢出；视频卡片菜单完整可见
      await send("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 1, mobile: true });
      await sleep(300);
      const mobileOverflows = {};
      for (const view of visibleViews) {
        await evaluate(`document.querySelector('.tab[data-go="${view}"]').click();`);
        await sleep(220);
        mobileOverflows[view] = await evaluate(`document.documentElement.scrollWidth - window.innerWidth`);
      }
      for (const [view, overflow] of Object.entries(mobileOverflows)) {
        assert(overflow <= 1, `移动端 ${view} 存在横向溢出：${overflow}`);
      }
      const tabsScrollable = await evaluate(`(() => { const t = document.getElementById("mainTabs"); return t.scrollWidth > t.clientWidth + 5; })()`);
      assert(tabsScrollable, "窄屏模块标签应可横向滚动");
      await evaluate(`document.querySelector('.tab[data-go="library"]').click();`);
      await sleep(250);
      const mobileMenu = await waitFor(async () => {
        const raw = await evaluate(`(() => {
          const btn = document.querySelector("#libraryGrid [data-act='card-menu']");
          if (!btn) return { missing: true };
          if (document.querySelector(".vcard.menu-open")) document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
          return null;
        })()`);
        if (raw && raw.missing) return raw;
        await sleep(80);
        await evaluate(`document.querySelector("#libraryGrid [data-act='card-menu']").click();`);
        await sleep(150);
        return evaluate(`(() => {
          const menu = document.querySelector(".vcard.menu-open .menu");
          if (!menu) return null;
          const r = menu.getBoundingClientRect();
          return { left: r.left, top: r.top, right: r.right, bottom: r.bottom, vw: innerWidth, vh: innerHeight };
        })()`);
      }, 6000, "移动端卡片菜单");
      if (!mobileMenu.missing) {
        assert(mobileMenu.left >= -0.5 && mobileMenu.top >= -0.5 && mobileMenu.right <= mobileMenu.vw + 0.5 && mobileMenu.bottom <= mobileMenu.vh + 0.5, `移动端菜单越出视口：${JSON.stringify(mobileMenu)}`);
      } else {
        assert(expectedCards <= 0, "存在视频卡片但未找到移动端卡片菜单");
      }
      await evaluate(`document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));`);
      await send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 1400, deviceScaleFactor: 1, mobile: false });
      await sleep(250);
      await evaluate(`document.querySelector('.tab[data-go="overview"]').click();`);
      await sleep(200);

      // 7) 外部请求 / 错误 / 缓存头 / 磁盘一致
      const externalRequests = Array.from(new Set(allRequests.filter((url) => {
        if (!/^https?:/i.test(url)) return false;
        return !url.startsWith(BASE_URL);
      })));
      assert(externalRequests.length === 0, `存在外部请求：${externalRequests.join(", ")}`);
      assert(appScriptUrl.includes("/static/app.js?v="), `app.js 未带缓存破坏版本号：${appScriptUrl}`);
      assert(appScriptResponse && [200, 304].includes(appScriptResponse.status), `app.js HTTP 状态异常：${appScriptResponse && appScriptResponse.status}`);
      const indexCache = indexResponse?.headers?.["cache-control"] || indexResponse?.headers?.["Cache-Control"] || "";
      const appCache = appScriptResponse?.headers?.["cache-control"] || appScriptResponse?.headers?.["Cache-Control"] || "";
      assert(indexCache.includes("no-cache"), `首页缺少 Cache-Control: no-cache（${indexCache || "无"}）`);
      assert(appCache.includes("no-cache"), `app.js 缺少 Cache-Control: no-cache（${appCache || "无"}）`);
      const diskAppJs = readFileSync(join(REPO_ROOT, "app", "static", "app.js"));
      const servedAppJs = Buffer.from(await (await fetch(`${BASE_URL}${appScriptUrl.slice(BASE_URL.length)}`)).arrayBuffer());
      assert(sha256(diskAppJs) === sha256(servedAppJs), "页面请求到的 app.js 与磁盘文件不一致");
      assert(consoleErrors.length === 0, `存在 console error：${consoleErrors.join(" | ")}`);
      assert(pageErrors.length === 0, `存在 pageerror：${pageErrors.join(" | ")}`);
      const unexpectedLogErrors = logErrors.filter((entry) => !mockFailedUrls.some((url) => entry.includes(url)));
      assert(unexpectedLogErrors.length === 0, `存在资源加载错误：${unexpectedLogErrors.join(" | ")}`);

      const shot = await send("Page.captureScreenshot", { format: "png", captureBeyondViewport: true });
      writeFileSync(SCREENSHOT_PATH, Buffer.from(shot.data, "base64"));
      const report = {
        ok: failures.length === 0,
        url: `${BASE_URL}/`,
        testVideoId,
        analyzedVideoId: analyzedId,
        expectedCards,
        tabs: initial.tabs,
        overviewStorage: initial.overviewStorage,
        overviewHealth: initial.overviewHealth,
        menuRect,
        mobileMenu,
        mobileOverflows,
        nvrFlow,
        mockFailedUrls,
        unexpectedLogErrors,
        totalFrames,
        resultState,
        storageBeforeDelete,
        storageAfterDelete,
        externalRequests,
        appScriptUrl,
        appCacheControl: appCache,
        indexCacheControl: indexCache,
        apiVideoRequests: apiVideoRequests.length,
        maxConcurrentVideoRequests,
        mainDocumentNavigations,
        consoleErrors,
        pageErrors,
        logErrors,
        screenshot: SCREENSHOT_PATH,
        failures,
      };
      console.log(JSON.stringify(report, null, 2));
      if (failures.length) process.exitCode = 1;
    } finally {
      try { ws && ws.close(); } catch { /* ignore */ }
      try { chrome.kill(); } catch { /* ignore */ }
      await sleep(300);
      try { rmSync(profileDir, { recursive: true, force: true }); } catch { /* ignore */ }
    }
  } finally {
    for (const id of createdIds) {
      try { await apiFetch(`/api/videos/${id}`, { method: "DELETE" }); } catch { /* ignore */ }
    }
    try { rmSync(workDir, { recursive: true, force: true }); } catch { /* ignore */ }
  }
}

main().catch((err) => {
  console.error(`browser_smoke 失败：${err.stack || err.message || err}`);
  process.exitCode = 1;
});
