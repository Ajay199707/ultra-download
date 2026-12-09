const DAEMON_BASE = "http://127.0.0.1:9090";

async function isDaemonOnline() {
  try {
    const res = await fetch(`${DAEMON_BASE}/api/health`, { method: "GET" });
    return res.ok;
  } catch {
    return false;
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

async function sendToUltraGet({ url, filename, referrer }) {
  const cookieHeader = await getCookieHeader(url);
  const headers = {
    "User-Agent": navigator.userAgent,
  };
  if (referrer) headers["Referer"] = referrer;
  if (cookieHeader) headers["Cookie"] = cookieHeader;

  const res = await fetch(`${DAEMON_BASE}/api/downloads`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      url,
      filename: filename || undefined,
      headers,
    }),
  });
  if (!res.ok) {
    throw new Error(`Daemon responded ${res.status}`);
  }
  return res.json();
}

chrome.downloads.onDeterminingFilename.addListener((item, suggest) => {
  (async () => {
    const { interceptEnabled = true } = await chrome.storage.local.get("interceptEnabled");
    const targetUrl = item.finalUrl || item.url;
    if (!interceptEnabled || !targetUrl || targetUrl.startsWith("blob:") || targetUrl.startsWith("data:")) {
      suggest();
      return;
    }

    const online = await isDaemonOnline();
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
});
