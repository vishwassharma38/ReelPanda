/**
 * ReelPanda – Frontend Application Logic
 * Multi-page architecture: index, downloader, instagram, twitter
 */

// ═══════════════════════════════════════════════════════
// CONFIG
// ═══════════════════════════════════════════════════════
const _isLocal = ["localhost", "127.0.0.1"].includes(window.location.hostname);
// In production, route API calls through this site's Cloudflare Worker.
// The Worker selects the Debian home server first and Render as fallback.
const API_BASE = _isLocal ? "http://localhost:8000" : "";
// Native download anchors expose no response timing to this page. Keep the
// estimate and fallback lifetime configurable until server timings are available.
const DOWNLOAD_WAIT_ESTIMATE_SECONDS = 30;
const DOWNLOAD_NOTICE_MAX_SECONDS = 180;
const DOWNLOAD_STRATEGY = Object.freeze({
  INSTAGRAM: "instagram",
  MERGE: "merge",
  PROXY: "proxy",
});

// ═══════════════════════════════════════════════════════
// PAGE CONTEXT
// ═══════════════════════════════════════════════════════
const PAGE_KEY = document.body.getAttribute("data-platform-key") || "home";
const IS_PLATFORM_PAGE = document.body.getAttribute("data-platform") === "true";

// ═══════════════════════════════════════════════════════
// STATE
// ═══════════════════════════════════════════════════════
const state = {
  loading: false,
  results: null,
  theme: "dark",
  // legacy tab support (old-style tab bar, gracefully ignored on current pages)
  activeTab: PAGE_KEY,
  downloadNotices: new Set(),
};

// ═══════════════════════════════════════════════════════
// DOM REFERENCES  (null-safe — not all elements exist on every page)
// ═══════════════════════════════════════════════════════
const $ = (id) => document.getElementById(id);

const dom = {
  html: document.documentElement,
  themeToggle: $("theme-toggle"),
  iconSun: $("icon-sun"),
  iconMoon: $("icon-moon"),
  faqList: $("faq-list"),

  // Results (shared by all pages)
  resultsSection: $("results-section"),
  resultsHeading: $("results-heading"),
  resultsCount: $("results-count"),
  mediaFeed: $("media-feed"),

  // Platform-page direct input (url-input-direct / fetch-btn-direct)
  urlInputDirect: $("url-input-direct"),
  fetchBtnDirect: $("fetch-btn-direct"),
  fetchIconDirect: $("fetch-icon-direct"),
  fetchSpinnerDirect: $("fetch-spinner-direct"),
  fetchBtnTextDirect: $("fetch-btn-text-direct"),
  errorBoxDirect: $("error-box-direct"),
  errorTextDirect: $("error-text-direct"),

  // Home-page downloader input (url-input / fetch-btn)
  urlInput: $("url-input"),
  fetchBtn: $("fetch-btn"),
  fetchIcon: $("fetch-icon"),
  fetchSpinner: $("fetch-spinner"),
  fetchBtnText: $("fetch-btn-text"),
  errorBox: $("error-box"),
  errorText: $("error-text"),

  // Legacy tab support
  tabButtons: document.querySelectorAll(".tab-btn"),
  subOptions: $("sub-options-container"),
};

// ═══════════════════════════════════════════════════════
// INPUT / BUTTON HELPERS
// ═══════════════════════════════════════════════════════
function getActiveInput() {
  return IS_PLATFORM_PAGE ? dom.urlInputDirect : dom.urlInput;
}
function getActiveFetchBtn() {
  return IS_PLATFORM_PAGE ? dom.fetchBtnDirect : dom.fetchBtn;
}
function getActiveErrorBox() {
  return IS_PLATFORM_PAGE ? dom.errorBoxDirect : dom.errorBox;
}
function getActiveErrorText() {
  return IS_PLATFORM_PAGE ? dom.errorTextDirect : dom.errorText;
}
function getActiveIcon() {
  return IS_PLATFORM_PAGE ? dom.fetchIconDirect : dom.fetchIcon;
}
function getActiveSpinner() {
  return IS_PLATFORM_PAGE ? dom.fetchSpinnerDirect : dom.fetchSpinner;
}
function getActiveBtnText() {
  return IS_PLATFORM_PAGE ? dom.fetchBtnTextDirect : dom.fetchBtnText;
}

// ═══════════════════════════════════════════════════════
// PLATFORM SUB-OPTION BUTTONS (.pld-sub-btn)
// ═══════════════════════════════════════════════════════
function initPlatformSubOpts() {
  const subBtns = document.querySelectorAll(".pld-sub-btn");
  subBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      subBtns.forEach((b) => b.setAttribute("data-selected", "false"));
      btn.setAttribute("data-selected", "true");
      updateDirectInputPlaceholder();
    });
  });
}

function getSelectedPlatformSubOpt() {
  const sel = document.querySelector('.pld-sub-btn[data-selected="true"]');
  return sel ? sel.id : null;
}

