/* ScoreSnap Studio — Mobile-First PWA & Native-App-Ready Sheet-to-Music Frontend */

const API_BASE_KEY = "scoresnap_api_base";

function getApiBase() {
  const saved = (localStorage.getItem(API_BASE_KEY) || "").trim().replace(/\/+$/, "");
  return saved;
}

function apiUrl(path) {
  if (!path) return "";
  if (/^https?:\/\//i.test(path)) return path;
  const base = getApiBase();
  return base ? `${base}${path.startsWith("/") ? path : "/" + path}` : path;
}

function isCapacitorNative() {
  return Boolean(window.Capacitor && typeof window.Capacitor.isNativePlatform === "function" && window.Capacitor.isNativePlatform());
}

const state = {
  queuedFiles: [],
  cameraStream: null,
  facingMode: "environment",
  jobId: null,
  job: null,
  originalNotes: [],
  editedNotes: [],
  notesDirty: false,
  selectedNoteId: null,
  photoTab: "original",
  photoZoom: 100,
  scoreTab: "sheet",
  osmd: null,
  pollTimer: null,
  rafId: null,
  audioCtx: null,
  deferredInstallPrompt: null,
};

const $ = (id) => document.getElementById(id);

const NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"];
function midiToName(midi) {
  const m = Math.max(21, Math.min(108, Math.round(midi)));
  return NOTE_NAMES[m % 12] + (Math.floor(m / 12) - 1);
}

function formatTime(sec) {
  if (!Number.isFinite(sec) || sec < 0) return "0:00";
  const m = Math.floor(sec / 60);
  const s = Math.floor(sec % 60);
  return `${m}:${String(s).padStart(2, "0")}`;
}

function showView(viewId) {
  ["captureView", "libraryView", "processingView", "studioView"].forEach((id) => {
    $(id).classList.toggle("hidden", id !== viewId);
  });

  // Sync active nav states across desktop & mobile bottom bar
  document.querySelectorAll("[data-nav]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.nav === viewId);
  });

  const hasJob = Boolean(state.job);
  $("desktopStudioNav").classList.toggle("hidden", !hasJob);
  $("mobileStudioNav").disabled = !hasJob;

  if (viewId === "libraryView") {
    loadLibrary();
  }
}

function showError(msg) {
  const el = $("captureError");
  if (!msg) {
    el.classList.add("hidden");
    el.textContent = "";
    return;
  }
  el.textContent = msg;
  el.classList.remove("hidden");
}

/* ==================== PWA REGISTRATION & INSTALL ==================== */
function registerServiceWorker() {
  if ("serviceWorker" in navigator && !isCapacitorNative()) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }
}

window.addEventListener("beforeinstallprompt", (e) => {
  e.preventDefault();
  state.deferredInstallPrompt = e;
  $("installAppBtn").classList.remove("hidden");
});

async function promptInstallApp() {
  if (!state.deferredInstallPrompt) return;
  state.deferredInstallPrompt.prompt();
  await state.deferredInstallPrompt.userChoice;
  state.deferredInstallPrompt = null;
  $("installAppBtn").classList.add("hidden");
}

/* ==================== HEALTH CHECK & SERVER SETTINGS ==================== */
async function checkHealth() {
  const pill = $("engineStatus");
  try {
    const res = await fetch(apiUrl("/api/health"));
    const data = await res.json();
    pill.textContent = data.ffmpeg_available
      ? "Local Neural OMR Ready • MP3/WAV/MIDI"
      : "Local Neural OMR Ready • WAV/MIDI";
    pill.classList.add("ready");
    return true;
  } catch {
    pill.textContent = "Server unreachable";
    pill.classList.remove("ready");
    return false;
  }
}

function openModal(id) {
  $(id).classList.remove("hidden");
}

function closeModal(id) {
  $(id).classList.add("hidden");
}

async function openPhoneConnectModal() {
  openModal("phoneModal");
  $("qrBox").textContent = "Generating QR code...";
  try {
    const res = await fetch(apiUrl("/api/connect-info"));
    const data = await res.json();
    $("lanUrlInput").value = data.lan_url || window.location.origin;
    if (data.qr_svg) {
      $("qrBox").innerHTML = data.qr_svg;
    } else {
      $("qrBox").textContent = data.lan_url;
    }
  } catch {
    $("lanUrlInput").value = window.location.origin;
    $("qrBox").textContent = "Open the URL below on your phone.";
  }
}

function openServerModal() {
  $("serverUrlInput").value = getApiBase();
  $("serverTestMsg").textContent = "";
  openModal("serverModal");
}

async function testAndSaveServerUrl() {
  const raw = $("serverUrlInput").value.trim().replace(/\/+$/, "");
  const msg = $("serverTestMsg");
  msg.style.color = "";
  msg.textContent = "Testing connection...";

  try {
    const target = raw ? `${raw}/api/health` : "/api/health";
    const res = await fetch(target);
    const data = await res.json();
    if (!res.ok || data.status !== "ok") throw new Error("Unexpected response");
    localStorage.setItem(API_BASE_KEY, raw);
    msg.style.color = "#34d399";
    msg.textContent = `Connected! Engine: ${data.engine}`;
    checkHealth();
    setTimeout(() => closeModal("serverModal"), 700);
  } catch (err) {
    msg.style.color = "#f87171";
    msg.textContent = `Could not reach server (${err.message}). Make sure the backend is running and accessible.`;
  }
}

