const statusEl = document.getElementById("status");
const mediaListEl = document.getElementById("mediaList");
const interceptEl = document.getElementById("interceptToggle");
const manualUrlEl = document.getElementById("manualUrl");

async function checkDaemon() {
  const { serverUrl } = await chrome.storage.local.get({ serverUrl: "http://127.0.0.1:9090" });
  try {
    const resp = await fetch(`${serverUrl}/api/health`);
    if (resp.ok) {
      statusEl.textContent = `Connected to UltraGet (${serverUrl})`;
      statusEl.style.color = "#4ade80";
      return;
    }
  } catch {}
  statusEl.textContent = "UltraGet daemon not running (run: ultraget serve)";
  statusEl.style.color = "#f87171";
}

async function loadMediaForActiveTab() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab) return;
  const key = `media_${tab.id}`;
  const items = (await chrome.storage.session.get({ [key]: [] }))[key];

  if (!items.length) {
    mediaListEl.innerHTML = '<div style="color:#64748b">No streaming media detected on this tab.</div>';
    return;
  }

  mediaListEl.innerHTML = "";
  for (const item of items) {
    const div = document.createElement("div");
    div.className = "item";

    const span = document.createElement("span");
    span.className = "url";
    span.title = item.url;
    span.textContent = item.url.split("/").pop().split("?")[0] || item.url;

    const btn = document.createElement("button");
    btn.textContent = "Get";
    btn.onclick = () => {
      chrome.runtime.sendMessage(
        { type: "SEND_TO_PYDM", url: item.url, referer: tab.url },
        (res) => {
          statusEl.textContent = res?.ok ? "Sent to UltraGet!" : `Error: ${res?.error}`;
        }
      );
    };

    div.appendChild(span);
    div.appendChild(btn);
    mediaListEl.appendChild(div);
  }
}

document.getElementById("sendManual").onclick = () => {
  const url = manualUrlEl.value.trim();
  if (!url) return;
  chrome.runtime.sendMessage({ type: "SEND_TO_PYDM", url }, (res) => {
    statusEl.textContent = res?.ok ? "Sent to UltraGet!" : `Error: ${res?.error}`;
    if (res?.ok) manualUrlEl.value = "";
  });
};

chrome.storage.local.get({ interceptDownloads: false }, ({ interceptDownloads }) => {
  interceptEl.checked = interceptDownloads;
});
interceptEl.onchange = () => {
  chrome.storage.local.set({ interceptDownloads: interceptEl.checked });
};

checkDaemon();
loadMediaForActiveTab();