function updateDirectInputPlaceholder() {
  const input = dom.urlInputDirect;
  if (!input) return;
  const sel = getSelectedPlatformSubOpt();
  const placeholders = {
    // Instagram
    "opt-ig-reel": "https://www.instagram.com/reel/DCr8uByfeI/",
    "opt-ig-post": "https://www.instagram.com/p/Cx7p8uByfeI/",
    "opt-ig-story": "https://www.instagram.com/stories/username/…",
    // Twitter / X
    "opt-x-video": "https://x.com/username/status/1234567890",
  };
  if (sel && placeholders[sel]) {
    input.placeholder = placeholders[sel];
  }
}

// ═══════════════════════════════════════════════════════
// LEGACY TABS (only used on old index.html if tab-bar exists)
// ═══════════════════════════════════════════════════════
const TAB_CONFIG = {
  instagram: {
    placeholderHint: "e.g. https://www.instagram.com/p/… or /reel/…",
    subOptions: [
      { id: "opt-ig-post", label: "Post", emoji: "🖼" },
      { id: "opt-ig-reel", label: "Reel", emoji: "🎥" },
    ],
  },
  twitter: {
    placeholderHint: "e.g. https://x.com/username/status/1234567890",
    subOptions: [],
  },
  downloader: {
    placeholderHint: "Paste an Instagram or X public link",
    subOptions: [],
  },
};

function switchTab(tabKey) {
  if (state.activeTab === tabKey) return;
  state.activeTab = tabKey;
  dom.tabButtons.forEach((btn) => {
    btn.setAttribute("aria-selected", String(btn.dataset.tab === tabKey));
  });
  if (dom.subOptions) renderSubOptions(tabKey);
  if (dom.urlInput) updateLegacyPlaceholder();
  clearResults();
}

function renderSubOptions(tabKey) {
  if (!dom.subOptions) return;
  const config = TAB_CONFIG[tabKey];
  dom.subOptions.innerHTML = "";
  if (!config) return;

  if (config.banner) {
    const banner = document.createElement("div");
    banner.className = "platform-banner";
    banner.innerHTML = `<span class="platform-banner-icon" aria-hidden="true">🌐</span><span>${config.banner}</span>`;
    dom.subOptions.appendChild(banner);
    return;
  }
  config.subOptions.forEach((opt, i) => {
    const btn = document.createElement("button");
    btn.id = opt.id;
    btn.type = "button";
    btn.dataset.selected = i === 0 ? "true" : "false";
    btn.className = "sub-opt-btn";
    btn.textContent = `${opt.emoji} ${opt.label}`;
    btn.addEventListener("click", () => selectSubOption(btn));
    dom.subOptions.appendChild(btn);
  });
}

function selectSubOption(clicked) {
  if (!dom.subOptions) return;
  dom.subOptions.querySelectorAll(".sub-opt-btn").forEach((btn) => {
    btn.dataset.selected = btn === clicked ? "true" : "false";
  });
  updateLegacyPlaceholder();
}

function getSelectedSubOption() {
  if (!dom.subOptions) return null;
  const sel = dom.subOptions.querySelector(
    '.sub-opt-btn[data-selected="true"]',
  );
  return sel ? sel.id : null;
}

function updateLegacyPlaceholder() {
  if (!dom.urlInput) return;
  const tab = TAB_CONFIG[state.activeTab];
  if (!tab || !tab.subOptions.length) return;
  const sel = getSelectedSubOption();
  if (!sel) return;
  const map = {
    "opt-ig-post": "e.g. https://www.instagram.com/p/Cx7p8uByfeI/",
    "opt-ig-reel": "e.g. https://www.instagram.com/reel/DCr8uByfeI/",
    "opt-x-video": "e.g. https://x.com/username/status/1234567890",
  };
  if (map[sel]) dom.urlInput.placeholder = map[sel];
}

// ═══════════════════════════════════════════════════════
// VALIDATION
// ═══════════════════════════════════════════════════════
function parseUrlLoose(rawUrl) {
  const trimmed = (rawUrl || "").trim();
  if (!trimmed) return null;
  const candidate = /^https?:\/\//i.test(trimmed)
    ? trimmed
    : `https://${trimmed}`;
  try {
    return new URL(candidate);
  } catch (_) {
    return null;
  }
}

/**
 * Identify the supported platform from a URL using exact hostname matching.
 * Returns "instagram", "twitter" (Twitter/X), or null.
 */
function detectPlatformFromUrl(rawUrl) {
  const parsed = parseUrlLoose(rawUrl);
  if (!parsed) return null;
  const host = parsed.hostname.toLowerCase();
  if (host === "instagram.com" || host === "www.instagram.com") {
    return "instagram";
  }
  if (/^(?:www\.|m\.|mobile\.)?(?:x|twitter)\.com$/.test(host)) {
    return "twitter";
  }
  return null;
}

function validateUrl(rawUrl) {
  const trimmed = (rawUrl || "").trim();
  if (!trimmed) return "Please paste a URL first.";

  const parsed = parseUrlLoose(trimmed);
  if (!parsed || !parsed.hostname || !parsed.hostname.includes(".")) {
    return "That doesn't look like a valid URL. Make sure to include the full link.";
  }

  const platform = detectPlatformFromUrl(trimmed);
  if (!platform) {
    return "ReelPanda only supports Instagram and Twitter/X links. Paste an instagram.com, x.com, or twitter.com URL.";
  }

  if (PAGE_KEY === "instagram" && platform !== "instagram") {
    return "This page downloads Instagram media. Paste an instagram.com link, or use the Twitter/X downloader.";
  }
  if (PAGE_KEY === "twitter" && platform !== "twitter") {
    return "This page downloads Twitter/X media. Paste an x.com or twitter.com link, or use the Instagram downloader.";
  }

  return null;
}

