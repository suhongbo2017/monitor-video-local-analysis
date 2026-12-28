/**
 * 真实 headless Chrome 前端回归脚本（无第三方依赖，Node >= 22 自带 WebSocket）。
 *
 * 运行命令（需要本机 127.0.0.1:8000 已启动包含当前代码的服务）：
 *   node tests/browser_smoke.mjs
 *   node tests/browser_smoke.mjs http://127.0.0.1:8000 <截图输出路径.png>
 *
 * 校验内容：
 *   1. 页面渲染本地视频列表、GB28181 取流/录制区块与任务区块；
 *   2. 若存在已分析视频，无需点击/手动刷新，自动展示最新已分析视频的检测汇总与帧列表；
 *   3. 页面打开后自动轮询 /api/videos（有 JS 存活标记、无整页刷新），请求不重叠；
 *   4. 无 console error / pageerror / 资源加载失败；
 *   5. 页面引用的 app.js 带缓存破坏版本号，服务端返回 Cache-Control: no-cache，且内容与磁盘一致。
 */
import { spawn } from "node:child_process";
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

async function main() {
  const videosResp = await fetch(`${BASE_URL}/api/videos?limit=100&offset=0`);
  if (!videosResp.ok) throw new Error(`读取 /api/videos 失败：HTTP ${videosResp.status}`);
  const videosData = await videosResp.json();
  const expectedVideos = videosData.items || [];
  const analyzedVideo = expectedVideos.find(
    (video) => video.latest_analysis && video.latest_analysis.status === "succeeded"
  );
  const expectedCards = expectedVideos.length;

  const chromePath = findChrome();
  const profileDir = mkdtempSync(join(tmpdir(), "monitor-video-smoke-"));
  const chrome = spawn(
    chromePath,
    [
      "--headless=new",
      "--remote-debugging-port=0",
      `--user-data-dir=${profileDir}`,
      "--no-first-run",
      "--no-default-browser-check",
      "--disable-gpu",
      "--disable-dev-shm-usage",
      "--window-size=1440,1400",
      "--hide-scrollbars",
      "about:blank",
    ],
    { stdio: "ignore" }
  );

  let ws;
  try {
    const portFile = join(profileDir, "DevToolsActivePort");
    const port = await waitFor(() => {
      if (!existsSync(portFile)) return null;
      const first = readFileSync(portFile, "utf8").split(/\r?\n/)[0].trim();
      return first ? Number(first) : null;
    }, 15000, "Chrome DevTools 端口");
    const targets = await waitFor(async () => {
      const resp = await fetch(`http://127.0.0.1:${port}/json/list`);
      if (!resp.ok) return null;
      const list = await resp.json();
      return list.find((item) => item.type === "page") || null;
    }, 10000, "Chrome 页面 target");

    ws = new WebSocket(targets.webSocketDebuggerUrl);
    await new Promise((resolveOpen, rejectOpen) => {
      ws.onopen = resolveOpen;
      ws.onerror = () => rejectOpen(new Error("CDP WebSocket 连接失败"));
    });

    let seq = 0;
    const pending = new Map();
    const consoleErrors = [];
    const pageErrors = [];
    const logErrors = [];
    const apiVideoRequests = [];
    const activeVideoRequests = new Set();
    let maxConcurrentVideoRequests = 0;
    let mainDocumentNavigations = 0;
    let appScriptUrl = "";
    let appScriptResponse = null;
    let indexResponse = null;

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
        if (request.url.includes("/api/videos?")) {
          apiVideoRequests.push({ url: request.url, at: Date.now() });
          activeVideoRequests.add(requestId);
          maxConcurrentVideoRequests = Math.max(maxConcurrentVideoRequests, activeVideoRequests.size);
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
    await send("Emulation.setDeviceMetricsOverride", {
      width: 1440,
      height: 1400,
      deviceScaleFactor: 1,
      mobile: false,
    });

    await send("Page.navigate", { url: `${BASE_URL}/` });

    async function evaluate(expression) {
      const result = await send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
      if (result.exceptionDetails) {
        throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text || "evaluate failed");
      }
      return result.result.value;
    }

    const analyzedId = analyzedVideo ? String(analyzedVideo.id) : "";
    const analyzedName = analyzedVideo ? String(analyzedVideo.original_name) : "";

    const snapshot = await waitFor(async () => {
      const raw = await evaluate(`(() => {
        const normalize = (text) => (text || "").replace(/\\s+/g, " ").trim();
        const cards = Array.from(document.querySelectorAll("#videosGrid .video-card"));
        if (cards.length !== ${expectedCards}) return null;
        const gbCard = document.getElementById("gbCard");
        const gbChannel = document.getElementById("gbChannel");
        const gbCapture = document.getElementById("gbCapture");
        if (!gbCard || !gbChannel || !gbCapture) return null;
        const resultsSection = document.getElementById("resultsSection");
        const analyzedId = "${analyzedId}";
        const analyzedName = "${analyzedName.replace(/\\/g, "\\\\").replace(/"/g, '\\"')}";
        let resultsVisible = resultsSection && !resultsSection.classList.contains("hidden");
        let title = normalize(document.getElementById("resultsTitle")?.textContent);
        let summary = normalize(document.getElementById("resultsSummary")?.innerText);
        let frameCards = document.querySelectorAll("#framesGrid .frame-card").length;
        const gbConfigured = document.getElementById("gbConfigured");
        const gbConfiguredVisible = Boolean(gbConfigured && !gbConfigured.classList.contains("hidden"));
        const gbHint = normalize(document.getElementById("gbChannelsHint")?.textContent);
        const storageUsage = normalize(document.getElementById("storageUsage")?.textContent);
        const optionCount = gbChannel ? gbChannel.options.length : 0;
        if (gbConfiguredVisible && optionCount < 2 && !gbHint.includes("失败") && !gbHint.includes("0 个通道")) {
          return null;
        }
        const nvrBlock = document.getElementById("nvrHistoryBlock");
        const nvrStart = document.getElementById("nvrStart");
        const nvrEnd = document.getElementById("nvrEnd");
        const nvrQuery = document.getElementById("nvrQuery");
        const nvrMode = document.getElementById("nvrMode");
        const nvrFallback = document.getElementById("nvrFallback");
        if (!nvrBlock || !nvrStart || !nvrEnd || !nvrQuery || !nvrMode || !nvrFallback) return null;
        const activityCard = document.getElementById("activityCard");
        const actScan = document.getElementById("actScan");
        const actDlBtn = document.getElementById("actDlBtn");
        const actStart = document.getElementById("actStart");
        const actEnd = document.getElementById("actEnd");
        const actDlStart = document.getElementById("actDlStart");
        const actDlEnd = document.getElementById("actDlEnd");
        const actTrafficNote = normalize(document.getElementById("actTrafficNote")?.textContent);
        const actDlLimits = normalize(document.getElementById("actDlLimits")?.textContent);
        const actChannel = document.getElementById("actChannel");
        const actPlayer = document.getElementById("actPlayer");
        if (!activityCard || !actScan || !actDlBtn || !actStart || !actEnd || !actDlStart || !actDlEnd || !actTrafficNote || !actDlLimits || !actChannel || !actPlayer) return null;
        if (analyzedId) {
          const card = cards.find((item) => item.dataset.videoId === analyzedId);
          if (!card || !resultsVisible || !title.includes(analyzedName) || frameCards === 0) return null;
        }
        return {
          cards: cards.length,
          cardIds: cards.map((card) => card.dataset.videoId),
          resultsVisible: Boolean(resultsVisible),
          title,
          summary,
          frameCards,
          gbCardVisible: Boolean(gbCard && gbCard.offsetParent !== null),
          gbConfiguredVisible,
          gbChannelOptions: optionCount,
          gbChannelSample: gbChannel && gbChannel.options.length ? gbChannel.options[0].textContent : "",
          gbChannelsHint: gbHint,
          gbText: normalize(gbCard?.innerText).slice(0, 240),
          nvrBlockVisible: Boolean(nvrBlock && nvrBlock.offsetParent !== null),
          nvrStartValue: nvrStart?.value || "",
          nvrEndValue: nvrEnd?.value || "",
          nvrRangeHours: (() => {
            const start = Date.parse(nvrStart?.value || "");
            const end = Date.parse(nvrEnd?.value || "");
            return Number.isFinite(start) && Number.isFinite(end) ? (end - start) / 3600000 : null;
          })(),
          nvrModeValue: nvrMode?.value || "",
          nvrFallbackText: normalize(nvrFallback?.textContent),
          nvrFallbackGoImport: Boolean(document.getElementById("nvrGoImport")),
           nvrRecordsVisible: Boolean(!document.getElementById("nvrRecordsWrap")?.classList.contains("hidden")),
           storageUsage,
           activityVisible: Boolean(activityCard && activityCard.offsetParent !== null),
           actScanVisible: Boolean(actScan && actScan.offsetParent !== null),
           actTrafficNote,
           actDlLimits,
           actChannelOptions: actChannel ? actChannel.options.length : 0,
           actScanDisabled: Boolean(actScan && actScan.disabled),
           actPlayerControls: Boolean(actPlayer && actPlayer.controls),
           actProgressHidden: Boolean(document.getElementById("actProgressWrap")?.classList.contains("hidden")),
        };
      })()`);
      return raw || null;
    }, 15000, "页面渲染与自动展示检测结果");

    const failures = [];
    const assert = (condition, message) => {
      if (!condition) failures.push(message);
    };

    assert(snapshot.cards === expectedCards, `视频卡片数量应为 ${expectedCards}，实际 ${snapshot.cards}`);
     assert(snapshot.gbCardVisible, "GB28181 区块不可见");
    assert(snapshot.activityVisible, "人形活动索引/播放/下载区块不可见");
    assert(snapshot.actScanVisible, "活动扫描按钮不可见");
    assert(snapshot.actPlayerControls, "活动播放器 <video controls> 缺失");
    assert(
      snapshot.actTrafficNote.includes("不调用乐橙云") &&
        snapshot.actTrafficNote.includes("MiBeeNvr") &&
        snapshot.actTrafficNote.includes("47.116.199.150"),
      `活动区块流量说明不完整：${snapshot.actTrafficNote}`
    );
    assert(
      snapshot.actDlLimits.includes("10 分钟") &&
        snapshot.actDlLimits.includes("上限") &&
        snapshot.actDlLimits.includes("不转码"),
      `下载上限/不转码提示不完整：${snapshot.actDlLimits}`
    );
    if (snapshot.gbConfiguredVisible) {
      assert(snapshot.actChannelOptions >= 2, `活动区块通道下拉框未同步：${snapshot.actChannelOptions}`);
    }
     assert(
       snapshot.storageUsage && snapshot.storageUsage.includes("本地视频存储") && snapshot.storageUsage.includes("MB"),
       `页面未展示本地存储占用：${snapshot.storageUsage || "空"}`
     );
    assert(
      snapshot.gbChannelOptions >= (snapshot.gbConfiguredVisible ? 2 : 1),
      `GB28181 通道下拉框选项数量异常：${snapshot.gbChannelOptions}（${snapshot.gbChannelsHint}）`
    );
    if (snapshot.gbConfiguredVisible) {
      assert(snapshot.nvrBlockVisible, "NVR 已保存录像区块不可见");
      assert(
        snapshot.nvrRangeHours !== null && snapshot.nvrRangeHours > 23.9 && snapshot.nvrRangeHours < 24.1,
        `NVR 默认查询范围应约为近 24 小时，实际 ${snapshot.nvrRangeHours}`
      );
      assert(
        snapshot.nvrModeValue === "playback" || snapshot.nvrModeValue === "download",
        `NVR 拉取方式默认值异常：${snapshot.nvrModeValue}`
      );
      assert(
        snapshot.nvrFallbackText.includes("MiBeeNvr") &&
          snapshot.nvrFallbackText.includes("客户端") &&
          snapshot.nvrFallbackText.includes("导入本地视频"),
        `NVR 手动兜底说明不完整：${snapshot.nvrFallbackText}`
      );
      assert(snapshot.nvrFallbackGoImport, "NVR 兜底入口按钮缺失");
    }
    if (analyzedVideo) {
      assert(snapshot.resultsVisible, "检测结果区域不可见（应自动展示）");
      assert(snapshot.title.includes(analyzedName), `检测结果标题错误：${snapshot.title}`);
      assert(snapshot.frameCards > 0, "检测帧网格为空");
      assert(snapshot.summary.includes("抽帧总数"), "检测汇总缺少抽帧总数");
    }

    // 证明自动轮询：设置 JS 标记后等待至少一次新的 /api/videos 请求，且未发生整页刷新
    const videosRequestsBefore = apiVideoRequests.length;
    await evaluate(`window.__monitorSmokeAlive = "${Date.now()}";`);
    await waitFor(
      () => apiVideoRequests.length > videosRequestsBefore,
      10000,
      "页面自动轮询 /api/videos"
    );
    const markerAlive = await evaluate("window.__monitorSmokeAlive || ''");
    assert(Boolean(markerAlive), "等待自动轮询期间页面发生了整页刷新");
    assert(mainDocumentNavigations === 1, `主文档导航次数应为 1，实际 ${mainDocumentNavigations}`);
    assert(maxConcurrentVideoRequests <= 1, `轮询 /api/videos 出现重叠请求（最大并发 ${maxConcurrentVideoRequests}）`);

    // NVR 已保存录像查询交互（配置了 MiBeeNvr 时执行；只读查询，不触发拉取）
    let nvrQueryResult = null;
    if (snapshot.gbConfiguredVisible) {
      await evaluate(`document.getElementById("nvrQuery").click();`);
      nvrQueryResult = await waitFor(async () => {
        const raw = await evaluate(`(() => {
          const btn = document.getElementById("nvrQuery");
          if (!btn || btn.disabled) return null;
          const wrap = document.getElementById("nvrRecordsWrap");
          const result = document.getElementById("nvrResult");
          const rows = document.querySelectorAll("#nvrRecordsBody tr").length;
          const text = (result?.textContent || "").replace(/\\s+/g, " ").trim();
          const cls = result?.className || "";
          if (!text || cls.includes("hidden")) return null;
          return {
            recordsVisible: Boolean(wrap && !wrap.classList.contains("hidden")),
            rows,
            text,
            cls,
            fallbackVisible: Boolean(document.getElementById("nvrFallback") && !document.getElementById("nvrFallback").classList.contains("hidden")),
          };
        })()`);
        if (!raw) return null;
        if (raw.recordsVisible || raw.cls.includes("alert-error")) return raw;
        return null;
      }, 20000, "NVR 已保存录像查询");
      assert(
        nvrQueryResult.recordsVisible ||
          nvrQueryResult.cls.includes("alert-error"),
        `NVR 查询未展示结果或错误：${JSON.stringify(nvrQueryResult)}`
      );
      assert(
        nvrQueryResult.recordsVisible
          ? nvrQueryResult.rows > 0
          : nvrQueryResult.text.includes("查询 NVR 已保存录像失败") && nvrQueryResult.fallbackVisible,
        `NVR 查询结果异常：${JSON.stringify(nvrQueryResult)}`
      );
    }

    // 静态资源版本与缓存头
    assert(appScriptUrl.includes("/static/app.js?v="), `app.js 未带缓存破坏版本号：${appScriptUrl}`);
    assert(appScriptResponse && appScriptResponse.status === 200, "app.js HTTP 状态不是 200");
    const indexCacheControl = indexResponse?.headers?.["cache-control"] || indexResponse?.headers?.["Cache-Control"] || "";
    const appCacheControl = appScriptResponse?.headers?.["cache-control"] || appScriptResponse?.headers?.["Cache-Control"] || "";
    assert(indexCacheControl.includes("no-cache"), `首页缺少 Cache-Control: no-cache（实际：${indexCacheControl || "无"}）`);
    assert(appCacheControl.includes("no-cache"), `app.js 缺少 Cache-Control: no-cache（实际：${appCacheControl || "无"}）`);

    const diskAppJs = readFileSync(join(REPO_ROOT, "app", "static", "app.js"));
    const servedAppJs = Buffer.from(await (await fetch(`${BASE_URL}${appScriptUrl.slice(BASE_URL.length)}`)).arrayBuffer());
    assert(sha256(diskAppJs) === sha256(servedAppJs), "页面请求到的 app.js 与磁盘文件不一致");

    assert(consoleErrors.length === 0, `存在 console error：${consoleErrors.join(" | ")}`);
    assert(pageErrors.length === 0, `存在 pageerror：${pageErrors.join(" | ")}`);
    assert(logErrors.length === 0, `存在资源加载错误：${logErrors.join(" | ")}`);

    mkdirSync(dirname(SCREENSHOT_PATH), { recursive: true });
    const shot = await send("Page.captureScreenshot", { format: "png", captureBeyondViewport: true });
    writeFileSync(SCREENSHOT_PATH, Buffer.from(shot.data, "base64"));

    const report = {
      ok: failures.length === 0,
      url: `${BASE_URL}/`,
      cards: snapshot.cards,
      cardIds: snapshot.cardIds,
      analyzedId,
      title: snapshot.title,
      frameCards: snapshot.frameCards,
      gbChannelOptions: snapshot.gbChannelOptions,
      gbChannelSample: snapshot.gbChannelSample,
      gbChannelsHint: snapshot.gbChannelsHint,
      gbText: snapshot.gbText,
      nvrStartValue: snapshot.nvrStartValue,
      nvrEndValue: snapshot.nvrEndValue,
      nvrRangeHours: snapshot.nvrRangeHours,
       nvrQueryResult,
       storageUsage: snapshot.storageUsage,
       activityVisible: snapshot.activityVisible,
       actScanVisible: snapshot.actScanVisible,
       actTrafficNote: snapshot.actTrafficNote,
       actDlLimits: snapshot.actDlLimits,
       actChannelOptions: snapshot.actChannelOptions,
       appScriptUrl,
      appCacheControl,
      indexCacheControl,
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
    try {
      ws && ws.close();
    } catch {
      // ignore
    }
    try {
      chrome.kill();
    } catch {
      // ignore
    }
    await sleep(300);
    try {
      rmSync(profileDir, { recursive: true, force: true });
    } catch {
      // ignore
    }
  }
}

main().catch((err) => {
  console.error(`browser_smoke 失败：${err.stack || err.message || err}`);
  process.exitCode = 1;
});
