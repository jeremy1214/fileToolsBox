(() => {
  "use strict";

  const {
    $,
    escapeHtml,
    showToast,
    readErrorDetail,
    setButtonLoading,
    subscribeJobStream,
    bindFolderControl,
  } = window.FileTools;

  const STORAGE_DIR_KEY = "filetools-yt-output-dir";

  const state = {
    available: false,
    activeJobId: null,
    activeOutputDir: null,
    stream: null,
  };

  const folderCtrl = bindFolderControl({
    inputEl: $("#ytOutputDir"),
    pickBtn: $("#ytPickFolderBtn"),
    openBtn: $("#ytOpenFolderBtn"),
    storageKey: STORAGE_DIR_KEY,
    dialogTitle: "選擇 YouTube 下載資料夾",
    getOpenPath: () => state.activeOutputDir || $("#ytOutputDir").value,
  });

  function updateRunButtonState() {
    const url = ($("#ytUrlInput").value || "").trim();
    $("#ytRunBtn").disabled = !state.available || !url || Boolean(state.activeJobId);
  }

  async function checkYtStatus() {
    const badge = $("#ytStatusBadge");
    const banner = $("#ytSetupBanner");
    const cookieHint = $("#ytCookieHint");
    try {
      const resp = await fetch("/api/yt/status");
      const data = await resp.json();
      state.available = Boolean(data.available);
      folderCtrl.setDefaultDir(data.default_output_dir);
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
    if (state.stream) {
      state.stream.close();
      state.stream = null;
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
    listEl.innerHTML = names.length > 0
      ? names
          .map(
            (name) =>
              `<div class="job-file-row"><span class="job-file-name" title="${escapeHtml(name)}">${escapeHtml(name)}</span><span class="job-status-tag done">已完成</span></div>`
          )
          .join("")
      : "";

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
      closeStream();
      state.stream = subscribeJobStream("/api/yt/jobs", snap.job_id, {
        onSnapshot: renderJobSnapshot,
        onError: (err) => {
          closeStream();
          state.activeJobId = null;
          $("#ytCancelBtn").classList.add("hidden");
          $("#ytJobTitle").textContent = "❌ 無法追蹤下載狀態";
          $("#ytJobMessage").textContent = err.message;
          updateRunButtonState();
          showToast(err.message, "error", 6000);
        },
      });
    } catch (err) {
      showToast(err.message, "error", 6000);
      updateRunButtonState();
    }
  }

  async function cancelDownload() {
    if (!state.activeJobId) return;
    try {
      const resp = await fetch(`/api/yt/jobs/${encodeURIComponent(state.activeJobId)}/cancel`, { method: "POST" });
      if (resp.ok) renderJobSnapshot(await resp.json());
    } catch {
      showToast("取消請求失敗", "error");
    }
  }

  async function updateYtDlp() {
    const btn = $("#ytUpdateBtn");
    setButtonLoading(btn, true, "更新中...");
    try {
      const resp = await fetch("/api/yt/update", { method: "POST" });
      if (!resp.ok) throw new Error(await readErrorDetail(resp));
      const data = await resp.json();
      showToast(data.message || "yt-dlp 更新完成！", "success");
      await checkYtStatus();
    } catch (err) {
      showToast(err.message, "error", 6000);
    } finally {
      setButtonLoading(btn, false);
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

  $("#ytRunBtn").addEventListener("click", startDownload);
  $("#ytCancelBtn").addEventListener("click", cancelDownload);
  $("#ytUpdateBtn").addEventListener("click", updateYtDlp);
  $("#ytRecheckBtn").addEventListener("click", checkYtStatus);

  checkYtStatus();
})();