function validatePlatformUrl(rawUrl) {
  const sel = IS_PLATFORM_PAGE
    ? getSelectedPlatformSubOpt()
    : getSelectedSubOption();
  if (!sel) return null;
  const rules = {
    "opt-ig-post": {
      re: /^\/(?:p|tv)\/[^/?#]+/i,
      msg: "This doesn't look like an Instagram post. The URL should contain /p/ — e.g. instagram.com/p/XXXXXXX/",
    },
    "opt-ig-reel": {
      re: /^\/reels?\/[^/?#]+/i,
      msg: "This doesn't look like an Instagram Reel. The URL should contain /reel/ or /reels/ — e.g. instagram.com/reels/XXXXXXX/",
    },
    "opt-ig-story": {
      re: /^\/stories\/[^/?#]+/i,
      msg: "This doesn't look like an Instagram Story. The URL should contain /stories/ — e.g. instagram.com/stories/username/…",
    },
    "opt-x-video": {
      re: /\/status(?:es)?\/\d+/i,
      msg: "This doesn't look like a post URL. It should contain /status/ — e.g. x.com/username/status/1234567890",
    },
  };
  if (rules[sel]) {
    const parsed = parseUrlLoose(rawUrl);
    const path = parsed ? parsed.pathname : "";
    if (!rules[sel].re.test(path)) return rules[sel].msg;
  }
  return null;
}

// ═══════════════════════════════════════════════════════
// ERROR
// ═══════════════════════════════════════════════════════
function showError(msg) {
  const box = getActiveErrorBox();
  const txt = getActiveErrorText();
  if (box && txt) {
    txt.textContent = msg;
    box.classList.add("show");
  }
}

function clearError() {
  [dom.errorBox, dom.errorBoxDirect].forEach((box) => {
    if (box) box.classList.remove("show");
  });
  [dom.errorText, dom.errorTextDirect].forEach((txt) => {
    if (txt) txt.textContent = "";
  });
}

// ═══════════════════════════════════════════════════════
// LOADING
// ═══════════════════════════════════════════════════════
function setLoading(loading) {
  state.loading = loading;
  const btn = getActiveFetchBtn();
  const icon = getActiveIcon();
  const spinner = getActiveSpinner();
  const text = getActiveBtnText();
  if (btn) btn.disabled = loading;
  if (loading) {
    if (icon) icon.classList.add("hidden");
    if (spinner) spinner.classList.remove("hidden");
    if (text) text.textContent = "Fetching your video…";
  } else {
    if (icon) icon.classList.remove("hidden");
    if (spinner) spinner.classList.add("hidden");
    if (text) text.textContent = "Download Free";
  }
}

// ═══════════════════════════════════════════════════════
// RESULTS
// ═══════════════════════════════════════════════════════
function clearResults() {
  clearDownloadNotices();
  if (dom.resultsSection) dom.resultsSection.classList.remove("show");
  if (dom.mediaFeed) dom.mediaFeed.innerHTML = "";
  if (dom.resultsHeading) dom.resultsHeading.textContent = "";
  if (dom.resultsCount) dom.resultsCount.textContent = "";
}

function renderResults(data) {
  clearDownloadNotices();
  state.results = data;
  if (!dom.mediaFeed) return;
  dom.mediaFeed.innerHTML = "";

  // The backend reports "generic" for X links, so also infer the platform
  // from the URL the user submitted before assigning a label.
  const activeInput = getActiveInput();
  const sourcePlatform = detectPlatformFromUrl(
    activeInput ? activeInput.value.trim() : "",
  );
  const labels = {
    instagram: "Instagram",
    twitter: "Twitter/X",
    generic: "Web",
  };
  const platformKey =
    data.platform && data.platform !== "generic" && labels[data.platform]
      ? data.platform
      : sourcePlatform || "generic";
  const label = labels[platformKey] || "Web";
  if (dom.resultsHeading)
    dom.resultsHeading.textContent = data.title
      ? truncate(data.title, 64)
      : `${label} Media`;
  if (dom.resultsCount)
    dom.resultsCount.textContent = `${data.media.length} item${data.media.length !== 1 ? "s" : ""}`;

  data.media.forEach((item, index) => {
    dom.mediaFeed.appendChild(buildMediaCard(item, index));
  });

  if (dom.resultsSection) {
    dom.resultsSection.classList.add("show");
    setTimeout(
      () =>
        dom.resultsSection.scrollIntoView({
          behavior: "smooth",
          block: "start",
        }),
      80,
    );
  }
}

// ═══════════════════════════════════════════════════════
// MEDIA CARD
// ═══════════════════════════════════════════════════════
function formatWaitEstimate(seconds) {
  const minutes = Math.floor(seconds / 60);
  const remainder = seconds % 60;
  if (minutes && remainder)
    return `${minutes} minute${minutes === 1 ? "" : "s"} ${remainder} seconds`;
  if (minutes) return `${minutes} minute${minutes === 1 ? "" : "s"}`;
  return `${seconds} seconds`;
}

function formatCountdown(seconds) {
  return `${String(Math.floor(seconds / 60)).padStart(2, "0")}:${String(seconds % 60).padStart(2, "0")}`;
}

function clearDownloadNotices() {
  state.downloadNotices.forEach((notice) => clearTimeout(notice.timer));
  state.downloadNotices.clear();
}

function showDownloadNotice(card) {
  for (const existing of state.downloadNotices) {
    if (existing.card === card) {
      clearTimeout(existing.timer);
      existing.notice.remove();
      state.downloadNotices.delete(existing);
    }
  }
  const notice = document.createElement("div");
  notice.className = "download-wait-notice";
  notice.setAttribute("role", "status");
  notice.setAttribute("aria-live", "polite");
  const message = document.createElement("p");
  const countdown = document.createElement("span");
  countdown.className = "download-wait-countdown";
  const startedAt = Date.now();
  message.appendChild(
    document.createTextNode(
      `I'm running this VPS from my mom's basement. Please wait for ${formatWaitEstimate(DOWNLOAD_WAIT_ESTIMATE_SECONDS)}, or `,
    ),
  );
  const donateLink = document.createElement("a");
  donateLink.href = "https://ko-fi.com/daedricvish";
  donateLink.target = "_blank";
  donateLink.rel = "noopener noreferrer";
  donateLink.textContent = "donate";
  message.appendChild(donateLink);
  message.appendChild(
    document.createTextNode(
      " to support this project to make this server faster.",
    ),
  );
  notice.appendChild(message);
  notice.appendChild(countdown);
  card.appendChild(notice);

  const entry = { timer: null, card, notice };
  state.downloadNotices.add(entry);
  const update = () => {
    if (card.isConnected === false) {
      clearTimeout(entry.timer);
      state.downloadNotices.delete(entry);
      return;
    }
    const elapsed = Math.floor((Date.now() - startedAt) / 1000);
    if (elapsed >= DOWNLOAD_NOTICE_MAX_SECONDS) {
      notice.remove();
      state.downloadNotices.delete(entry);
      return;
    }
    const remaining = Math.max(0, DOWNLOAD_WAIT_ESTIMATE_SECONDS - elapsed);
    if (remaining === 0) {
      message.textContent =
        "still waiting??... The estimate has passed, so please hang in there.";
      countdown.textContent = "Taking longer than estimated";
    } else {
      countdown.textContent = `Estimated time remaining: ${formatCountdown(remaining)}`;
    }
    entry.timer = setTimeout(update, 1000);
  };
  update();
}

function buildMediaCard(item, index) {
  const isVideo = item.type === "video";
  const card = document.createElement("article");
  card.className = "media-card";
  card.style.animationDelay = `${index * 60}ms`;
  card.setAttribute("aria-label", `${item.type} item ${index + 1}`);

  // Header
  const header = document.createElement("div");
  header.className = "media-card-header";
  const typeInfo = document.createElement("div");
  typeInfo.className = "media-card-type";
  const badge = document.createElement("span");
  badge.className = `type-badge${isVideo ? "" : " photo"}`;
  badge.setAttribute("aria-hidden", "true");
  badge.innerHTML = isVideo
    ? `<svg viewBox="0 0 24 24" fill="currentColor"><path d="M8 5v14l11-7z"/></svg>`
    : `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="M21 15l-5-5L5 21"/></svg>`;
  typeInfo.appendChild(badge);
  typeInfo.appendChild(document.createTextNode(`${item.type} ${index + 1}`));
  header.appendChild(typeInfo);
  if (item.duration) {
    const dur = document.createElement("span");
    dur.className = "media-card-duration";
    dur.textContent = formatDuration(item.duration);
    header.appendChild(dur);
  }
  card.appendChild(header);

  // Preview
  const preview = document.createElement("div");
  preview.className = "media-preview";
  if (isVideo) {
    const video = document.createElement("video");
    video.controls = true;
    video.preload = "metadata";
    video.setAttribute("aria-label", `Video preview ${index + 1}`);
    if (item.thumbnail) video.poster = item.thumbnail;
    const source = document.createElement("source");
    source.src = buildProxyUrl(item.url);
    source.type = "video/mp4";
    video.appendChild(source);
    preview.appendChild(video);
  } else {
    const img = document.createElement("img");
    img.src = buildProxyUrl(item.url);
    img.alt = item.title || `Photo ${index + 1}`;
    img.loading = "lazy";
    img.decoding = "async";
    img.onerror = function () {
      if (!this.dataset.retried) {
        this.dataset.retried = "1";
        this.src = item.url;
      }
    };
    preview.appendChild(img);
  }
  card.appendChild(preview);

  if (isVideo && item.audio_unavailable === true) {
    const warning = document.createElement("p");
    warning.className = "instagram-audio-warning";
    warning.textContent =
      "Instagram did not provide an audio track for this video. The available source may be silent";
    card.appendChild(warning);
  }

  // Footer / Download
  const footer = document.createElement("div");
  footer.className = "media-card-footer";
  const dlBtn = document.createElement("a");
  dlBtn.id = `dl-btn-${index}`;
  const activeInput = getActiveInput();
  const sourceUrl = activeInput ? activeInput.value.trim() : "";
  const strategy = selectDownloadStrategy(item, sourceUrl, index);
  const fileName = strategy.fileName;
  dlBtn.href = strategy.href;
  // Video routes return their actual extension in Content-Disposition:
  // Instagram/merge return MP4, while the proxy uses the source content type.
  if (!isVideo) dlBtn.download = fileName;
  else if (
    strategy.mode === DOWNLOAD_STRATEGY.INSTAGRAM &&
    !strategy.hasReliableCombinedSource
  )
    dlBtn.download = `${fileName}.mp4`;
  dlBtn.rel = "noopener noreferrer";
  dlBtn.className = `dl-btn${isVideo ? "" : " photo-btn"}`;
  dlBtn.innerHTML = `
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
      <path stroke-linecap="round" stroke-linejoin="round" d="M3 16.5v2.25A2.25 2.25 0 005.25 21h13.5A2.25 2.25 0 0021 18.75V16.5M16.5 12L12 16.5m0 0L7.5 12m4.5 4.5V3" />
    </svg>
    <span>Download ${isVideo ? "Video" : "Photo"}</span>
  `;
  dlBtn.addEventListener("click", () => {
    // The browser performs the download itself, so we cannot verify when it
    // finishes. Show honest feedback and never block the anchor's navigation.
    const orig = dlBtn.innerHTML;
    dlBtn.innerHTML = `<span>Starting download…</span>`;
    setTimeout(() => {
      dlBtn.innerHTML = orig;
    }, 1800);
    if (isVideo) showDownloadNotice(card);
  });
  footer.appendChild(dlBtn);
  card.appendChild(footer);
  return card;
}

// ═══════════════════════════════════════════════════════
// PROXY URL
// ═══════════════════════════════════════════════════════
function buildProxyUrl(mediaUrl, filename, downloadIntent = false) {
  const params = new URLSearchParams({ media_url: mediaUrl });
  if (filename) params.set("filename", filename);
  // Preview playback and preview thumbnails omit this flag; only the explicit
  // Download button sets it so the backend can prioritize real downloads.
  if (downloadIntent) params.set("download", "1");
  const input = getActiveInput();
  const sourceUrl = input ? input.value.trim() : "";
  if (sourceUrl) params.set("source_url", sourceUrl);
  return `${API_BASE}/api/download-proxy?${params.toString()}`;
}

function isInstagramVideoSource(rawUrl) {
  try {
    const parsed = new URL(rawUrl);
    const isInstagramHost = ["instagram.com", "www.instagram.com"].includes(
      parsed.hostname.toLowerCase(),
    );
    // Instagram videos can be shared as /p/ posts, /reel(s)/ links, or
    // legacy /tv/ IGTV URLs. Only individual content permalinks are accepted.
    return (
      isInstagramHost &&
      /^\/(?:reels?|p|tv)\/[A-Za-z0-9_-]+\/?$/i.test(parsed.pathname)
    );
  } catch (_) {
    return false;
  }
}

function buildInstagramDownloadUrl(sourceUrl, filename, mediaIndex = 0) {
  const params = new URLSearchParams({
    source_url: sourceUrl,
    media_index: String(mediaIndex),
  });
  if (filename) params.set("filename", filename);
  return `${API_BASE}/api/download-instagram?${params.toString()}`;
}

function buildAudioMergeUrl(videoUrl, audioUrl, filename, mediaIndex = 0) {
  const params = new URLSearchParams({
    video_url: videoUrl,
    audio_url: audioUrl,
    filename,
    media_index: String(mediaIndex),
  });
  const input = getActiveInput();
  const sourceUrl = input ? input.value.trim() : "";
  if (sourceUrl) params.set("source_url", sourceUrl);
  return `${API_BASE}/api/download-merge?${params.toString()}`;
}

// ═══════════════════════════════════════════════════════
// DOWNLOAD STRATEGY + SPECULATIVE PREFETCH
// ═══════════════════════════════════════════════════════

/**
 * Single source of truth for how a media item will be downloaded.
 * buildMediaCard() and the prefetch eligibility check both call this helper,
 * so the Download button and prefetching can never choose different routes.
 */
function selectDownloadStrategy(item, sourceUrl, index) {
  const isVideo = item.type === "video";
  const fileName = isVideo
    ? `ReelPanda_Video_${index + 1}`
    : `reelpanda_image_${index + 1}.jpg`;
  const isInstagramVideo = isVideo && isInstagramVideoSource(sourceUrl);
  const hasAudio = item.has_audio;
  const hasReliableCombinedSource = isVideo && item.url && hasAudio === true;
  const hasReliableSeparateSources =
    isVideo && hasAudio === false && item.audio_url;

  if (
    isInstagramVideo &&
    !hasReliableCombinedSource &&
    !hasReliableSeparateSources
  ) {
    return {
      mode: DOWNLOAD_STRATEGY.INSTAGRAM,
      href: buildInstagramDownloadUrl(
          sourceUrl,
          fileName,
          item.original_index ?? index,
        ),
      fileName,
      hasReliableCombinedSource,
    };
  }

  if (isVideo && item.audio_url && (hasAudio === false || hasAudio == null)) {
    return {
      mode: DOWNLOAD_STRATEGY.MERGE,
      href: buildAudioMergeUrl(
        item.url,
        item.audio_url,
        fileName,
        item.original_index ?? index,
      ),
      fileName,
      hasReliableCombinedSource,
    };
  }

  return {
    mode: DOWNLOAD_STRATEGY.PROXY,
    href: buildProxyUrl(item.url, fileName, true),
    fileName,
    hasReliableCombinedSource,
  };
}

/**
 * Phase 1 is deliberately narrow: one Instagram video item that the shared
 * strategy selector routes to the yt-dlp fallback pipeline. Photos, carousels,
 * Twitter/X, direct proxy, and FFmpeg merge are excluded.
 */
function isPrefetchEligible(data, sourceUrl, item, index) {
  if (!data || !Array.isArray(data.media) || data.media.length !== 1) {
    return false;
  }
  if (!item || item.type !== "video") return false;
  if (!sourceUrl || !isInstagramVideoSource(sourceUrl)) return false;
  return (
    selectDownloadStrategy(item, sourceUrl, index).mode ===
    DOWNLOAD_STRATEGY.INSTAGRAM
  );
}

/**
 * Best-effort fire-and-forget hint to the backend. Never awaited, never
 * surfaced to the user, and safe to call even if the endpoint is unavailable.
 */
function requestPrefetch(data) {
  try {
    const input = getActiveInput();
    const sourceUrl = input ? input.value.trim() : "";
    if (!data || !Array.isArray(data.media) || data.media.length !== 1) return;
    const item = data.media[0];
    const index = item.original_index ?? 0;
    if (!isPrefetchEligible(data, sourceUrl, item, index)) return;

    fetch(`${API_BASE}/api/prefetch`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ source_url: sourceUrl, media_index: index }),
      keepalive: true,
    }).catch(() => {
      /* Prefetch is an optimisation; failures stay invisible. */
    });
  } catch (_) {
    /* Never let prefetch affect preview rendering or normal downloads. */
  }
}

