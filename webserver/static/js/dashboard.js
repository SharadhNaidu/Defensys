document.addEventListener("DOMContentLoaded", () => {
  // ── Tab switching ──────────────────────────────────────────────────
  const tabs = document.querySelectorAll('.tab[data-tab]');
  const panels = document.querySelectorAll('.tab-panel[data-tab-panel]');
  tabs.forEach((tab) => {
    tab.addEventListener("click", () => {
      const target = tab.dataset.tab;
      tabs.forEach((t) => t.setAttribute("aria-selected", t === tab ? "true" : "false"));
      panels.forEach((p) => {
        if (p.dataset.tabPanel === target) p.setAttribute("data-active", "");
        else p.removeAttribute("data-active");
      });
      window.scrollTo({ top: 0, behavior: "instant" });
    });
  });

  const gatePanel = document.querySelector("[data-gate-panel]");
  if (!gatePanel) return;

  const unlockBtn       = document.querySelector('[data-action="unlock-gate"]');
  const toggleFeedBtn   = document.querySelector('[data-action="toggle-feed"]');
  const refreshLogsBtn  = document.querySelector('[data-action="refresh-logs"]');
  const surveillanceBtn = document.querySelector('[data-action="toggle-surveillance"]');
  const clearDetBtn     = document.querySelector('[data-action="clear-detections"]');
  const statusEl        = document.querySelector('[data-gate-status]');
  const feedWrapper     = document.querySelector('[data-live-feed]');
  const feedImg         = document.querySelector('[data-live-feed-img]');
  const feedSrc         = feedImg?.dataset.feedSrc || "";
  const gateLogsEl      = document.querySelector('[data-gate-logs]');
  const detectionsGrid  = document.querySelector('[data-detections-grid]');
  const detectionsEmpty = document.querySelector('[data-detections-empty]');
  const surveillanceLabel = document.querySelector('[data-surveillance-label]');

  // ── Toasts ─────────────────────────────────────────────────────────
  const toastsEl = document.querySelector("[data-toasts]");
  const toast = (msg, kind = "info") => {
    if (!toastsEl) return;
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = msg;
    toastsEl.appendChild(el);
    setTimeout(() => el.remove(), 3500);
  };
  const setStatus = (msg, isError = false) => {
    if (statusEl) statusEl.textContent = msg;
    if (isError) toast(msg, "error");
  };

  // ── Surveillance pill (visual state mirror) ────────────────────────
  const survPill = document.getElementById("surv-pill");
  const renderSurvPill = (on) => {
    if (!survPill) return;
    survPill.textContent = on ? "Surveillance on" : "Surveillance off";
    survPill.classList.toggle("warn", !!on);
  };

  // ── HTML escape helper ─────────────────────────────────────────────
  const esc = (s) => String(s ?? "").replace(/[<>&"]/g, (c) => ({ "<":"&lt;", ">":"&gt;", "&":"&amp;", '"':"&quot;" }[c]));

  // ── Detections render ──────────────────────────────────────────────
  const renderDetections = (dets) => {
    if (!detectionsGrid) return;
    if (!dets.length) {
      detectionsGrid.innerHTML = "";
      if (detectionsEmpty) detectionsEmpty.removeAttribute("hidden");
      return;
    }
    if (detectionsEmpty) detectionsEmpty.setAttribute("hidden", "hidden");
    detectionsGrid.innerHTML = dets.map((d) => `
      <article class="det-card${d.is_known ? "" : " unknown"}">
        <img src="/uploads/${esc(d.image_path)}" alt="${esc(d.name)}" loading="lazy">
        <div class="det-meta">
          <span class="det-name">${esc(d.name)}</span>
          <span class="det-time">${esc(d.formatted_time)}</span>
        </div>
      </article>`).join("");
  };

  // ── Logs render ────────────────────────────────────────────────────
  const renderLogs = (logs) => {
    if (!gateLogsEl) return;
    if (!logs.length) {
      gateLogsEl.innerHTML = '<p class="empty">No unlocks recorded yet.</p>';
      return;
    }
    const rows = logs.map((log) => {
      const kind = log.is_face ? "face" : (String(log.action).includes("manual") ? "manual" : "");
      const action = String(log.action).replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
      return `
        <div class="log-row ${kind}">
          <span></span>
          <div class="log-row__main">
            <div class="log-row__actor">${esc(log.actor)}</div>
            <div class="log-row__action">${esc(action)}</div>
          </div>
          <div class="log-row__time">${esc(log.formatted_time)}</div>
        </div>`;
    }).join("");
    gateLogsEl.innerHTML = `<div class="log-list">${rows}</div>`;
  };

  // ── Fetch helpers ──────────────────────────────────────────────────
  const refreshLogs = async () => {
    try {
      const r = await fetch("/api/gate/logs");
      renderLogs(await r.json());
    } catch (err) { console.error("logs:", err); }
  };
  const refreshDetections = async () => {
    try {
      const r = await fetch("/api/detections");
      renderDetections(await r.json());
    } catch (err) { console.error("detections:", err); }
  };

  // ── Unlock ─────────────────────────────────────────────────────────
  unlockBtn?.addEventListener("click", async () => {
    unlockBtn.disabled = true;
    setStatus("Sending unlock signal…");
    try {
      const r = await fetch("/gate/unlock", { method: "POST", headers: { "X-Requested-With": "fetch" } });
      const data = await r.json();
      if (r.ok && data.status === "ok") {
        setStatus(data.message || "Gate unlocking.");
        toast("Gate unlocked", "success");
        setTimeout(refreshLogs, 1000);
      } else {
        setStatus(data.message || "Failed to unlock gate.", true);
      }
    } catch (err) {
      setStatus("Network error while unlocking.", true);
    } finally {
      unlockBtn.disabled = false;
    }
  });

  // ── Live feed toggle (also pauses when hidden) ─────────────────────
  const showFeed = () => {
    if (!feedWrapper || !feedImg || !feedSrc) return;
    feedImg.src = `${feedSrc}?t=${Date.now()}`;
    feedWrapper.removeAttribute("hidden");
    if (toggleFeedBtn) toggleFeedBtn.textContent = "Hide";
  };
  const hideFeed = () => {
    if (!feedWrapper || !feedImg) return;
    feedWrapper.setAttribute("hidden", "hidden");
    feedImg.removeAttribute("src");
    if (toggleFeedBtn) toggleFeedBtn.textContent = "Show";
  };
  toggleFeedBtn?.addEventListener("click", () => {
    if (feedWrapper?.hasAttribute("hidden")) showFeed(); else hideFeed();
  });

  // ── Refresh logs button ────────────────────────────────────────────
  refreshLogsBtn?.addEventListener("click", () => {
    refreshLogs();
    toast("Activity refreshed", "info");
  });

  // ── Surveillance toggle ────────────────────────────────────────────
  surveillanceBtn?.addEventListener("click", async () => {
    surveillanceBtn.disabled = true;
    try {
      const r = await fetch("/api/config/surveillance", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      const data = await r.json();
      const on = !!data.surveillance_mode;
      surveillanceBtn.dataset.state = on ? "1" : "0";
      if (surveillanceLabel) surveillanceLabel.textContent = on ? "ON" : "OFF";
      renderSurvPill(on);
      toast(`Surveillance ${on ? "enabled" : "disabled"}`, "info");
    } catch (err) {
      toast("Failed to toggle surveillance", "error");
    } finally {
      surveillanceBtn.disabled = false;
    }
  });

  // ── Clear detections ───────────────────────────────────────────────
  clearDetBtn?.addEventListener("click", async () => {
    if (!confirm("Delete all detection records and snapshots?")) return;
    try {
      await fetch("/api/detections/clear", { method: "POST" });
      await refreshDetections();
      toast("Detections cleared", "info");
    } catch (err) {
      toast("Failed to clear detections", "error");
    }
  });

  // ── Page Visibility-aware polling (saves CPU & bandwidth) ──────────
  const visible = () => !document.hidden;
  setInterval(() => visible() && refreshLogs(),       12000);
  setInterval(() => visible() && refreshDetections(),  6000);

  // Pause MJPEG when tab hidden, resume when shown (if it was open)
  let feedWasOpen = false;
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      feedWasOpen = !feedWrapper?.hasAttribute("hidden");
      if (feedWasOpen) hideFeed();
    } else if (feedWasOpen) {
      showFeed();
      feedWasOpen = false;
    }
  });
});
