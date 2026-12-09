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

document.addEventListener("DOMContentLoaded", async () => {
  const toggle = document.getElementById("interceptToggle");
  const urlInput = document.getElementById("urlInput");
  const sendBtn = document.getElementById("sendBtn");
  const statusText = document.getElementById("statusText");

  const { interceptEnabled = true } = await chrome.storage.local.get("interceptEnabled");
  toggle.checked = interceptEnabled;
  toggle.addEventListener("change", () => {
    chrome.storage.local.set({ interceptEnabled: toggle.checked });
  });

  sendBtn.addEventListener("click", () => {
    const url = urlInput.value.trim();
    if (!url) return;
    chrome.runtime.sendMessage(
      { type: "SEND_URL", payload: { url } },
      (resp) => {
        if (resp?.ok) {
          statusText.textContent = `Queued: ${resp.job.filename}`;
          urlInput.value = "";
        } else {
          statusText.textContent = `Failed: ${resp?.error || "Daemon offline"}`;
        }
      }
    );
  });

  refreshStatus();
});