/* ==================== CAMERA CAPTURE (WEB + CAPACITOR NATIVE) ==================== */
async function startCamera() {
  showError("");

  // If running inside a Capacitor iOS/Android native phone build, use native Camera plugin!
  if (isCapacitorNative() && window.Capacitor?.Plugins?.Camera) {
    try {
      const photo = await window.Capacitor.Plugins.Camera.getPhoto({
        quality: 95,
        allowEditing: false,
        resultType: "dataUrl",
        source: "CAMERA",
      });
      if (photo && photo.dataUrl) {
        const res = await fetch(photo.dataUrl);
        const blob = await res.blob();
        const file = new File([blob], `sheet-camera-${Date.now()}.jpg`, { type: blob.type || "image/jpeg" });
        addFiles([file]);
      }
      return;
    } catch (err) {
      showError("Native camera cancelled or unavailable: " + err.message);
      return;
    }
  }

  stopCamera();
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    showError("Live browser camera needs HTTPS on remote phones — tap 'Phone Camera Capture' right below instead (works over Wi-Fi!).");
    return;
  }
  try {
    const stream = await navigator.mediaDevices.getUserMedia({
      video: {
        facingMode: { ideal: state.facingMode },
        width: { ideal: 1920 },
        height: { ideal: 1440 },
      },
      audio: false,
    });
    state.cameraStream = stream;
    const video = $("cameraVideo");
    video.srcObject = stream;
    $("cameraIdle").classList.add("hidden");
    $("cameraActive").classList.remove("hidden");
  } catch (err) {
    showError("Could not open live camera (" + err.message + "). Tap 'Phone Camera Capture' or upload an image instead.");
  }
}

function stopCamera() {
  if (state.cameraStream) {
    state.cameraStream.getTracks().forEach((t) => t.stop());
    state.cameraStream = null;
  }
  $("cameraVideo").srcObject = null;
  $("cameraActive").classList.add("hidden");
  $("cameraIdle").classList.remove("hidden");
}

function captureCameraFrame() {
  const video = $("cameraVideo");
  if (!video.videoWidth || !video.videoHeight) return;
  const canvas = $("captureCanvas");
  canvas.width = video.videoWidth;
  canvas.height = video.videoHeight;
  const ctx = canvas.getContext("2d");
  ctx.drawImage(video, 0, 0, canvas.width, canvas.height);

  canvas.toBlob(
    (blob) => {
      if (!blob) return;
      const idx = state.queuedFiles.length + 1;
      const file = new File([blob], `camera-page-${idx}.png`, { type: "image/png" });
      addFiles([file]);
      stopCamera();
    },
    "image/png",
    1.0
  );
}

/* ==================== FILE QUEUE ==================== */
function addFiles(fileList) {
  showError("");
  for (const file of fileList) {
    const isPdf = file.name.toLowerCase().endsWith(".pdf") || file.type === "application/pdf";
    const previewUrl = isPdf ? null : URL.createObjectURL(file);
    state.queuedFiles.push({ file, previewUrl, isPdf });
  }
  renderQueuedFiles();
}

function removeQueuedFile(index) {
  const [removed] = state.queuedFiles.splice(index, 1);
  if (removed && removed.previewUrl) URL.revokeObjectURL(removed.previewUrl);
  renderQueuedFiles();
}

function clearQueuedFiles() {
  state.queuedFiles.forEach((f) => {
    if (f.previewUrl) URL.revokeObjectURL(f.previewUrl);
  });
  state.queuedFiles = [];
  renderQueuedFiles();
}

function renderQueuedFiles() {
  const wrap = $("queuedFilesWrap");
  const list = $("queuedList");
  $("queuedCount").textContent = String(state.queuedFiles.length);
  $("startScanBtn").disabled = state.queuedFiles.length === 0;

  if (state.queuedFiles.length === 0) {
    wrap.classList.add("hidden");
    list.innerHTML = "";
    return;
  }

  wrap.classList.remove("hidden");
  list.innerHTML = "";
  state.queuedFiles.forEach((item, idx) => {
    const div = document.createElement("div");
    div.className = "queued-item";

    if (item.isPdf) {
      const thumb = document.createElement("div");
      thumb.className = "queued-pdf-thumb";
      thumb.textContent = "PDF";
      div.appendChild(thumb);
    } else {
      const img = document.createElement("img");
      img.src = item.previewUrl;
      img.alt = item.file.name;
      div.appendChild(img);
    }

    const name = document.createElement("div");
    name.className = "queued-name";
    name.textContent = item.file.name;
    div.appendChild(name);

    const rm = document.createElement("button");
    rm.className = "queued-remove";
    rm.type = "button";
    rm.textContent = "×";
    rm.title = "Remove page";
    rm.addEventListener("click", () => removeQueuedFile(idx));
    div.appendChild(rm);

    list.appendChild(div);
  });
}

