(() => {
  "use strict";

  const { $, escapeHtml, showToast, readErrorDetail } = window.FileTools;
  const STORAGE_DIR_KEY = "filetools-yt-output-dir";

  const state = {
    available: false,
    activeJobId: null,
    activeOutputDir: null,
    eventSource: null,
    pollTimer: null,
  };

  function updateRunButtonState() {
    const url = ($("#ytUrlInput").value || "").trim();
    const running = Boolean(state.activeJobId);
    $("#ytRunBtn").disabled = !state.available || !url || running;
  }

  async function checkYtStatus() {
    const badge = $("#ytStatusBadge");
    const banner = $("#ytSetupBanner");
    const cookieHint = $("#ytCookieHint");
    try {
      const resp = await fetch("/api/yt/status");
      const data = await resp.json();
      state.available = Boolean(data.available);

      const savedDir = localStorage.getItem(STORAGE_DIR_KEY);
      if (!$("#ytOutputDir").value) {
        $("#ytOutputDir").value = savedDir || data.default_output_dir || "";
      }

      cookieHint.classList.toggle("hidden", !data.has_cookie);

      if (state.available) {
        const ver = data.version ? ` ${data.version}` : "";
        badge.textContent = `✓ yt-dlp 就緒${ver}`;
        badge.className = "engine-status-pill ready";
        banner.classList.add("hidden");
      } else {
        badge.textContent = "⚠ 尚未安裝 yt-dlp";
        badge.className = "engine-status-pill missing";
        if (data.error) $("#ytSetupDetail").textContent = data.error;
        banner.classList.remove("hidden");
      }
    } catch {
      badge.textContent = "⚠ 無法連線後端";
      badge.className = "engine-status-pill missing";
    }
    updateRunButtonState();
  }

  function closeStream() {
    if (state.eventSource) {
      state.eventSource.close();
      state.eventSource = null;
    }
    if (state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
  }

  function renderJobSnapshot(snap) {
    $("#ytProgressCard").classList.remove("hidden");
    const pct = Math.max(0, Math.min(100, Number(snap.percent) || 0));
    $("#ytProgressFill").style.width = `${pct}%`;
    $("#ytJobMessage").textContent = snap.message || "";

    const metaParts = [];
    if (snap.current_title) metaParts.push(snap.current_title);
    if (snap.speed) metaParts.push(snap.speed);
    if (snap.eta) metaParts.push(`剩餘 ${snap.eta}`);
    const metaEl = $("#ytJobMeta");
    if (metaParts.length > 0 && snap.status === "running") {
      metaEl.textContent = metaParts.join(" ・ ");
      metaEl.classList.remove("hidden");
    } else {
      metaEl.classList.add("hidden");
    }

    const isRunning = snap.status === "queued" || snap.status === "running";
    $("#ytCancelBtn").classList.toggle("hidden", !isRunning);
    $("#ytOpenFolderBtn").classList.toggle("hidden", snap.status !== "done");

    const titles = {
      queued: "排隊準備中...",
      running: `下載進行中（${pct}%）`,
      done: "✅ 下載完成",
      failed: "❌ 下載失敗",
      cancelled: "⏹️ 已取消下載",
    };
    $("#ytJobTitle").textContent = titles[snap.status] || "處理中...";

    const listEl = $("#ytOutputList");
    const names = snap.output_names || [];
    if (names.length > 0) {
      listEl.innerHTML = names
        .map(
          (name) =>
            `<div class="job-file-row"><span class="job-file-name" title="${escapeHtml(name)}">${escapeHtml(name)}</span><span class="job-status done">已完成</span></div>`
        )
        .join("");
    } else {
      listEl.innerHTML = "";
    }

    if (!isRunning && state.activeJobId === snap.job_id) {
      closeStream();
      state.activeJobId = null;
      updateRunButtonState();
      if (snap.status === "done") {
        showToast("YouTube 下載完成！", "success");
      } else if (snap.status === "failed") {
        showToast(snap.message || "下載失敗", "error", 6000);
      } else if (snap.status === "cancelled") {
        showToast("已取消下載", "warning");
      }
    }
  }

  function startPolling(jobId) {
    if (state.pollTimer) return;
    state.pollTimer = setInterval(async () => {
      try {
        const resp = await fetch(`/api/yt/jobs/${jobId}`);
        if (!resp.ok) return;
        renderJobSnapshot(await resp.json());
      } catch {
        // ignore transient errors
      }
    }, 1500);
  }

  function subscribeJob(jobId) {
    closeStream();
    try {
      const es = new EventSource(`/api/yt/jobs/${jobId}/events`);
      state.eventSource = es;
      es.onmessage = (evt) => {
        try {
          renderJobSnapshot(JSON.parse(evt.data));
        } catch {
          // ignore parse error
        }
      };
      es.onerror = () => {
        if (state.activeJobId === jobId) {
          es.close();
          state.eventSource = null;
          startPolling(jobId);
        }
      };
    } catch {
      startPolling(jobId);
    }
  }

  async function startDownload() {
    const url = ($("#ytUrlInput").value || "").trim();
    if (!url) {
      showToast("請貼上 YouTube 網址", "warning");
      return;
    }
    const modeEl = document.querySelector('input[name="ytMode"]:checked');
    const mode = modeEl ? modeEl.value : "best_mp4";
    const isPlaylist = !$("#ytPlaylistRow").classList.contains("hidden") && $("#ytPlaylistCheck").checked;
    const outputDir = ($("#ytOutputDir").value || "").trim();
    if (outputDir) localStorage.setItem(STORAGE_DIR_KEY, outputDir);

    $("#ytRunBtn").disabled = true;
    try {
      const resp = await fetch("/api/yt/jobs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          url,
          mode,
          is_playlist: isPlaylist,
          output_dir: outputDir || null,
        }),
      });
      if (!resp.ok) throw new Error(await readErrorDetail(resp));
      const snap = await resp.json();
      state.activeJobId = snap.job_id;
      state.activeOutputDir = snap.output_dir;
      renderJobSnapshot(snap);
      subscribeJob(snap.job_id);
    } catch (err) {
      showToast(err.message, "error", 6000);
      updateRunButtonState();
    }
  }

  async function cancelDownload() {
    if (!state.activeJobId) return;
    try {
      const resp = await fetch(`/api/yt/jobs/${state.activeJobId}/cancel`, { method: "POST" });
      if (resp.ok) renderJobSnapshot(await resp.json());
    } catch {
      showToast("取消請求失敗", "error");
    }
  }

  async function pickFolder() {
    try {
      const resp = await fetch("/api/pick-folder", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ initial_dir: $("#ytOutputDir").value || null }),
      });
      if (!resp.ok) throw new Error(await readErrorDetail(resp));
      const data = await resp.json();
      if (data.path) {
        $("#ytOutputDir").value = data.path;
        localStorage.setItem(STORAGE_DIR_KEY, data.path);
      }
    } catch (err) {
      showToast(`選擇資料夾失敗：${err.message}`, "error");
    }
  }

  async function openFolder() {
    const dir = state.activeOutputDir || $("#ytOutputDir").value;
    if (!dir) return;
    try {
      const resp = await fetch("/api/open-folder", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: dir }),
      });
      if (!resp.ok) throw new Error(await readErrorDetail(resp));
    } catch (err) {
      showToast(`開啟資料夾失敗：${err.message}`, "error");
    }
  }

  async function updateYtDlp() {
    const btn = $("#ytUpdateBtn");
    const label = btn.querySelector(".btn-label");
    const orig = label.textContent;
    btn.disabled = true;
    label.textContent = "⏳ 更新中...";
    try {
      const resp = await fetch("/api/yt/update", { method: "POST" });
      if (!resp.ok) throw new Error(await readErrorDetail(resp));
      const data = await resp.json();
      showToast(data.message || "yt-dlp 更新完成！", "success");
      await checkYtStatus();
    } catch (err) {
      showToast(err.message, "error", 6000);
    } finally {
      btn.disabled = false;
      label.textContent = orig;
    }
  }

  // ===================== Event Bindings =====================
  $("#ytUrlInput").addEventListener("input", () => {
    const url = ($("#ytUrlInput").value || "").trim();
    const hasList = url.includes("list=");
    $("#ytPlaylistRow").classList.toggle("hidden", !hasList);
    if (!hasList) $("#ytPlaylistCheck").checked = false;
    updateRunButtonState();
  });

  $("#ytUrlInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !$("#ytRunBtn").disabled) startDownload();
  });

  $("#ytOutputDir").addEventListener("change", () => {
    const val = ($("#ytOutputDir").value || "").trim();
    if (val) localStorage.setItem(STORAGE_DIR_KEY, val);
  });

  $("#ytPickFolderBtn").addEventListener("click", pickFolder);
  $("#ytRunBtn").addEventListener("click", startDownload);
  $("#ytCancelBtn").addEventListener("click", cancelDownload);
  $("#ytOpenFolderBtn").addEventListener("click", openFolder);
  $("#ytUpdateBtn").addEventListener("click", updateYtDlp);
  $("#ytRecheckBtn").addEventListener("click", checkYtStatus);

  checkYtStatus();
})();
