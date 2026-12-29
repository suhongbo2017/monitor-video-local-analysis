/**
 * 真实 headless Chrome 活动索引/播放/下载回归脚本（无第三方依赖，Node >= 22 自带 WebSocket）。
 *
 * 运行（需要本机 127.0.0.1:8000 服务已加载当前代码且 MiBeeNvr/SSH 隧道可用）：
 *   node tests/browser_activity.mjs <BASE_URL> <CHANNEL> <START_ISO> <END_ISO> <SCREENSHOT>
 *
 * 校验：
 *   1. 页面加载活动回放模块、通道下拉框、流量/上限提示；
 *   2. 页面发起真实短窗口扫描 → 显示进度 → 完成后显示活动时间段列表；
 *   3. 点击活动段“播放”→ 拉取原始 MP4 并加载 <video>（可播放，或 H.265 解码失败时明确中文提示 + 下载兜底）；
 *   4. 关闭播放器 → DELETE 清理临时播放文件（再次 GET 404）；
 *   5. 下载表单：超 10 分钟禁用并给出中文提示；合法短窗口 → 确认弹窗 → 任务 → 下载链接；DELETE 清理临时文件；
 *      全程视频库数量不变、不新增 videos 记录；
 *   6. 无 console error / pageerror / 资源加载错误；截图输出到指定路径。
 */
import { spawn } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";

const BASE_URL = (process.argv[2] || "http://127.0.0.1:8000").replace(/\/+$/, "");
const CHANNEL = process.argv[3] || "";
const START_ISO = process.argv[4] || "";
const END_ISO = process.argv[5] || "";
const SCREENSHOT_PATH = process.argv[6] || "";

if (!CHANNEL || !START_ISO || !END_ISO || !SCREENSHOT_PATH) {
  console.error("用法: node tests/browser_activity.mjs <BASE_URL> <CHANNEL> <START_ISO> <END_ISO> <SCREENSHOT>");
  process.exit(2);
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
    await sleep(150);
  }
  throw new Error(`等待超时：${label}${last instanceof Error ? `（${last.message}）` : ""}`);
}