/* ==================== LIBRARY / HISTORY VIEW ==================== */
async function loadLibrary() {
  const grid = $("libraryGrid");
  const empty = $("libraryEmpty");
  grid.innerHTML = "<p class='small-muted'>Loading saved scores...</p>";
  empty.classList.add("hidden");

  try {
    const res = await fetch(apiUrl("/api/jobs"));
    const data = await res.json();
    const jobs = (data.jobs || []).filter((j) => j.status === "completed");
    grid.innerHTML = "";

    if (jobs.length === 0) {
      empty.classList.remove("hidden");
      return;
    }

    jobs.forEach((item) => {
      const card = document.createElement("div");
      card.className = "lib-card";

      if (item.thumbnail) {
        const img = document.createElement("img");
        img.className = "lib-thumb";
        img.src = apiUrl(item.thumbnail);
        img.alt = item.title;
        img.loading = "lazy";
        card.appendChild(img);
      } else {
        const ph = document.createElement("div");
        ph.className = "lib-thumb-placeholder";
        ph.textContent = "🎼";
        card.appendChild(ph);
      }

      const body = document.createElement("div");
      body.className = "lib-body";

      const title = document.createElement("h4");
      title.className = "lib-title";
      title.textContent = item.title || "Scanned Sheet Music";
      body.appendChild(title);

      const meta = document.createElement("div");
      meta.className = "lib-meta";
      meta.textContent = `${item.key_signature || "C major"} • ${item.time_signature || "4/4"} • ${Math.round(item.tempo_bpm || 100)} BPM • ${item.notes_count || 0} notes (${formatTime(item.duration_sec || 0)})`;
      body.appendChild(meta);

      const actions = document.createElement("div");
      actions.className = "lib-actions";

      const openBtn = document.createElement("button");
      openBtn.className = "btn btn-primary btn-sm";
      openBtn.type = "button";
      openBtn.textContent = "Open in Studio";
      openBtn.addEventListener("click", () => openSavedJob(item.id));
      actions.appendChild(openBtn);

      const delBtn = document.createElement("button");
      delBtn.className = "btn btn-danger btn-sm";
      delBtn.type = "button";
      delBtn.textContent = "Delete";
      delBtn.addEventListener("click", async () => {
        await fetch(apiUrl(`/api/jobs/${item.id}`), { method: "DELETE" });
        if (state.jobId === item.id) {
          state.jobId = null;
          state.job = null;
          $("desktopStudioNav").classList.add("hidden");
          $("mobileStudioNav").disabled = true;
        }
        loadLibrary();
      });
      actions.appendChild(delBtn);

      body.appendChild(actions);
      card.appendChild(body);
      grid.appendChild(card);
    });
  } catch (err) {
    grid.innerHTML = `<div class="alert-error">Could not load library: ${err.message}</div>`;
  }
}

async function openSavedJob(jobId) {
  try {
    const res = await fetch(apiUrl(`/api/jobs/${jobId}`));
    const job = await res.json();
    if (!res.ok) throw new Error(job.detail || "Could not load score.");
    state.jobId = jobId;
    openStudio(job);
  } catch (err) {
    alert(err.message);
  }
}

/* ==================== SCAN JOB SUBMISSION & POLLING ==================== */
async function startScan() {
  if (state.queuedFiles.length === 0) return;
  stopCamera();
  showError("");
  showView("processingView");
  $("progressFill").style.width = "4%";
  $("progressPercent").textContent = "4%";
  $("progressStage").textContent = "Uploading sheet music photo...";

  const form = new FormData();
  state.queuedFiles.forEach((item) => form.append("files", item.file, item.file.name));
  form.append("preprocess_mode", $("preprocessSelect").value);
  form.append("accidental_mode", $("initAccidentalMode").value);
  form.append("tempo_bpm", $("initTempoInput").value);
  form.append("instrument", $("initInstrumentSelect").value);
  form.append("reverb", "true");

  try {
    const res = await fetch(apiUrl("/api/scan"), { method: "POST", body: form });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.detail || "Upload failed");
    }
    state.jobId = data.job_id;
    pollJobStatus(data.job_id);
  } catch (err) {
    showView("captureView");
    showError(err.message || "Failed to start recognition. Check Server Connection settings if on a phone.");
  }
}

function pollJobStatus(jobId) {
  if (state.pollTimer) clearTimeout(state.pollTimer);

  const tick = async () => {
    try {
      const res = await fetch(apiUrl(`/api/jobs/${jobId}`));
      const job = await res.json();
      if (!res.ok) throw new Error(job.detail || "Failed to fetch job status.");

      const pct = Math.max(4, Math.min(100, Number(job.progress || 5)));
      $("progressFill").style.width = `${pct}%`;
      $("progressPercent").textContent = `${pct}%`;
      $("progressStage").textContent = job.stage || "Processing...";

      if (job.status === "completed") {
        openStudio(job);
        return;
      }
      if (job.status === "failed") {
        showView("captureView");
        showError(job.error || "Sheet music recognition failed.");
        return;
      }
      state.pollTimer = setTimeout(tick, 750);
    } catch (err) {
      showView("captureView");
      showError(err.message || "Connection lost while processing.");
    }
  };
  tick();
}

/* ==================== STUDIO WORKSPACE ==================== */
function openStudio(job) {
  state.job = job;
  state.originalNotes = JSON.parse(JSON.stringify(job.notes || []));
  state.editedNotes = JSON.parse(JSON.stringify(job.notes || []));
  state.notesDirty = false;
  state.selectedNoteId = null;

  showView("studioView");
  syncStudioUI(job, true);
}

