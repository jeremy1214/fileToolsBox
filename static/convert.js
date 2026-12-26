(() => {
  "use strict";

  const {
    $,
    $$,
    formatBytes,
    escapeHtml,
    showToast,
    readErrorDetail,
    setupDropzone,
    setButtonLoading,
    subscribeJobStream,
    bindFolderControl,
  } = window.FileTools;

  const QUICK_PRIORITY = [
    "mp4", "mkv", "webm", "gif", "mp3", "wav", "m4a",
    "jpg", "png", "webp", "pdf", "docx", "xlsx", "pptx", "txt", "zip",
  ];

  const STORAGE_DIR_KEY = "filetools-output-dir";

  const state = {
    installed: false,
    files: [],
    commonTargets: [], // [{ext, needs_engines}]
    perExtension: {},
    hasExtensionless: false,
    formatSeq: 0,
    selectedTarget: "",
    activeJobId: null,
    downloadJobId: null,
    activeOutputDir: null,
    isRunning: false,
    stream: null,
  };

  function getExt(filename) {
    const idx = filename.lastIndexOf(".");
    if (idx <= 0 || idx === filename.length - 1) return "";
    return filename.slice(idx + 1).toLowerCase();
  }

  const folderCtrl = bindFolderControl({
    inputEl: $("#convertOutputDir"),
    pickBtn: $("#convertPickFolderBtn"),
    openBtn: $("#convertOpenFolderBtn"),
    storageKey: STORAGE_DIR_KEY,
    dialogTitle: "選擇轉檔輸出資料夾",
    getOpenPath: () => state.activeOutputDir || $("#convertOutputDir").value,
  });

  // ===================== Filee Status & Install =====================
  async function checkFileeStatus() {
    const badge = $("#fileeStatusBadge");
    const banner = $("#fileeSetupBanner");
    try {
      const resp = await fetch("/api/filee/status");
      const data = await resp.json();
      state.installed = Boolean(data.installed);
      folderCtrl.setDefaultDir(data.default_output_dir);

      if (state.installed) {
        const ver = data.version ? ` ${data.version}` : "";
        badge.textContent = `✓ Filee 就緒${ver}`;
        badge.className = "engine-status-pill ready";
        banner.classList.add("hidden");
      } else {
        badge.textContent = "⚠ 尚未安裝 Filee";
        badge.className = "engine-status-pill missing";
        banner.classList.remove("hidden");
      }
      updateRunButtonState();
    } catch {
      badge.textContent = "⚠ 無法連線後端";
      badge.className = "engine-status-pill missing";
    }
  }

  async function installFileePortable() {
    const btn = $("#fileeInstallBtn");
    setButtonLoading(btn, true, "正在下載並安裝 Filee...");
    try {
      const resp = await fetch("/api/filee/install", { method: "POST" });
      if (!resp.ok) throw new Error(await readErrorDetail(resp));
      showToast("Filee Portable 版安裝完成！", "success");
      await checkFileeStatus();
      if (state.files.length > 0) await refreshAvailableFormats();
    } catch (err) {
      showToast(`安裝失敗：${err.message}`, "error", 6000);
    } finally {
      setButtonLoading(btn, false);
    }
  }

  // ===================== File Queue & Formats =====================
  function renderFileList() {
    const hasFiles = state.files.length > 0;
    $("#convertDropzone").classList.toggle("hidden", hasFiles);
    $("#convertListHeader").classList.toggle("hidden", !hasFiles);
    $("#convertClearBtn").classList.toggle("hidden", !hasFiles);
    $("#convertOptionsCard").classList.toggle("hidden", !hasFiles);

    const totalSize = state.files.reduce((acc, f) => acc + f.size, 0);
    $("#convertStats").textContent = `已選擇 ${state.files.length} 個檔案（共 ${formatBytes(totalSize)}）`;

    const listEl = $("#convertFileList");
    listEl.innerHTML = "";
    state.files.forEach((file, idx) => {
      const ext = getExt(file.name) || "FILE";
      const row = document.createElement("div");
      row.className = "convert-file-item";
      row.innerHTML = `
        <div class="convert-file-meta">
          <span class="ext-badge">${escapeHtml(ext)}</span>
          <div class="file-summary-meta">
            <div class="file-summary-name" title="${escapeHtml(file.name)}">${escapeHtml(file.name)}</div>
            <div class="file-summary-sub"><span>${formatBytes(file.size)}</span></div>
          </div>
        </div>
        <button class="btn-icon danger" data-remove="${idx}" title="移除">✕</button>
      `;
      row.querySelector("[data-remove]").addEventListener("click", () => {
        state.files.splice(idx, 1);
        renderFileList();
        refreshAvailableFormats();
      });
      listEl.appendChild(row);
    });
  }

  function updateEngineHint() {
    const hint = $("#convertEngineHint");
    const found = state.commonTargets.find((t) => t.ext === state.selectedTarget);
    if (found && found.needs_engines && found.needs_engines.length > 0) {
      hint.textContent = `首次轉換需自動下載引擎：${found.needs_engines.join(", ")}`;
      hint.classList.remove("hidden");
    } else {
      hint.classList.add("hidden");
    }
  }

  function renderFormatControls(filterText = "") {
    const chipsEl = $("#convertQuickChips");
    const selectEl = $("#convertTargetSelect");
    const warnEl = $("#convertNoCommonWarning");

    chipsEl.innerHTML = "";
    selectEl.innerHTML = "";

    if (!state.installed) {
      warnEl.textContent = "請先安裝 Filee 引擎後再選擇目標格式。";
      warnEl.classList.remove("hidden");
      updateRunButtonState();
      return;
    }

    if (state.hasExtensionless) {
      warnEl.textContent = "清單中包含沒有副檔名的檔案，請移除或補上副檔名後再轉檔。";
      warnEl.classList.remove("hidden");
      state.selectedTarget = "";
      updateEngineHint();
      updateRunButtonState();
      return;
    }

    if (state.commonTargets.length === 0) {
      const extList = Object.keys(state.perExtension || {});
      if (extList.length > 1) {
        const summary = extList
          .map((e) => `.${e}（${(state.perExtension[e] || []).length} 種）`)
          .join("、");
        warnEl.textContent = `選取的檔案類型（${summary}）沒有共同的可轉換目標格式，請分批處理不同類型的檔案。`;
      } else {
        warnEl.textContent = "目前選取的檔案沒有可轉換的目標格式。";
      }
      warnEl.classList.remove("hidden");
      state.selectedTarget = "";
      updateEngineHint();
      updateRunButtonState();
      return;
    }

    warnEl.classList.add("hidden");

    const q = filterText.trim().toLowerCase();
    const filtered = q
      ? state.commonTargets.filter((t) => t.ext.includes(q))
      : state.commonTargets;

    const sortedForChips = [...state.commonTargets].sort((a, b) => {
      const ia = QUICK_PRIORITY.indexOf(a.ext);
      const ib = QUICK_PRIORITY.indexOf(b.ext);
      const ra = ia === -1 ? 999 : ia;
      const rb = ib === -1 ? 999 : ib;
      return ra - rb || a.ext.localeCompare(b.ext);
    });
    const quickList = sortedForChips.slice(0, 10);

    if (!state.selectedTarget || !state.commonTargets.some((t) => t.ext === state.selectedTarget)) {
      state.selectedTarget = quickList[0]?.ext || state.commonTargets[0].ext;
    }

    quickList.forEach((item) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `format-chip${item.ext === state.selectedTarget ? " active" : ""}`;
      btn.textContent = item.ext.toUpperCase();
      btn.addEventListener("click", () => {
        state.selectedTarget = item.ext;
        renderFormatControls($("#convertFormatSearch").value);
      });
      chipsEl.appendChild(btn);
    });

    filtered.forEach((item) => {
      const opt = document.createElement("option");
      opt.value = item.ext;
      const engSuffix = item.needs_engines?.length ? `（需 ${item.needs_engines.join("/")}）` : "";
      opt.textContent = `.${item.ext.toUpperCase()}${engSuffix}`;
      if (item.ext === state.selectedTarget) opt.selected = true;
      selectEl.appendChild(opt);
    });

    updateEngineHint();
    updateRunButtonState();
  }

  async function refreshAvailableFormats() {
    const seq = ++state.formatSeq;
    if (state.files.length === 0) {
      state.commonTargets = [];
      state.perExtension = {};
      state.hasExtensionless = false;
      state.selectedTarget = "";
      return;
    }
    if (!state.installed) {
      renderFormatControls();
      return;
    }

    const rawExts = state.files.map((f) => getExt(f.name));
    state.hasExtensionless = rawExts.some((e) => !e);
    if (state.hasExtensionless) {
      state.commonTargets = [];
      state.perExtension = {};
      renderFormatControls();
      return;
    }

    const exts = Array.from(new Set(rawExts));
    try {
      const resp = await fetch(`/api/convert/formats?exts=${encodeURIComponent(exts.join(","))}`);
      if (seq !== state.formatSeq) return;
      if (!resp.ok) throw new Error(await readErrorDetail(resp));
      const data = await resp.json();
      if (seq !== state.formatSeq) return;
      state.commonTargets = data.common_targets || [];
      state.perExtension = data.per_extension || {};
      renderFormatControls($("#convertFormatSearch").value);
    } catch (err) {
      if (seq !== state.formatSeq) return;
      state.commonTargets = [];
      state.perExtension = {};
      renderFormatControls();
      showToast(`無法查詢支援格式：${err.message}`, "error");
    }
  }

  function updateRunButtonState() {
    const btn = $("#convertRunBtn");
    btn.disabled = !state.installed || state.files.length === 0 || !state.selectedTarget || state.isRunning;
  }

  // ===================== Output Mode =====================
  function getSelectedOutputMode() {
    const checked = document.querySelector('input[name="convertOutputMode"]:checked');
    return checked ? checked.value : "download";
  }

  function syncOutputModeUI() {
    $("#convertFolderGroup").classList.toggle("hidden", getSelectedOutputMode() !== "local_folder");
  }

  // ===================== Job Execution & SSE Progress =====================
  function stopStream() {
    if (state.stream) {
      state.stream.close();
      state.stream = null;
    }
  }

  function statusLabel(st) {
    const map = {
      pending: "等待中",
      running: "轉換中",
      done: "已完成",
      failed: "失敗",
      cancelled: "已取消",
    };
    return map[st] || st;
  }

  function renderJobSnapshot(snap) {
    $("#convertProgressCard").classList.remove("hidden");
    $("#convertProgressFill").style.width = `${snap.overall_percent || 0}%`;
    $("#convertJobMessage").textContent = snap.message || "";

    const isRunning = snap.status === "queued" || snap.status === "running";
    state.isRunning = isRunning;

    const titleMap = {
      queued: "排隊中...",
      running: `轉檔進行中（${snap.overall_percent || 0}%）`,
      done: "✅ 轉檔完成",
      partial: "⚠️ 部分檔案轉檔完成",
      failed: "❌ 轉檔失敗",
      cancelled: "⏹️ 轉檔已取消",
    };
    $("#convertJobTitle").textContent = titleMap[snap.status] || snap.status;

    $("#convertCancelBtn").classList.toggle("hidden", !isRunning);
    const canDownload = !isRunning && snap.output_mode === "download" && snap.succeeded_count > 0;
    const canOpenFolder = !isRunning && snap.output_mode === "local_folder" && snap.succeeded_count > 0 && snap.output_dir;
    $("#convertDownloadBtn").classList.toggle("hidden", !canDownload);
    $("#convertOpenFolderBtn").classList.toggle("hidden", !canOpenFolder);
    if (snap.output_dir) state.activeOutputDir = snap.output_dir;

    const listEl = $("#convertJobFileList");
    listEl.innerHTML = "";
    (snap.files || []).forEach((f) => {
      const row = document.createElement("div");
      row.className = "job-file-row";
      const detail = f.error ? ` — ${escapeHtml(f.error)}` : (f.message ? ` · ${escapeHtml(f.message)}` : "");
      row.innerHTML = `
        <span>${escapeHtml(f.original_name)}<small style="color:var(--text-muted)">${detail}</small></span>
        <span class="job-status-tag ${escapeHtml(f.status)}">${escapeHtml(statusLabel(f.status))} ${f.status === "running" ? `${f.percent}%` : ""}</span>
      `;
      listEl.appendChild(row);
    });

    if (!isRunning) {
      stopStream();
      state.activeJobId = null;
      updateRunButtonState();
    }
  }

  async function startConvert() {
    if (!state.installed || state.files.length === 0 || !state.selectedTarget) return;

    const outputMode = getSelectedOutputMode();
    const outputDir = $("#convertOutputDir").value.trim();
    if (outputMode === "local_folder") {
      if (!outputDir) {
        showToast("請輸入或選擇本機輸出資料夾", "error");
        return;
      }
      localStorage.setItem(STORAGE_DIR_KEY, outputDir);
    }

    const fd = new FormData();
    state.files.forEach((f) => fd.append("files", f, f.name));
    fd.append("target_ext", state.selectedTarget);
    fd.append("output_mode", outputMode);
    if (outputMode === "local_folder") fd.append("output_dir", outputDir);
    const quality = $("#convertQuality").value;
    if (quality) fd.append("quality", quality);

    const runBtn = $("#convertRunBtn");
    setButtonLoading(runBtn, true, "上傳並建立任務中...");

    try {
      const resp = await fetch("/api/convert/jobs", { method: "POST", body: fd });
      if (!resp.ok) throw new Error(await readErrorDetail(resp));
      const snap = await resp.json();
      state.activeJobId = snap.job_id;
      state.downloadJobId = snap.job_id;
      state.isRunning = true;
      renderJobSnapshot(snap);
      stopStream();
      state.stream = subscribeJobStream("/api/convert/jobs", snap.job_id, {
        onSnapshot: renderJobSnapshot,
        onError: (err) => {
          stopStream();
          state.activeJobId = null;
          state.isRunning = false;
          $("#convertCancelBtn").classList.add("hidden");
          $("#convertJobTitle").textContent = "❌ 無法追蹤任務狀態";
          $("#convertJobMessage").textContent = err.message;
          updateRunButtonState();
          showToast(err.message, "error", 6000);
        },
      });
    } catch (err) {
      state.isRunning = false;
      showToast(`啟動轉檔失敗：${err.message}`, "error", 6000);
    } finally {
      setButtonLoading(runBtn, false);
      updateRunButtonState();
    }
  }

  // ===================== Wire Events =====================
  function addFiles(newFiles) {
    if (!newFiles || newFiles.length === 0) return;
    state.files.push(...newFiles);
    renderFileList();
    refreshAvailableFormats();
  }

  setupDropzone($("#convertDropzone"), $("#convertInput"), addFiles);

  $("#convertAddMoreBtn")?.addEventListener("click", () => $("#convertInput").click());
  $("#convertClearBtn")?.addEventListener("click", () => {
    if (state.activeJobId && state.isRunning) {
      fetch(`/api/convert/jobs/${encodeURIComponent(state.activeJobId)}/cancel`, { method: "POST" }).catch(() => {});
    }
    stopStream();
    state.activeJobId = null;
    state.downloadJobId = null;
    state.isRunning = false;
    state.files = [];
    state.commonTargets = [];
    state.perExtension = {};
    state.hasExtensionless = false;
    state.selectedTarget = "";
    $("#convertCancelBtn").classList.add("hidden");
    renderFileList();
    $("#convertProgressCard").classList.add("hidden");
    updateRunButtonState();
  });
  $("#convertFormatSearch")?.addEventListener("input", (e) => renderFormatControls(e.target.value));
  $("#convertTargetSelect")?.addEventListener("change", (e) => {
    state.selectedTarget = e.target.value;
    renderFormatControls($("#convertFormatSearch").value);
  });
  $$('input[name="convertOutputMode"]').forEach((r) => r.addEventListener("change", syncOutputModeUI));
  $("#convertRunBtn")?.addEventListener("click", startConvert);
  $("#fileeInstallBtn")?.addEventListener("click", installFileePortable);
  $("#fileeRecheckBtn")?.addEventListener("click", async () => {
    await checkFileeStatus();
    if (state.files.length > 0) await refreshAvailableFormats();
  });

  $("#convertCancelBtn")?.addEventListener("click", async () => {
    if (!state.activeJobId) return;
    await fetch(`/api/convert/jobs/${encodeURIComponent(state.activeJobId)}/cancel`, { method: "POST" });
  });

  $("#convertDownloadBtn")?.addEventListener("click", () => {
    if (!state.downloadJobId) return;
    window.location.href = `/api/convert/jobs/${encodeURIComponent(state.downloadJobId)}/download`;
  });

  syncOutputModeUI();
  checkFileeStatus();
})();
