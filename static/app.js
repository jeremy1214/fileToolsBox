(() => {
  "use strict";

  // ===================== Utilities =====================
  const { $, $$, formatBytes, escapeHtml, showToast, readErrorDetail, setupDropzone } = window.FileTools;

  function extractFilename(resp, fallback) {
    const cd = resp.headers.get("Content-Disposition") || "";
    const utf8Match = cd.match(/filename\*=UTF-8''([^;]+)/i);
    if (utf8Match) {
      try {
        return decodeURIComponent(utf8Match[1]);
      } catch {
        // ignore
      }
    }
    const asciiMatch = cd.match(/filename="([^"]+)"/i);
    if (asciiMatch) return asciiMatch[1];
    return fallback;
  }

  function downloadBlob(blob, filename) {
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
  }

  function setLoading(btn, loading, loadingText = "處理中...") {
    const label = btn.querySelector(".btn-label");
    if (loading) {
      btn.dataset.origText = label ? label.textContent : btn.textContent;
      btn.disabled = true;
      if (label) label.textContent = `⏳ ${loadingText}`;
      else btn.textContent = `⏳ ${loadingText}`;
    } else {
      btn.disabled = false;
      const orig = btn.dataset.origText;
      if (orig) {
        if (label) label.textContent = orig;
        else btn.textContent = orig;
      }
    }
  }

  function renderSummaryCard(el, info) {
    const thumbHtml = info.thumbnail
      ? `<img class="file-summary-thumb" src="${info.thumbnail}" alt="預覽" />`
      : `<div class="file-summary-thumb-placeholder">${info.is_encrypted ? "🔒" : "📄"}</div>`;
    const pagesText = info.page_count ? `<span>共 ${info.page_count} 頁</span>` : "";
    const lockBadge = info.is_encrypted
      ? `<span class="badge-lock">${info.needs_password ? "🔒 需要密碼" : "🔓 權限鎖定"}</span>`
      : "";
    el.innerHTML = `
      ${thumbHtml}
      <div class="file-summary-meta">
        <div class="file-summary-name" title="${escapeHtml(info.filename)}">${escapeHtml(info.filename)}</div>
        <div class="file-summary-sub">
          <span>${formatBytes(info.size)}</span>
          ${pagesText}
          ${lockBadge}
        </div>
      </div>
    `;
  }

  async function inspectPdf(file, { includeThumbnails = false } = {}) {
    const fd = new FormData();
    fd.append("file", file);
    fd.append("include_thumbnails", includeThumbnails ? "true" : "false");
    const resp = await fetch("/api/inspect", { method: "POST", body: fd });
    if (!resp.ok) throw new Error(await readErrorDetail(resp));
    return resp.json();
  }

  // ===================== Navigation & Theme =====================
  $$(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tab = btn.dataset.tab;
      $$(".nav-item").forEach((b) => {
        b.classList.toggle("active", b === btn);
        b.setAttribute("aria-selected", b === btn ? "true" : "false");
      });
      $$(".panel").forEach((p) => p.classList.toggle("active", p.id === `panel-${tab}`));
    });
  });

  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    $("#themeIcon").textContent = theme === "dark" ? "☀️" : "🌙";
    $("#themeLabel").textContent = theme === "dark" ? "淺色模式" : "深色模式";
    localStorage.setItem("filetools-theme", theme);
  }
  const savedTheme = localStorage.getItem("filetools-theme") || localStorage.getItem("pdftools-theme") || "light";
  applyTheme(savedTheme);
  $("#themeToggle").addEventListener("click", () => {
    const current = document.documentElement.getAttribute("data-theme");
    applyTheme(current === "dark" ? "light" : "dark");
  });

  // ===================== 1. MERGE PDF =====================
  const mergeState = { items: [], dragIdx: null };

  function renderMergeList() {
    const listEl = $("#mergeList");
    const hasItems = mergeState.items.length > 0;
    $("#mergeDropzone").classList.toggle("hidden", hasItems);
    $("#mergeListHeader").classList.toggle("hidden", !hasItems);
    $("#mergeActionBar").classList.toggle("hidden", !hasItems);
    $("#mergeClearBtn").classList.toggle("hidden", !hasItems);

    const totalPages = mergeState.items.reduce((acc, it) => acc + (it.info?.page_count || 0), 0);
    const totalSize = mergeState.items.reduce((acc, it) => acc + it.file.size, 0);
    $("#mergeStats").textContent = `已選擇 ${mergeState.items.length} 個檔案・共 ${totalPages} 頁（${formatBytes(totalSize)}）— 可拖曳調整順序`;

    listEl.innerHTML = "";
    mergeState.items.forEach((item, idx) => {
      const card = document.createElement("div");
      card.className = "merge-item";
      card.draggable = true;
      card.dataset.index = idx;

      const thumbHtml = item.info?.thumbnail
        ? `<img class="file-summary-thumb" src="${item.info.thumbnail}" alt="" />`
        : `<div class="file-summary-thumb-placeholder">${item.info?.needs_password ? "🔒" : "📄"}</div>`;
      const pagesLabel = item.info?.needs_password
        ? `<span class="badge-lock">🔒 已加密（請先解密）</span>`
        : `<span>${item.info?.page_count ?? "..."} 頁</span>`;

      card.innerHTML = `
        <span class="drag-handle" title="拖曳排序">⋮⋮</span>
        <span class="order-badge">${idx + 1}</span>
        ${thumbHtml}
        <div class="file-summary-meta">
          <div class="file-summary-name" title="${escapeHtml(item.file.name)}">${escapeHtml(item.file.name)}</div>
          <div class="file-summary-sub">
            <span>${formatBytes(item.file.size)}</span>
            ${pagesLabel}
          </div>
        </div>
        <div class="item-actions">
          <button class="btn-icon" data-act="up" title="上移" ${idx === 0 ? "disabled" : ""}>↑</button>
          <button class="btn-icon" data-act="down" title="下移" ${idx === mergeState.items.length - 1 ? "disabled" : ""}>↓</button>
          <button class="btn-icon danger" data-act="remove" title="移除">✕</button>
        </div>
      `;

      card.addEventListener("dragstart", () => {
        mergeState.dragIdx = idx;
        card.classList.add("dragging");
      });
      card.addEventListener("dragend", () => {
        mergeState.dragIdx = null;
        card.classList.remove("dragging");
        $$(".merge-item.drag-over").forEach((el) => el.classList.remove("drag-over"));
      });
      card.addEventListener("dragover", (e) => {
        e.preventDefault();
        if (mergeState.dragIdx !== null && mergeState.dragIdx !== idx) {
          card.classList.add("drag-over");
        }
      });
      card.addEventListener("dragleave", () => card.classList.remove("drag-over"));
      card.addEventListener("drop", (e) => {
        e.preventDefault();
        card.classList.remove("drag-over");
        if (mergeState.dragIdx !== null && mergeState.dragIdx !== idx) {
          const [moved] = mergeState.items.splice(mergeState.dragIdx, 1);
          mergeState.items.splice(idx, 0, moved);
          mergeState.dragIdx = null;
          renderMergeList();
        }
      });

      card.querySelector('[data-act="up"]').addEventListener("click", () => {
        if (idx > 0) {
          [mergeState.items[idx - 1], mergeState.items[idx]] = [mergeState.items[idx], mergeState.items[idx - 1]];
          renderMergeList();
        }
      });
      card.querySelector('[data-act="down"]').addEventListener("click", () => {
        if (idx < mergeState.items.length - 1) {
          [mergeState.items[idx + 1], mergeState.items[idx]] = [mergeState.items[idx], mergeState.items[idx + 1]];
          renderMergeList();
        }
      });
      card.querySelector('[data-act="remove"]').addEventListener("click", () => {
        mergeState.items.splice(idx, 1);
        renderMergeList();
      });

      listEl.appendChild(card);
    });
  }

  async function addMergeFiles(files) {
    const pdfs = files.filter((f) => f.name.toLowerCase().endsWith(".pdf") || f.type === "application/pdf");
    if (pdfs.length === 0) {
      showToast("請選擇 PDF 檔案", "warning");
      return;
    }
    for (const file of pdfs) {
      const entry = { file, info: null };
      mergeState.items.push(entry);
      renderMergeList();
      try {
        entry.info = await inspectPdf(file);
        renderMergeList();
      } catch (err) {
        showToast(`無法讀取 ${file.name}：${err.message}`, "error");
        mergeState.items = mergeState.items.filter((x) => x !== entry);
        renderMergeList();
      }
    }
  }

  setupDropzone($("#mergeDropzone"), $("#mergeInput"), addMergeFiles);
  $("#mergeAddMoreBtn").addEventListener("click", () => $("#mergeInput").click());
  $("#mergeClearBtn").addEventListener("click", () => {
    mergeState.items = [];
    renderMergeList();
  });

  $("#mergeRunBtn").addEventListener("click", async () => {
    if (mergeState.items.length < 2) {
      showToast("請至少加入 2 個 PDF 檔案才能合併", "warning");
      return;
    }
    const encryptedItem = mergeState.items.find((it) => it.info?.needs_password);
    if (encryptedItem) {
      showToast(`「${encryptedItem.file.name}」已加密，請先解除密碼再合併`, "warning");
      return;
    }
    const btn = $("#mergeRunBtn");
    setLoading(btn, true, "正在合併...");
    try {
      const fd = new FormData();
      mergeState.items.forEach((it) => fd.append("files", it.file));
      fd.append("output_name", $("#mergeOutputName").value || "合併文件.pdf");
      const resp = await fetch("/api/merge", { method: "POST", body: fd });
      if (!resp.ok) throw new Error(await readErrorDetail(resp));
      const blob = await resp.blob();
      const filename = extractFilename(resp, "合併文件.pdf");
      const pages = resp.headers.get("X-Total-Pages") || "";
      downloadBlob(blob, filename);
      showToast(`合併完成！共 ${pages} 頁（${formatBytes(blob.size)}）`, "success");
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      setLoading(btn, false);
    }
  });

  // ===================== 2. SPLIT / EXTRACT =====================
  const splitState = {
    file: null,
    info: null,
    selected: new Set(),
    lastClicked: null,
  };

  function setToRangeString(set) {
    const sorted = Array.from(set).sort((a, b) => a - b);
    if (sorted.length === 0) return "";
    const parts = [];
    let start = sorted[0];
    let prev = sorted[0];
    for (let i = 1; i < sorted.length; i++) {
      if (sorted[i] === prev + 1) {
        prev = sorted[i];
      } else {
        parts.push(start === prev ? `${start}` : `${start}-${prev}`);
        start = sorted[i];
        prev = sorted[i];
      }
    }
    parts.push(start === prev ? `${start}` : `${start}-${prev}`);
    return parts.join(", ");
  }

  function parseRangeToSet(str, maxPage) {
    const result = new Set();
    if (!str.trim()) return result;
    const tokens = str.split(/[,，\s]+/).filter(Boolean);
    for (const token of tokens) {
      if (token.includes("-")) {
        const [a, b] = token.split("-").map((s) => parseInt(s.trim(), 10));
        if (Number.isInteger(a) && Number.isInteger(b)) {
          const lo = Math.max(1, Math.min(a, b));
          const hi = Math.min(maxPage, Math.max(a, b));
          for (let p = lo; p <= hi; p++) result.add(p);
        }
      } else {
        const p = parseInt(token, 10);
        if (Number.isInteger(p) && p >= 1 && p <= maxPage) result.add(p);
      }
    }
    return result;
  }

  function syncSplitThumbsFromSet() {
    $$("#splitThumbGrid .thumb-card").forEach((card) => {
      const p = parseInt(card.dataset.page, 10);
      const isSel = splitState.selected.has(p);
      card.classList.toggle("selected", isSel);
      card.querySelector(".thumb-check").textContent = isSel ? "✓" : "";
    });
    $("#splitHint").textContent = `已選取 ${splitState.selected.size} / ${splitState.info?.page_count || 0} 頁（點擊縮圖選取，按住 Shift 可連續選取）`;
  }

  function renderSplitThumbnails() {
    const grid = $("#splitThumbGrid");
    grid.innerHTML = "";
    const thumbs = splitState.info?.thumbnails || [];
    thumbs.forEach(({ page, thumb }) => {
      const card = document.createElement("div");
      card.className = "thumb-card";
      card.dataset.page = page;
      card.innerHTML = `
        <span class="thumb-check"></span>
        <img src="${thumb}" alt="第 ${page} 頁" loading="lazy" />
        <span class="thumb-label">第 ${page} 頁</span>
      `;
      card.addEventListener("click", (e) => {
        if (e.shiftKey && splitState.lastClicked !== null) {
          const lo = Math.min(splitState.lastClicked, page);
          const hi = Math.max(splitState.lastClicked, page);
          for (let p = lo; p <= hi; p++) splitState.selected.add(p);
        } else {
          if (splitState.selected.has(page)) splitState.selected.delete(page);
          else splitState.selected.add(page);
        }
        splitState.lastClicked = page;
        $("#splitRangeInput").value = setToRangeString(splitState.selected);
        syncSplitThumbsFromSet();
      });
      grid.appendChild(card);
    });
    if (splitState.info?.thumbnails_truncated) {
      const note = document.createElement("div");
      note.className = "status-banner info";
      note.style.gridColumn = "1 / -1";
      note.textContent = `檔案頁數較多（共 ${splitState.info.page_count} 頁），縮圖僅預覽前 ${thumbs.length} 頁；您仍可直接在上方輸入任意頁碼範圍。`;
      grid.appendChild(note);
    }
    syncSplitThumbsFromSet();
  }

  async function loadSplitFile(files) {
    const file = files[0];
    if (!file) return;
    showToast("正在產生頁面縮圖，請稍候...", "info", 2200);
    try {
      const info = await inspectPdf(file, { includeThumbnails: true });
      if (info.needs_password) {
        showToast("此 PDF 已加密，請先到「解除密碼」移除密碼", "warning");
        return;
      }
      splitState.file = file;
      splitState.info = info;
      splitState.selected = new Set();
      splitState.lastClicked = null;
      $("#splitDropzone").classList.add("hidden");
      $("#splitWorkspace").classList.remove("hidden");
      $("#splitClearBtn").classList.remove("hidden");
      renderSummaryCard($("#splitFileSummary"), info);
      $("#splitRangeInput").value = "";
      $("#splitOutputName").value = `${file.name.replace(/\.pdf$/i, "")}_擷取`;
      renderSplitThumbnails();
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  setupDropzone($("#splitDropzone"), $("#splitInput"), loadSplitFile);
  $("#splitClearBtn").addEventListener("click", () => {
    splitState.file = null;
    splitState.info = null;
    splitState.selected.clear();
    $("#splitDropzone").classList.remove("hidden");
    $("#splitWorkspace").classList.add("hidden");
    $("#splitClearBtn").classList.add("hidden");
  });

  $("#splitRangeInput").addEventListener("input", (e) => {
    if (!splitState.info) return;
    splitState.selected = parseRangeToSet(e.target.value, splitState.info.page_count);
    syncSplitThumbsFromSet();
  });

  $("#splitSelectAll").addEventListener("click", () => {
    if (!splitState.info) return;
    splitState.selected = new Set(Array.from({ length: splitState.info.page_count }, (_, i) => i + 1));
    $("#splitRangeInput").value = setToRangeString(splitState.selected);
    syncSplitThumbsFromSet();
  });
  $("#splitSelectNone").addEventListener("click", () => {
    splitState.selected.clear();
    $("#splitRangeInput").value = "";
    syncSplitThumbsFromSet();
  });
  $("#splitSelectOdd").addEventListener("click", () => {
    if (!splitState.info) return;
    splitState.selected = new Set();
    for (let p = 1; p <= splitState.info.page_count; p += 2) splitState.selected.add(p);
    $("#splitRangeInput").value = setToRangeString(splitState.selected);
    syncSplitThumbsFromSet();
  });
  $("#splitSelectEven").addEventListener("click", () => {
    if (!splitState.info) return;
    splitState.selected = new Set();
    for (let p = 2; p <= splitState.info.page_count; p += 2) splitState.selected.add(p);
    $("#splitRangeInput").value = setToRangeString(splitState.selected);
    syncSplitThumbsFromSet();
  });

  $("#splitRunBtn").addEventListener("click", async () => {
    if (!splitState.file) return;
    const mode = document.querySelector('input[name="splitMode"]:checked').value;
    const pagesVal = $("#splitRangeInput").value.trim();
    if (mode === "extract" && !pagesVal) {
      showToast("請先點選縮圖或輸入要擷取的頁碼範圍", "warning");
      return;
    }
    const btn = $("#splitRunBtn");
    setLoading(btn, true, "正在拆分...");
    try {
      const fd = new FormData();
      fd.append("file", splitState.file);
      fd.append("mode", mode);
      fd.append("pages", pagesVal);
      fd.append("output_name", $("#splitOutputName").value.trim());
      const resp = await fetch("/api/split", { method: "POST", body: fd });
      if (!resp.ok) throw new Error(await readErrorDetail(resp));
      const blob = await resp.blob();
      const filename = extractFilename(resp, mode === "each_page" ? "拆分頁面.zip" : "擷取頁面.pdf");
      const count = resp.headers.get("X-Extracted-Pages") || "";
      downloadBlob(blob, filename);
      showToast(`拆分完成！共匯出 ${count} 頁`, "success");
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      setLoading(btn, false);
    }
  });

  // ===================== 3. UNLOCK PDF =====================
  const unlockState = { file: null, info: null };

  async function loadUnlockFile(files) {
    const file = files[0];
    if (!file) return;
    try {
      const info = await inspectPdf(file);
      unlockState.file = file;
      unlockState.info = info;

      $("#unlockDropzone").classList.add("hidden");
      $("#unlockCard").classList.remove("hidden");
      $("#unlockClearBtn").classList.remove("hidden");
      renderSummaryCard($("#unlockFileSummary"), info);

      const banner = $("#unlockStatusBanner");
      const pwdRow = $("#unlockPasswordRow");
      const pwdInput = $("#unlockPasswordInput");
      pwdInput.value = "";

      if (info.needs_password) {
        banner.className = "status-banner warning";
        banner.textContent = "🔐 此 PDF 設有「開啟密碼」，請在下方輸入密碼以永久解除保護。";
        pwdRow.classList.remove("hidden");
        setTimeout(() => pwdInput.focus(), 50);
      } else if (info.is_encrypted && info.can_unlock_without_password) {
        banner.className = "status-banner success";
        banner.textContent = "✨ 偵測到權限限制密碼（例如禁止列印／複製），免輸入密碼即可一鍵解除！";
        pwdRow.classList.add("hidden");
      } else {
        banner.className = "status-banner info";
        banner.textContent = "ℹ️ 此 PDF 目前沒有加密保護，若需要仍可直接重新儲存一份乾淨的副本。";
        pwdRow.classList.add("hidden");
      }
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  setupDropzone($("#unlockDropzone"), $("#unlockInput"), loadUnlockFile);
  $("#unlockClearBtn").addEventListener("click", () => {
    unlockState.file = null;
    unlockState.info = null;
    $("#unlockDropzone").classList.remove("hidden");
    $("#unlockCard").classList.add("hidden");
    $("#unlockClearBtn").classList.add("hidden");
  });

  $("#togglePwdVis").addEventListener("click", () => {
    const input = $("#unlockPasswordInput");
    input.type = input.type === "password" ? "text" : "password";
  });

  $("#unlockPasswordInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") $("#unlockRunBtn").click();
  });

  $("#unlockRunBtn").addEventListener("click", async () => {
    if (!unlockState.file) return;
    const pwd = $("#unlockPasswordInput").value;
    if (unlockState.info?.needs_password && !pwd) {
      showToast("請輸入 PDF 開啟密碼", "warning");
      $("#unlockPasswordInput").focus();
      return;
    }
    const btn = $("#unlockRunBtn");
    setLoading(btn, true, "正在解密...");
    try {
      const fd = new FormData();
      fd.append("file", unlockState.file);
      fd.append("password", pwd);
      const resp = await fetch("/api/unlock", { method: "POST", body: fd });
      if (!resp.ok) throw new Error(await readErrorDetail(resp));
      const blob = await resp.blob();
      const filename = extractFilename(resp, "已解密.pdf");
      downloadBlob(blob, filename);
      showToast("密碼已成功解除並開始下載！", "success");
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      setLoading(btn, false);
    }
  });

  // ===================== 4. COMPRESS PDF =====================
  const compressState = { file: null, info: null, lastBlob: null, lastFilename: null };

  async function loadCompressFile(files) {
    const file = files[0];
    if (!file) return;
    try {
      const info = await inspectPdf(file);
      if (info.needs_password) {
        showToast("此 PDF 已加密，請先到「解除密碼」移除密碼", "warning");
        return;
      }
      compressState.file = file;
      compressState.info = info;
      compressState.lastBlob = null;
      compressState.lastFilename = null;

      $("#compressDropzone").classList.add("hidden");
      $("#compressCard").classList.remove("hidden");
      $("#compressClearBtn").classList.remove("hidden");
      $("#compressResult").classList.add("hidden");
      $("#compressDownloadBtn").classList.add("hidden");
      renderSummaryCard($("#compressFileSummary"), info);
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  setupDropzone($("#compressDropzone"), $("#compressInput"), loadCompressFile);
  $("#compressClearBtn").addEventListener("click", () => {
    compressState.file = null;
    compressState.info = null;
    compressState.lastBlob = null;
    $("#compressDropzone").classList.remove("hidden");
    $("#compressCard").classList.add("hidden");
    $("#compressClearBtn").classList.add("hidden");
  });

  $("#compressRunBtn").addEventListener("click", async () => {
    if (!compressState.file) return;
    const level = document.querySelector('input[name="compressLevel"]:checked').value;
    const btn = $("#compressRunBtn");
    setLoading(btn, true, "正在壓縮...");
    try {
      const fd = new FormData();
      fd.append("file", compressState.file);
      fd.append("level", level);
      const resp = await fetch("/api/compress", { method: "POST", body: fd });
      if (!resp.ok) throw new Error(await readErrorDetail(resp));
      const blob = await resp.blob();
      const filename = extractFilename(resp, "壓縮文件.pdf");
      const origSize = parseInt(resp.headers.get("X-Original-Size") || compressState.file.size, 10);
      const compSize = parseInt(resp.headers.get("X-Compressed-Size") || blob.size, 10);
      const savedPct = resp.headers.get("X-Saved-Percent") || "0.0";

      compressState.lastBlob = blob;
      compressState.lastFilename = filename;

      const resEl = $("#compressResult");
      resEl.classList.remove("hidden");
      resEl.innerHTML = `
        <div class="compress-stats">
          <strong>壓縮完成：</strong>
          <span>${formatBytes(origSize)} → <strong>${formatBytes(compSize)}</strong></span>
          <span class="saved-badge">節省 ${savedPct}%</span>
        </div>
        <span style="font-size:0.82rem;color:var(--text-muted)">可切換其他壓縮等級再試一次</span>
      `;
      $("#compressDownloadBtn").classList.remove("hidden");
      downloadBlob(blob, filename);
      showToast(`壓縮完成！體積減少 ${savedPct}%`, "success");
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      setLoading(btn, false);
    }
  });

  $("#compressDownloadBtn").addEventListener("click", () => {
    if (compressState.lastBlob) {
      downloadBlob(compressState.lastBlob, compressState.lastFilename || "壓縮文件.pdf");
    }
  });

  // ===================== 5. IMAGES TO PDF =====================
  const imagesState = { items: [], dragIdx: null };

  function renderImagesGrid() {
    const grid = $("#imagesGrid");
    const hasItems = imagesState.items.length > 0;
    $("#imagesDropzone").classList.toggle("hidden", hasItems);
    $("#imagesListHeader").classList.toggle("hidden", !hasItems);
    $("#imagesOptionsCard").classList.toggle("hidden", !hasItems);
    $("#imagesClearBtn").classList.toggle("hidden", !hasItems);

    const totalSize = imagesState.items.reduce((acc, it) => acc + it.file.size, 0);
    $("#imagesStats").textContent = `已選擇 ${imagesState.items.length} 張圖片（${formatBytes(totalSize)}）— 可拖曳調整順序或單張旋轉`;

    grid.innerHTML = "";
    imagesState.items.forEach((item, idx) => {
      const card = document.createElement("div");
      card.className = "img-card";
      card.draggable = true;
      card.innerHTML = `
        <div class="img-preview-box">
          <span class="img-order">${idx + 1}</span>
          <img src="${item.url}" alt="${escapeHtml(item.file.name)}" style="transform: rotate(${item.rotation}deg)" />
        </div>
        <div class="img-card-name" title="${escapeHtml(item.file.name)}">${escapeHtml(item.file.name)}</div>
        <div class="img-card-actions">
          <button class="btn-icon" data-act="rotate" title="順時針旋轉 90°">↻</button>
          <button class="btn-icon" data-act="left" title="往前移" ${idx === 0 ? "disabled" : ""}>←</button>
          <button class="btn-icon" data-act="right" title="往後移" ${idx === imagesState.items.length - 1 ? "disabled" : ""}>→</button>
          <button class="btn-icon danger" data-act="remove" title="移除">✕</button>
        </div>
      `;

      card.addEventListener("dragstart", () => {
        imagesState.dragIdx = idx;
        card.classList.add("dragging");
      });
      card.addEventListener("dragend", () => {
        imagesState.dragIdx = null;
        card.classList.remove("dragging");
        $$(".img-card.drag-over").forEach((el) => el.classList.remove("drag-over"));
      });
      card.addEventListener("dragover", (e) => {
        e.preventDefault();
        if (imagesState.dragIdx !== null && imagesState.dragIdx !== idx) {
          card.classList.add("drag-over");
        }
      });
      card.addEventListener("dragleave", () => card.classList.remove("drag-over"));
      card.addEventListener("drop", (e) => {
        e.preventDefault();
        card.classList.remove("drag-over");
        if (imagesState.dragIdx !== null && imagesState.dragIdx !== idx) {
          const [moved] = imagesState.items.splice(imagesState.dragIdx, 1);
          imagesState.items.splice(idx, 0, moved);
          imagesState.dragIdx = null;
          renderImagesGrid();
        }
      });

      card.querySelector('[data-act="rotate"]').addEventListener("click", () => {
        item.rotation = (item.rotation + 90) % 360;
        renderImagesGrid();
      });
      card.querySelector('[data-act="left"]').addEventListener("click", () => {
        if (idx > 0) {
          [imagesState.items[idx - 1], imagesState.items[idx]] = [imagesState.items[idx], imagesState.items[idx - 1]];
          renderImagesGrid();
        }
      });
      card.querySelector('[data-act="right"]').addEventListener("click", () => {
        if (idx < imagesState.items.length - 1) {
          [imagesState.items[idx + 1], imagesState.items[idx]] = [imagesState.items[idx], imagesState.items[idx + 1]];
          renderImagesGrid();
        }
      });
      card.querySelector('[data-act="remove"]').addEventListener("click", () => {
        URL.revokeObjectURL(item.url);
        imagesState.items.splice(idx, 1);
        renderImagesGrid();
      });

      grid.appendChild(card);
    });
  }

  function addImageFiles(files) {
    const imgs = files.filter((f) => f.type.startsWith("image/") || /\.(jpe?g|png|webp|bmp|gif|tiff?)$/i.test(f.name));
    if (imgs.length === 0) {
      showToast("請選擇圖片檔案（JPG / PNG / WEBP 等）", "warning");
      return;
    }
    imgs.forEach((file) => {
      imagesState.items.push({
        file,
        url: URL.createObjectURL(file),
        rotation: 0,
      });
    });
    renderImagesGrid();
  }

  setupDropzone($("#imagesDropzone"), $("#imagesInput"), addImageFiles);
  $("#imagesAddMoreBtn").addEventListener("click", () => $("#imagesInput").click());
  $("#imagesClearBtn").addEventListener("click", () => {
    imagesState.items.forEach((it) => URL.revokeObjectURL(it.url));
    imagesState.items = [];
    renderImagesGrid();
  });

  $("#imgPageSize").addEventListener("change", (e) => {
    const isFit = e.target.value === "fit";
    $("#imgOrientation").disabled = isFit;
    $("#imgMargin").disabled = isFit;
  });

  $("#imagesRunBtn").addEventListener("click", async () => {
    if (imagesState.items.length === 0) {
      showToast("請至少加入一張圖片", "warning");
      return;
    }
    const btn = $("#imagesRunBtn");
    setLoading(btn, true, "正在轉換...");
    try {
      const fd = new FormData();
      imagesState.items.forEach((it) => fd.append("files", it.file));
      fd.append("page_size", $("#imgPageSize").value);
      fd.append("orientation", $("#imgOrientation").value);
      fd.append("margin", $("#imgMargin").value);
      fd.append("rotations", JSON.stringify(imagesState.items.map((it) => it.rotation)));
      fd.append("output_name", $("#imgOutputName").value || "照片集.pdf");

      const resp = await fetch("/api/images-to-pdf", { method: "POST", body: fd });
      if (!resp.ok) throw new Error(await readErrorDetail(resp));
      const blob = await resp.blob();
      const filename = extractFilename(resp, "照片集.pdf");
      const pages = resp.headers.get("X-Total-Pages") || imagesState.items.length;
      downloadBlob(blob, filename);
      showToast(`轉換完成！共 ${pages} 頁（${formatBytes(blob.size)}）`, "success");
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      setLoading(btn, false);
    }
  });
})();
