(() => {
  const state = {
    config: null,
    audioFormat: "mp3",
    quality: "320",
    preview: null,
    jobs: {},
  };

  const $ = (id) => document.getElementById(id);

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function formatDuration(sec) {
    if (!sec || sec <= 0) return "--:--";
    const m = Math.floor(sec / 60);
    const s = Math.floor(sec % 60);
    return `${m}:${String(s).padStart(2, "0")}`;
  }

  function platformLabel(id) {
    const map = {
      youtube_music: "YouTube Music",
      youtube: "YouTube",
      spotify: "Spotify",
      jiosaavn: "JioSaavn",
      gaana: "Gaana",
      apple_music: "Apple Music",
      deezer: "Deezer",
      soundcloud: "SoundCloud",
      bandcamp: "Bandcamp",
      mixcloud: "Mixcloud",
      audiomack: "Audiomack",
      tidal: "Tidal",
      wynk: "Wynk",
      search: "Smart Search",
      generic: "Universal Link",
    };
    return map[id] || id || "Universal";
  }

  let toastTimer = null;
  function showToast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), 2800);
  }

  // Tabs
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      $(`tab-${btn.dataset.tab}`).classList.add("active");
      if (btn.dataset.tab === "library") loadLibrary();
    });
  });

  // Load config & render chips
  async function loadConfig() {
    const res = await fetch("/api/config");
    state.config = await res.json();
    state.isCloud = !!state.config.is_cloud;
    state.downloadDir = state.config.download_dir;
    const savedAskPref = localStorage.getItem("sv_ask_location");
    if (state.isCloud) {
      // Keep Choose Save Folder visible when browser supports saving straight to a local folder
      if (typeof window.showDirectoryPicker === "function") {
        $("chooseFolderBtn").classList.remove("hidden");
        $("folderLabel").textContent = "Choose Save Folder";
        $("chooseFolderBtn").title = "Pick a folder on your device to save downloaded songs";
      } else {
        $("chooseFolderBtn").classList.add("hidden");
      }
      $("openFolderBtn").classList.add("hidden");
      $("optAskLocation").checked = savedAskPref !== null ? savedAskPref === "1" : true;
      $("optAskLocation").closest(".toggle-item")?.classList.remove("hidden");
      $("libraryPathText").textContent = "Cloud Session — completed songs auto-save to your chosen folder or click Save ↓";
    } else {
      $("folderLabel").textContent = state.config.download_folder_name || "Choose Save Folder";
      $("chooseFolderBtn").title = `Current save location: ${state.config.download_dir}`;
      $("libraryPathText").textContent = state.config.download_dir;
      $("optAskLocation").checked =
        savedAskPref !== null ? savedAskPref === "1" : state.config.ask_save_location !== false;
    }

    $("platformStrip").innerHTML = state.config.platforms
      .map(
        (p) =>
          `<span class="platform-pill"><span class="platform-dot" style="background:${p.color}"></span>${escapeHtml(p.name)}</span>`
      )
      .join("");

    renderFormatChips();
    renderQualityChips();
  }

  // In-app Folder Browser Modal (reliable across every browser & OS)
  let folderModalResolve = null;
  let browsingPath = "";
  let browsingParent = null;

  async function refreshFolderList(path) {
    const r = await fetch(`/api/fs/list?path=${encodeURIComponent(path || "")}`);
    const d = await r.json();
    browsingPath = d.path;
    browsingParent = d.parent;
    $("folderPathInput").value = d.path;
    $("folderUpBtn").disabled = !d.parent;

    if (!d.dirs.length) {
      $("folderList").innerHTML = `<div class="empty-state" style="padding:24px">No subfolders here. Click <strong>Save Here</strong> to save directly in this folder, or create a new folder below.</div>`;
      return;
    }

    $("folderList").innerHTML = d.dirs
      .map(
        (dir) =>
          `<button type="button" class="folder-item" data-path="${escapeHtml(dir.path)}">
            <span>📁</span>
            <span>${escapeHtml(dir.name)}</span>
          </button>`
      )
      .join("");

    $("folderList").querySelectorAll(".folder-item").forEach((el) => {
      el.addEventListener("click", () => refreshFolderList(el.dataset.path));
    });
  }

  async function applySaveFolder(path) {
    const r = await fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ download_dir: path }),
    });
    const d = await r.json();
    if (!r.ok) {
      showToast(d.detail || "Invalid folder path.");
      return null;
    }
    state.downloadDir = d.download_dir;
    $("folderLabel").textContent = d.download_folder_name || d.download_dir;
    $("chooseFolderBtn").title = `Current save location: ${d.download_dir}`;
    $("libraryPathText").textContent = d.download_dir;
    loadLibraryCount();
    showToast(`Save folder: ${d.download_dir}`);
    return d.download_dir;
  }

  function closeFolderModal(resultPath = null) {
    $("folderModal").classList.add("hidden");
    const resolver = folderModalResolve;
    folderModalResolve = null;
    if (resolver) resolver(resultPath);
  }

  async function promptChooseFolder(title = "Choose Where to Save", subtitle = "Select a folder on your device for this download") {
    $("folderModalTitle").textContent = title;
    $("folderModalSub").textContent = subtitle;
    $("newFolderNameInput").value = "";

    const rootsRes = await fetch("/api/fs/roots");
    const rootsData = await rootsRes.json();
    $("folderRoots").innerHTML = rootsData.roots
      .map((rt) => `<button type="button" class="root-chip" data-root="${escapeHtml(rt.path)}">${escapeHtml(rt.label)}</button>`)
      .join("");
    $("folderRoots").querySelectorAll(".root-chip").forEach((btn) => {
      btn.addEventListener("click", () => refreshFolderList(btn.dataset.root));
    });

    await refreshFolderList(state.downloadDir || rootsData.current);
    $("folderModal").classList.remove("hidden");

    return new Promise((resolve) => {
      folderModalResolve = resolve;
    });
  }

  $("folderUpBtn").addEventListener("click", () => {
    if (browsingParent) refreshFolderList(browsingParent);
  });
  $("folderGoBtn").addEventListener("click", () => {
    const val = $("folderPathInput").value.trim();
    if (val) refreshFolderList(val);
  });
  $("folderPathInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      const val = $("folderPathInput").value.trim();
      if (val) refreshFolderList(val);
    }
  });
  $("createFolderBtn").addEventListener("click", async () => {
    const name = $("newFolderNameInput").value.trim();
    if (!name) return showToast("Enter a folder name first.");
    const r = await fetch("/api/fs/mkdir", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ parent: browsingPath, name }),
    });
    const d = await r.json();
    if (!r.ok) return showToast(d.detail || "Could not create folder.");
    $("newFolderNameInput").value = "";
    await refreshFolderList(d.path);
    showToast(`Created folder: ${d.name}`);
  });
  $("confirmFolderBtn").addEventListener("click", async () => {
    const typed = $("folderPathInput").value.trim() || browsingPath;
    if (!typed) return showToast("Please select a valid folder.");
    const saved = await applySaveFolder(typed);
    if (saved) closeFolderModal(saved);
  });
  $("nativePickerBtn").addEventListener("click", async () => {
    const btn = $("nativePickerBtn");
    btn.disabled = true;
    btn.textContent = "Opening...";
    try {
      const r = await fetch("/api/choose-folder", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: browsingPath || state.downloadDir || null }),
      });
      const d = await r.json();
      if (d.selected && d.path) {
        const saved = await applySaveFolder(d.path);
        if (saved) closeFolderModal(saved);
      } else {
        showToast("Windows dialog cancelled or unavailable — use the browser above.");
      }
    } catch (_) {
      showToast("Use the folder browser above.");
    } finally {
      btn.disabled = false;
      btn.textContent = "Windows Dialog";
    }
  });
  $("cancelFolderBtn").addEventListener("click", () => closeFolderModal(null));
  $("closeFolderModalBtn").addEventListener("click", () => closeFolderModal(null));
  $("folderModal").querySelector(".modal-backdrop").addEventListener("click", () => closeFolderModal(null));

  // Client-side local folder handle (used in cloud/Vercel mode via File System Access API)
  const savedAutoDownloads = new Set();
  const savedTrackStates = {}; // trackKey -> "saving" | "saved" | "failed"

  function _trackSaveKey(jobId, trackIndex) {
    return `${jobId || ""}:${trackIndex}`;
  }

  async function pickBrowserFolderHandle() {
    if (typeof window.showDirectoryPicker !== "function") return null;
    try {
      const handle = await window.showDirectoryPicker({
        id: "soundvault-save-dir",
        mode: "readwrite",
        startIn: "music",
      });
      if (handle.requestPermission) {
        const perm = await handle.requestPermission({ mode: "readwrite" });
        if (perm !== "granted") {
          showToast("Folder write permission denied.");
          return "cancelled";
        }
      }
      state.localDirHandle = handle;
      $("folderLabel").textContent = handle.name || "Selected Folder";
      $("chooseFolderBtn").title = `Saving whole playlist to: ${handle.name}`;
      return handle;
    } catch (err) {
      if (err && err.name === "AbortError") return "cancelled";
      showToast(`Folder picker error: ${err.message || err}`);
      return null;
    }
  }

  function _sanitizeBrowserFilename(name) {
    const raw = String(name || "song.mp3");
    const lastDot = raw.lastIndexOf(".");
    const hasExt = lastDot > 0 && raw.length - lastDot <= 8;
    let stem = hasExt ? raw.slice(0, lastDot) : raw;
    const ext = hasExt ? raw.slice(lastDot) : "";
    stem = stem
      .replace(/[<>:"/\\|?*\x00-\x1f]/g, " ")
      .replace(/\s+/g, " ")
      .trim()
      .replace(/^[.\s]+|[.\s]+$/g, "");
    if (!stem || /^(con|prn|aux|nul|com[1-9]|lpt[1-9])$/i.test(stem)) {
      stem = "song";
    }
    if (stem.length > 110) stem = stem.slice(0, 110).replace(/[.\s]+$/, "");
    return `${stem}${ext}`;
  }

  let localWriteQueue = Promise.resolve();

  async function _fetchWithRetry(url, retries = 5) {
    let lastErr = null;
    for (let i = 0; i < retries; i++) {
      try {
        const resp = await fetch(url, { cache: "no-store" });
        if (resp.ok) return resp;
        lastErr = new Error(`HTTP ${resp.status}`);
        // Do not wait long on hard client errors other than 404/429 (404 can be transient on cloud routing)
        if (resp.status >= 400 && resp.status < 500 && resp.status !== 404 && resp.status !== 429) {
          throw lastErr;
        }
      } catch (e) {
        lastErr = e;
        if (e && /^HTTP 4\d\d$/.test(e.message) && e.message !== "HTTP 404" && e.message !== "HTTP 429") {
          throw e;
        }
      }
      await new Promise((r) => setTimeout(r, 700 * (i + 1)));
    }
    throw lastErr || new Error("Download failed");
  }

  async function _writeBlobToDirHandle(dirHandle, filename, blob, retries = 3) {
    let lastErr = null;
    for (let i = 0; i < retries; i++) {
      let writable = null;
      try {
        const fileHandle = await dirHandle.getFileHandle(filename, { create: true });
        writable = await fileHandle.createWritable();
        await writable.write(blob);
        await writable.close();
        return;
      } catch (err) {
        lastErr = err;
        if (writable) {
          try { await writable.abort(); } catch (_) {}
        }
        // Only retry transient lock/state errors, not user permission denial
        if (err && err.name === "NotAllowedError") throw err;
        await new Promise((r) => setTimeout(r, 400 * (i + 1)));
      }
    }
    throw lastErr || new Error("File write failed");
  }

  async function saveCompletedTrackToDevice(evt) {
    if (!evt || !evt.rel_path || !state.isCloud) return;
    const tKey = _trackSaveKey(evt.job_id, evt.track_index);
    const dedupKey = `${tKey}:${evt.rel_path}`;
    if (savedAutoDownloads.has(dedupKey)) return;
    savedAutoDownloads.add(dedupKey);

    const url = `/api/library/download?rel_path=${encodeURIComponent(evt.rel_path)}`;
    const filename = _sanitizeBrowserFilename(evt.filename || evt.rel_path.split("/").pop() || "song.mp3");

    if (state.localDirHandle) {
      savedTrackStates[tKey] = "saving";
      renderJobs();

      // Serialize fetch + disk writes to avoid NoModificationAllowedError & parallel handle collisions
      localWriteQueue = localWriteQueue.then(async () => {
        try {
          const resp = await _fetchWithRetry(url, 5);
          const blob = await resp.blob();
          if (!blob || blob.size === 0) throw new Error("Empty file received");
          await _writeBlobToDirHandle(state.localDirHandle, filename, blob, 3);
          savedTrackStates[tKey] = "saved";
          renderJobs();
        } catch (err) {
          console.warn("[SoundVault auto-save failed]", filename, err);
          savedTrackStates[tKey] = "failed";
          const reason = err?.message || err?.name || "error";
          showToast(`Could not auto-save "${filename}" (${reason}) — click Save ↓ to retry.`);
          renderJobs();
        }
      });
      return;
    }

    // Only auto-trigger browser download for a SINGLE song when no folder handle exists.
    // For playlists (total > 1), do NOT spam one Save dialog per song — use the single "Download All (.ZIP)" button!
    const totalTracks = Number(evt.track_total || 1);
    if (totalTracks <= 1) {
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      savedTrackStates[tKey] = "saved";
      renderJobs();
    }
  }

  $("chooseFolderBtn").addEventListener("click", () => {
    if (state.isCloud && typeof window.showDirectoryPicker === "function") {
      pickBrowserFolderHandle();
    } else {
      promptChooseFolder("Default Save Folder", "Pick where downloaded songs and playlists are saved");
    }
  });

  $("optAskLocation").addEventListener("change", async () => {
    const val = $("optAskLocation").checked;
    localStorage.setItem("sv_ask_location", val ? "1" : "0");
    if (!state.isCloud) {
      await fetch("/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ask_save_location: val }),
      });
    }
  });

  function renderFormatChips() {
    const formats = state.config.formats;
    $("formatChips").innerHTML = Object.entries(formats)
      .map(
        ([key, info]) =>
          `<button type="button" class="chip ${state.audioFormat === key ? "active" : ""}" data-fmt="${key}" title="${escapeHtml(info.description)}">${escapeHtml(info.label)}</button>`
      )
      .join("");

    $("formatChips").querySelectorAll(".chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.audioFormat = btn.dataset.fmt;
        const info = formats[state.audioFormat];
        if (info.lossless) {
          state.quality = "best";
        } else if (state.quality === "best") {
          state.quality = info.default_bitrate || "320";
        }
        renderFormatChips();
        renderQualityChips();
      });
    });
  }

  function renderQualityChips() {
    const isLossless = state.config.formats[state.audioFormat]?.lossless;
    $("qualityChips").innerHTML = state.config.qualities
      .map((q) => {
        const disabled = isLossless && q.id !== "best";
        const active = isLossless ? q.id === "best" : state.quality === q.id;
        return `<button type="button" class="chip ${active ? "active" : ""}" data-q="${q.id}" ${disabled ? "disabled" : ""} title="${escapeHtml(q.description)}">${escapeHtml(q.label)}</button>`;
      })
      .join("");

    $("qualityChips").querySelectorAll(".chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (btn.disabled) return;
        state.quality = btn.dataset.q;
        renderQualityChips();
      });
    });
  }

  // Platform auto-detection as user types/pastes
  let detectTimer = null;
  $("urlInput").addEventListener("input", () => {
    clearTimeout(detectTimer);
    const val = $("urlInput").value.trim();
    if (!val) {
      $("detectedBadge").classList.add("hidden");
      return;
    }
    detectTimer = setTimeout(async () => {
      try {
        const r = await fetch("/api/detect", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ url: val }),
        });
        const data = await r.json();
        const badge = $("detectedBadge");
        badge.textContent = `Detected: ${platformLabel(data.platform)}`;
        badge.classList.remove("hidden");
      } catch (_) {}
    }, 180);
  });

  $("pasteBtn").addEventListener("click", async () => {
    try {
      const text = await navigator.clipboard.readText();
      $("urlInput").value = text.trim();
      $("urlInput").dispatchEvent(new Event("input"));
    } catch (_) {
      showToast("Clipboard access blocked — press Ctrl+V instead");
    }
  });

  $("openFolderBtn").addEventListener("click", async () => {
    const r = await fetch("/api/open-folder", { method: "POST" });
    const d = await r.json();
    showToast(d.opened ? `Opened ${d.path}` : `Folder: ${d.path}`);
  });

  function collectOptions() {
    const sr = $("sampleRateSelect").value;
    return {
      audio_format: state.audioFormat,
      quality: state.quality,
      sample_rate: sr ? parseInt(sr, 10) : null,
      concurrency: parseInt($("concurrencySelect").value, 10) || 2,
      enrich_metadata: $("optEnrich").checked,
      embed_cover: $("optCover").checked,
      embed_lyrics: $("optLyrics").checked,
      normalize_audio: $("optNormalize").checked,
      skip_existing: $("optSkipExisting").checked,
      playlist_subfolder: $("optSubfolder").checked,
      save_m3u: $("optM3u").checked,
      save_json_sidecar: false,
      save_cover_file: false,
    };
  }

  // Preview tracks
  $("previewBtn").addEventListener("click", async () => {
    const url = $("urlInput").value.trim();
    if (!url) return showToast("Please paste a song or playlist link first.");
    const btn = $("previewBtn");
    btn.disabled = true;
    btn.textContent = "Loading...";
    try {
      const res = await fetch("/api/resolve", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Failed to analyze link.");
      state.preview = data;
      renderPreview(data);
    } catch (err) {
      showToast(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Preview";
    }
  });

  function renderPreview(data) {
    $("previewSection").classList.remove("hidden");
    $("previewPlatform").textContent = `${platformLabel(data.platform)} • ${data.kind}`;
    $("previewTitle").textContent = data.title;
    $("previewSub").textContent = `${data.track_count} track${data.track_count === 1 ? "" : "s"}${data.author ? " • " + data.author : ""}`;
    if (data.cover_url) {
      $("previewCover").src = data.cover_url;
      $("previewCover").classList.remove("hidden");
    } else {
      $("previewCover").classList.add("hidden");
    }

    $("previewTracks").innerHTML = data.tracks
      .map(
        (t, i) => `
        <label class="track-row">
          <input type="checkbox" class="track-check" data-idx="${i}" checked />
          ${
            t.cover_url
              ? `<img class="track-row-cover" src="${escapeHtml(t.cover_url)}" alt="" loading="lazy" onerror="this.style.visibility='hidden'" />`
              : `<div class="track-row-cover" style="display:grid;place-items:center;color:rgba(255,255,255,0.35);font-size:16px">♪</div>`
          }
          <div class="track-row-info">
            <div class="track-row-title">${escapeHtml(t.title)}</div>
            <div class="track-row-sub">${escapeHtml(t.artist_display)}${t.album ? " • " + escapeHtml(t.album) : ""}${t.genre ? " • " + escapeHtml(t.genre) : ""}</div>
          </div>
          <span class="track-row-dur">${formatDuration(t.duration)}</span>
        </label>`
      )
      .join("");
  }

  $("selectAllBtn").addEventListener("click", () => {
    document.querySelectorAll(".track-check").forEach((c) => (c.checked = true));
  });
  $("deselectAllBtn").addEventListener("click", () => {
    document.querySelectorAll(".track-check").forEach((c) => (c.checked = false));
  });

  let downloadSubmitting = false;
  async function startDownload(usePreviewSelection = false) {
    if (downloadSubmitting) return;
    const url = $("urlInput").value.trim();
    if (!url) return showToast("Please paste a song or playlist link first.");

    downloadSubmitting = true;
    const dlBtn = $("downloadBtn");
    const selBtn = $("downloadSelectedBtn");
    if (dlBtn) dlBtn.disabled = true;
    if (selBtn) selBtn.disabled = true;

    try {
      let selectedDir = state.downloadDir || null;
      if (state.isCloud) {
        if (typeof window.showDirectoryPicker === "function") {
          if ($("optAskLocation").checked || !state.localDirHandle) {
            const handle = await pickBrowserFolderHandle();
            if (handle === "cancelled") {
              showToast("Download cancelled — no save folder chosen.");
              return;
            }
          }
        }
      } else if ($("optAskLocation").checked) {
        const label = usePreviewSelection && state.preview?.title ? `"${state.preview.title}"` : "this download";
        const picked = await promptChooseFolder(
          "Choose Where to Save",
          `Select a local folder to save ${label}`
        );
        if (!picked) {
          showToast("Download cancelled — no save folder chosen.");
          return;
        }
        selectedDir = picked;
      }

      const body = { url, output_dir: selectedDir, ...collectOptions() };
      if (usePreviewSelection && state.preview) {
        const selected = Array.from(document.querySelectorAll(".track-check:checked")).map((c) =>
          parseInt(c.dataset.idx, 10)
        );
        if (!selected.length) return showToast("Select at least one track to download.");
        body.preview_id = state.preview.preview_id;
        body.selected_indices = selected;
      }

      const res = await fetch("/api/download", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await res.json();
      if (!res.ok) return showToast(data.detail || "Could not start download.");

      // Show the Download Queue card IMMEDIATELY without waiting for SSE (critical on cloud/Vercel)
      if (data.job_id) {
        const incomingJob = data.job || {
          job_id: data.job_id,
          url,
          platform: state.preview?.platform || "generic",
          title: (usePreviewSelection && state.preview?.title) || state.preview?.title || url,
          format: state.audioFormat.toUpperCase(),
          quality: state.quality,
          status: "queued",
          tracks: {},
          total: body.selected_indices ? body.selected_indices.length : (state.preview?.track_count || 1),
          completed: 0,
          skipped: 0,
          failed: 0,
          message: "Starting download...",
        };
        const prevSeq = state.jobs[data.job_id]?._seq;
        incomingJob._seq = prevSeq || seqCounter++;
        state.jobs[data.job_id] = state.jobs[data.job_id]
          ? mergeJobState(state.jobs[data.job_id], incomingJob)
          : incomingJob;
        renderJobs();
        syncBackgroundGuards();
      }

      if (data.status === "already_running") {
        showToast("Already downloading in your queue!");
      } else if (state.isCloud && state.localDirHandle) {
        const cloudNote = body.concurrency > 5 ? " (Cloud runs 5 at a time for stability.)" : "";
        showToast(`Saving directly into "${state.localDirHandle.name}"!${cloudNote}`);
      } else if (state.isCloud) {
        showToast("Browser blocked direct folder access — use 'Download All (.ZIP)' to save the whole playlist in 1 click!");
      } else {
        showToast(`Download started! Saving to ${selectedDir || "selected folder"}`);
      }
    } finally {
      setTimeout(() => {
        downloadSubmitting = false;
        if (dlBtn) dlBtn.disabled = false;
        if (selBtn) selBtn.disabled = false;
      }, 600);
    }
  }

  $("downloadBtn").addEventListener("click", () => startDownload(false));
  $("downloadSelectedBtn").addEventListener("click", () => startDownload(true));
  $("urlInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") startDownload(false);
  });

  $("clearJobsBtn").addEventListener("click", async () => {
    await fetch("/api/jobs/completed", { method: "DELETE" }).catch(() => {});
    for (const [jid, j] of Object.entries(state.jobs)) {
      if (j.status !== "queued" && j.status !== "running") {
        delete state.jobs[jid];
      }
    }
    renderJobs();
    syncBackgroundGuards();
    await loadJobs(true, false);
  });

  // Background-tab resilience: live tab title, Web Lock, periodic sync & auto-save catch-up
  let activeEventSource = null;
  let releaseWebLock = null;
  let webLockPending = false;

  function hasActiveJobs() {
    return Object.values(state.jobs).some((j) => j.status === "queued" || j.status === "running");
  }

  function syncBackgroundGuards() {
    const active = Object.values(state.jobs).filter((j) => j.status === "queued" || j.status === "running");
    if (active.length) {
      const done = active.reduce((acc, j) => acc + (j.completed || 0) + (j.skipped || 0), 0);
      const tot = active.reduce((acc, j) => acc + (j.total || 1), 0);
      document.title = `(${done}/${tot}) SoundVault`;

      // Hold a Web Lock so Chrome/Edge Memory Saver won't freeze/discard this background tab
      if (!releaseWebLock && !webLockPending && navigator.locks && typeof navigator.locks.request === "function") {
        webLockPending = true;
        navigator.locks.request("soundvault-active-download", () => new Promise((resolve) => {
          webLockPending = false;
          if (!hasActiveJobs()) {
            resolve();
            return;
          }
          releaseWebLock = resolve;
        })).catch(() => {
          webLockPending = false;
        });
      }
    } else {
      document.title = "SoundVault";
      if (releaseWebLock) {
        releaseWebLock();
        releaseWebLock = null;
      }
    }
  }

  function processCompletedTracksForAutoSave(job) {
    if (!state.isCloud || !job || !job.tracks) return;
    for (const evt of Object.values(job.tracks)) {
      if ((evt.stage === "completed" || evt.stage === "skipped") && evt.rel_path) {
        const normalized = evt.job_id && evt.track_total
          ? evt
          : { ...evt, job_id: evt.job_id || job.job_id, track_total: evt.track_total || job.total || 1 };
        saveCompletedTrackToDevice(normalized);
      }
    }
  }

  // Merge helper so a stale or empty snapshot from another cloud container never wipes live progress
  const STAGE_RANK = { queued: 0, metadata: 1, searching: 2, downloading: 3, converting: 4, tagging: 5, skipped: 6, completed: 6, error: 6, cancelled: 6 };

  function mergeJobState(prev, incoming) {
    if (!prev) return incoming;
    const prevTracks = prev.tracks || {};
    const incTracks = incoming.tracks || {};
    const mergedTracks = { ...prevTracks };
    for (const [k, evt] of Object.entries(incTracks)) {
      const old = mergedTracks[k];
      if (!old) {
        mergedTracks[k] = evt;
      } else {
        const oldRank = STAGE_RANK[old.stage] ?? 0;
        const newRank = STAGE_RANK[evt.stage] ?? 0;
        if (newRank > oldRank || (newRank === oldRank && (evt.percent || 0) >= (old.percent || 0))) {
          mergedTracks[k] = evt;
        }
      }
    }
    const vals = Object.values(mergedTracks);
    const prevTerminal = prev.status === "done" || prev.status === "error" || prev.status === "cancelled";
    const incTerminal = incoming.status === "done" || incoming.status === "error" || incoming.status === "cancelled";
    const titleIsUrl = (t) => !t || /^https?:\/\//i.test(t);
    return {
      ...prev,
      ...incoming,
      _seq: prev._seq || incoming._seq || seqCounter++,
      title: !titleIsUrl(incoming.title) ? incoming.title : (!titleIsUrl(prev.title) ? prev.title : (incoming.title || prev.title)),
      platform: incoming.platform && incoming.platform !== "generic" ? incoming.platform : (prev.platform || incoming.platform),
      status: incTerminal ? incoming.status : (prevTerminal ? prev.status : (incoming.status === "running" || prev.status === "running" ? "running" : incoming.status)),
      tracks: mergedTracks,
      total: Math.max(prev.total || 1, incoming.total || 1, vals.length ? Math.max(...vals.map((t) => t.track_total || 1)) : 1),
      completed: vals.length ? vals.filter((t) => t.stage === "completed").length : Math.max(prev.completed || 0, incoming.completed || 0),
      skipped: vals.length ? vals.filter((t) => t.stage === "skipped").length : Math.max(prev.skipped || 0, incoming.skipped || 0),
      failed: vals.length ? vals.filter((t) => t.stage === "error").length : Math.max(prev.failed || 0, incoming.failed || 0),
    };
  }

  let renderJobsTimer = null;
  function scheduleRenderJobs() {
    if (renderJobsTimer) return;
    renderJobsTimer = setTimeout(() => {
      renderJobsTimer = null;
      renderJobs();
    }, 120);
  }

  // Live jobs via SSE + resilient sync (merges instead of wiping active cards on cloud containers)
  async function loadJobs(preserveSeq = false, replace = false) {
    try {
      const r = await fetch("/api/jobs");
      if (!r.ok) return;
      const d = await r.json();
      const jobsList = Array.isArray(d.jobs) ? d.jobs : [];
      if (replace) {
        const next = {};
        for (const j of jobsList) {
          j._seq = preserveSeq && state.jobs[j.job_id]?._seq ? state.jobs[j.job_id]._seq : seqCounter++;
          next[j.job_id] = j;
        }
        state.jobs = next;
      } else {
        for (const j of jobsList) {
          const prev = state.jobs[j.job_id];
          if (!prev) j._seq = seqCounter++;
          state.jobs[j.job_id] = prev ? mergeJobState(prev, j) : j;
          if (preserveSeq) processCompletedTracksForAutoSave(state.jobs[j.job_id]);
        }
      }
      renderJobs();
      syncBackgroundGuards();
    } catch (_) {}
  }

  // Keep syncing every 4s while any job is active (works even if SSE drops in background tabs)
  setInterval(() => {
    if (hasActiveJobs()) loadJobs(true);
  }, 4000);

  // Immediately catch up & reconnect SSE when user switches back to the tab
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") {
      loadJobs(true);
      if (!activeEventSource || activeEventSource.readyState === EventSource.CLOSED) {
        connectSSE();
      }
    }
  });
  window.addEventListener("focus", () => {
    if (hasActiveJobs()) loadJobs(true);
  });

  // Warn before accidentally closing a tab mid-download
  window.addEventListener("beforeunload", (e) => {
    if (hasActiveJobs()) {
      e.preventDefault();
      e.returnValue = "";
    }
  });

  function renderJobs() {
    const list = Object.values(state.jobs);
    if (!list.length) {
      $("jobsContainer").innerHTML =
        `<div class="empty-state">No downloads yet. Paste any Spotify, YouTube Music, JioSaavn, Gaana, Apple Music, Deezer, or SoundCloud link above to begin.</div>`;
      return;
    }

    $("jobsContainer").innerHTML = list
      .sort((a, b) => (b._seq || 0) - (a._seq || 0))
      .map((job) => {
        const tracks = Object.values(job.tracks || {});
        const canCancel = job.status === "running" || job.status === "queued";
        const trackRows = tracks
          .sort((a, b) => (a.track_index || 0) - (b.track_index || 0))
          .map((t) => {
            const chips = [
              t.genre ? `Genre: ${t.genre}` : "",
              t.author ? `Author: ${t.author}` : "",
              t.publisher ? `Publisher: ${t.publisher}` : "",
              t.size_mb ? `${t.size_mb} MB` : "",
            ]
              .filter(Boolean)
              .map((c) => `<span class="meta-chip">${escapeHtml(c)}</span>`)
              .join("");
            const tSaveState = savedTrackStates[_trackSaveKey(job.job_id, t.track_index)];
            const showManualSave =
              state.isCloud &&
              (t.stage === "completed" || t.stage === "skipped") &&
              t.rel_path &&
              (!state.localDirHandle || tSaveState === "failed");
            const badgeText =
              tSaveState === "saved"
                ? `SAVED TO ${state.localDirHandle ? state.localDirHandle.name.toUpperCase() : "DEVICE"} ✓`
                : tSaveState === "saving"
                  ? "SAVING..."
                  : t.stage || "working";
            return `
              <div class="job-track-item">
                <div class="job-track-row">
                  <div>
                    <strong>${escapeHtml(t.title || "Track")}</strong>
                    <span class="muted">${t.artist ? " — " + escapeHtml(t.artist) : ""}</span>
                  </div>
                  <div style="display:flex;align-items:center;gap:6px;">
                    ${
                      showManualSave
                        ? `<a class="ghost-btn" style="padding:2px 9px;font-size:0.72rem;text-decoration:none;" href="/api/library/download?rel_path=${encodeURIComponent(t.rel_path)}" download>Save ↓</a>`
                        : ""
                    }
                    <span class="status-badge status-${escapeHtml(tSaveState === "saved" ? "completed" : t.stage || "running")}">${escapeHtml(badgeText)}</span>
                  </div>
                </div>
                <div class="progress-bar"><div class="progress-fill" style="width:${Math.min(100, t.percent || 0)}%"></div></div>
                <div class="job-track-msg">${escapeHtml(t.message || "")}</div>
                ${chips ? `<div class="meta-chips">${chips}</div>` : ""}
              </div>`;
          })
          .join("");

        return `
          <div class="job-card ${canCancel ? "is-active" : ""}">
            <div class="job-top">
              <div>
                <div class="job-title">${escapeHtml(job.title || job.url)}</div>
                <div class="muted">${escapeHtml(platformLabel(job.platform))} • ${escapeHtml(job.format)} ${escapeHtml(job.quality === "best" ? "Best" : job.quality + " kbps")} • ${job.completed || 0}/${job.total || 1} saved${job.skipped ? ` • ${job.skipped} skipped` : ""}${job.failed ? ` • ${job.failed} failed` : ""}</div>
              </div>
              <div class="job-badges">
                ${
                  state.isCloud && (job.completed || 0) + (job.skipped || 0) > 1
                    ? `<a class="secondary-btn" style="padding:4px 11px;font-size:0.74rem;text-decoration:none;" href="/api/jobs/${encodeURIComponent(job.job_id)}/zip" download>Download All (.ZIP)</a>`
                    : ""
                }
                <span class="status-badge status-${escapeHtml(job.status)}">${escapeHtml(job.status)}</span>
                ${canCancel ? `<button class="danger-btn" data-cancel="${job.job_id}">Cancel</button>` : ""}
              </div>
            </div>
            ${job.error ? `<div class="job-track-msg" style="color:#fca5a5">${escapeHtml(job.error)}</div>` : ""}
            ${trackRows || `<div class="job-track-msg">${escapeHtml(job.message || "Preparing download...")}</div>`}
          </div>`;
      })
      .join("");

    $("jobsContainer").querySelectorAll("[data-cancel]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await fetch(`/api/jobs/${btn.dataset.cancel}/cancel`, { method: "POST" });
        showToast("Cancelling download...");
      });
    });
  }

  let seqCounter = 1;
  let sseRetryTimer = null;
  function connectSSE() {
    clearTimeout(sseRetryTimer);
    if (activeEventSource) {
      try { activeEventSource.close(); } catch (_) {}
    }
    const es = new EventSource("/api/events");
    activeEventSource = es;
    es.onmessage = (e) => {
      try {
        const data = JSON.parse(e.data);
        if (data.type === "job_update" && data.job) {
          const prev = state.jobs[data.job.job_id];
          if (!prev) data.job._seq = seqCounter++;
          state.jobs[data.job.job_id] = prev ? mergeJobState(prev, data.job) : data.job;
          renderJobs();
          syncBackgroundGuards();
        } else if (data.type === "track_progress") {
          let job = state.jobs[data.job_id];
          if (!job) {
            job = {
              job_id: data.job_id,
              title: data.event?.playlist_title || data.event?.title || "Download",
              platform: data.event?.platform || "generic",
              format: state.audioFormat.toUpperCase(),
              quality: state.quality,
              status: "running",
              tracks: {},
              total: data.event?.track_total || 1,
              completed: 0,
              skipped: 0,
              failed: 0,
              _seq: seqCounter++,
            };
            state.jobs[data.job_id] = job;
          }
          if (job) {
            job.status = "running";
            if (!job.tracks) job.tracks = {};
            const evt = data.event;
            if (evt.stage === "resolving") {
              job.message = evt.message;
              scheduleRenderJobs();
            } else if (evt.stage === "playlist_resolved") {
              if (evt.playlist_title) job.title = evt.playlist_title;
              if (evt.platform) job.platform = evt.platform;
              if (evt.track_total) job.total = Math.max(job.total || 1, evt.track_total);
              job.message = evt.message || job.message;
              renderJobs();
            } else {
              job.tracks[String(evt.track_index || 0)] = evt;
              job.total = Math.max(job.total || 1, evt.track_total || 1);
              job.completed = Object.values(job.tracks).filter((t) => t.stage === "completed").length;
              job.skipped = Object.values(job.tracks).filter((t) => t.stage === "skipped").length;
              job.failed = Object.values(job.tracks).filter((t) => t.stage === "error").length;
              if (state.isCloud && (evt.stage === "completed" || evt.stage === "skipped") && evt.rel_path) {
                saveCompletedTrackToDevice(evt);
                renderJobs();
              } else {
                scheduleRenderJobs();
              }
            }
            syncBackgroundGuards();
          }
        } else if (data.type === "job_done" && data.job) {
          const prev = state.jobs[data.job.job_id];
          if (!prev) data.job._seq = seqCounter++;
          state.jobs[data.job.job_id] = prev ? mergeJobState(prev, data.job) : data.job;
          processCompletedTracksForAutoSave(state.jobs[data.job.job_id]);
          renderJobs();
          syncBackgroundGuards();
          loadLibraryCount();
        }
      } catch (_) {}
    };
    es.onerror = () => {
      try { es.close(); } catch (_) {}
      activeEventSource = null;
      clearTimeout(sseRetryTimer);
      sseRetryTimer = setTimeout(connectSSE, 2000);
    };
  }

  // Library & Tag Inspector
  async function loadLibraryCount() {
    try {
      const r = await fetch("/api/library");
      const d = await r.json();
      $("libraryCountBadge").textContent = d.count || 0;
    } catch (_) {}
  }

  async function loadLibrary() {
    const q = $("librarySearch").value.trim();
    const r = await fetch(`/api/library?q=${encodeURIComponent(q)}`);
    const d = await r.json();
    $("libraryCountBadge").textContent = d.count || 0;
    $("libraryPathText").textContent = d.download_dir;

    if (!d.tracks.length) {
      $("libraryGrid").innerHTML = `<div class="empty-state" style="grid-column:1/-1">No downloaded songs found in "${escapeHtml(d.download_dir)}".</div>`;
      return;
    }

    $("libraryGrid").innerHTML = d.tracks
      .map((t) => {
        const enc = encodeURIComponent(t.rel_path);
        return `
          <div class="lib-card">
            <div class="lib-cover-wrap">
              ${t.has_cover ? `<img src="/api/library/cover?rel_path=${enc}" alt="" loading="lazy" />` : `<svg width="42" height="42" viewBox="0 0 24 24" fill="none" stroke="rgba(255,255,255,0.35)" stroke-width="1.6"><path d="M9 18V5l12-2v13"></path><circle cx="6" cy="18" r="3"></circle><circle cx="18" cy="16" r="3"></circle></svg>`}
              <span class="lib-format-tag">${escapeHtml(t.format)} ${t.bitrate_kbps ? "• " + t.bitrate_kbps + "k" : ""}</span>
            </div>
            <div class="lib-body">
              <div class="lib-title" title="${escapeHtml(t.title)}">${escapeHtml(t.title)}</div>
              <div class="lib-artist">${escapeHtml(t.artist || "Unknown Artist")}</div>
              <div class="meta-chips">
                ${t.genre ? `<span class="meta-chip">${escapeHtml(t.genre)}</span>` : ""}
                ${t.publisher ? `<span class="meta-chip">${escapeHtml(t.publisher)}</span>` : ""}
              </div>
              <div class="lib-actions">
                <button class="ghost-btn" data-play="${escapeHtml(t.rel_path)}" data-title="${escapeHtml(t.title)}" data-artist="${escapeHtml(t.artist)}" data-cover="${t.has_cover ? `/api/library/cover?rel_path=${enc}` : ""}">Play</button>
                <a class="ghost-btn" style="text-decoration:none;justify-content:center;padding:6px 8px;font-size:0.76rem;flex:1;" href="/api/library/download?rel_path=${enc}" download>Save</a>
                <button class="secondary-btn" data-tags="${escapeHtml(t.rel_path)}">Tags</button>
                <button class="danger-btn" data-del="${escapeHtml(t.rel_path)}">Del</button>
              </div>
            </div>
          </div>`;
      })
      .join("");

    $("libraryGrid").querySelectorAll("[data-play]").forEach((btn) => {
      btn.addEventListener("click", () => {
        $("playerBar").classList.remove("hidden");
        $("playerTitle").textContent = btn.dataset.title;
        $("playerArtist").textContent = btn.dataset.artist || "Unknown Artist";
        $("playerCover").src = btn.dataset.cover || "";
        $("playerCover").classList.toggle("hidden", !btn.dataset.cover);
        $("audioPlayer").src = `/api/library/audio?rel_path=${encodeURIComponent(btn.dataset.play)}`;
        $("audioPlayer").play().catch(() => {});
      });
    });

    $("libraryGrid").querySelectorAll("[data-tags]").forEach((btn) => {
      btn.addEventListener("click", () => openTagModal(btn.dataset.tags));
    });

    $("libraryGrid").querySelectorAll("[data-del]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!confirm(`Delete "${btn.dataset.del}" from downloaded music?`)) return;
        await fetch(`/api/library?rel_path=${encodeURIComponent(btn.dataset.del)}`, { method: "DELETE" });
        showToast("Deleted song");
        loadLibrary();
      });
    });
  }

  async function openTagModal(relPath) {
    const r = await fetch(`/api/library/tags?rel_path=${encodeURIComponent(relPath)}`);
    const t = await r.json();
    const rows = [
      ["Title", t.title],
      ["Singer / Artist", t.artist],
      ["Album Artist", t.album_artist],
      ["Album", t.album],
      ["Author / Composer", t.author],
      ["Lyricist", t.lyricist],
      ["Genre", t.genre],
      ["Publisher / Label", t.publisher],
      ["Copyright", t.copyright],
      ["Year / Release Date", t.release_date || t.year],
      ["Track Number", t.track_number],
      ["Disc Number", t.disc_number],
      ["ISRC", t.isrc],
      ["Language", t.language],
      ["Platform", t.platform],
      ["Source URL", t.source_url],
      ["Format / Quality", `${t.format} • ${t.bitrate_kbps} kbps • ${t.sample_rate} Hz • ${t.size_mb} MB`],
      ["Cover Art (Template)", t.has_cover ? "Embedded inside audio file" : "None"],
      ["Lyrics", t.has_lyrics ? "Embedded inside audio file" : "None"],
      ["Filename", t.filename],
    ];

    $("tagModalBody").innerHTML = `
      <div class="tag-grid">
        ${rows.map(([k, v]) => `<div class="tag-key">${escapeHtml(k)}</div><div class="tag-val">${escapeHtml(v || "—")}</div>`).join("")}
      </div>
      ${t.lyrics_preview ? `<div class="lyrics-box">${escapeHtml(t.lyrics_preview)}…</div>` : ""}
    `;
    $("tagModal").classList.remove("hidden");
  }

  $("closeModalBtn").addEventListener("click", () => $("tagModal").classList.add("hidden"));
  $("tagModal").querySelector(".modal-backdrop").addEventListener("click", () => $("tagModal").classList.add("hidden"));
  $("refreshLibraryBtn").addEventListener("click", loadLibrary);
  let searchTimer = null;
  $("librarySearch").addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(loadLibrary, 220);
  });

  // Sunset Ember Live Visual Engine (Canvas Waves + Ember/Note Particles + Cursor Glow + Audio Equalizer)
  const liveCanvas = $("liveCanvas");
  const liveCtx = liveCanvas ? liveCanvas.getContext("2d") : null;
  const cursorGlow = $("cursorGlow");
  const eqWrap = $("eqVisualizer");
  const audioEl = $("audioPlayer");
  let liveEnabled = localStorage.getItem("sv_live_mode") !== "0";

  function applyLiveMode() {
    document.body.classList.toggle("live-enabled", liveEnabled);
    const btn = $("liveToggleBtn");
    const lbl = $("liveToggleLabel");
    if (btn && lbl) {
      btn.classList.toggle("active", liveEnabled);
      lbl.textContent = liveEnabled ? "LIVE" : "STATIC";
    }
    if (!liveEnabled) {
      if (liveCtx) liveCtx.clearRect(0, 0, liveCanvas.width, liveCanvas.height);
      $("headphonesCursor")?.classList.remove("visible");
      cursorGlow?.classList.remove("visible");
    }
  }

  $("liveToggleBtn")?.addEventListener("click", () => {
    liveEnabled = !liveEnabled;
    localStorage.setItem("sv_live_mode", liveEnabled ? "1" : "0");
    applyLiveMode();
  });

  // Soft cursor-follow ambient glow + Custom Headphones Music Cursor
  const headphonesCursor = $("headphonesCursor");
  document.addEventListener("mousemove", (e) => {
    if (!liveEnabled) return;
    if (cursorGlow) {
      cursorGlow.style.left = `${e.clientX}px`;
      cursorGlow.style.top = `${e.clientY}px`;
      cursorGlow.classList.add("visible");
    }
    if (headphonesCursor) {
      const overField = !!e.target.closest('input[type="text"], input[type="search"], textarea, select');
      const overInteractive = !!e.target.closest("button, a, label, summary, .track-row, .folder-item, .chip");
      headphonesCursor.style.left = `${e.clientX}px`;
      headphonesCursor.style.top = `${e.clientY}px`;
      headphonesCursor.classList.toggle("visible", !overField);
      headphonesCursor.classList.toggle("hovering", overInteractive && !overField);
    }
  });
  document.addEventListener("mousedown", () => {
    headphonesCursor?.classList.add("pressing");
  });
  document.addEventListener("mouseup", () => {
    headphonesCursor?.classList.remove("pressing");
  });
  document.addEventListener("mouseleave", () => {
    cursorGlow?.classList.remove("visible");
    headphonesCursor?.classList.remove("visible");
  });

  // Build 22 equalizer bars
  const eqBars = [];
  if (eqWrap) {
    for (let i = 0; i < 22; i++) {
      const bar = document.createElement("div");
      bar.className = "eq-bar";
      eqWrap.appendChild(bar);
      eqBars.push(bar);
    }
  }

  // Web Audio API real-time analyser for the Library player
  let audioCtx = null;
  let analyser = null;
  let freqData = null;

  function initAudioAnalyser() {
    if (audioCtx || !audioEl) return;
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return;
      audioCtx = new AC();
      const src = audioCtx.createMediaElementSource(audioEl);
      analyser = audioCtx.createAnalyser();
      analyser.fftSize = 64;
      src.connect(analyser);
      analyser.connect(audioCtx.destination);
      freqData = new Uint8Array(analyser.frequencyBinCount);
    } catch (_) {}
  }

  audioEl?.addEventListener("play", () => {
    initAudioAnalyser();
    if (audioCtx && audioCtx.state === "suspended") {
      audioCtx.resume().catch(() => {});
    }
  });

  // Floating subtle ember light & musical note particles
  const particles = Array.from({ length: 30 }, (_, i) => ({
    x: Math.random(),
    y: Math.random(),
    r: 1.4 + Math.random() * 2.4,
    vx: (Math.random() - 0.5) * 0.00022,
    vy: -0.00016 - Math.random() * 0.00038,
    note: i % 6 === 0,
    phase: Math.random() * Math.PI * 2,
  }));

  function resizeLiveCanvas() {
    if (!liveCanvas || !liveCtx) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    liveCanvas.width = Math.floor(window.innerWidth * dpr);
    liveCanvas.height = Math.floor(window.innerHeight * dpr);
    liveCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }
  window.addEventListener("resize", resizeLiveCanvas);
  resizeLiveCanvas();
  applyLiveMode();

  let animT = 0;
  function animateLive() {
    if (liveEnabled && liveCtx) {
      const w = window.innerWidth;
      const h = window.innerHeight;
      liveCtx.clearRect(0, 0, w, h);
      animT += 0.018;

      // Flowing Sunset Ember waveform ribbons at bottom
      const ribbons = [
        { color: "rgba(255, 106, 0, 0.10)", yFrac: 0.85, amp: 18, speed: 1.0, phase: 0 },
        { color: "rgba(255, 183, 3, 0.07)", yFrac: 0.90, amp: 14, speed: 1.3, phase: 1.6 },
      ];
      for (const rb of ribbons) {
        liveCtx.beginPath();
        const baseY = h * rb.yFrac;
        for (let x = 0; x <= w; x += 18) {
          const y =
            baseY +
            Math.sin(x * 0.005 + animT * rb.speed + rb.phase) * rb.amp +
            Math.cos(x * 0.012 - animT * 0.7) * (rb.amp * 0.45);
          if (x === 0) liveCtx.moveTo(x, y);
          else liveCtx.lineTo(x, y);
        }
        liveCtx.lineTo(w, h);
        liveCtx.lineTo(0, h);
        liveCtx.closePath();
        liveCtx.fillStyle = rb.color;
        liveCtx.fill();
      }

      // Subtle floating ember sparks & music notes
      liveCtx.fillStyle = "rgba(255, 150, 75, 0.45)";
      liveCtx.font = "13px sans-serif";
      for (const p of particles) {
        p.x += p.vx;
        p.y += p.vy;
        if (p.y < -0.04) { p.y = 1.04; p.x = Math.random(); }
        if (p.x < -0.04) p.x = 1.04;
        if (p.x > 1.04) p.x = -0.04;
        liveCtx.globalAlpha = Math.max(0.06, 0.22 + 0.24 * Math.sin(animT * 1.4 + p.phase));
        if (p.note) {
          liveCtx.fillText("♪", p.x * w, p.y * h);
        } else {
          liveCtx.beginPath();
          liveCtx.arc(p.x * w, p.y * h, p.r, 0, Math.PI * 2);
          liveCtx.fill();
        }
      }
      liveCtx.globalAlpha = 1;
    }

    // Equalizer update (real Web Audio API data when playing)
    if (eqBars.length) {
      const playing = audioEl && !audioEl.paused && !audioEl.ended;
      if (playing && analyser && freqData) {
        analyser.getByteFrequencyData(freqData);
        for (let i = 0; i < eqBars.length; i++) {
          const val = freqData[i % freqData.length] || 0;
          const hPx = Math.max(4, Math.round((val / 255) * 30));
          eqBars[i].style.height = `${hPx}px`;
        }
      } else if (playing && liveEnabled) {
        for (let i = 0; i < eqBars.length; i++) {
          const wave = Math.sin(animT * 4.5 + i * 0.5) * 0.5 + 0.5;
          eqBars[i].style.height = `${Math.round(5 + wave * 18)}px`;
        }
      } else {
        for (let i = 0; i < eqBars.length; i++) {
          eqBars[i].style.height = liveEnabled ? `${Math.round(4 + (Math.sin(animT * 1.5 + i * 0.4) * 0.5 + 0.5) * 4)}px` : "4px";
        }
      }
    }

    requestAnimationFrame(animateLive);
  }
  animateLive();

  // Boot
  (async () => {
    await loadConfig();
    await loadJobs();
    await loadLibraryCount();
    connectSSE();
  })();
})();