// ═══════════════════════════════════════════════════════
// FETCH / DOWNLOAD
// ═══════════════════════════════════════════════════════
async function handleFetch() {
  const input = getActiveInput();
  const rawUrl = input ? input.value.trim() : "";

  clearError();
  clearResults();

  // Basic validation
  const basicErr = validateUrl(rawUrl);
  if (basicErr) {
    showError(basicErr);
    if (input) input.focus();
    return;
  }

  // Platform-specific validation (sub-option match)
  const platformErr = validatePlatformUrl(rawUrl);
  if (platformErr) {
    showError(platformErr);
    return;
  }

  setLoading(true);

  try {
    const response = await fetch(`${API_BASE}/api/fetch-info`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url: rawUrl }),
    });

    if (!response.ok) {
      let userMessage = "An unknown error occurred. Please try again.";
      try {
        const errData = await response.json();
        const d = errData.detail;
        if (typeof d === "string") {
          userMessage = d;
        } else if (Array.isArray(d)) {
          userMessage = d.map((e) => e.msg || JSON.stringify(e)).join("; ");
        } else if (d && typeof d === "object") {
          userMessage = d.message || d.msg || JSON.stringify(d);
          if (d.hint) userMessage += ` — ${d.hint}`;
        }
      } catch (_) {
        /* keep default */
      }

      const prefix =
        {
          403: "🔒 ",
          404: "🔍 ",
          410: "⚖️ ",
          451: "🌍 ",
          429: "⏳ ",
        }[response.status] || (response.status >= 500 ? "⚠️ " : "❌ ");

      showError(prefix + userMessage);
      return;
    }

    const data = await response.json();
    if (!data.media || data.media.length === 0) {
      showError("No media items were found in this post.");
      return;
    }
    // Metadata is enough to render the cards. Video processing starts only
    // when the user explicitly taps a Download Video button.
    renderResults(data);
    // The preview is already rendered. Ask the backend to prepare an eligible
    // single Instagram video in the background; this is fire-and-forget.
    requestPrefetch(data);
  } catch (err) {
    if (err.name === "AbortError") {
      showError("The request was cancelled. Please try again.");
    } else if (err.name === "TypeError") {
      // fetch() rejects with a TypeError when the network request fails
      // before any HTTP response is available (including on mobile Safari,
      // where the message is often just "Load failed").
      showError(
        "The network connection was interrupted while contacting ReelPanda. Check your internet connection and try again.",
      );
    } else {
      showError(err.message || `Unexpected error: ${err.message}`);
    }
    console.error("[ReelPanda] Fetch error:", err);
  } finally {
    setLoading(false);
  }
}