function syncStudioUI(job, reloadSheet = true) {
  const s = job.summary || {};
  const settings = job.settings || {};
  const assets = job.assets || {};

  $("scoreTitle").textContent = s.title || "Scanned Sheet Music";

  // Metadata pills
  const pills = [
    { label: `Key: ${s.key_signature || "C major"}`, cls: "accent" },
    { label: `Time: ${s.time_signature || "4/4"}` },
    { label: `${Math.round(s.tempo_bpm || 100)} BPM` },
    { label: `${s.measures_count || 1} Measures` },
    { label: `${s.notes_count || 0} Notes` },
    { label: `${s.parts_count || 1} Staff/Part(s)` },
  ];
  const cr = job.clean_report;
  if (cr && (cr.accidentals_cleaned > 0 || cr.clef_octave_flips_fixed > 0 || cr.measures_repaired > 0)) {
    const parts = [];
    if (cr.accidentals_cleaned > 0) parts.push(`${cr.accidentals_cleaned} false accidentals cleaned`);
    if (cr.clef_octave_flips_fixed > 0) parts.push(`${cr.clef_octave_flips_fixed} clef flip(s) fixed`);
    if (cr.measures_repaired > 0) parts.push(`${cr.measures_repaired} measure timing(s) repaired`);
    pills.push({ label: `✨ ${parts.join(" • ")}`, cls: "good" });
  }
  const pillsEl = $("scoreMetaPills");
  pillsEl.innerHTML = "";
  pills.forEach((p) => {
    const span = document.createElement("span");
    span.className = "meta-pill" + (p.cls ? ` ${p.cls}` : "");
    span.textContent = p.label;
    pillsEl.appendChild(span);
  });

  // Preprocessing report summary
  const reps = job.preprocess_reports || [];
  if (reps.length > 0) {
    const r = reps[0];
    const flags = [];
    if (r.perspective_warped) flags.push("Perspective dewarped");
    if (Math.abs(r.deskew_angle_deg) >= 0.25) flags.push(`Deskewed ${r.deskew_angle_deg}°`);
    if (r.shadow_normalized) flags.push("Shadows normalized");
    $("preprocessBadge").textContent = flags.length ? flags.join(" • ") : `Mode: ${r.mode}`;
  } else {
    $("preprocessBadge").textContent = "PDF / Direct scan";
  }

  // Export links (routed through apiUrl so native mobile builds work too)
  const bindDl = (id, url) => {
    const el = $(id);
    if (url) {
      const full = apiUrl(url);
      el.href = `${full}${full.includes("?") ? "&" : "?"}download=1`;
      el.classList.remove("hidden");
    } else {
      el.classList.add("hidden");
    }
  };
  bindDl("dlMp3Btn", assets.mp3);
  bindDl("dlWavBtn", assets.wav);
  bindDl("dlMidiBtn", assets.midi);
  bindDl("dlXmlBtn", assets.musicxml);

  // Show native Share Sheet button on phones that support Web Share API with files
  const canShare = Boolean(navigator.share && navigator.canShare);
  $("shareAudioBtn").classList.toggle("hidden", !canShare || !(assets.mp3 || assets.wav));

  // Mixer controls
  $("studioInstrument").value = settings.instrument || "piano";
  $("studioAccidentalMode").value = settings.accidental_mode || "smart";
  $("studioKeyOverride").value =
    settings.key_fifths_override === null || settings.key_fifths_override === undefined
      ? "auto"
      : String(settings.key_fifths_override);
  $("studioTempo").value = String(Math.round(settings.tempo_bpm || 100));
  $("studioTempoVal").textContent = String(Math.round(settings.tempo_bpm || 100));
  $("studioTranspose").value = String(settings.transpose || 0);
  $("studioTransposeVal").textContent = String(settings.transpose || 0);
  $("studioReverb").checked = settings.reverb !== false;
  $("applyRenderBtn").classList.remove("dirty");

  // Audio player source
  const audio = $("audioPlayer");
  const wasPlaying = !audio.paused;
  audio.pause();
  audio.src = apiUrl(assets.wav || assets.mp3 || "");
  audio.load();
  $("playPauseBtn").textContent = "▶ Play";
  $("currentTimeLabel").textContent = "0:00";
  $("totalTimeLabel").textContent = formatTime(s.duration_sec || 0);
  $("audioScrubber").value = "0";
  if (wasPlaying) {
    audio.play().catch(() => {});
  }

  updatePhotoPreview();

  if (reloadSheet && assets.musicxml) {
    renderSheetMusic(apiUrl(assets.musicxml));
  }

  drawPianoRoll();
  updateEditorButtons();
}

async function shareAudioFile() {
  const assets = state.job?.assets || {};
  const target = assets.mp3 || assets.wav;
  if (!target || !navigator.share) return;
  try {
    const res = await fetch(apiUrl(target));
    const blob = await res.blob();
    const isMp3 = Boolean(assets.mp3);
    const filename = isMp3 ? "sheet-music.mp3" : "sheet-music.wav";
    const file = new File([blob], filename, { type: isMp3 ? "audio/mpeg" : "audio/wav" });
    if (navigator.canShare && navigator.canShare({ files: [file] })) {
      await navigator.share({
        title: state.job?.summary?.title || "Scanned Sheet Music",
        text: "Converted with ScoreSnap Studio",
        files: [file],
      });
    }
  } catch {
    // User cancelled share sheet
  }
}

function updatePhotoPreview() {
  const assets = (state.job && state.job.assets) || {};
  const map = {
    original: assets.original_image,
    preprocessed: assets.preprocessed_image,
    teaser: assets.teaser_image || assets.preprocessed_image,
  };
  const src = map[state.photoTab] || assets.original_image || "";
  const img = $("sheetPhotoImg");
  if (src) {
    img.src = apiUrl(src);
    img.style.width = `${state.photoZoom}%`;
  }
  $("zoomLabel").textContent = `${state.photoZoom}%`;

  document.querySelectorAll("#photoTabs .tab-btn").forEach((btn) => {
    const tab = btn.dataset.photoTab;
    btn.classList.toggle("active", tab === state.photoTab);
    if (tab === "teaser") {
      btn.disabled = !assets.teaser_image;
    }
  });
}

