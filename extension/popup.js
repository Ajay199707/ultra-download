const DAEMON_BASE = "http://127.0.0.1:9090";

async function refreshStatus() {
  const badge = document.getElementById("connBadge");
  const statusText = document.getElementById("statusText");
  try {
    const res = await fetch(`${DAEMON_BASE}/api/downloads`);
    if (!res.ok) throw new Error("Offline");
    const data = await res.json();
    const active = (data.downloads || []).filter((d) => d.status === "downloading").length;
    badge.textContent = "Online";
    badge.classList.add("online");
    statusText.textContent = `Active downloads: ${active}`;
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
  const urlInput = document.getElementById("urlInput");
  const qualitySelect = document.getElementById("qualitySelect");
  const sendBtn = document.getElementById("sendBtn");
  const grabPageBtn = document.getElementById("grabPageBtn");
  const sniffedList = document.getElementById("sniffedList");
  const statusText = document.getElementById("statusText");

  const { interceptEnabled = true } = await chrome.storage.local.get("interceptEnabled");
  toggle.checked = interceptEnabled;
  toggle.addEventListener("change", () => {
    chrome.storage.local.set({ interceptEnabled: toggle.checked });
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