// ═══════════════════════════════════════════════════════
// FAQ DATA — categorized by page context
// ═══════════════════════════════════════════════════════
const FAQ_ALL = [
  // Shared homepage / combined downloader
  {
    tags: ["home", "downloader"],
    q: "How do I download videos with ReelPanda?",
    a: 'Copy the link to a public Instagram or X (Twitter) post, paste it into ReelPanda\'s input box, and click "Download Free". ReelPanda finds the available media and shows each item with its own Download button.',
  },
  {
    tags: ["home", "downloader"],
    q: "Which platforms does ReelPanda support?",
    a: "ReelPanda supports Instagram (Reels, posts, carousels, and public Stories) and public Twitter/X posts. Other websites are not supported.",
  },
  {
    tags: ["home", "downloader"],
    q: "Is ReelPanda free to use?",
    a: "Yes. ReelPanda is free to use — there is no sign-up required and no subscription.",
  },
  {
    tags: ["home", "downloader"],
    q: "Does ReelPanda add watermarks to downloaded videos?",
    a: "ReelPanda does not add its own watermark. It downloads the original source file provided by the platform.",
  },
  {
    tags: ["home", "downloader"],
    q: "What quality does ReelPanda download?",
    a: "ReelPanda downloads the highest-quality source the platform makes available for a post — typically the original HD file. If a higher-resolution version is not provided by the platform, it cannot be downloaded.",
  },
  {
    tags: ["home", "downloader"],
    q: "Is it safe to use ReelPanda?",
    a: "ReelPanda never asks for your social media login credentials. It only fetches publicly accessible links, and downloads are streamed directly to your device.",
  },
  {
    tags: ["home", "downloader"],
    q: "Does ReelPanda work on iPhone and Android?",
    a: "Yes. ReelPanda is fully mobile-responsive. On iPhone/iOS, downloaded files are saved to your Files app or Photos library. On Android, they are saved to your Downloads folder. No app installation required.",
  },
  {
    tags: ["home", "downloader"],
    q: "Do I need an Instagram or X account?",
    a: "No. ReelPanda works without an Instagram or X login. Only public content can be downloaded.",
  },
  {
    tags: ["home", "downloader"],
    q: "Does ReelPanda work without a browser extension?",
    a: "Yes. ReelPanda is a web-based tool that works entirely in your browser — no Chrome extension, Firefox add-on, or software installation needed. Just paste the URL and download.",
  },
  {
    tags: ["home", "downloader"],
    q: "Can I convert a video to MP3 with ReelPanda?",
    a: "ReelPanda downloads the original media files from Instagram and X. It does not include an audio converter. To extract audio, save the video and use a separate conversion tool.",
  },

  // Instagram-specific
  {
    tags: ["instagram"],
    q: "How do I download Instagram Reels without a watermark?",
    a: 'Open the Instagram Reel in your browser or tap Share and copy the link. Paste it into ReelPanda and click "Download Free". ReelPanda saves the source video file that Instagram provides, without adding its own watermark.',
  },
  {
    tags: ["instagram"],
    q: "How do I download an entire Instagram carousel post?",
    a: 'Paste the Instagram post URL (e.g. instagram.com/p/XXXXXXX/) into ReelPanda and click "Download Free". ReelPanda extracts every image and video in the carousel as individual items — each with its own Download button.',
  },
  {
    tags: ["instagram"],
    q: "Can I download Instagram Stories?",
    a: "ReelPanda can download media from public Instagram Stories while they are still available. It requires no Instagram login and only works with public accounts — private stories are not accessible.",
  },
  {
    tags: ["instagram"],
    q: "Can I download private Instagram posts?",
    a: "No. ReelPanda only works with publicly accessible content. Private accounts and posts require authentication, which ReelPanda does not support.",
  },
  {
    tags: ["instagram"],
    q: "What types of Instagram content can I download?",
    a: "ReelPanda supports Instagram Reels, posts (photos and videos), carousel/multi-slide posts, IGTV videos, and public Stories. Each item gets its own download button.",
  },
  {
    tags: ["instagram"],
    q: "Do I need an Instagram account to use ReelPanda?",
    a: "No. ReelPanda works without any Instagram login. It only accesses publicly available content.",
  },

  // Twitter / X-specific
  {
    tags: ["twitter"],
    q: "How do I download a video from X (Twitter)?",
    a: 'Open the post containing the video and copy its link (tap Share → Copy Link in the app, or copy the URL from your browser). Paste the x.com or twitter.com link into ReelPanda and click "Download Free".',
  },
  {
    tags: ["twitter"],
    q: "Which X links does ReelPanda support?",
    a: "ReelPanda accepts public post links from x.com and twitter.com, including links that contain /status/. The post must contain media that the platform serves publicly.",
  },
  {
    tags: ["twitter"],
    q: "Can I download videos from protected or private X accounts?",
    a: "No. ReelPanda only works with public posts. Protected accounts and posts that require a login are not accessible.",
  },
  {
    tags: ["twitter"],
    q: "Do I need an X account to use ReelPanda?",
    a: "No. ReelPanda works without an X (Twitter) login and only accesses public posts.",
  },
  {
    tags: ["twitter"],
    q: "What can I download from X?",
    a: "ReelPanda can download videos and animated GIFs from public X posts when the platform provides a downloadable source file.",
  },
  {
    tags: ["twitter"],
    q: "Does ReelPanda work for X on mobile?",
    a: "Yes. ReelPanda works in mobile browsers on iPhone and Android. Paste the post link and download the video directly — no app required.",
  },
];

