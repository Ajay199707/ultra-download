async function getDaemonBase() {
  const { daemonPort = 9090 } = await chrome.storage.local.get("daemonPort");
  return `http://127.0.0.1:${daemonPort || 9090}`;
}

async function refreshStatus() {
  const badge = document.getElementById("connBadge");
  const statusText = document.getElementById("statusText");
  try {
    const base = await getDaemonBase();
    const res = await fetch(`${base}/api/downloads`);
    if (!res.ok) throw new Error("Offline");
    const data = await res.json();
    const active = (data.downloads || []).filter((d) => d.status === "downloading").length;
    badge.textContent = "Online";
    badge.classList.add("online");
    statusText.textContent = `Active downloads: ${active}`;
    fetch(`${base}/api/register-extension`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ extension_id: chrome.runtime.id }),
    }).catch(() => {});
  } catch {
    badge.textContent = "Offline";
    badge.classList.remove("online");
    statusText.textContent = "Start UltraGet desktop app to intercept downloads.";
  }
}

function sendUrl(url, quality, statusText, referrer = "") {
  chrome.runtime.sendMessage(
    { type: "SEND_URL", payload: { url, quality, referrer } },
    (resp) => {
      if (resp?.ok) {
        statusText.textContent = `Queued: ${resp.job.filename}`;
      } else {
        statusText.textContent = `Failed: ${resp?.error || "Daemon offline"}`;
      }
    }
  );
}

document.addEventListener("DOMContentLoaded", async () => {
  const toggle = document.getElementById("interceptToggle");
  const portInput = document.getElementById("portInput");
  const urlInput = document.getElementById("urlInput");
  const qualitySelect = document.getElementById("qualitySelect");
  const sendBtn = document.getElementById("sendBtn");
  const grabPageBtn = document.getElementById("grabPageBtn");
  const sniffedList = document.getElementById("sniffedList");
  const statusText = document.getElementById("statusText");

  const { interceptEnabled = true, daemonPort = 9090 } = await chrome.storage.local.get(["interceptEnabled", "daemonPort"]);
  toggle.checked = interceptEnabled;
  portInput.value = String(daemonPort || 9090);
  toggle.addEventListener("change", () => {
    chrome.storage.local.set({ interceptEnabled: toggle.checked });
  });
  portInput.addEventListener("change", () => {
    const p = Math.max(1024, Math.min(65535, parseInt(portInput.value || "9090", 10) || 9090));
    portInput.value = String(p);
    chrome.storage.local.set({ daemonPort: p }, refreshStatus);
  });

  sendBtn.addEventListener("click", () => {
    const url = urlInput.value.trim();
    if (!url) return;
    sendUrl(url, qualitySelect.value, statusText);
    urlInput.value = "";
  });

  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  grabPageBtn.addEventListener("click", () => {
    if (!tab?.url) return;
    sendUrl(tab.url, qualitySelect.value, statusText, tab.url);
  });

  const grabAllLinksBtn = document.getElementById("grabAllLinksBtn");
  grabAllLinksBtn.addEventListener("click", async () => {
    if (!tab?.id) return;
    try {
      const results = await chrome.scripting.executeScript({
        target: { tabId: tab.id },
        func: () => {
          const exts = [".zip", ".7z", ".rar", ".tar", ".gz", ".iso", ".exe", ".msi", ".pdf", ".mp4", ".mkv", ".mp3", ".torrent"];
          const urls = new Set();
          document.querySelectorAll("a[href]").forEach((a) => {
            const href = a.href || "";
            const low = href.split("?")[0].toLowerCase();
            if (href.startsWith("magnet:?") || exts.some((e) => low.endsWith(e))) {
              urls.add(href);
            }
          });
          return Array.from(urls);
        },
      });
      const found = results?.[0]?.result || [];
      if (found.length === 0) {
        statusText.textContent = "No downloadable links found on this page.";
        return;
      }
      found.forEach((u) => sendUrl(u, qualitySelect.value, statusText, tab.url || ""));
      statusText.textContent = `Sent ${found.length} links to UltraGet.`;
    } catch (err) {
      statusText.textContent = `Scan failed: ${err}`;
    }
  });

  if (tab?.id != null) {
    chrome.runtime.sendMessage({ type: "GET_TAB_MEDIA", tabId: tab.id }, (resp) => {
      const urls = resp?.urls || [];
      urls.forEach((mUrl) => {
        const btn = document.createElement("button");
        btn.className = "secondary";
        const shortName = mUrl.split("?")[0].split("/").pop() || "stream";
        btn.textContent = `Grab Stream: ${shortName.slice(0, 26)}`;
        btn.addEventListener("click", () => sendUrl(mUrl, qualitySelect.value, statusText, tab.url || ""));
        sniffedList.appendChild(btn);
      });
    });
  }

  refreshStatus();
});
