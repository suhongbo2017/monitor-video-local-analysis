/**
 * 真实 headless Chrome 前端回归脚本（无第三方依赖，Node >= 22 自带 WebSocket）。
 *
 * 运行命令（需要本机 127.0.0.1:8000 已启动包含当前代码的服务）：
 *   node tests/browser_smoke.mjs
 *   node tests/browser_smoke.mjs http://127.0.0.1:8000 D:/PI/imou-video/_tmp_verify/page-after.png
 *
 * 校验内容：
 *   1. 页面渲染 4 个视频卡片，id 4（clip_nvr_32s.mp4）已分析且结果按钮可用；
 *   2. 无需点击/手动刷新，页面自动展示 id 4 的检测汇总与帧列表；
 *   3. 页面打开后自动轮询 /api/videos（有 JS 存活标记、无整页刷新），且请求不重叠；
 *   4. 无 console error / pageerror / 资源加载失败；
 *   5. 页面引用的 app.js 带缓存破坏版本号，服务端返回 Cache-Control: no-cache，且内容与磁盘一致。
 * 任一项失败退出码为 1。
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
const EXPECTED_CARDS = 4;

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
  const chromePath = findChrome();
  const profileDir = mkdtempSync(join(tmpdir(), "imou-video-smoke-"));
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
    const requestUrls = new Map();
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
        requestUrls.set(requestId, request.url);
        if (request.url.includes("/api/videos?")) {
          apiVideoRequests.push({ url: request.url, at: Date.now() });
          activeVideoRequests.add(requestId);
          maxConcurrentVideoRequests = Math.max(maxConcurrentVideoRequests, activeVideoRequests.size);
        }
      } else if (method === "Network.loadingFinished" || method === "Network.loadingFailed") {
        activeVideoRequests.delete(params.requestId);
        requestUrls.delete(params.requestId);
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

    // 等待页面完成初始加载并自动展示已分析结果（不点击任何按钮、不手动刷新）
    const snapshot = await waitFor(async () => {
      const raw = await evaluate(`(() => {
        const normalize = (text) => (text || "").replace(/\\s+/g, " ").trim();
        const cards = Array.from(document.querySelectorAll("#videosGrid .video-card"));
        const card4 = cards.find((card) => card.dataset.videoId === "4");
        const resultsSection = document.getElementById("resultsSection");
        const resultsVisible = resultsSection && !resultsSection.classList.contains("hidden");
        if (cards.length !== ${EXPECTED_CARDS} || !card4 || !resultsVisible) return null;
        const title = normalize(document.getElementById("resultsTitle")?.textContent);
        const summary = normalize(document.getElementById("resultsSummary")?.innerText);
        const frameCards = document.querySelectorAll("#framesGrid .frame-card").length;
        if (!title.includes("clip_nvr_32s.mp4") || frameCards === 0) return null;
        const resultsButton = card4.querySelector('button[data-action="results"]');
        return {
          cards: cards.length,
          cardIds: cards.map((card) => card.dataset.videoId),
          card4Text: normalize(card4.innerText),
          resultsButtonDisabled: !resultsButton || resultsButton.disabled,
          resultsVisible: true,
          title,
          summary,
          frameCards,
          resultsHint: normalize(document.getElementById("resultsHint")?.textContent),
        };
      })()`);
      return raw || null;
    }, 15000, "视频卡片与 id 4 自动展示的检测结果");

    const failures = [];
    const assert = (condition, message) => {
      if (!condition) failures.push(message);
    };

    assert(snapshot.cards === EXPECTED_CARDS, `视频卡片数量应为 ${EXPECTED_CARDS}，实际 ${snapshot.cards}`);
    assert(snapshot.card4Text.includes("clip_nvr_32s.mp4"), "id 4 卡片缺少 clip_nvr_32s.mp4");
    assert(snapshot.card4Text.includes("已分析"), "id 4 卡片未显示已分析");
    assert(snapshot.card4Text.includes("检测到人形 32 / 32"), "id 4 卡片缺少 32/32 人形帧汇总");
    assert(snapshot.resultsButtonDisabled === false, "id 4 卡片“查看结果”按钮不可用");
    assert(snapshot.resultsVisible, "检测结果区域不可见（应自动展示）");
    assert(snapshot.title.includes("clip_nvr_32s.mp4"), `检测结果标题错误：${snapshot.title}`);
    assert(snapshot.summary.includes("抽帧总数 32"), `检测结果缺少抽帧总数 32：${snapshot.summary}`);
    assert(snapshot.summary.includes("检测到人形的帧 32"), `检测结果缺少人形帧 32：${snapshot.summary}`);
    assert(snapshot.summary.includes("检测框总数 54"), `检测结果缺少检测框总数 54：${snapshot.summary}`);
    assert(snapshot.summary.includes("单帧最大人数 2"), `检测结果缺少单帧最大人数 2：${snapshot.summary}`);
    assert(snapshot.frameCards > 0, "检测帧网格为空");

    // 证明自动轮询：设置 JS 标记后等待至少一次新的 /api/videos 请求，且未发生整页刷新
    const videosRequestsBefore = apiVideoRequests.length;
    await evaluate(`window.__imouSmokeAlive = "${Date.now()}";`);
    await waitFor(
      () => apiVideoRequests.length > videosRequestsBefore,
      10000,
      "页面自动轮询 /api/videos"
    );
    const markerAlive = await evaluate("window.__imouSmokeAlive || ''");
    assert(Boolean(markerAlive), "等待自动轮询期间页面发生了整页刷新");
    assert(mainDocumentNavigations === 1, `主文档导航次数应为 1，实际 ${mainDocumentNavigations}`);
    assert(maxConcurrentVideoRequests <= 1, `轮询 /api/videos 出现重叠请求（最大并发 ${maxConcurrentVideoRequests}）`);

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
      title: snapshot.title,
      frameCards: snapshot.frameCards,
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