function getFaqForPage() {
  return FAQ_ALL.filter((f) => f.tags.includes(PAGE_KEY));
}

function renderFAQ() {
  if (!dom.faqList) return;
  const btns = dom.faqList.querySelectorAll(".faq-question");

  btns.forEach((btn) => {
    btn.addEventListener("click", () => {
      const isOpen = btn.getAttribute("aria-expanded") === "true";
      btn.setAttribute("aria-expanded", String(!isOpen));

      const ddId = btn.getAttribute("aria-controls");
      const dd = document.getElementById(ddId);
      if (dd) {
        dd.style.maxHeight = isOpen ? "0" : `${dd.scrollHeight}px`;
      }
    });
  });
}

// ═══════════════════════════════════════════════════════
// THEME
// ═══════════════════════════════════════════════════════
function applyTheme(theme) {
  state.theme = theme;
  localStorage.setItem("reelpanda-theme", theme);
  dom.html.setAttribute("data-theme", theme);
  if (dom.iconSun && dom.iconMoon) {
    if (theme === "dark") {
      dom.iconSun.classList.remove("hidden");
      dom.iconMoon.classList.add("hidden");
    } else {
      dom.iconSun.classList.add("hidden");
      dom.iconMoon.classList.remove("hidden");
    }
  }
}