/* ==================== SHEET MUSIC RENDERING (OSMD) ==================== */
async function renderSheetMusic(musicxmlUrl) {
  const container = $("osmdContainer");
  const notice = $("osmdNotice");
  notice.classList.add("hidden");

  if (typeof opensheetmusicdisplay === "undefined") {
    notice.textContent = "Sheet engraving library (OSMD) unavailable offline — switch to Piano Roll Editor to inspect & edit all notes.";
    notice.classList.remove("hidden");
    container.innerHTML = "<p style='padding:1rem;color:#444'>OpenSheetMusicDisplay CDN is offline. Your MusicXML file is ready to download and all notes are viewable in the Piano Roll Editor tab.</p>";
    return;
  }

  try {
    container.innerHTML = "";
    const osmd = new opensheetmusicdisplay.OpenSheetMusicDisplay(container, {
      autoResize: true,
      backend: "svg",
      drawTitle: true,
      drawPartNames: false,
      drawMeasureNumbers: true,
    });
    const res = await fetch(musicxmlUrl);
    const xmlText = await res.text();
    await osmd.load(xmlText);
    osmd.render();
    state.osmd = osmd;
  } catch {
    notice.textContent = "Sheet engraving preview encountered a formatting quirk in MusicXML — you can still inspect & edit notes in Piano Roll Editor.";
    notice.classList.remove("hidden");
  }
}

/* ==================== INTERACTIVE PIANO ROLL & NOTE EDITOR ==================== */
const PR_KEY_WIDTH = 52;
const PR_BEAT_PX = 58;
const PR_ROW_H = 14;

function getPianoRollBounds() {
  const notes = state.editedNotes;
  if (!notes.length) return { minMidi: 48, maxMidi: 84, totalBeats: 16 };
  let minM = 108;
  let maxM = 21;
  let maxB = 8;
  for (const n of notes) {
    if (n.midi < minM) minM = n.midi;
    if (n.midi > maxM) maxM = n.midi;
    const end = n.onset_beats + n.duration_beats;
    if (end > maxB) maxB = end;
  }
  return {
    minMidi: Math.max(21, minM - 4),
    maxMidi: Math.min(108, maxM + 4),
    totalBeats: Math.ceil(maxB + 2),
  };
}

function drawPianoRoll() {
  const canvas = $("pianoRollCanvas");
  const ctx = canvas.getContext("2d");
  const { minMidi, maxMidi, totalBeats } = getPianoRollBounds();
  const rows = maxMidi - minMidi + 1;
  const width = Math.max(640, PR_KEY_WIDTH + totalBeats * PR_BEAT_PX);
  const height = Math.max(340, rows * PR_ROW_H + 24);

  if (canvas.width !== width || canvas.height !== height) {
    canvas.width = width;
    canvas.height = height;
  }

  const topOffset = 22;
  ctx.fillStyle = "#0b0e14";
  ctx.fillRect(0, 0, width, height);

  ctx.fillStyle = "#141925";
  ctx.fillRect(0, 0, width, topOffset);

  const blackKeys = new Set([1, 3, 6, 8, 10]);

  for (let m = maxMidi; m >= minMidi; m--) {
    const row = maxMidi - m;
    const y = topOffset + row * PR_ROW_H;
    const isBlack = blackKeys.has(m % 12);
    const isC = m % 12 === 0;

    ctx.fillStyle = isBlack ? "#10141e" : "#151a26";
    ctx.fillRect(PR_KEY_WIDTH, y, width - PR_KEY_WIDTH, PR_ROW_H);

    ctx.fillStyle = isBlack ? "#1d2332" : "#2b3347";
    ctx.fillRect(0, y, PR_KEY_WIDTH - 1, PR_ROW_H - 1);

    if (isC || m === maxMidi || m === minMidi) {
      ctx.fillStyle = isC ? "#e5a94c" : "#98a3b8";
      ctx.font = "10px monospace";
      ctx.fillText(midiToName(m), 6, y + 10);
    }

    ctx.strokeStyle = isC ? "rgba(229,169,76,0.22)" : "rgba(255,255,255,0.04)";
    ctx.beginPath();
    ctx.moveTo(PR_KEY_WIDTH, y + PR_ROW_H);
    ctx.lineTo(width, y + PR_ROW_H);
    ctx.stroke();
  }

  const beatsPerBar = parseInt(((state.job?.summary?.time_signature || "4/4").split("/")[0]), 10) || 4;
  for (let b = 0; b <= totalBeats; b++) {
    const x = PR_KEY_WIDTH + b * PR_BEAT_PX;
    const isBar = b % beatsPerBar === 0;
    ctx.strokeStyle = isBar ? "rgba(255,255,255,0.18)" : "rgba(255,255,255,0.05)";
    ctx.beginPath();
    ctx.moveTo(x, topOffset);
    ctx.lineTo(x, height);
    ctx.stroke();

    if (isBar) {
      ctx.fillStyle = "#98a3b8";
      ctx.font = "10px sans-serif";
      ctx.fillText(`M${Math.floor(b / beatsPerBar) + 1}`, x + 4, 14);
    }
  }

  const transpose = parseInt($("studioTranspose").value, 10) || 0;
  for (const n of state.editedNotes) {
    const m = Math.max(minMidi, Math.min(maxMidi, n.midi));
    const row = maxMidi - m;
    const x = PR_KEY_WIDTH + n.onset_beats * PR_BEAT_PX;
    const y = topOffset + row * PR_ROW_H + 1;
    const w = Math.max(8, n.duration_beats * PR_BEAT_PX - 2);
    const h = PR_ROW_H - 2;
    const selected = n.id === state.selectedNoteId;

    const partColors = ["#e5a94c", "#60a5fa", "#34d399", "#c084fc"];
    ctx.fillStyle = selected ? "#ffffff" : partColors[n.part_index % partColors.length];
    ctx.fillRect(x, y, w, h);

    if (selected) {
      ctx.strokeStyle = "#e5a94c";
      ctx.lineWidth = 2;
      ctx.strokeRect(x, y, w, h);
      ctx.lineWidth = 1;
    }

    if (w > 26) {
      ctx.fillStyle = "#111";
      ctx.font = "bold 9px sans-serif";
      ctx.fillText(midiToName(n.midi + transpose), x + 3, y + h - 2);
    }
  }

  const audio = $("audioPlayer");
  const bpm = parseFloat($("studioTempo").value) || 100;
  if (audio && audio.currentTime > 0) {
    const curBeat = audio.currentTime * (bpm / 60.0);
    const px = PR_KEY_WIDTH + curBeat * PR_BEAT_PX;
    if (px >= PR_KEY_WIDTH && px <= width) {
      ctx.strokeStyle = "#34d399";
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.moveTo(px, 0);
      ctx.lineTo(px, height);
      ctx.stroke();
      ctx.lineWidth = 1;
    }
  }
}

