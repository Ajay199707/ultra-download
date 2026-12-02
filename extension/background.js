const DEFAULT_SERVER = "http://127.0.0.1:9090";
const MEDIA_EXTENSIONS = [".m3u8", ".mpd", ".mp4", ".webm", ".mkv", ".mp3"];

async function getSettings() {
  const res = await chrome.storage.local.get({
    serverUrl: DEFAULT_SERVER,
    apiToken: "",
    interceptDownloads: false,
  });
  return res;
}

async function getCookiesHeader(url) {
  try {
    const cookies = await chrome.cookies.getAll({ url });
    return cookies.map((c) => `${c.name}=${c.value}`).join("; ");
  } catch {
    return "";
  }
}

async function sendToPyDM(url, filename = null, referer = null) {
  const { serverUrl, apiToken } = await getSettings();
  const cookieHeader = await getCookiesHeader(url);
  const headers = {};
  if (referer) headers["Referer"] = referer;
  if (cookieHeader) headers["Cookie"] = cookieHeader;

  const reqHeaders = { "Content-Type": "application/json" };
  if (apiToken) reqHeaders["X-PyDM-Token"] = apiToken;

  const resp = await fetch(`${serverUrl}/api/downloads`, {
    method: "POST",
    headers: reqHeaders,
    body: JSON.stringify({ url, filename, headers }),
  });
  if (!resp.ok) {
    throw new Error(`PyDM server returned ${resp.status}`);
  }
  return resp.json();
}

// Sniff streaming media & video URLs per tab
chrome.webRequest.onCompleted.addListener(
  async (details) => {
    if (details.tabId < 0) return;
    const lower = details.url.split("?")[0].toLowerCase();
    const isMedia = MEDIA_EXTENSIONS.some((ext) => lower.endsWith(ext));
    if (!isMedia) return;

    const key = `media_${details.tabId}`;
    const existing = (await chrome.storage.session.get({ [key]: [] }))[key];
    if (!existing.some((item) => item.url === details.url)) {
      existing.unshift({
        url: details.url,
        type: details.type,
        initiator: details.initiator || "",
        ts: Date.now(),
      });
      await chrome.storage.session.set({ [key]: existing.slice(0, 25) });
      chrome.action.setBadgeText({ tabId: details.tabId, text: String(existing.length) });
      chrome.action.setBadgeBackgroundColor({ tabId: details.tabId, color: "#2563eb" });
    }
  },
  { urls: ["<all_urls>"] }
);

// Optional automatic download interception
chrome.downloads.onCreated.addListener(async (item) => {
  const { interceptDownloads } = await getSettings();
  if (!interceptDownloads || !item.url || !item.url.startsWith("http")) return;

  try {
    await sendToPyDM(item.url, item.filename || null, item.referrer || null);
    await chrome.downloads.cancel(item.id);
    await chrome.downloads.erase({ id: item.id });
  } catch (err) {
    console.warn("PyDM intercept failed, falling back to browser:", err);
  }
});

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg.type === "SEND_TO_PYDM") {
    sendToPyDM(msg.url, msg.filename, msg.referer)
      .then((data) => sendResponse({ ok: true, data }))
      .catch((err) => sendResponse({ ok: false, error: err.message }));
    return true;
  }
});
