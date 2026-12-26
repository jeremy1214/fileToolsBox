(() => {
  "use strict";

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  function formatBytes(bytes) {
    if (!Number.isFinite(bytes) || bytes < 0) return "0 B";
    if (bytes < 1024) return `${bytes} B`;
    const units = ["KB", "MB", "GB"];
    let val = bytes / 1024;
    let idx = 0;
    while (val >= 1024 && idx < units.length - 1) {
      val /= 1024;
      idx++;
    }
    return `${val.toFixed(val >= 100 ? 0 : val >= 10 ? 1 : 2)} ${units[idx]}`;
  }

  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function showToast(message, type = "info", duration = 3600) {
    const container = $("#toastContainer");
    if (!container) return;
    const toast = document.createElement("div");
    toast.className = `toast ${type}`;
    toast.textContent = message;
    container.appendChild(toast);
    setTimeout(() => {
      toast.style.opacity = "0";
      toast.style.transform = "translateY(8px)";
      toast.style.transition = "all 0.2s ease";
      setTimeout(() => toast.remove(), 220);
    }, duration);
  }

  async function readErrorDetail(resp) {
    try {
      const data = await resp.json();
      return data.detail || `發生錯誤（狀態碼 ${resp.status}）`;
    } catch {
      return `發生錯誤（狀態碼 ${resp.status}）`;
    }
  }

  function setupDropzone(dropzoneEl, inputEl, onFiles) {
    if (!dropzoneEl || !inputEl) return;
    dropzoneEl.addEventListener("click", () => inputEl.click());
    inputEl.addEventListener("change", () => {
      if (inputEl.files && inputEl.files.length > 0) {
        onFiles(Array.from(inputEl.files));
        inputEl.value = "";
      }
    });
    ["dragenter", "dragover"].forEach((evt) => {
      dropzoneEl.addEventListener(evt, (e) => {
        e.preventDefault();
        e.stopPropagation();
        dropzoneEl.classList.add("dragover");
      });
    });
    ["dragleave", "drop"].forEach((evt) => {
      dropzoneEl.addEventListener(evt, (e) => {
        e.preventDefault();
        e.stopPropagation();
        dropzoneEl.classList.remove("dragover");
      });
    });
    dropzoneEl.addEventListener("drop", (e) => {
      const files = Array.from(e.dataTransfer?.files || []);
      if (files.length > 0) onFiles(files);
    });
  }

  function setButtonLoading(btn, loading, loadingText = "處理中...") {
    if (!btn) return;
    const label = btn.querySelector(".btn-label");
    if (loading) {
      if (btn.dataset.origText === undefined) {
        btn.dataset.origText = label ? label.textContent : btn.textContent;
      }
      btn.disabled = true;
      const text = `⏳ ${loadingText}`;
      if (label) label.textContent = text;
      else btn.textContent = text;
    } else {
      btn.disabled = false;
      if (btn.dataset.origText !== undefined) {
        if (label) label.textContent = btn.dataset.origText;
        else btn.textContent = btn.dataset.origText;
        delete btn.dataset.origText;
      }
    }
  }

  function subscribeJobStream(
    baseUrl,
    jobId,
    {
      onSnapshot,
      onError,
      pollIntervalMs = 1200,
      terminalStatuses = ["done", "partial", "failed", "cancelled"],
    } = {}
  ) {
    let closed = false;
    let eventSource = null;
    let pollTimer = null;
    const encodedId = encodeURIComponent(jobId);

    function close() {
      closed = true;
      if (eventSource) {
        eventSource.close();
        eventSource = null;
      }
      if (pollTimer) {
        clearInterval(pollTimer);
        pollTimer = null;
      }
    }

    function deliver(snap) {
      if (closed || !snap) return;
      const isTerminal = terminalStatuses.includes(snap.status);
      if (isTerminal) close();
      if (onSnapshot) onSnapshot(snap);
    }

    function startPolling() {
      if (closed || pollTimer) return;
      pollTimer = setInterval(async () => {
        if (closed) return;
        try {
          const resp = await fetch(`${baseUrl}/${encodedId}`);
          if (resp.status === 404) {
            close();
            if (onError) onError(new Error("任務已過期或不存在"));
            return;
          }
          if (!resp.ok) return;
          deliver(await resp.json());
        } catch {
          // Keep polling across transient network blips until closed or 404.
        }
      }, pollIntervalMs);
    }

    try {
      const es = new EventSource(`${baseUrl}/${encodedId}/events`);
      eventSource = es;
      es.onmessage = (evt) => {
        try {
          deliver(JSON.parse(evt.data));
        } catch {
          // ignore malformed SSE chunk
        }
      };
      es.onerror = () => {
        if (eventSource) {
          eventSource.close();
          eventSource = null;
        }
        startPolling();
      };
    } catch {
      startPolling();
    }

    return { close };
  }

  function bindFolderControl({
    inputEl,
    pickBtn,
    openBtn,
    storageKey,
    dialogTitle = "選擇輸出資料夾",
    getOpenPath,
  }) {
    if (inputEl && storageKey) {
      inputEl.addEventListener("change", () => {
        const val = (inputEl.value || "").trim();
        if (val) localStorage.setItem(storageKey, val);
      });
    }

    async function pickFolder() {
      if (!pickBtn) return;
      pickBtn.disabled = true;
      try {
        const resp = await fetch("/api/pick-folder", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            initial_dir: inputEl?.value || null,
            title: dialogTitle,
          }),
        });
        if (!resp.ok) throw new Error(await readErrorDetail(resp));
        const data = await resp.json();
        if (data.path && inputEl) {
          inputEl.value = data.path;
          if (storageKey) localStorage.setItem(storageKey, data.path);
        }
      } catch (err) {
        showToast(`選擇資料夾失敗：${err.message}`, "error");
      } finally {
        pickBtn.disabled = false;
      }
    }

    async function openFolder(pathOverride) {
      const dir = pathOverride || (getOpenPath ? getOpenPath() : inputEl?.value);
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

    if (pickBtn) pickBtn.addEventListener("click", pickFolder);
    if (openBtn) openBtn.addEventListener("click", () => openFolder());

    return {
      openFolder,
      setDefaultDir(defaultDir) {
        if (!inputEl || inputEl.value) return;
        const saved = storageKey ? localStorage.getItem(storageKey) : null;
        inputEl.value = saved || defaultDir || "";
      },
    };
  }

  function attachDragReorder(cardEl, index, state, selector, onReorder) {
    cardEl.addEventListener("dragstart", () => {
      state.dragIdx = index;
      cardEl.classList.add("dragging");
    });
    cardEl.addEventListener("dragend", () => {
      state.dragIdx = null;
      cardEl.classList.remove("dragging");
      $$(selector + ".drag-over").forEach((el) => el.classList.remove("drag-over"));
    });
    cardEl.addEventListener("dragover", (e) => {
      e.preventDefault();
      if (state.dragIdx !== null && state.dragIdx !== index) {
        cardEl.classList.add("drag-over");
      }
    });
    cardEl.addEventListener("dragleave", () => cardEl.classList.remove("drag-over"));
    cardEl.addEventListener("drop", (e) => {
      e.preventDefault();
      cardEl.classList.remove("drag-over");
      if (state.dragIdx !== null && state.dragIdx !== index) {
        const [moved] = state.items.splice(state.dragIdx, 1);
        state.items.splice(index, 0, moved);
        state.dragIdx = null;
        onReorder();
      }
    });
  }

  window.FileTools = {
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
    attachDragReorder,
  };
})();