function auditionNote(midi) {
  try {
    if (!state.audioCtx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      state.audioCtx = new AC();
    }
    const ctx = state.audioCtx;
    if (ctx.state === "suspended") ctx.resume();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "triangle";
    osc.frequency.value = 440 * Math.pow(2, (midi - 69) / 12);
    gain.gain.setValueAtTime(0.001, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.22, ctx.currentTime + 0.015);
    gain.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + 0.35);
    osc.connect(gain).connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + 0.38);
  } catch {
    // Ignore WebAudio restrictions
  }
}

function handlePianoRollClick(evt) {
  const canvas = $("pianoRollCanvas");
  const rect = canvas.getBoundingClientRect();
  const x = evt.clientX - rect.left;
  const y = evt.clientY - rect.top;
  const { minMidi, maxMidi } = getPianoRollBounds();
  const topOffset = 22;

  let hit = null;
  for (const n of state.editedNotes) {
    const row = maxMidi - n.midi;
    const nx = PR_KEY_WIDTH + n.onset_beats * PR_BEAT_PX;
    const ny = topOffset + row * PR_ROW_H;
    const nw = Math.max(10, n.duration_beats * PR_BEAT_PX);
    if (x >= nx && x <= nx + nw && y >= ny && y <= ny + PR_ROW_H) {
      hit = n;
      break;
    }
  }

  state.selectedNoteId = hit ? hit.id : null;
  if (hit) {
    const transpose = parseInt($("studioTranspose").value, 10) || 0;
    auditionNote(hit.midi + transpose);
  }
  updateEditorButtons();
  drawPianoRoll();
}

function getSelectedNote() {
  return state.editedNotes.find((n) => n.id === state.selectedNoteId) || null;
}

function markStudioDirty() {
  $("applyRenderBtn").classList.add("dirty");
}

function updateEditorButtons() {
  const note = getSelectedNote();
  const has = Boolean(note);
  ["pitchUpBtn", "pitchDownBtn", "durShorterBtn", "durLongerBtn", "deleteNoteBtn"].forEach((id) => {
    $(id).disabled = !has;
  });
  if (note) {
    $("selectedNoteInfo").textContent =
      `Selected: ${midiToName(note.midi)} • Measure ${note.measure} • Beat ${note.onset_beats.toFixed(2)} • Dur ${note.duration_beats.toFixed(2)} beats`;
  } else {
    $("selectedNoteInfo").textContent = "Tap any note on the piano roll to audition or adjust";
  }
}

