const DEFAULT_PORT = 9090;
const NATIVE_HOST = "com.ultraget.host";
const tabMediaMap = new Map();
let registeredExt = false;
let launchingPromise = null;

async function getDaemonBase() {
  const { daemonPort = DEFAULT_PORT } = await chrome.storage.local.get("daemonPort");
  return `http://127.0.0.1:${daemonPort || DEFAULT_PORT}`;
}

async function isDaemonOnline() {
  try {
    const base = await getDaemonBase();
    const res = await fetch(`${base}/api/health`, { method: "GET" });
    if (res.ok && !registeredExt) {
      registeredExt = true;
      fetch(`${base}/api/register-extension`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ extension_id: chrome.runtime.id }),
      }).catch(() => {});
    }
    return res.ok;
  } catch {
    return false;
  }
}

async function ensureDaemonRunning() {
  if (await isDaemonOnline()) return true;
  if (launchingPromise) return launchingPromise;

  launchingPromise = (async () => {
    try {
      await new Promise((resolve) => {
        chrome.runtime.sendNativeMessage(NATIVE_HOST, { action: "launch" }, () => resolve());
      });
    } catch {
      return false;
    }
    // PyInstaller onefile .exe takes ~5-10s to unpack on cold start
    for (let i = 0; i < 40; i++) {
      await new Promise((r) => setTimeout(r, 400));
      if (await isDaemonOnline()) return true;
    }
    return false;
  })();

  try {
    return await launchingPromise;
  } finally {
    launchingPromise = null;
  }
}

async function getCookieHeader(url) {
  try {
    const cookies = await chrome.cookies.getAll({ url });
    if (!cookies || cookies.length === 0) return "";
    return cookies.map((c) => `${c.name}=${c.value}`).join("; ");
  } catch {
    return "";
  }
}

async function sendToUltraGet({ url, filename, referrer, quality }) {
  const ok = await ensureDaemonRunning();
  if (!ok) {
    throw new Error("UltraGet is offline. Open UltraGet once to enable auto-launch.");
  }
  const cookieHeader = await getCookieHeader(url);
  const headers = {
    "User-Agent": navigator.userAgent,
  };
  if (referrer) headers["Referer"] = referrer;
  if (cookieHeader) headers["Cookie"] = cookieHeader;

  const base = await getDaemonBase();
  const res = await fetch(`${base}/api/downloads`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      url,
      filename: filename || undefined,
      quality: quality || "best",
      headers,
    }),
  });
  if (!res.ok) {
    throw new Error(`Daemon responded ${res.status}`);
  }
  return res.json();
}

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.create({
    id: "ultraget-download",
    title: "Download with UltraGet",
    contexts: ["link", "video", "audio"],
  });
});

chrome.contextMenus.onClicked.addListener((info, tab) => {
  if (info.menuItemId !== "ultraget-download") return;
  const targetUrl = info.linkUrl || info.srcUrl;
  if (!targetUrl) return;
  sendToUltraGet({ url: targetUrl, referrer: tab?.url || "" }).catch(() => {});
});

chrome.webRequest.onBeforeRequest.addListener(
  (details) => {
    if (details.tabId < 0) return;
    const lower = details.url.split("?")[0].toLowerCase();
    if (lower.endsWith(".m3u8") || lower.endsWith(".mpd") || lower.endsWith(".mp4")) {
      const list = tabMediaMap.get(details.tabId) || [];
      if (!list.includes(details.url)) {
        list.unshift(details.url);
        if (list.length > 5) list.pop();
        tabMediaMap.set(details.tabId, list);
        chrome.action.setBadgeText({ tabId: details.tabId, text: String(list.length) });
        chrome.action.setBadgeBackgroundColor({ tabId: details.tabId, color: "#0284c7" });
      }
    }
  },
  { urls: ["<all_urls>"] }
);

chrome.tabs.onRemoved.addListener((tabId) => {
  tabMediaMap.delete(tabId);
});

chrome.downloads.onDeterminingFilename.addListener((item, suggest) => {
  (async () => {
    const { interceptEnabled = true } = await chrome.storage.local.get("interceptEnabled");
    const targetUrl = item.finalUrl || item.url;
    if (!interceptEnabled || !targetUrl || targetUrl.startsWith("blob:") || targetUrl.startsWith("data:")) {
      suggest();
      return;
    }

    const online = await ensureDaemonRunning();
    if (!online) {
      suggest();
      return;
    }

    try {
      await sendToUltraGet({
        url: targetUrl,
        filename: item.filename ? item.filename.split(/[\\/]/).pop() : undefined,
        referrer: item.referrer || "",
      });
      await chrome.downloads.cancel(item.id);
      await chrome.downloads.erase({ id: item.id });
    } catch {
      suggest();
    }
  })();
  return true;
});

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg?.type === "SEND_URL") {
    sendToUltraGet(msg.payload)
      .then((job) => sendResponse({ ok: true, job }))
      .catch((err) => sendResponse({ ok: false, error: String(err) }));
    return true;
  }
  if (msg?.type === "GET_TAB_MEDIA") {
    sendResponse({ urls: tabMediaMap.get(msg.tabId) || [] });
    return false;
  }
});
