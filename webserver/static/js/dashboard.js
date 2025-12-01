document.addEventListener("DOMContentLoaded", () => {
  const gatePanel = document.querySelector("[data-gate-panel]");
  if (!gatePanel) {
    return;
  }

  const unlockBtn = gatePanel.querySelector('[data-action="unlock-gate"]');
  const toggleBtn = gatePanel.querySelector('[data-action="toggle-feed"]');
  const refreshLogsBtn = gatePanel.querySelector('[data-action="refresh-logs"]');
  const statusEl = gatePanel.querySelector('[data-gate-status]');
  const feedWrapper = gatePanel.querySelector('[data-live-feed]');
  const feedImg = gatePanel.querySelector('[data-live-feed-img]');
  const feedSrc = feedImg?.dataset.feedSrc || "";
  const gateLogsEl = gatePanel.querySelector('[data-gate-logs]');

  const setStatus = (message, isError = false) => {
    if (!statusEl) return;
    statusEl.textContent = message;
    statusEl.style.color = isError ? "#b00020" : "#555";
  };

  const refreshLogs = async () => {
    try {
      const response = await fetch("/api/gate/logs");
      const logs = await response.json();
      
      if (!gateLogsEl) return;
      
      let html = '<h2>Recent Gate Activity</h2>';
      if (logs.length > 0) {
        html += '<ul>';
        for (const log of logs) {
          const liClass = log.is_face ? 'face-unlock' : (log.action.includes('manual') ? 'manual-unlock' : '');
          const icon = log.is_face ? '👤' : '🔑';
          const actionText = log.action.replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase());
          html += `
            <li class="${liClass}">
              <span class="icon">${icon}</span>
              <strong>${log.actor}</strong>
              <span class="action">→ ${actionText}</span>
              <span class="timestamp">@ ${log.formatted_time}</span>
            </li>
          `;
        }
        html += '</ul>';
      } else {
        html += '<p class="hint">No unlocks recorded yet.</p>';
      }
      
      gateLogsEl.innerHTML = html;
      setStatus(`Logs refreshed at ${new Date().toLocaleTimeString()}`);
    } catch (err) {
      console.error('Failed to refresh logs:', err);
      setStatus('Failed to refresh logs', true);
    }
  };

  unlockBtn?.addEventListener("click", async () => {
    if (!unlockBtn) return;
    unlockBtn.disabled = true;
    setStatus("Sending unlock signal...");
    try {
      const response = await fetch("/gate/unlock", {
        method: "POST",
        headers: {
          "X-Requested-With": "fetch",
        },
      });
      const data = await response.json();
      if (response.ok && data.status === "ok") {
        setStatus(data.message || "Gate unlocking signal sent.");
        // Refresh logs after successful unlock
        setTimeout(refreshLogs, 1000);
      } else {
        setStatus(data.message || "Failed to unlock gate.", true);
      }
    } catch (err) {
      console.error(err);
      setStatus("Network error while unlocking gate.", true);
    } finally {
      unlockBtn.disabled = false;
    }
  });

  toggleBtn?.addEventListener("click", () => {
    if (!feedWrapper || !feedImg) return;
    const hidden = feedWrapper.hasAttribute("hidden");
    if (hidden) {
      if (feedSrc) {
        feedImg.src = `${feedSrc}?t=${Date.now()}`;
      }
      feedWrapper.removeAttribute("hidden");
      toggleBtn.textContent = "Hide Live Feed";
    } else {
      feedWrapper.setAttribute("hidden", "hidden");
      feedImg.removeAttribute("src");
      toggleBtn.textContent = "Show Live Feed";
    }
  });

  refreshLogsBtn?.addEventListener("click", refreshLogs);

  // Auto-refresh logs every 10 seconds
  setInterval(refreshLogs, 10000);
});