/* ==================== RE-RENDER WITH STUDIO CONTROLS ==================== */
async function applyStudioRender() {
  if (!state.jobId) return;
  const btn = $("applyRenderBtn");
  const statusEl = $("renderStatusMsg");
  btn.disabled = true;
  btn.textContent = "Rendering...";
  statusEl.classList.add("hidden");

  try {
    const keyVal = $("studioKeyOverride").value;
    const keyOverride = keyVal === "auto" ? null : parseInt(keyVal, 10);
    const accMode = $("studioAccidentalMode").value;
    const prevSettings = state.job?.settings || {};
    const filterChanged =
      accMode !== (prevSettings.accidental_mode || "smart") ||
      keyOverride !== (prevSettings.key_fifths_override ?? null);

    const payload = {
      tempo_bpm: parseFloat($("studioTempo").value) || 100,
      transpose: parseInt($("studioTranspose").value, 10) || 0,
      instrument: $("studioInstrument").value,
      reverb: $("studioReverb").checked,
      accidental_mode: accMode,
      key_fifths_override: keyOverride,
      notes: state.notesDirty && !filterChanged ? state.editedNotes : null,
      notes_edited: state.notesDirty && !filterChanged,
    };

    const res = await fetch(apiUrl(`/api/jobs/${state.jobId}/render`), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const updated = await res.json();
    if (!res.ok) throw new Error(updated.detail || "Re-render failed.");

    const reloadXml =
      filterChanged || state.notesDirty || payload.transpose !== (prevSettings.transpose || 0);
    state.job = updated;
    if (filterChanged) {
      state.originalNotes = JSON.parse(JSON.stringify(updated.notes || []));
    }
    state.editedNotes = JSON.parse(JSON.stringify(updated.notes || []));
    state.notesDirty = false;
    syncStudioUI(updated, reloadXml);

    statusEl.style.color = "";
    statusEl.textContent = `Updated audio, MIDI & MusicXML (${payload.instrument.replace("_", " ")}, ${Math.round(payload.tempo_bpm)} BPM, ${updated.summary?.key_signature || ""}).`;
    statusEl.classList.remove("hidden");
  } catch (err) {
    statusEl.textContent = "Error: " + err.message;
    statusEl.style.color = "#f87171";
    statusEl.classList.remove("hidden");
  } finally {
    btn.disabled = false;
    btn.textContent = "↻ Apply & Re-render";
  }
}

/* ==================== AUDIO PLAYBACK LOOP ==================== */
function updatePlaybackProgress() {
  const audio = $("audioPlayer");
  if (!audio) return;
  const dur = audio.duration || state.job?.summary?.duration_sec || 1;
  const cur = audio.currentTime || 0;
  $("currentTimeLabel").textContent = formatTime(cur);
  $("totalTimeLabel").textContent = formatTime(dur);
  $("audioScrubber").value = String(Math.min(1000, Math.round((cur / Math.max(0.01, dur)) * 1000)));

  const bpm = parseFloat($("studioTempo").value) || 100;
  const beatsPerBar = parseInt(((state.job?.summary?.time_signature || "4/4").split("/")[0]), 10) || 4;
  const curMeasure = Math.floor((cur * (bpm / 60.0)) / beatsPerBar) + 1;
  $("activeMeasureLabel").textContent = `Measure ${curMeasure}`;

  if (state.scoreTab === "pianoroll") {
    drawPianoRoll();
  }

  if (!audio.paused) {
    state.rafId = requestAnimationFrame(updatePlaybackProgress);
  }
}

/* ==================== WIRE UP EVENTS ==================== */
window.addEventListener("DOMContentLoaded", () => {
  registerServiceWorker();
  checkHealth();

  // Desktop & Mobile Navigation
  document.querySelectorAll("[data-nav]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.dataset.nav;
      if (target === "studioView" && !state.job) return;
      if (target !== "studioView") $("audioPlayer").pause();
      showView(target);
    });
  });

  $("installAppBtn").addEventListener("click", promptInstallApp);
  $("phoneConnectBtn").addEventListener("click", openPhoneConnectModal);
  $("serverSettingsBtn").addEventListener("click", openServerModal);
  $("mobileServerNav").addEventListener("click", openServerModal);
  $("refreshLibraryBtn").addEventListener("click", loadLibrary);
  $("emptyScanBtn").addEventListener("click", () => showView("captureView"));

  // Modals
  document.querySelectorAll("[data-close-modal]").forEach((btn) => {
    btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
  });
  ["phoneModal", "serverModal"].forEach((id) => {
    $(id).addEventListener("click", (e) => {
      if (e.target === $(id)) closeModal(id);
    });
  });
  $("copyLanUrlBtn").addEventListener("click", async () => {
    const val = $("lanUrlInput").value;
    try {
      await navigator.clipboard.writeText(val);
      $("copyLanUrlBtn").textContent = "Copied!";
      setTimeout(() => ($("copyLanUrlBtn").textContent = "Copy"), 1500);
    } catch {
      $("lanUrlInput").select();
    }
  });
  $("saveServerBtn").addEventListener("click", testAndSaveServerUrl);
  $("resetServerBtn").addEventListener("click", () => {
    $("serverUrlInput").value = "";
    testAndSaveServerUrl();
  });

  // Camera buttons
  $("startCameraBtn").addEventListener("click", startCamera);
  $("stopCameraBtn").addEventListener("click", stopCamera);
  $("shutterBtn").addEventListener("click", captureCameraFrame);
  $("switchCameraBtn").addEventListener("click", () => {
    state.facingMode = state.facingMode === "environment" ? "user" : "environment";
    startCamera();
  });
  $("nativeCameraInput").addEventListener("change", (e) => {
    if (e.target.files?.length) addFiles(e.target.files);
    e.target.value = "";
  });

  // Upload & Drag-Drop
  const dropZone = $("dropZone");
  const fileInput = $("fileInput");
  dropZone.addEventListener("click", () => fileInput.click());
  dropZone.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") fileInput.click();
  });
  fileInput.addEventListener("change", (e) => {
    if (e.target.files?.length) addFiles(e.target.files);
    e.target.value = "";
  });
  dropZone.addEventListener("dragover", (e) => {
    e.preventDefault();
    dropZone.classList.add("dragover");
  });
  dropZone.addEventListener("dragleave", () => dropZone.classList.remove("dragover"));
  dropZone.addEventListener("drop", (e) => {
    e.preventDefault();
    dropZone.classList.remove("dragover");
    if (e.dataTransfer?.files?.length) addFiles(e.dataTransfer.files);
  });

  $("clearFilesBtn").addEventListener("click", clearQueuedFiles);
  $("initTempoInput").addEventListener("input", (e) => {
    $("initTempoVal").textContent = e.target.value;
  });
  $("startScanBtn").addEventListener("click", startScan);
  $("shareAudioBtn").addEventListener("click", shareAudioFile);

  // Audio player controls
  const audio = $("audioPlayer");
  $("playPauseBtn").addEventListener("click", () => {
    if (audio.paused) {
      audio.play().catch(() => {});
    } else {
      audio.pause();
    }
  });
  $("stopBtn").addEventListener("click", () => {
    audio.pause();
    audio.currentTime = 0;
    $("playPauseBtn").textContent = "▶ Play";
    updatePlaybackProgress();
  });
  audio.addEventListener("play", () => {
    $("playPauseBtn").textContent = "⏸ Pause";
    updatePlaybackProgress();
  });
  audio.addEventListener("pause", () => {
    $("playPauseBtn").textContent = "▶ Play";
    if (state.rafId) cancelAnimationFrame(state.rafId);
  });
  audio.addEventListener("ended", () => {
    $("playPauseBtn").textContent = "▶ Play";
    if (state.rafId) cancelAnimationFrame(state.rafId);
    updatePlaybackProgress();
  });
  $("audioScrubber").addEventListener("input", (e) => {
    const dur = audio.duration || state.job?.summary?.duration_sec || 0;
    if (dur > 0) {
      audio.currentTime = (Number(e.target.value) / 1000) * dur;
      updatePlaybackProgress();
    }
  });

  // Mixer controls
  $("studioTempo").addEventListener("input", (e) => {
    $("studioTempoVal").textContent = e.target.value;
    markStudioDirty();
  });
  $("studioTranspose").addEventListener("input", (e) => {
    const v = Number(e.target.value);
    $("studioTransposeVal").textContent = v > 0 ? `+${v}` : String(v);
    markStudioDirty();
    drawPianoRoll();
  });
  $("studioInstrument").addEventListener("change", markStudioDirty);
  $("studioAccidentalMode").addEventListener("change", markStudioDirty);
  $("studioKeyOverride").addEventListener("change", markStudioDirty);
  $("studioReverb").addEventListener("change", markStudioDirty);
  $("applyRenderBtn").addEventListener("click", applyStudioRender);

  // Photo tabs & zoom
  document.querySelectorAll("#photoTabs .tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.photoTab = btn.dataset.photoTab;
      updatePhotoPreview();
    });
  });
  $("zoomInBtn").addEventListener("click", () => {
    state.photoZoom = Math.min(250, state.photoZoom + 25);
    updatePhotoPreview();
  });
  $("zoomOutBtn").addEventListener("click", () => {
    state.photoZoom = Math.max(50, state.photoZoom - 25);
    updatePhotoPreview();
  });
  $("zoomResetBtn").addEventListener("click", () => {
    state.photoZoom = 100;
    updatePhotoPreview();
  });

  // Score view tabs
  document.querySelectorAll("#scoreTabs .tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.scoreTab = btn.dataset.scoreTab;
      document.querySelectorAll("#scoreTabs .tab-btn").forEach((b) => {
        b.classList.toggle("active", b.dataset.scoreTab === state.scoreTab);
      });
      $("sheetTabContent").classList.toggle("hidden", state.scoreTab !== "sheet");
      $("pianorollTabContent").classList.toggle("hidden", state.scoreTab !== "pianoroll");
      if (state.scoreTab === "pianoroll") {
        drawPianoRoll();
      }
    });
  });

  // Piano roll editor actions
  $("pianoRollCanvas").addEventListener("click", handlePianoRollClick);
  $("pitchUpBtn").addEventListener("click", () => {
    const n = getSelectedNote();
    if (!n || n.midi >= 108) return;
    n.midi += 1;
    n.pitch_name = midiToName(n.midi);
    state.notesDirty = true;
    auditionNote(n.midi + (parseInt($("studioTranspose").value, 10) || 0));
    markStudioDirty();
    updateEditorButtons();
    drawPianoRoll();
  });
  $("pitchDownBtn").addEventListener("click", () => {
    const n = getSelectedNote();
    if (!n || n.midi <= 21) return;
    n.midi -= 1;
    n.pitch_name = midiToName(n.midi);
    state.notesDirty = true;
    auditionNote(n.midi + (parseInt($("studioTranspose").value, 10) || 0));
    markStudioDirty();
    updateEditorButtons();
    drawPianoRoll();
  });
  $("durLongerBtn").addEventListener("click", () => {
    const n = getSelectedNote();
    if (!n) return;
    n.duration_beats = Math.min(16, Math.round((n.duration_beats + 0.25) * 4) / 4);
    state.notesDirty = true;
    markStudioDirty();
    updateEditorButtons();
    drawPianoRoll();
  });
  $("durShorterBtn").addEventListener("click", () => {
    const n = getSelectedNote();
    if (!n) return;
    n.duration_beats = Math.max(0.25, Math.round((n.duration_beats - 0.25) * 4) / 4);
    state.notesDirty = true;
    markStudioDirty();
    updateEditorButtons();
    drawPianoRoll();
  });
  $("deleteNoteBtn").addEventListener("click", () => {
    if (!state.selectedNoteId) return;
    state.editedNotes = state.editedNotes.filter((n) => n.id !== state.selectedNoteId);
    state.selectedNoteId = null;
    state.notesDirty = true;
    markStudioDirty();
    updateEditorButtons();
    drawPianoRoll();
  });
  $("resetEditsBtn").addEventListener("click", () => {
    state.editedNotes = JSON.parse(JSON.stringify(state.originalNotes));
    state.selectedNoteId = null;
    state.notesDirty = true;
    markStudioDirty();
    updateEditorButtons();
    drawPianoRoll();
  });
});
