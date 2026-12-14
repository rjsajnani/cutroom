/* Cutroom local editor. Rendering and importing are performed by the local API. */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const video = $("source-video");
  let project = {
    title: "Podcast to shorts",
    sourceUrl: "",
    source: null,
    clips: [],
  };
  let selectedId = null;
  let mediaOffset = 0;
  let zoom = 1;
  let sourceView = false;
  let toastTimer;
  let dirty = false;
  let activeJob = null;
  let editRevision = 0;
  let saveQueue = Promise.resolve();
  let importInFlight = false;
  let pendingSeek = null;
  let lastCaptionIndex = -2;
  let previewGroups = [];
  let lastPreviewKey = "";
  const dimensions = {
    portrait: [1080, 1920],
    square: [1080, 1080],
    landscape: [1920, 1080],
  };
  const esc = (text) =>
    String(text ?? "").replace(
      /[&<>"']/g,
      (char) =>
        ({
          "&": "&amp;",
          "<": "&lt;",
          ">": "&gt;",
          '"': "&quot;",
          "'": "&#39;",
        })[char],
    );
  const selected = () =>
    project.clips.find((clip) => String(clip.id) === String(selectedId));
  const pad = (n, l = 2) => String(Math.floor(n)).padStart(l, "0");
  const clock = (seconds, decimals = false) => {
    const value = Math.max(0, Number(seconds) || 0);
    const hours = Math.floor(value / 3600);
    return `${hours ? pad(hours) + ":" : ""}${pad((value / 60) % 60)}:${pad(value % 60)}${decimals ? "." + pad((value % 1) * 100) : ""}`;
  };
  const length = (clip) =>
    Math.max(0.01, Number(clip?.end || 0) - Number(clip?.start || 0));
  const sourceTime = () => video.currentTime + mediaOffset;
  const clipSegments = (clip) => {
    if (!clip) return [];
    const segments =
      clip.captionSegments ||
      (Array.isArray(clip.captions) ? clip.captions : null) ||
      project.source?.captionSegments ||
      [];
    return segments.filter(
      (seg) =>
        Number(seg.end) > Number(clip.start) &&
        Number(seg.start) < Number(clip.end),
    );
  };
  function buildPreviewGroups(clip) {
    const allWords = clip.words || project.source?.words || [];
    const words = allWords
      .filter(
        (word) =>
          Number(word.end) > clip.start && Number(word.start) < clip.end,
      )
      .map((word) => ({
        ...word,
        start: Math.max(clip.start, Number(word.start)),
        end: Math.min(clip.end, Number(word.end)),
      }));
    const groups = [];
    let current = [];
    words.forEach((word, i) => {
      current.push(word);
      const following = words[i + 1];
      const charCount = current.map((w) => w.text).join(" ").length;
      const gap = following ? following.start - word.end : Infinity;
      const sentenceEnd = /[.!?]["']?$/.test(word.text);
      const phraseEnd = /[,;:]["']?$/.test(word.text);
      const boundary =
        current.length >= 5 ||
        charCount >= 32 ||
        (current.length >= 2 && sentenceEnd) ||
        (current.length >= 3 && phraseEnd) ||
        gap >= 0.22 ||
        (following &&
          current.length >= 3 &&
          charCount + following.text.length + 1 > 34);
      if (boundary || !following) {
        let end = Math.min(clip.end, current[current.length - 1].end + 0.15);
        if (following) end = Math.min(end, following.start);
        groups.push({
          start: current[0].start,
          end: Math.max(current[0].start + 0.02, end),
          words: current,
        });
        current = [];
      }
    });
    return groups;
  }
  function notify(message) {
    $("toast").textContent = message;
    $("toast").classList.add("visible");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => $("toast").classList.remove("visible"), 2800);
  }
  function markDirty() {
    dirty = true;
    editRevision++;
    $("save-state").textContent = "Unsaved changes";
  }
  const renderSignature = (clip) =>
    JSON.stringify([
      clip?.title,
      clip?.hook,
      clip?.credit,
      clip?.start,
      clip?.end,
      clip?.fitMode,
      clip?.cropMode,
      clip?.cropX,
      clip?.captions,
      clip?.captionsEnabled,
      clip?.captionStyle,
      clip?.titleY,
      clip?.captionY,
      clip?.hookDuration,
    ]);
  function invalidateExport(clip, reframe = false) {
    if (!clip) return;
    clip.exported = false;
    clip.output = null;
    delete clip.exportedRange;
    if (reframe) {
      delete clip.file;
      delete clip.timeOffset;
      delete clip.previewRevision;
    }
    $("export-status").textContent = activeJob
      ? "Rendering a saved version. New changes need another export."
      : "Changes need a new export.";
    renderExports();
    renderClipList();
  }
  function editableClip() {
    return selected();
  }
  function hasTimedWords(clip) {
    return (
      !!clip &&
      Array.isArray(project.source?.words) &&
      project.source.words.some(
        (word) =>
          Number(word.end) > clip.start && Number(word.start) < clip.end,
      )
    );
  }
  function syncCaptionAvailability(clip) {
    const available = hasTimedWords(clip);
    if (!available) {
      clip.captions = false;
      clip.captionsEnabled = false;
    }
    $("captions-toggle").disabled = !available;
    $("captions-toggle").checked = available && clip.captions !== false;
    $("caption-note").textContent = available
      ? "Preview and export use the source word timings."
      : "No timed transcript in this range. Captions stay off; original audio is retained.";
    $("caption-y").disabled = !available || clip.captions === false;
  }
  function resetSelection() {
    video.pause();
    video.removeAttribute("src");
    video.load();
    mediaOffset = 0;
    pendingSeek = null;
    $("empty-preview").style.display = "flex";
    $("preview-hook").style.display = "none";
    $("video-caption").innerHTML = "";
    $("clip-title").value = "";
    $("clip-in").value = "";
    $("clip-out").value = "";
    $("selected-label").textContent = "NO CLIP SELECTED";
    $("range-duration").textContent = "—";
    $("current-time").textContent = "00:00.00";
    $("clip-duration").textContent = "00:00.00";
    $("timeline-footer-duration").textContent = "—";
    $("transcript-content").innerHTML =
      '<div class="empty-list">Add a clip to review its source transcript.</div>';
    $("transcript-label").textContent = "NO SELECTION";
    [
      "clip-title",
      "clip-in",
      "clip-out",
      "fit-mode",
      "crop-x",
      "captions-toggle",
      "title-y",
      "caption-y",
    ].forEach((id) => ($(id).disabled = true));
    renderTimeline();
  }
  async function request(path, options) {
    const response = await fetch(path, options);
    const contentType = response.headers.get("content-type") || "";
    const data = contentType.includes("json")
      ? await response.json()
      : { error: await response.text() };
    if (!response.ok) {
      const detail = data.error || data.message || data.detail;
      throw new Error(
        typeof detail === "string"
          ? detail
          : detail
            ? JSON.stringify(detail)
            : `Request failed (${response.status})`,
      );
    }
    return data;
  }
  function setProject(next, requestedId) {
    const incoming = next?.project || next;
    if (!incoming || typeof incoming !== "object") return;
    const oldId = requestedId ?? selectedId;
    project = {
      title: "Podcast to shorts",
      ...incoming,
      clips: Array.isArray(incoming.clips) ? incoming.clips : [],
    };
    project.clips.forEach((clip, index) => {
      clip.id = clip.id ?? `clip-${index + 1}`;
      clip.start = Number(clip.start) || 0;
      clip.end = Number(clip.end) || clip.start + 30;
      clip.cropX = clip.cropX ?? 50;
      clip.format = "portrait";
      clip.fitMode = clip.fitMode === "contain" ? "contain" : "portrait";
      clip.cropMode =
        clip.fitMode !== "contain" && clip.cropMode === "manual"
          ? "manual"
          : "auto";
      clip.captions =
        typeof clip.captions === "boolean"
          ? clip.captions
          : clip.captionsEnabled !== false;
      clip.captionsEnabled = clip.captions;
      clip.titleY = Number.isFinite(Number(clip.titleY))
        ? Number(clip.titleY)
        : 200;
      clip.captionY = Number.isFinite(Number(clip.captionY))
        ? Number(clip.captionY)
        : 1168;
    });
    $("project-title").textContent = project.title;
    $("source-name").textContent =
      project.source?.title || project.title || "Import a podcast";
    $("source-duration").textContent = project.source
      ? clock(project.source.duration)
      : "—";
    $("source-meta").textContent = project.source
      ? `${project.source.width || "—"} × ${project.source.height || "—"} · Original source`
      : "Original video · local source";
    const thumb = project.source?.thumbnail || project.thumbnail;
    $("source-thumbnail").style.backgroundImage = thumb
      ? `url("${String(thumb).replace(/["\\]/g, "\\$&")}")`
      : "";
    $("source-attribution").textContent =
      project.attribution || project.source?.title || "No source loaded";
    $("video-credit").textContent =
      project.credit || project.source?.uploader || "";
    $("preview-kicker").textContent =
      project.source?.shortCredit || "YOUR SELECTED MOMENT";
    $("clip-count").textContent = project.clips.length;
    $("selection-count").textContent = pad(project.clips.length);
    $("export-button").disabled = !project.clips.length || !!activeJob;
    $("save-button").disabled = !project.clips.length;
    $("add-clip").disabled = !project.source;
    $("remove-clip").disabled = !project.clips.length;
    selectedId = project.clips.some((c) => String(c.id) === String(oldId))
      ? oldId
      : (project.clips[0]?.id ?? null);
    renderClipList();
    if (selectedId !== null) selectClip(selectedId);
    else resetSelection();
    renderExports();
    dirty = false;
    $("save-state").textContent = "All changes saved";
    return project;
  }
  function renderClipList() {
    $("clip-list").innerHTML = project.clips.length
      ? project.clips
          .map(
            (clip, index) =>
              `<button class="clip-card ${String(clip.id) === String(selectedId) ? "active" : ""}" data-testid="clip-${index + 1}" data-clip-id="${esc(clip.id)}"><span class="clip-index">${pad(index + 1)}</span><span class="clip-card-content"><span class="clip-card-title">${esc(clip.title || `Moment ${index + 1}`)}</span><span class="clip-card-meta"><span>${clock(clip.start)} → ${clock(clip.end)}</span><span class="clip-length">${length(clip).toFixed(1)}s</span></span></span>${clip.exported || clip.output ? '<span class="clip-exported">✓</span>' : ""}</button>`,
          )
          .join("")
      : '<div class="empty-list">Your selected moments will appear here.</div>';
    $("clip-list")
      .querySelectorAll("[data-clip-id]")
      .forEach((button) =>
        button.addEventListener("click", () =>
          selectClip(button.dataset.clipId),
        ),
      );
  }
  function loadClipMedia(clip, time = clip.start) {
    const useSource = sourceView || clip.cropMode === "manual";
    let file = useSource
      ? project.source?.file
      : clip.file || project.source?.file;
    if (file && !useSource && clip.file && clip.previewRevision)
      file += `${file.includes("?") ? "&" : "?"}v=${encodeURIComponent(clip.previewRevision)}`;
    mediaOffset = Number(
      !useSource && clip.file
        ? (clip.timeOffset ?? clip.start)
        : project.source?.timeOffset || 0,
    );
    if (!file) return;
    const url = new URL(file, location.href).href;
    if (video.src !== url) {
      video.src = file;
      pendingSeek = Math.max(0, time - mediaOffset);
      video.load();
    } else seek(time);
  }
  function selectClip(id) {
    const clip = project.clips.find((c) => String(c.id) === String(id));
    if (!clip) return false;
    video.pause();
    selectedId = clip.id;
    sourceView = false;
    $("source-view-button").classList.remove("active");
    document
      .querySelector(".viewer-tabs button:first-child")
      .classList.add("active");
    ["clip-title", "clip-in", "clip-out", "fit-mode", "title-y"].forEach(
      (id) => ($(id).disabled = false),
    );
    $("clip-title").value = clip.title || "";
    $("clip-in").value = clip.start;
    $("clip-out").value = clip.end;
    $("crop-x").value = clip.cropX;
    $("crop-value").textContent = `${Math.round(clip.cropX)}%`;
    $("fit-mode").value =
      clip.fitMode === "contain" ? "contain" : clip.cropMode || "auto";
    $("crop-x").disabled = clip.cropMode !== "manual";
    syncCaptionAvailability(clip);
    $("title-y").value = clip.titleY;
    $("title-y-value").textContent = `${clip.titleY} px`;
    $("caption-y").value = clip.captionY;
    $("caption-y-value").textContent = `${clip.captionY} px`;
    $("selected-label").textContent =
      `CLIP ${pad(project.clips.indexOf(clip) + 1)} · PREVIEW`;
    $("timeline-project-name").textContent = clip.title || "Selected clip";
    $("preview-title").textContent = clip.hook || clip.title || "";
    $("preview-kicker").textContent = String(
      clip.credit || project.source?.shortCredit || "YOUR SELECTED MOMENT",
    ).slice(0, 64);
    $("preview-hook").style.top = `${((clip.titleY ?? 200) / 1920) * 100}%`;
    $("video-caption").style.top = `${((clip.captionY ?? 1168) / 1920) * 100}%`;
    previewGroups = buildPreviewGroups(clip);
    lastPreviewKey = "";
    $("range-duration").textContent = `${length(clip).toFixed(1)} seconds`;
    $("clip-duration").textContent = clock(length(clip), true);
    $("timeline-footer-duration").textContent =
      `${clock(clip.start)} — ${clock(clip.end)} · ${length(clip).toFixed(1)}s`;
    $("empty-preview").style.display = "none";
    loadClipMedia(clip);
    renderClipList();
    applyFraming();
    renderTranscript();
    renderTimeline();
    updatePlayback();
    return true;
  }
  function applyFraming() {
    const clip = selected();
    if (!clip) return;
    const format = clip.format || "portrait";
    const size = dimensions[format] || dimensions.portrait;
    $("video-frame").className =
      `video-frame ${sourceView ? "landscape" : format}`;
    video.style.objectFit =
      sourceView || clip.fitMode === "contain" ? "contain" : "cover";
    const w = video.videoWidth || project.source?.width || 1920,
      h = video.videoHeight || project.source?.height || 1080,
      cropWidth = (h * 9) / 16;
    const cropPosition =
      w > cropWidth
        ? Math.max(
            0,
            Math.min(
              100,
              (((w * (clip.cropX ?? 50)) / 100 - cropWidth / 2) /
                (w - cropWidth)) *
                100,
            ),
          )
        : 50;
    video.style.objectPosition =
      sourceView || clip.fitMode === "contain"
        ? "50% 50%"
        : `${cropPosition}% center`;
    $("viewer-spec").textContent = sourceView
      ? `${project.source?.width || "—"} × ${project.source?.height || "—"}`
      : `${size[0]} × ${size[1]}`;
    document.querySelector(".spec-pill").textContent = sourceView
      ? "SOURCE"
      : { portrait: "9:16", square: "1:1", landscape: "16:9" }[format];
    $("export-resolution").textContent = `${size[0]} × ${size[1]}`;
    $("caption-style-card").style.opacity =
      clip.captionsEnabled === false ? 0.4 : 1;
    document
      .querySelectorAll("[data-format]")
      .forEach((button) =>
        button.classList.toggle("active", button.dataset.format === format),
      );
    $("video-caption").style.display =
      sourceView || clip.captionsEnabled === false ? "none" : "block";
    $("preview-hook").style.display = sourceView ? "none" : "block";
    $("selected-label").textContent = sourceView
      ? "ORIGINAL SOURCE"
      : `CLIP ${pad(project.clips.indexOf(clip) + 1)} · ${clip.fitMode === "contain" ? "FULL FRAME" : clip.cropMode === "auto" && !clip.file ? "CROP APPLIED ON EXPORT" : "PREVIEW"}`;
  }
  function renderTranscript() {
    const clip = selected();
    const segments = clipSegments(clip);
    $("transcript-label").textContent = `${segments.length} SOURCE CAPTIONS`;
    $("transcript-content").innerHTML = segments.length
      ? segments
          .map(
            (segment, index) =>
              `<button class="transcript-line" data-segment-index="${index}" data-start="${Number(segment.start)}"><span>${clock(segment.start)}</span><span>${esc(segment.text)}</span></button>`,
          )
          .join("")
      : '<div class="empty-list">No caption track loaded for this selection.</div>';
    $("transcript-content")
      .querySelectorAll("[data-start]")
      .forEach((button) =>
        button.addEventListener("click", () =>
          seek(Number(button.dataset.start)),
        ),
      );
    lastCaptionIndex = -2;
  }
  function renderTimeline() {
    const clip = selected();
    const duration = length(clip);
    $("timeline-content").style.minWidth = `calc(${100 * zoom}% - 133px)`;
    $("timeline-ruler").innerHTML = Array.from(
      { length: 7 },
      (_, i) =>
        `<span>${clock((clip?.start || 0) + (duration * i) / 6)}</span>`,
    ).join("");
    $("picture-track-label").textContent = clip?.title || "Select a moment";
    const thumb =
      clip?.thumbnail || project.source?.thumbnail || project.thumbnail;
    $("picture-track").style.backgroundImage = thumb
      ? `url("${String(thumb).replace(/["\\]/g, "\\$&")}")`
      : "";
    const segments = clipSegments(clip);
    $("caption-track").innerHTML = segments
      .map((segment) => {
        const start = Math.max(clip.start, Number(segment.start));
        const end = Math.min(clip.end, Number(segment.end));
        return `<span class="caption-block" style="left:${((start - clip.start) / duration) * 100}%;width:${Math.max(0.3, ((end - start) / duration) * 100)}%" title="${esc(segment.text)}">${esc(segment.text)}</span>`;
      })
      .join("");
    $("caption-track").style.opacity =
      clip?.captionsEnabled === false ? 0.3 : 1;
    requestAnimationFrame(drawWaveform);
  }
  function drawWaveform() {
    const canvas = $("waveform"),
      rect = canvas.getBoundingClientRect(),
      dpr = window.devicePixelRatio || 1;
    canvas.width = Math.max(1, rect.width * dpr);
    canvas.height = Math.max(1, rect.height * dpr);
    const ctx = canvas.getContext("2d");
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, rect.width, rect.height);
    const clip = selected();
    const clipPeaks = clip?.waveformPeaks;
    const sourcePeaks = project.source?.waveformPeaks;
    let peaks = clipPeaks;
    if (
      clip &&
      !peaks &&
      Array.isArray(sourcePeaks) &&
      sourcePeaks.length &&
      project.source.duration
    ) {
      const a = Math.floor(
        (clip.start / project.source.duration) * sourcePeaks.length,
      );
      const b = Math.ceil(
        (clip.end / project.source.duration) * sourcePeaks.length,
      );
      peaks = sourcePeaks.slice(a, b);
    }
    if (Array.isArray(peaks) && peaks.length) {
      $("audio-track-label").style.display = "none";
      ctx.fillStyle = "#95c67f";
      const count = Math.floor(rect.width / 3);
      for (let i = 0; i < count; i++) {
        const value = Math.min(
          1,
          Math.abs(Number(peaks[Math.floor((i / count) * peaks.length)]) || 0),
        );
        const height = Math.max(1, value * (rect.height - 5));
        ctx.fillRect(i * 3, (rect.height - height) / 2, 1.5, height);
      }
    } else {
      $("audio-track-label").style.display = "block";
      ctx.strokeStyle = "#5e8354";
      ctx.beginPath();
      ctx.moveTo(0, rect.height / 2);
      ctx.lineTo(rect.width, rect.height / 2);
      ctx.stroke();
    }
  }
  function seek(time) {
    const clip = selected();
    if (!clip) return;
    const target = Math.max(clip.start, Math.min(clip.end, Number(time)));
    const local = Math.max(0, target - mediaOffset);
    if (video.readyState < 1) pendingSeek = local;
    else
      video.currentTime = Math.min(
        Number.isFinite(video.duration) ? video.duration : local,
        local,
      );
    updatePlayback();
  }
  function updatePlayback() {
    const clip = selected();
    if (!clip) return;
    const time = sourceTime();
    const relative = Math.max(0, Math.min(length(clip), time - clip.start));
    $("current-time").textContent = clock(relative, true);
    $("play-button").textContent = video.paused ? "▶" : "Ⅱ";
    $("playhead").style.left =
      `calc(8px + (100% - 16px) * ${relative / length(clip)})`;
    const segments = clipSegments(clip);
    const index = segments.findIndex(
      (segment) => Number(segment.start) <= time && Number(segment.end) > time,
    );
    if (index !== lastCaptionIndex) {
      lastCaptionIndex = index;
      $("transcript-content")
        .querySelectorAll("[data-segment-index]")
        .forEach((line) =>
          line.classList.toggle(
            "active",
            Number(line.dataset.segmentIndex) === index,
          ),
        );
      const line = $("transcript-content").querySelector(".active");
      if (line && !video.paused)
        line.scrollIntoView({ block: "nearest", behavior: "smooth" });
    }
    const groupIndex = previewGroups.findIndex(
      (group) => group.start <= time && group.end > time,
    );
    const group = previewGroups[groupIndex];
    const wordIndex = group
      ? group.words.findIndex((word) => word.start <= time && word.end > time)
      : -1;
    const previewKey = `${groupIndex}:${wordIndex}:${index}`;
    if (previewKey !== lastPreviewKey) {
      lastPreviewKey = previewKey;
      $("video-caption").innerHTML = group
        ? group.words
            .map((word, i) =>
              i === wordIndex
                ? `<mark>${esc(word.text)}</mark>`
                : esc(word.text),
            )
            .join(" ")
        : previewGroups.length
          ? ""
          : esc(index >= 0 ? segments[index].text : "");
    }
    $("preview-hook").style.display =
      !sourceView && relative < Number(clip.hookDuration ?? 4.4)
        ? "block"
        : "none";
  }
  async function togglePlayback() {
    if (!selected() || !video.src) return;
    if (video.paused) {
      if (
        sourceTime() >= selected().end - 0.08 ||
        sourceTime() < selected().start
      )
        seek(selected().start);
      try {
        await video.play();
      } catch (error) {
        notify(`Preview unavailable: ${error.message}`);
      }
    } else video.pause();
    updatePlayback();
  }
  function save() {
    const snapshot = JSON.parse(JSON.stringify(project));
    const revision = editRevision,
      id = selectedId;
    const operation = async () => {
      try {
        const result = await request("/api/project", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(snapshot),
        });
        if (editRevision === revision) {
          if (result.project) setProject(result.project, id);
          dirty = false;
          $("save-state").textContent = "All changes saved";
        }
        notify("Project changes saved");
        return result;
      } catch (error) {
        $("save-state").textContent = "Save failed · changes kept locally";
        notify(error.message);
        throw error;
      }
    };
    const pending = saveQueue.catch(() => {}).then(operation);
    saveQueue = pending;
    return pending;
  }
  function renderExports() {
    $("export-list").innerHTML = project.clips
      .filter((c) => c.output)
      .map(
        (c) =>
          `<a class="export-link" href="${esc(typeof c.output === "string" ? c.output : c.output.url || c.output.file)}" download data-testid="download-${esc(c.id)}"><span>✓ ${esc(c.title)}</span><span>↓ MP4</span></a>`,
      )
      .join("");
  }
  async function exportClip() {
    const clip = selected();
    if (!clip || activeJob || importInFlight) return;
    const signature = renderSignature(clip);
    video.pause();
    $("export-button").disabled = true;
    $("export-status").className = "export-status";
    $("export-status").textContent = "Saving the edit…";
    $("export-status").scrollIntoView({ block: "nearest", behavior: "smooth" });
    try {
      await save();
      $("export-status").textContent = "Starting the render…";
      const result = await request("/api/export", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ clipId: clip.id }),
      });
      if (result.output || result.url) {
        finishExport(selected(), result, signature);
        return;
      }
      const id = result.jobId || result.id || result.job?.id;
      if (!id)
        throw new Error("Export did not return a job ID or an output file.");
      activeJob = { id, clipId: clip.id, signature };
      await pollJob();
    } catch (error) {
      activeJob = null;
      $("export-status").className = "export-status error";
      $("export-status").textContent = error.message;
      notify(`Export failed: ${error.message}`);
    } finally {
      $("export-button").disabled = !project.clips.length || !!activeJob;
    }
  }
  async function pollJob() {
    while (activeJob) {
      const job = await request(
        `/api/jobs/${encodeURIComponent(activeJob.id)}`,
      );
      const status = String(
        job.status || job.state || "rendering",
      ).toLowerCase();
      if (["failed", "error", "cancelled"].includes(status))
        throw new Error(job.error || job.message || "Render failed.");
      if (
        ["complete", "completed", "done", "success", "succeeded"].includes(
          status,
        )
      ) {
        const clip = project.clips.find(
          (c) => String(c.id) === String(activeJob.clipId),
        );
        finishExport(clip, job);
        return;
      }
      const progress = Number(job.progress);
      const valid =
        Number.isFinite(progress) &&
        job.progress !== null &&
        job.progress !== undefined;
      const percent = valid
        ? Math.max(0, Math.min(100, progress <= 1 ? progress * 100 : progress))
        : null;
      $("export-status").innerHTML =
        `<div>${esc(job.message || job.stage || "Rendering your short…")}${percent !== null ? " · " + Math.round(percent) + "%" : ""}</div>${percent !== null ? `<div class="export-progress"><div style="width:${percent}%"></div></div>` : ""}`;
      await new Promise((resolve) => setTimeout(resolve, 1000));
    }
  }
  function finishExport(clip, result, signature = activeJob?.signature) {
    const output =
      result.output || result.url || result.file || result.result?.output;
    if (!output) throw new Error("Render finished without an output link.");
    const stale = !clip || (signature && renderSignature(clip) !== signature);
    if (clip && !stale) {
      clip.exported = true;
      clip.output = output;
    }
    activeJob = null;
    $("export-status").className = "export-status";
    $("export-status").textContent = stale
      ? "The saved version finished. Export again to include your new changes."
      : "✓ Render complete. Your short is ready.";
    $("export-button").disabled = false;
    renderExports();
    renderClipList();
    notify(
      stale
        ? "New changes need another export"
        : "Your short is ready to download",
    );
    if (!dirty && !stale) {
      request("/api/project")
        .then((next) => {
          if (dirty) return;
          const incoming = next.project || next;
          const refreshed = incoming.clips?.find(
            (c) => String(c.id) === String(clip?.id),
          );
          if (refreshed) refreshed.previewRevision = Date.now();
          setProject(incoming, clip?.id);
        })
        .catch((error) =>
          notify(`Export is ready; preview refresh failed: ${error.message}`),
        );
    }
  }
  function updateRange() {
    const clip = selected();
    if (!clip) return;
    const start = Number($("clip-in").value),
      end = Number($("clip-out").value);
    if (
      !Number.isFinite(start) ||
      !Number.isFinite(end) ||
      start < 0 ||
      end <= start
    ) {
      notify("The OUT time must be after the IN time.");
      $("clip-in").value = clip.start;
      $("clip-out").value = clip.end;
      return;
    }
    if (project.source?.duration && end > project.source.duration) {
      notify("The selection extends beyond the source.");
      $("clip-out").value = clip.end;
      return;
    }
    if (start === clip.start && end === clip.end) return;
    invalidateExport(clip, true);
    delete clip.waveformPeaks;
    clip.start = start;
    clip.end = end;
    markDirty();
    selectClip(clip.id);
  }
  $("play-button").addEventListener("click", togglePlayback);
  video.addEventListener("click", togglePlayback);
  video.addEventListener("loadedmetadata", () => {
    if (pendingSeek !== null) {
      video.currentTime = Math.min(pendingSeek, video.duration || pendingSeek);
      pendingSeek = null;
    }
    applyFraming();
    updatePlayback();
  });
  video.addEventListener("timeupdate", () => {
    if (selected() && sourceTime() >= selected().end) {
      video.pause();
    }
    updatePlayback();
  });
  video.addEventListener("play", updatePlayback);
  video.addEventListener("pause", updatePlayback);
  $("back-button").addEventListener("click", () => seek(sourceTime() - 5));
  $("forward-button").addEventListener("click", () => seek(sourceTime() + 5));
  $("mute-button").addEventListener("click", () => {
    video.muted = !video.muted;
    $("mute-button").textContent = video.muted ? "◖×" : "◖))";
  });
  $("source-view-button").addEventListener("click", () => {
    const time = sourceTime();
    sourceView = !sourceView;
    $("source-view-button").classList.toggle("active", sourceView);
    document
      .querySelector(".viewer-tabs button:first-child")
      .classList.toggle("active", !sourceView);
    if (selected()) loadClipMedia(selected(), time);
    applyFraming();
  });
  document
    .querySelector(".viewer-tabs button:first-child")
    .addEventListener("click", () => {
      const time = sourceTime();
      sourceView = false;
      $("source-view-button").classList.remove("active");
      document
        .querySelector(".viewer-tabs button:first-child")
        .classList.add("active");
      if (selected()) loadClipMedia(selected(), time);
      applyFraming();
    });
  $("expand-button").addEventListener("click", () => {
    $("video-frame").requestFullscreen?.();
  });
  $("clip-title").addEventListener("input", () => {
    if (!selected()) return;
    selected().title = $("clip-title").value;
    $("preview-title").textContent = selected().title;
    $("timeline-project-name").textContent = selected().title;
    $("picture-track-label").textContent = selected().title;
    delete selected().hook;
    invalidateExport(selected());
    markDirty();
  });
  $("clip-in").addEventListener("change", updateRange);
  $("clip-out").addEventListener("change", updateRange);
  $("crop-x").addEventListener("input", () => {
    if (!selected()) return;
    selected().cropX = Number($("crop-x").value);
    $("crop-value").textContent = `${selected().cropX}%`;
    invalidateExport(selected(), true);
    applyFraming();
    markDirty();
  });
  $("fit-mode").addEventListener("change", () => {
    if (!selected()) return;
    const time = sourceTime();
    selected().fitMode =
      $("fit-mode").value === "contain" ? "contain" : "portrait";
    selected().cropMode = $("fit-mode").value === "manual" ? "manual" : "auto";
    invalidateExport(selected(), true);
    $("crop-x").disabled = selected().cropMode !== "manual";
    loadClipMedia(selected(), time);
    applyFraming();
    markDirty();
  });
  $("captions-toggle").addEventListener("change", () => {
    if (!selected()) return;
    selected().captions = $("captions-toggle").checked;
    selected().captionsEnabled = selected().captions;
    invalidateExport(selected());
    syncCaptionAvailability(selected());
    applyFraming();
    renderTimeline();
    markDirty();
  });
  ["title", "caption"].forEach((kind) =>
    $(kind + "-y").addEventListener("input", () => {
      const clip = editableClip();
      if (!clip) return;
      const key = kind === "title" ? "titleY" : "captionY";
      clip[key] = Number($(kind + "-y").value);
      $(kind + "-y-value").textContent = `${clip[key]} px`;
      $(kind === "title" ? "preview-hook" : "video-caption").style.top =
        `${(clip[key] / 1920) * 100}%`;
      invalidateExport(clip);
      markDirty();
    }),
  );
  $("save-button").addEventListener("click", () => save().catch(() => {}));
  $("add-clip").addEventListener("click", () => {
    if (!project.source) return;
    const start = Math.max(
      0,
      Math.min(
        project.source.duration - 0.1,
        Number.isFinite(sourceTime()) ? sourceTime() : 0,
      ),
    );
    const clip = {
      id: "clip-" + crypto.randomUUID().slice(0, 8),
      title: "New moment",
      start,
      end: Math.min(project.source.duration, start + 30),
      cropX: 50,
      cropMode: "auto",
      format: "portrait",
      captionStyle: "highlight",
      captions: !!project.source.words?.length,
      captionsEnabled: !!project.source.words?.length,
    };
    project.clips.push(clip);
    setProject(project, clip.id);
    markDirty();
    save().catch(() => {});
  });
  $("remove-clip").addEventListener("click", () => {
    if (!selected()) return;
    project.clips = project.clips.filter((c) => c.id !== selectedId);
    setProject(project);
    markDirty();
    save().catch(() => {});
  });
  $("export-button").addEventListener("click", exportClip);
  $("timeline-content").addEventListener("click", (event) => {
    const clip = selected();
    if (!clip) return;
    const rect = $("timeline-content").getBoundingClientRect();
    seek(
      clip.start +
        Math.max(
          0,
          Math.min(1, (event.clientX - rect.left - 8) / (rect.width - 16)),
        ) *
          length(clip),
    );
  });
  function setZoom(value) {
    zoom = Math.max(1, Math.min(4, value));
    $("zoom-label").textContent = `${Math.round(zoom * 100)}%`;
    renderTimeline();
  }
  $("timeline-plus").addEventListener("click", () => setZoom(zoom + 0.5));
  $("timeline-minus").addEventListener("click", () => setZoom(zoom - 0.5));
  $("import-open").addEventListener("click", () => {
    if (activeJob) {
      notify("Wait for the current export before importing a source.");
      return;
    }
    $("source-url").value = "";
    $("source-file").value = "";
    $("import-message").textContent = dirty
      ? "Import replaces this project. Save your current changes first if you need them."
      : "";
    $("import-dialog").showModal();
  });
  $("import-close").addEventListener("click", () => $("import-dialog").close());
  $("import-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = event.submitter;
    const url = $("source-url").value.trim();
    const file = $("source-file").files[0];
    if (!url && !file) {
      $("import-message").textContent =
        "Enter a YouTube URL or choose a local video.";
      return;
    }
    if (importInFlight) return;
    importInFlight = true;
    button.disabled = true;
    $("import-close").disabled = true;
    $("export-button").disabled = true;
    $("import-message").textContent = "Importing source footage…";
    try {
      let options;
      if (file) {
        const body = new FormData();
        body.append("file", file);
        options = { method: "POST", body };
      } else
        options = {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ url }),
        };
      const result = await request("/api/import", options);
      if (result.project || result.source) {
        setProject(result.project || result);
        $("import-dialog").close();
        notify("Source imported into the library");
      } else if (result.jobId || result.id) {
        $("import-message").textContent =
          result.message ||
          "Source import started. Waiting for the local importer…";
        const id = result.jobId || result.id;
        let done = false;
        while (!done) {
          await new Promise((resolve) => setTimeout(resolve, 1000));
          const job = await request(`/api/jobs/${encodeURIComponent(id)}`);
          $("import-message").textContent =
            job.message || job.stage || "Importing source footage…";
          if (["failed", "error", "cancelled"].includes(job.status))
            throw new Error(job.error || job.message);
          if (
            ["complete", "completed", "done", "success", "succeeded"].includes(
              job.status,
            )
          ) {
            const next = await request("/api/project");
            setProject(next);
            $("import-dialog").close();
            notify("Source imported into the library");
            done = true;
          }
        }
      } else
        throw new Error("The importer did not return a project or job ID.");
    } catch (error) {
      $("import-message").textContent = error.message;
    } finally {
      importInFlight = false;
      button.disabled = false;
      $("import-close").disabled = false;
      $("export-button").disabled = !project.clips.length || !!activeJob;
    }
  });
  document.addEventListener("keydown", (event) => {
    const tag = document.activeElement.tagName;
    if (
      ["INPUT", "TEXTAREA", "SELECT"].includes(tag) ||
      $("import-dialog").open
    )
      return;
    if (event.code === "Space") {
      event.preventDefault();
      togglePlayback();
    }
    if (event.key === "ArrowLeft") {
      event.preventDefault();
      seek(sourceTime() - (event.shiftKey ? 5 : 1));
    }
    if (event.key === "ArrowRight") {
      event.preventDefault();
      seek(sourceTime() + (event.shiftKey ? 5 : 1));
    }
    if ((event.metaKey || event.ctrlKey) && event.key === "s") {
      event.preventDefault();
      save().catch(() => {});
    }
  });
  $("source-file").addEventListener("change", () => {
    if ($("source-file").files.length) $("source-url").value = "";
  });
  $("source-url").addEventListener("input", () => {
    if ($("source-url").value.trim()) $("source-file").value = "";
  });
  $("import-dialog").addEventListener("cancel", (event) => {
    if (importInFlight) event.preventDefault();
  });
  video.addEventListener("error", () => {
    if (video.getAttribute("src"))
      notify("This source could not be previewed. Try importing an H.264 MP4.");
  });
  window.addEventListener("resize", drawWaveform);
  window.addEventListener("beforeunload", (event) => {
    if (dirty) {
      event.preventDefault();
      event.returnValue = "";
    }
  });
  window.__editor = {
    selectClip,
    setProject,
    getProject: () => JSON.parse(JSON.stringify(project)),
    seek,
    togglePlayback,
    save,
    exportClip,
    getSelectedClip: () => selected(),
    getSourceTime: () => sourceTime(),
  };
  request("/api/project")
    .then(setProject)
    .catch((error) => {
      $("save-state").textContent = "Waiting for local server";
      $("source-meta").textContent = error.message;
      $("export-button").disabled = true;
      $("save-button").disabled = true;
      $("add-clip").disabled = true;
      resetSelection();
    });
})();
