const form = document.getElementById("download-form");
const urlInput = document.getElementById("url");
const formatSelect = document.getElementById("format");
const qualitySelect = document.getElementById("quality");
const submitButton = document.getElementById("submit");

const infoPanel = document.getElementById("info");
const thumb = document.getElementById("thumb");
const titleEl = document.getElementById("title");
const durationEl = document.getElementById("duration");

const progressPanel = document.getElementById("progress");
const statusEl = document.getElementById("status");
const percentEl = document.getElementById("percent");
const barFill = document.getElementById("bar-fill");

const resultPanel = document.getElementById("result");
const downloadLink = document.getElementById("download-link");

const errorEl = document.getElementById("error");

const QUALITY_OPTIONS = {
  mp4: [
    { value: "2160", label: "4K (2160p)" },
    { value: "1080", label: "1080p" },
    { value: "720", label: "720p" },
    { value: "480", label: "480p" },
    { value: "360", label: "360p" },
  ],
  mp3: [
    { value: "128", label: "128 kbps" },
    { value: "320", label: "320 kbps" },
  ],
};

let pollTimer = null;
let resolvedVideoUrl = "";
const STATUS_LABELS = {
  queued: "Queued",
  starting: "Starting",
  downloading: "Downloading",
  processing: "Processing",
  retrying: "Retrying",
  finished: "Finished",
  error: "Error",
};

function setQualityOptions(format) {
  qualitySelect.innerHTML = "";
  QUALITY_OPTIONS[format].forEach((opt) => {
    const option = document.createElement("option");
    option.value = opt.value;
    option.textContent = opt.label;
    qualitySelect.appendChild(option);
  });
}

function showError(message) {
  errorEl.textContent = message;
  errorEl.classList.remove("hidden");
}

function clearError() {
  errorEl.textContent = "";
  errorEl.classList.add("hidden");
}

function resetUI() {
  infoPanel.classList.add("hidden");
  progressPanel.classList.add("hidden");
  resultPanel.classList.add("hidden");
  barFill.style.width = "0%";
  percentEl.textContent = "0%";
  if (statusEl) {
    statusEl.textContent = "Status";
  }
  if (pollTimer) {
    clearTimeout(pollTimer);
    pollTimer = null;
  }
}

function formatDuration(seconds) {
  if (!seconds && seconds !== 0) return "";
  const mins = Math.floor(seconds / 60);
  const secs = seconds % 60;
  return `${mins}:${secs.toString().padStart(2, "0")}`;
}

async function fetchInfo(url) {
  const response = await fetch("/api/info", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ url }),
  });
  const data = await response.json();
  if (!response.ok) {
    throw new Error(data.error || "Unable to fetch video info.");
  }
  return data;
}

async function startJob(url, format, quality) {
  const response = await fetch("/api/start", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ url, format, quality }),
  });
  const data = await response.json();
  if (!response.ok) {
    throw new Error(data.error || "Unable to start download.");
  }
  return data.job_id;
}

async function pollProgress(jobId) {
  if (pollTimer) {
    clearTimeout(pollTimer);
  }

  try {
    const response = await fetch(`/api/progress/${jobId}`);
    const data = await response.json();

    if (!response.ok) {
      throw new Error(data.error || "Unable to fetch progress.");
    }

    const progress = data.progress || 0;
    percentEl.textContent = `${progress}%`;
    barFill.style.width = `${progress}%`;
    if (statusEl) {
      statusEl.textContent = STATUS_LABELS[data.status] || "Working";
    }

    if (data.status === "finished") {
      downloadLink.href = `/download/${jobId}`;
      resultPanel.classList.remove("hidden");
      progressPanel.classList.add("hidden");
      submitButton.disabled = false;
      submitButton.textContent = "Get download";
      return;
    }

    if (data.status === "error") {
      throw new Error(data.error || "Download failed.");
    }

    pollTimer = setTimeout(() => pollProgress(jobId), 1200);
  } catch (err) {
    showError(err.message || "Download failed.");
    progressPanel.classList.add("hidden");
    resultPanel.classList.add("hidden");
    submitButton.disabled = false;
    submitButton.textContent = "Get download";
  }
}

formatSelect.addEventListener("change", (event) => {
  setQualityOptions(event.target.value);
});

setQualityOptions(formatSelect.value);

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  clearError();
  resetUI();
  resolvedVideoUrl = "";

  const url = urlInput.value.trim();
  const format = formatSelect.value;
  const quality = qualitySelect.value;

  if (!url) {
    showError("Please paste a YouTube URL.");
    return;
  }

  submitButton.disabled = true;
  submitButton.textContent = "Fetching info...";

  try {
    try {
      const info = await fetchInfo(url);
      resolvedVideoUrl = info.webpage_url || url;
      titleEl.textContent = info.title || "Untitled";
      durationEl.textContent = info.duration
        ? `Duration: ${formatDuration(info.duration)}`
        : "Duration: unknown";
      thumb.src = info.thumbnail || "";
      infoPanel.classList.remove("hidden");
    } catch (infoError) {
      // Metadata fetch may fail for some videos, but download can still succeed.
      resolvedVideoUrl = url;
      showError(
        "Metadata unavailable for this URL. Attempting direct download..."
      );
    }

    submitButton.textContent = "Starting download...";
    const jobId = await startJob(resolvedVideoUrl, format, quality);
    clearError();

    progressPanel.classList.remove("hidden");
    resultPanel.classList.add("hidden");

    submitButton.textContent = "Working...";
    await pollProgress(jobId);
  } catch (err) {
    showError(err.message || "Something went wrong.");
    submitButton.disabled = false;
    submitButton.textContent = "Get download";
  }
});