function initTheme() {
  const saved = localStorage.getItem("reelpanda-theme");
  const prefersDark = window.matchMedia("(prefers-color-scheme: dark)").matches;
  applyTheme(saved || (prefersDark ? "dark" : "light"));
}

if (dom.themeToggle) {
  dom.themeToggle.addEventListener("click", () => {
    applyTheme(state.theme === "dark" ? "light" : "dark");
  });
}
window
  .matchMedia("(prefers-color-scheme: dark)")
  .addEventListener("change", (e) => {
    if (!localStorage.getItem("reelpanda-theme"))
      applyTheme(e.matches ? "dark" : "light");
  });

// ═══════════════════════════════════════════════════════
// UTILITIES
// ═══════════════════════════════════════════════════════
function truncate(str, max) {
  return str.length > max ? str.slice(0, max) + "…" : str;
}
function formatDuration(secs) {
  const s = Math.round(secs);
  const m = Math.floor(s / 60);
  const sec = s % 60;
  return `${m}:${String(sec).padStart(2, "0")}`;
}

// ═══════════════════════════════════════════════════════
// EVENT BINDINGS
// ═══════════════════════════════════════════════════════

// Platform-page direct input
if (dom.fetchBtnDirect) {
  dom.fetchBtnDirect.addEventListener("click", () => {
    if (!state.loading) handleFetch();
  });
}
if (dom.urlInputDirect) {
  dom.urlInputDirect.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !state.loading) handleFetch();
  });
  dom.urlInputDirect.addEventListener("paste", () => {
    setTimeout(() => {
      if (dom.urlInputDirect.value.trim()) clearError();
    }, 50);
  });
}