async function main() {
  mkdirSync(dirname(SCREENSHOT_PATH), { recursive: true });
  const beforeVideos = await (await fetch(`${BASE_URL}/api/videos?limit=1&offset=0`)).json();
  const videosCountBefore = Number(beforeVideos.total || 0);
  const chromePath = findChrome();
  const profileDir = mkdtempSync(join(tmpdir(), "monitor-video-activity-"));
  const chrome = spawn(chromePath, [
    "--headless=new", "--remote-debugging-port=0", `--user-data-dir=${profileDir}`,
    "--no-first-run", "--no-default-browser-check", "--disable-gpu", "--disable-dev-shm-usage",
    "--window-size=1440,1600", "--hide-scrollbars", "about:blank",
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
      }
    };
    await send("Page.enable");
    await send("Runtime.enable");
    await send("Network.enable");
    await send("Log.enable");
    await send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 1600, deviceScaleFactor: 1, mobile: false });
    async function evaluate(expression) {
      const result = await send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
      if (result.exceptionDetails) {
        throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text || "evaluate failed");
      }
      return result.result.value;
    }
    async function screenshot(path) {
      mkdirSync(dirname(path), { recursive: true });
      const shot = await send("Page.captureScreenshot", { format: "png", captureBeyondViewport: true });
      writeFileSync(path, Buffer.from(shot.data, "base64"));
    }
    const localInputScript = (id, iso) => `(() => {
      const el = document.getElementById(${JSON.stringify(id)});
      const d = new Date(${JSON.stringify(iso)});
      const pad = (n) => String(n).padStart(2, "0");
      el.value = d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()) + "T" + pad(d.getHours()) + ":" + pad(d.getMinutes()) + ":" + pad(d.getSeconds());
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
      return el.value;
    })()`;

    await send("Page.navigate", { url: `${BASE_URL}/` });
    // 等待页面与通道列表就绪
    await waitFor(async () => {
      const state = await evaluate(`(() => {
        const banner = document.getElementById("actBanner");
        if (!banner || banner.textContent.includes("加载中")) return null;
        const options = document.getElementById("actChannel")?.options.length || 0;
        const gbConfigured = !document.getElementById("gbBanner").innerText.includes("未配置");
        if (gbConfigured && options < 2) return null;
        return { text: banner.textContent, options, gbConfigured };
      })()`);
      return state && (!state.gbConfigured || state.options >= 2) ? state : null;
    }, 25000, "页面加载与通道列表").catch(async () => {
      await evaluate(`document.getElementById("loadGbChannels")?.click();`);
      return waitFor(async () => {
        const options = await evaluate(`document.getElementById("actChannel")?.options.length || 0`);
        return options >= 2 ? true : null;
      }, 25000, "手动刷新通道列表");
    });

    await evaluate(`document.querySelector('.tab[data-go="activity"]').click();`);
    await sleep(300);
    const pageState = await evaluate(`(() => {
      const normalize = (t) => (t || "").replace(/\\s+/g, " ").trim();
      return {
        title: document.title,
        banner: normalize(document.getElementById("actBanner")?.innerText),
        dlInfo: normalize(document.getElementById("actDlInfo")?.innerText),
        channelOptions: document.getElementById("actChannel")?.options.length || 0,
      };
    })()`);

    // 选择通道与短窗口（自定义范围，不自动扫描）
    await evaluate(`(() => {
      const select = document.getElementById("actChannel");
      select.value = ${JSON.stringify(CHANNEL)};
      if (select.value !== ${JSON.stringify(CHANNEL)}) throw new Error("通道下拉框未找到目标通道: " + ${JSON.stringify(CHANNEL)});
      select.dispatchEvent(new Event("change", { bubbles: true }));
    })()`);
    await sleep(300);
    await evaluate(localInputScript("actCustomStart", START_ISO));
    await evaluate(localInputScript("actCustomEnd", END_ISO));
    await sleep(400);
    const beforeScan = await evaluate(`(() => {
      const run = document.querySelector("#actScan");
      return { runText: run?.textContent || "", progressVisible: Boolean(document.querySelector("#scanPanel #actProgressWrap")) };
    })()`);

    // 发起扫描并捕获进度
    await evaluate(`document.getElementById("actScan").click();`);
    const progressSnapshot = await waitFor(async () => {
      const raw = await evaluate(`(() => {
        const wrap = document.getElementById("actProgressWrap");
        const bar = document.getElementById("actProgressBar");
        const text = (document.getElementById("actProgressText")?.textContent || document.getElementById("scanPanel")?.innerText || "").replace(/\\s+/g, " ").trim();
        const status = (document.getElementById("actScanStatus")?.textContent || "").replace(/\\s+/g, " ").trim();
        if (!wrap && !document.getElementById("scanPanel")?.innerText.includes("扫描中")) return null;
        return { visible: true, width: bar ? bar.style.width : "", text, status };
      })()`);
      return raw || null;
    }, 12000, "扫描进度显示");

    const scanFinish = await waitFor(async () => {
      const raw = await evaluate(`(() => {
        const btn = document.getElementById("actScan");
        const status = document.getElementById("actScanStatus");
        const text = (status?.textContent || "").replace(/\\s+/g, " ").trim();
        if (!btn || btn.disabled) return null;
        if (!text) return null;
        if (text.includes("扫描完成") || text.includes("扫描失败") || text.includes("扫描已取消") || text.includes("提交扫描失败")) {
          return {
            text,
            className: status?.className || "",
            segmentsVisible: Boolean(document.getElementById("segmentsWrap")?.innerText.trim()),
            progressText: (document.getElementById("scanPanel")?.innerText || "").replace(/\\s+/g, " ").trim(),
          };
        }
        return null;
      })()`);
      return raw || null;
    }, 150000, "活动扫描完成");

    // 等活动段列表刷新
    const segments = await waitFor(async () => {
      const raw = await evaluate(`(() => {
        const wrap = document.getElementById("segmentsWrap");
        const hint = (document.getElementById("segmentsHint")?.textContent || "").replace(/\\s+/g, " ").trim();
        const items = Array.from(document.querySelectorAll("#segmentsWrap .seg"));
        if (!items.length) return null;
        return {
          countText: hint,
          rowCount: items.length,
          rows: items.map((item) => item.innerText.replace(/\\s+/g, " ").trim()),
        };
      })()`);
      return raw || null;
    }, 30000, "活动时间段列表");

    await evaluate(`document.querySelector("#view-activity").scrollIntoView({ block: "start" });`);
    await screenshot(SCREENSHOT_PATH);

    // 点击第一段播放
    await evaluate(`document.querySelector('#segmentsWrap [data-act="play-seg"]').click();`);
    const playback = await waitFor(async () => {
      const raw = await evaluate(`(() => {
        const video = document.getElementById("actPlayer");
        const info = (document.getElementById("actPlayerInfo")?.innerText || "").replace(/\\s+/g, " ").trim();
        const errBox = document.getElementById("actPlayerError");
        const errText = (errBox?.innerText || "").replace(/\\s+/g, " ").trim();
        const errVisible = Boolean(errBox && !errBox.classList.contains("hidden"));
        const link = document.getElementById("actPlayerDownloadLink");
        const linkVisible = Boolean(link && !link.classList.contains("hidden"));
        const src = video?.currentSrc || video?.getAttribute("src") || "";
        const readyState = video ? video.readyState : 0;
        const videoWidth = video ? video.videoWidth : 0;
        const errorCode = video && video.error ? video.error.code : null;
        if (src && (readyState >= 1 || errorCode !== null || errVisible)) {
          return {
            src, readyState, videoWidth, videoHeight: video ? video.videoHeight : 0,
            duration: Number.isFinite(video?.duration) ? video.duration : null,
            errorCode, errVisible, errText, linkVisible,
            downloadHref: link?.getAttribute("href") || "",
            downloadAttr: link?.getAttribute("download") || "",
            info,
            pill: (document.getElementById("actPlayerPill")?.innerText || "").trim(),
          };
        }
        if (errVisible && errText && info.includes("失败")) {
          return { src, readyState, videoWidth, errorCode, errVisible, errText, linkVisible, downloadHref: "", downloadAttr: "", info, failedBeforeVideo: true };
        }
        return null;
      })()`);
      return raw || null;
    }, 180000, "活动片段播放加载");

    await screenshot(SCREENSHOT_PATH.replace(/\.png$/i, "") + "-player.png");

    // 关闭播放器（触发 DELETE 清理临时播放文件）
    const playbackFileUrl = playback.src;
    await evaluate(`document.getElementById("actPlayerClose").click();`);
    const playbackClosed = await waitFor(async () => {
      const state = await evaluate(`(() => ({
        pill: (document.getElementById("actPlayerPill")?.innerText || "").trim(),
        linkHidden: document.getElementById("actPlayerDownloadLink")?.classList.contains("hidden") ?? true,
        src: document.getElementById("actPlayer")?.getAttribute("src") || "",
      }))()`);
      return state.pill === "未播放" && state.linkHidden && !state.src ? state : null;
    }, 12000, "关闭播放器并清理临时文件");
    if (playbackFileUrl) {
      await waitFor(async () => {
        const resp = await fetch(playbackFileUrl);
        return resp.status === 404;
      }, 8000, "播放临时文件已 DELETE 清理");
    }

    // 下载表单：超 10 分钟范围 → 按钮禁用 + 红色提示
    const overEndIso = new Date(Date.parse(START_ISO) + 700 * 1000).toISOString();
    await evaluate(localInputScript("actDlStart", START_ISO));
    await evaluate(localInputScript("actDlEnd", overEndIso));
    await sleep(200);
    const overLimit = await waitFor(async () => {
      const raw = await evaluate(`(() => {
        const check = document.getElementById("actDlCheck");
        const btn = document.getElementById("actDlBtn");
        const text = (check?.innerText || "").replace(/\\s+/g, " ").trim();
        if (!text) return null;
        if (text.includes("超过单次上限") || text.includes("10 分钟")) {
          return { text, disabled: Boolean(btn?.disabled), className: check?.className || "" };
        }
        return null;
      })()`);
      return raw || null;
    }, 8000, "下载超时长上限提示");

    // 合法短窗口：点击下载 → 确认弹窗 → 任务轮询 → 下载链接
    await evaluate(localInputScript("actDlStart", START_ISO));
    await evaluate(localInputScript("actDlEnd", END_ISO));
    await sleep(200);
    await evaluate(`document.getElementById("actDlBtn").click();`);
    const confirmModal = await waitFor(async () => {
      const raw = await evaluate(`(() => {
        const modal = document.querySelector("#modalRoot .modal");
        if (!modal) return null;
        return { text: modal.innerText.replace(/\\s+/g, " ").trim(), hasConfirm: Boolean(modal.querySelector('[data-act="modal-confirm"]')) };
      })()`);
      return raw || null;
    }, 6000, "下载确认弹窗");
    await evaluate(`document.querySelector('#modalRoot [data-act="modal-confirm"]').click();`);
    const downloadResult = await waitFor(async () => {
      const raw = await evaluate(`(() => {
        const box = document.getElementById("actDlStatus");
        const btn = document.getElementById("actDlBtn");
        const text = (box?.innerText || "").replace(/\\s+/g, " ").trim();
        if (!box || box.classList.contains("hidden") || !text) return null;
        if (btn && btn.disabled) return null;
        if (text.includes("录像已就绪") || text.includes("下载失败") || text.includes("提交下载失败") || text.includes("查询下载任务失败")) {
          const link = document.getElementById("actDlLink");
          return {
            text,
            className: box.className,
            linkVisible: Boolean(link && !link.classList.contains("hidden")),
            linkHref: link?.getAttribute("href") || "",
            linkDownload: link?.getAttribute("download") || "",
            resultText: (document.getElementById("actDlResult")?.innerText || "").replace(/\\s+/g, " ").trim(),
          };
        }
        return null;
      })()`);
      return raw || null;
    }, 120000, "页面时间段下载任务");

    // 清理临时下载文件（DELETE）
    await evaluate(`document.getElementById("actDlDeleteBtn")?.click();`);
    const downloadCleaned = await waitFor(async () => {
      const raw = await evaluate(`(() => {
        const box = document.getElementById("actDlResult");
        const text = (box?.innerText || "").replace(/\\s+/g, " ").trim();
        if (text.includes("下载临时文件已清理") && text.includes("delete_reason=cancelled")) return { text };
        return null;
      })()`);
      return raw || null;
    }, 10000, "清理下载临时文件");
    const afterVideos = await (await fetch(`${BASE_URL}/api/videos?limit=1&offset=0`)).json();
    const videosCountAfter = Number(afterVideos.total || 0);

    const failures = [];
    const assert = (condition, message) => { if (!condition) failures.push(message); };
    assert(pageState.banner.includes("不调用乐橙云") && pageState.banner.includes("MiBeeNvr"), `活动流量说明缺失：${pageState.banner}`);
    assert(pageState.dlInfo.includes("10 分钟") && pageState.dlInfo.includes("不转码") && pageState.dlInfo.includes("不进入视频库"), `下载限制/策略提示缺失：${pageState.dlInfo}`);
    assert(beforeScan.progressVisible === false, "未开始扫描前不应显示扫描进度");
    assert(scanFinish.text.includes("扫描完成"), `扫描未成功：${scanFinish.text}`);
    assert(segments.rowCount >= 1, `活动时间段列表为空：${segments.countText}`);
    assert(progressSnapshot.visible, "扫描进度未显示");
    const playable = Boolean(!playback.failedBeforeVideo && playback.src && playback.readyState >= 1 && playback.videoWidth > 0 && playback.errorCode === null);
    const h265Prompt = Boolean(
      (playback.errorCode === 3 || playback.errorCode === 4 || playback.errVisible) &&
      playback.linkVisible &&
      (playback.errText.includes("H.265") || playback.errText.includes("HEVC") || playback.errText.includes("无法解码") || playback.errText.includes("不支持"))
    );
    assert(playable || h265Prompt || (playback.errVisible && playback.errText.length > 0), `播放未加载且无明确错误说明：${JSON.stringify(playback)}`);
    if (!playable) {
      assert(playback.linkVisible && playback.downloadHref.includes("/download"), `浏览器不能解码时未提供原始文件下载按钮：${JSON.stringify(playback)}`);
      assert(playback.errText.includes("H.265") || playback.errText.includes("HEVC") || playback.errText.includes("解码") || playback.errText.includes("不支持"), `H.265 提示不明确：${playback.errText}`);
    }
    assert(playbackClosed, "关闭播放器后未恢复未播放状态/未隐藏下载链接");
    assert(overLimit.text.includes("超过单次上限") || overLimit.text.includes("10 分钟"), `下载超时长限制提示错误：${overLimit.text}`);
    assert(overLimit.disabled === true, "超过 10 分钟时下载按钮应禁用");
    assert(confirmModal.text.includes("不进入视频库") && confirmModal.text.includes("不转码") && confirmModal.text.includes("VPS 国标平台") && confirmModal.hasConfirm, `下载确认弹窗内容不完整：${confirmModal.text}`);
    assert(downloadResult.text.includes("录像已就绪"), `页面下载未成功：${downloadResult.text}`);
    assert(downloadResult.linkVisible && downloadResult.linkHref.includes("/api/gb28181/downloads/"), `下载链接缺失：${JSON.stringify(downloadResult)}`);
    assert(downloadResult.resultText.includes("不进入视频库"), `下载结果未标注不进入视频库：${downloadResult.resultText}`);
    assert(downloadCleaned.text.includes("delete_reason=cancelled") && downloadCleaned.text.includes("未进入视频库"), `清理提示不完整：${downloadCleaned.text}`);
    assert(videosCountAfter === videosCountBefore, `活动播放/下载不应新增视频记录：${videosCountBefore} → ${videosCountAfter}`);
    assert(consoleErrors.length === 0, `存在 console error：${consoleErrors.join(" | ")}`);
    assert(pageErrors.length === 0, `存在 pageerror：${pageErrors.join(" | ")}`);
    assert(logErrors.length === 0, `存在资源加载错误：${logErrors.join(" | ")}`);

    await screenshot(SCREENSHOT_PATH);

    const report = {
      ok: failures.length === 0,
      url: `${BASE_URL}/`,
      channel: CHANNEL,
      start: START_ISO,
      end: END_ISO,
      pageState,
      beforeScan,
      progressSnapshot,
      scanFinish,
      segments,
      playback: { ...playback, playable, h265Prompt },
      playbackClosed,
      overLimit,
      confirmModal,
      downloadResult,
      downloadCleaned,
      videosCountBefore,
      videosCountAfter,
      screenshots: [SCREENSHOT_PATH, SCREENSHOT_PATH.replace(/\.png$/i, "") + "-player.png"],
      consoleErrors,
      pageErrors,
      logErrors,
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
}

main().catch((err) => {
  console.error(err && err.stack ? err.stack : String(err));
  process.exitCode = 1;
});