// Home-page / legacy input
if (dom.fetchBtn) {
  dom.fetchBtn.addEventListener("click", () => {
    if (!state.loading) handleFetch();
  });
}
if (dom.urlInput) {
  dom.urlInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !state.loading) handleFetch();
  });
  dom.urlInput.addEventListener("paste", () => {
    setTimeout(() => {
      if (dom.urlInput.value.trim()) clearError();
    }, 50);
  });
}

// Legacy tabs
dom.tabButtons.forEach((btn) => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
});

// ═══════════════════════════════════════════════════════
// INIT
// ═══════════════════════════════════════════════════════
(function init() {
  initTheme();

  // Legacy tabs init (index.html with tab-bar, ignored on new pages)
  if (dom.tabButtons.length > 0 && dom.subOptions) {
    const pageMap = {
      instagram: "instagram",
      twitter: "twitter",
      downloader: "downloader",
      "online-video-downloader": "downloader",
    };
    const bodyPage = document.body.getAttribute("data-page");
    const defaultTab = pageMap[bodyPage] || state.activeTab;
    switchTab(defaultTab);
  }

  // Platform sub-option buttons (new .pld-sub-btn style)
  initPlatformSubOpts();
  updateDirectInputPlaceholder();

  // FAQ
  renderFAQ();
})();

// ═══════════════════════════════════════════════════════
// 10. Legal Banner
// ═══════════════════════════════════════════════════════
function initLegalBanner() {
  if (localStorage.getItem("reelpanda_terms_accepted") === "true") {
    return; // Already accepted
  }

  const banner = document.createElement("div");
  banner.className = "legal-banner";
  banner.innerHTML = `
    <p>
      By using ReelPanda, you agree to our <a href="/terms.html">Terms of Service</a> and <a href="/privacy.html">Privacy Policy</a>. 
      You are solely responsible for ensuring you have the right to download and use the media. 
      Using this site constitutes full legal acceptance of these terms.
    </p>
    <button class="legal-banner-btn" id="legal-accept-btn">Accept All</button>
  `;

  document.body.appendChild(banner);

  // Animate in
  setTimeout(() => {
    banner.classList.add("show");
  }, 500);

  document.getElementById("legal-accept-btn").addEventListener("click", () => {
    localStorage.setItem("reelpanda_terms_accepted", "true");
    banner.classList.remove("show");
    setTimeout(() => {
      banner.remove();
    }, 400);
  });
}

// Call init on load
window.addEventListener("DOMContentLoaded", initLegalBanner);
