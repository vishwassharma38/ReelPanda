import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const appSource = readFileSync(new URL("./app.js", import.meta.url), "utf8");

const REEL_URL = "https://www.instagram.com/reel/ABC123xyz/";

class FakeElement {
  constructor(tagName = "div") {
    this.tagName = tagName.toUpperCase();
    this.children = [];
    this.attributes = {};
    this.dataset = {};
    this.style = {};
    this.className = "";
    this.textContent = "";
    this.value = "";
    this.href = "";
    this.download = "";
    this.listeners = new Map();
    this._innerHTML = "";
    this._classes = new Set();
    this.classList = {
      add: (...names) => names.forEach((name) => this._classes.add(name)),
      remove: (...names) => names.forEach((name) => this._classes.delete(name)),
      contains: (name) => this._classes.has(name),
      toggle: (name) =>
        this._classes.has(name)
          ? (this._classes.delete(name), false)
          : (this._classes.add(name), true),
    };
  }
  appendChild(child) {
    child.parent = this;
    this.children.push(child);
    return child;
  }
  setAttribute(name, value) {
    this.attributes[name] = String(value);
  }
  getAttribute(name) {
    return name in this.attributes ? this.attributes[name] : null;
  }
  removeAttribute(name) {
    delete this.attributes[name];
  }
  addEventListener(type, handler) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(handler);
  }
  querySelectorAll() {
    return [];
  }
  scrollIntoView() {}
  focus() {}
  remove() {
    if (this.parent)
      this.parent.children = this.parent.children.filter((c) => c !== this);
  }
  get innerHTML() {
    return this._innerHTML;
  }
  set innerHTML(value) {
    this._innerHTML = String(value);
    this.children = [];
  }
}

function createHarness({ pageKey = "home" } = {}) {
  const elements = {};
  const ids = [
    "url-input",
    "fetch-btn",
    "fetch-icon",
    "fetch-spinner",
    "fetch-btn-text",
    "error-box",
    "error-text",
    "results-section",
    "results-heading",
    "results-count",
    "media-feed",
  ];
  ids.forEach((id) => {
    elements[id] = new FakeElement(id === "url-input" ? "input" : "div");
    elements[id].id = id;
  });
  const body = new FakeElement("body");
  body.setAttribute("data-platform-key", pageKey);
  const document = {
    body,
    documentElement: new FakeElement("html"),
    getElementById: (id) => elements[id] || null,
    querySelectorAll: () => [],
    createElement: (tag) => new FakeElement(tag),
    createTextNode: (text) => ({ textContent: String(text) }),
  };
  const localStorage = {
    store: new Map(),
    getItem(key) {
      return this.store.has(key) ? this.store.get(key) : null;
    },
    setItem(key, value) {
      this.store.set(key, String(value));
    },
  };
  const timers = [];
  const clearedTimers = [];
  const clock = { now: 1_000_000 };
  const consoleErrors = [];
  const objectUrlCalls = [];
  class SpyURL extends URL {
    static createObjectURL(...args) {
      objectUrlCalls.push(args);
      return "blob:reelpanda-test";
    }
    static revokeObjectURL(...args) {
      objectUrlCalls.push(args);
    }
  }
  let fetchImpl = async () => {
    throw new Error("fetch was not stubbed");
  };
  const requests = [];
  const context = vm.createContext({
    document,
    window: {
      location: { hostname: "reelpanda.online" },
      matchMedia: () => ({ matches: false, addEventListener() {} }),
      addEventListener() {},
    },
    localStorage,
    URL: SpyURL,
    URLSearchParams,
    Response,
    JSON,
    setTimeout: (fn, delay) => timers.push({ fn, delay }),
    clearTimeout: (id) => clearedTimers.push(id),
    Date: { now: () => clock.now },
    fetch: (...args) => {
      requests.push(args);
      return fetchImpl(...args);
    },
    console: {
      error: (...args) => consoleErrors.push(args),
      log() {},
      warn() {},
    },
  });
  const instrumented =
    `${appSource}\n` +
    "globalThis.__rp = { handleFetch, renderResults, buildMediaCard, buildInstagramDownloadUrl, state, dom };";
  vm.runInContext(instrumented, context, { filename: "app.js" });
  return {
    rp: context.__rp,
    elements,
    requests,
    timers,
    clearedTimers,
    clock,
    consoleErrors,
    objectUrlCalls,
    // Advance the fake clock and run the newest pending 1-second notice tick.
    tickNotice(seconds = 1) {
      clock.now += seconds * 1000;
      const tick = [...timers].reverse().find((t) => t.delay === 1000);
      tick.fn();
    },
    // Run the newest pending timer with the given delay (e.g. 1800 for the button label).
    runTimer(delay) {
      [...timers]
        .reverse()
        .find((t) => t.delay === delay)
        .fn();
    },
    setFetch(impl) {
      fetchImpl = impl;
    },
  };
}

function jsonResponse(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}
function walk(element, output = []) {
  if (!element) return output;
  output.push(element);
  (element.children || []).forEach((child) => walk(child, output));
  return output;
}
function downloadAnchors(elements) {
  return walk(elements["media-feed"]).filter(
    (element) =>
      typeof element.className === "string" &&
      element.className.split(" ").includes("dl-btn"),
  );
}
function findByClass(elements, className) {
  return walk(elements["media-feed"]).filter(
    (el) =>
      typeof el.className === "string" &&
      el.className.split(" ").includes(className),
  );
}
function textOf(element) {
  if (!element) return "";
  if (element.children && element.children.length > 0) {
    return element.children.map(textOf).join("");
  }
  return element.textContent || "";
}
async function fetchWith(harness, url, payload) {
  harness.elements["url-input"].value = url;
  harness.setFetch(async () => jsonResponse(payload));
  await harness.rp.handleFetch();
}
function videoItem(overrides = {}) {
  return {
    type: "video",
    url: "https://cdn.example.test/video.mp4",
    thumbnail: "https://cdn.example.test/thumb.jpg",
    ...overrides,
  };
}
function photoItem(overrides = {}) {
  return {
    type: "image",
    url: "https://cdn.example.test/photo.jpg",
    ...overrides,
  };
}

test("metadata extraction renders cards and stops the spinner without downloading video", async () => {
  const harness = createHarness();
  harness.elements["url-input"].value = REEL_URL;
  harness.setFetch(async () =>
    jsonResponse({
      platform: "instagram",
      title: "Reel",
      media: [videoItem()],
    }),
  );
  await harness.rp.handleFetch();
  assert.equal(harness.requests.length, 1);
  assert.equal(String(harness.requests[0][0]), "/api/fetch-info");
  assert.equal(harness.requests[0][1].method, "POST");
  assert.equal(downloadAnchors(harness.elements).length, 1);
  assert.equal(
    harness.elements["results-section"].classList.contains("show"),
    true,
  );
  assert.equal(harness.elements["results-count"].textContent, "1 item");
  assert.equal(
    harness.elements["fetch-spinner"].classList.contains("hidden"),
    true,
  );
  assert.equal(harness.elements["fetch-btn"].disabled, false);
  assert.equal(harness.rp.state.loading, false);
  assert.equal(
    harness.requests.some(([url]) =>
      String(url).includes("/api/download-instagram"),
    ),
    false,
  );
  assert.equal(harness.objectUrlCalls.length, 0);
});

test("Instagram video download uses a direct anchor URL and no JavaScript fetch", async () => {
  const harness = createHarness();
  harness.elements["url-input"].value = REEL_URL;
  harness.setFetch(async () =>
    jsonResponse({ platform: "instagram", media: [videoItem()] }),
  );
  await harness.rp.handleFetch();
  const anchor = downloadAnchors(harness.elements)[0];
  const downloadUrl = new URL(anchor.href, "https://reelpanda.online");
  assert.equal(downloadUrl.pathname, "/api/download-instagram");
  assert.equal(downloadUrl.searchParams.get("source_url"), REEL_URL);
  assert.equal(downloadUrl.searchParams.get("media_index"), "0");
  assert.equal(downloadUrl.searchParams.get("filename"), "ReelPanda_Video_1");
  assert.equal(anchor.download, "ReelPanda_Video_1.mp4");
  assert.equal(anchor.href.startsWith("blob:"), false);
  const requestCount = harness.requests.length;
  anchor.listeners.get("click").forEach((handler) => handler({}));
  assert.equal(harness.requests.length, requestCount);
  assert.equal(anchor.listeners.get("click").length, 1);
  assert.equal(harness.objectUrlCalls.length, 0);
});

test("video download shows a per-card estimate without intercepting the native anchor", async () => {
  const harness = createHarness();
  harness.elements["url-input"].value = REEL_URL;
  harness.setFetch(async () =>
    jsonResponse({ platform: "instagram", media: [videoItem()] }),
  );
  await harness.rp.handleFetch();
  const anchor = downloadAnchors(harness.elements)[0];
  const card = walk(harness.elements["media-feed"]).find(
    (element) => element.className === "media-card",
  );
  anchor.listeners.get("click").forEach((handler) => handler({}));
  const notice = card.children.find(
    (element) => element.className === "download-wait-notice",
  );
  assert.ok(notice);
  const messageText = textOf(notice.children[0]);
  assert.match(messageText, /Please wait for 30 seconds/);
  assert.match(messageText, /donate to support this project/);
  const donateLink = notice.children[0].children.find(
    (element) => element.tagName === "A",
  );
  assert.ok(donateLink, "donate is rendered as a link");
  assert.equal(donateLink.textContent, "donate");
  assert.equal(donateLink.href, "https://ko-fi.com/daedricvish");
  assert.equal(donateLink.target, "_blank");
  assert.equal(donateLink.rel, "noopener noreferrer");
  assert.equal(
    notice.children[1].textContent,
    "Estimated time remaining: 00:30",
  );
  assert.equal(anchor.href.includes("/api/download-instagram"), true);
  assert.equal(
    harness.requests.length,
    1,
    "click must not start a JavaScript download request",
  );
});

test("Instagram combined audio video metadata uses the direct proxy", async () => {
  const harness = createHarness();
  harness.elements["url-input"].value = REEL_URL;
  harness.setFetch(async () =>
    jsonResponse({
      platform: "instagram",
      media: [videoItem({ has_audio: true })],
    }),
  );
  await harness.rp.handleFetch();
  const url = new URL(
    downloadAnchors(harness.elements)[0].href,
    "https://reelpanda.online",
  );
  assert.equal(url.pathname, "/api/download-proxy");
  assert.equal(url.searchParams.get("media_url"), videoItem().url);
});

test("Instagram separate streams use the merge route", async () => {
  const harness = createHarness();
  harness.elements["url-input"].value = REEL_URL;
  harness.setFetch(async () =>
    jsonResponse({
      platform: "instagram",
      media: [
        videoItem({
          has_audio: false,
          audio_url: "https://cdn.example.test/audio.m4a",
        }),
      ],
    }),
  );
  await harness.rp.handleFetch();
  const url = new URL(
    downloadAnchors(harness.elements)[0].href,
    "https://reelpanda.online",
  );
  assert.equal(url.pathname, "/api/download-merge");
  assert.equal(
    url.searchParams.get("audio_url"),
    "https://cdn.example.test/audio.m4a",
  );
});

test("legacy Instagram metadata without audio status keeps the yt-dlp fallback", async () => {
  const harness = createHarness();
  harness.elements["url-input"].value = REEL_URL;
  harness.setFetch(async () =>
    jsonResponse({ platform: "instagram", media: [videoItem()] }),
  );
  await harness.rp.handleFetch();
  const url = new URL(
    downloadAnchors(harness.elements)[0].href,
    "https://reelpanda.online",
  );
  assert.equal(url.pathname, "/api/download-instagram");
});

test("carousel cards preserve each item's original media index", async () => {
  const harness = createHarness();
  harness.elements["url-input"].value =
    "https://www.instagram.com/p/CAROUSEL1/";
  harness.setFetch(async () =>
    jsonResponse({
      platform: "instagram",
      media: [
        videoItem({ original_index: 2 }),
        videoItem({ original_index: 0 }),
      ],
    }),
  );
  await harness.rp.handleFetch();
  const anchors = downloadAnchors(harness.elements);
  assert.equal(anchors.length, 2);
  assert.deepEqual(
    anchors.map((a) =>
      new URL(a.href, "https://reelpanda.online").searchParams.get(
        "media_index",
      ),
    ),
    ["2", "0"],
  );
  assert.equal(
    harness.requests.some(([url]) =>
      String(url).includes("/api/download-instagram"),
    ),
    false,
  );
});

test("Instagram photo cards keep using the proxy download URL", async () => {
  const harness = createHarness();
  harness.elements["url-input"].value = "https://www.instagram.com/p/PHOTO123/";
  harness.setFetch(async () =>
    jsonResponse({ platform: "instagram", media: [photoItem()] }),
  );
  await harness.rp.handleFetch();
  const anchor = downloadAnchors(harness.elements)[0];
  const downloadUrl = new URL(anchor.href, "https://reelpanda.online");
  assert.equal(downloadUrl.pathname, "/api/download-proxy");
  assert.equal(downloadUrl.searchParams.get("media_url"), photoItem().url);
  assert.equal(anchor.download, "reelpanda_image_1.jpg");
  assert.equal(
    harness.requests.some(([url]) =>
      String(url).includes("/api/download-instagram"),
    ),
    false,
  );
});

test("Twitter/X video cards keep their existing proxy workflow", async () => {
  const harness = createHarness();
  harness.elements["url-input"].value =
    "https://x.com/example/status/1234567890";
  harness.setFetch(async () =>
    jsonResponse({ platform: "generic", media: [videoItem()] }),
  );
  await harness.rp.handleFetch();
  const anchor = downloadAnchors(harness.elements)[0];
  const downloadUrl = new URL(anchor.href, "https://reelpanda.online");
  assert.equal(downloadUrl.pathname, "/api/download-proxy");
  assert.equal(downloadUrl.searchParams.get("media_url"), videoItem().url);
  assert.equal(
    harness.requests.some(([url]) =>
      String(url).includes("/api/download-instagram"),
    ),
    false,
  );
});

test("backend HTTP error details stay visible and the port 8000 message is gone", async () => {
  const harness = createHarness();
  harness.elements["url-input"].value = REEL_URL;
  harness.setFetch(async () =>
    jsonResponse({ detail: "Instagram post could not be read." }, 502),
  );
  await harness.rp.handleFetch();
  const message = harness.elements["error-text"].textContent;
  assert.match(message, /Instagram post could not be read\./);
  assert.doesNotMatch(message, /port 8000/i);
  assert.equal(
    harness.elements["fetch-spinner"].classList.contains("hidden"),
    true,
  );
});

test("network failures show an accurate message instead of the port 8000 hint", async () => {
  const harness = createHarness();
  harness.elements["url-input"].value = REEL_URL;
  harness.setFetch(async () => {
    throw new TypeError("Load failed");
  });
  await harness.rp.handleFetch();
  const message = harness.elements["error-text"].textContent;
  assert.equal(
    message,
    "The network connection was interrupted while contacting ReelPanda. Check your internet connection and try again.",
  );
  assert.doesNotMatch(message, /port 8000/i);
  assert.equal(
    harness.elements["fetch-spinner"].classList.contains("hidden"),
    true,
  );
  assert.equal(harness.consoleErrors.length > 0, true);
});

test("AbortError gets its own message", async () => {
  const harness = createHarness();
  harness.elements["url-input"].value = REEL_URL;
  harness.setFetch(async () => {
    const error = new Error("The operation was aborted");
    error.name = "AbortError";
    throw error;
  });
  await harness.rp.handleFetch();
  assert.equal(
    harness.elements["error-text"].textContent,
    "The request was cancelled. Please try again.",
  );
});

test("silent Instagram sources show the audio warning only on the affected video card", async () => {
  const harness = createHarness();
  await fetchWith(harness, "https://www.instagram.com/p/CAROUSEL1/", {
    platform: "instagram",
    media: [
      videoItem({ audio_unavailable: true }),
      videoItem(),
      photoItem({ audio_unavailable: true }),
    ],
  });
  const warnings = findByClass(harness.elements, "instagram-audio-warning");
  assert.equal(warnings.length, 1);
  assert.match(warnings[0].textContent, /did not provide an audio track/);
  assert.equal(warnings[0].parent.attributes["aria-label"], "video item 1");
});

test("clicking Download swaps the label briefly and restores it", async () => {
  const harness = createHarness();
  await fetchWith(harness, REEL_URL, {
    platform: "instagram",
    media: [videoItem()],
  });
  const anchor = downloadAnchors(harness.elements)[0];
  const original = anchor.innerHTML;
  anchor.listeners.get("click")[0]({});
  assert.match(anchor.innerHTML, /Starting download/);
  harness.runTimer(1800);
  assert.equal(anchor.innerHTML, original);
});

test("wait notice counts down, switches to the overrun message, then removes itself", async () => {
  const harness = createHarness();
  await fetchWith(harness, REEL_URL, {
    platform: "instagram",
    media: [videoItem()],
  });
  const card = findByClass(harness.elements, "media-card")[0];
  downloadAnchors(harness.elements)[0].listeners.get("click")[0]({});
  const notice = () =>
    card.children.find((el) => el.className === "download-wait-notice");
  const [message, countdown] = notice().children;

  harness.tickNotice(5);
  assert.equal(countdown.textContent, "Estimated time remaining: 00:25");

  harness.tickNotice(25); // 30s elapsed in total
  assert.match(message.textContent, /still waiting??.../);
  assert.equal(countdown.textContent, "Taking longer than estimated");
  assert.ok(notice(), "notice stays visible after the estimate passes");

  harness.tickNotice(150); // 180s elapsed in total
  assert.equal(notice(), undefined, "notice is removed at the hard limit");
  assert.equal(harness.rp.state.downloadNotices.size, 0);
});

test("clicking a video download twice keeps a single notice per card", async () => {
  const harness = createHarness();
  await fetchWith(harness, REEL_URL, {
    platform: "instagram",
    media: [videoItem()],
  });
  const card = findByClass(harness.elements, "media-card")[0];
  const click = downloadAnchors(harness.elements)[0].listeners.get("click")[0];
  click({});
  click({});
  assert.equal(
    card.children.filter((el) => el.className === "download-wait-notice")
      .length,
    1,
  );
  assert.equal(harness.rp.state.downloadNotices.size, 1);
  assert.equal(harness.clearedTimers.length >= 1, true);
});

test("each video card gets its own notice", async () => {
  const harness = createHarness();
  await fetchWith(harness, "https://www.instagram.com/p/CAROUSEL1/", {
    platform: "instagram",
    media: [videoItem({ original_index: 0 }), videoItem({ original_index: 1 })],
  });
  downloadAnchors(harness.elements).forEach((a) =>
    a.listeners.get("click")[0]({}),
  );
  const cards = findByClass(harness.elements, "media-card");
  assert.equal(cards.length, 2);
  cards.forEach((card) =>
    assert.equal(
      card.children.filter((el) => el.className === "download-wait-notice")
        .length,
      1,
    ),
  );
  assert.equal(harness.rp.state.downloadNotices.size, 2);
});

test("photo downloads never show the wait notice", async () => {
  const harness = createHarness();
  await fetchWith(harness, "https://www.instagram.com/p/PHOTO123/", {
    platform: "instagram",
    media: [photoItem()],
  });
  downloadAnchors(harness.elements)[0].listeners.get("click")[0]({});
  assert.equal(findByClass(harness.elements, "download-wait-notice").length, 0);
  assert.equal(harness.rp.state.downloadNotices.size, 0);
});

test("starting a new fetch clears pending notices and old cards", async () => {
  const harness = createHarness();
  await fetchWith(harness, REEL_URL, {
    platform: "instagram",
    media: [videoItem()],
  });
  downloadAnchors(harness.elements)[0].listeners.get("click")[0]({});
  assert.equal(harness.rp.state.downloadNotices.size, 1);

  await fetchWith(harness, "https://www.instagram.com/reel/SECOND99/", {
    platform: "instagram",
    media: [photoItem()],
  });
  assert.equal(harness.rp.state.downloadNotices.size, 0);
  assert.equal(findByClass(harness.elements, "download-wait-notice").length, 0);
  assert.equal(downloadAnchors(harness.elements).length, 1);
});

test("Instagram video links that are not post/reel permalinks fall back to the proxy", async () => {
  const harness = createHarness();
  await fetchWith(
    harness,
    "https://www.instagram.com/stories/someone/1234567890/",
    {
      platform: "instagram",
      media: [videoItem()],
    },
  );
  const anchor = downloadAnchors(harness.elements)[0];
  const url = new URL(anchor.href, "https://reelpanda.online");
  assert.equal(url.pathname, "/api/download-proxy");
  assert.equal(
    anchor.download,
    "",
    "proxy route supplies the filename and extension",
  );
});

test("Twitter/X links with a generic backend platform are labelled Twitter/X", async () => {
  const harness = createHarness();
  await fetchWith(harness, "https://twitter.com/example/status/1234567890", {
    platform: "generic",
    media: [videoItem()],
  });
  assert.equal(
    harness.elements["results-heading"].textContent,
    "Twitter/X Media",
  );
  assert.equal(harness.elements["results-count"].textContent, "1 item");
});

test("long titles are truncated and multiple items are pluralised", async () => {
  const harness = createHarness();
  await fetchWith(harness, REEL_URL, {
    platform: "instagram",
    title: "x".repeat(100),
    media: [photoItem(), photoItem()],
  });
  assert.equal(
    harness.elements["results-heading"].textContent,
    `${"x".repeat(64)}…`,
  );
  assert.equal(harness.elements["results-count"].textContent, "2 items");
});

test("unsupported or look-alike hosts are rejected before any request", async () => {
  for (const url of [
    "https://example.com/video/1",
    "https://instagram.com.evil.test/reel/ABC123xyz/",
    "https://notx.com/user/status/123",
  ]) {
    const harness = createHarness();
    harness.elements["url-input"].value = url;
    await harness.rp.handleFetch();
    assert.match(
      harness.elements["error-text"].textContent,
      /only supports Instagram and Twitter\/X/,
      url,
    );
    assert.equal(harness.requests.length, 0, url);
  }
});

test("empty input and malformed URLs show validation messages", async () => {
  const harness = createHarness();
  harness.elements["url-input"].value = "   ";
  await harness.rp.handleFetch();
  assert.equal(
    harness.elements["error-text"].textContent,
    "Please paste a URL first.",
  );

  harness.elements["url-input"].value = "not a url";
  await harness.rp.handleFetch();
  assert.match(
    harness.elements["error-text"].textContent,
    /doesn't look like a valid URL/,
  );
  assert.equal(harness.requests.length, 0);
});

test("platform-specific pages reject links for the other platform", async () => {
  const instagramPage = createHarness({ pageKey: "instagram" });
  instagramPage.elements["url-input"].value =
    "https://x.com/example/status/1234567890";
  await instagramPage.rp.handleFetch();
  assert.match(
    instagramPage.elements["error-text"].textContent,
    /This page downloads Instagram media/,
  );
  assert.equal(instagramPage.requests.length, 0);

  const twitterPage = createHarness({ pageKey: "twitter" });
  twitterPage.elements["url-input"].value = REEL_URL;
  await twitterPage.rp.handleFetch();
  assert.match(
    twitterPage.elements["error-text"].textContent,
    /This page downloads Twitter\/X media/,
  );
  assert.equal(twitterPage.requests.length, 0);
});

test("scheme-less links are accepted", async () => {
  const harness = createHarness();
  await fetchWith(harness, "instagram.com/reel/ABC123xyz/", {
    platform: "instagram",
    media: [videoItem()],
  });
  assert.equal(harness.requests.length, 1);
  assert.equal(downloadAnchors(harness.elements).length, 1);
});

test("an empty media list shows a friendly error and no results", async () => {
  const harness = createHarness();
  await fetchWith(harness, REEL_URL, { platform: "instagram", media: [] });
  assert.equal(
    harness.elements["error-text"].textContent,
    "No media items were found in this post.",
  );
  assert.equal(
    harness.elements["results-section"].classList.contains("show"),
    false,
  );
  assert.equal(
    harness.elements["fetch-spinner"].classList.contains("hidden"),
    true,
  );
});

test("HTTP errors get a status emoji, and object details include the hint", async () => {
  const cases = [
    [
      404,
      { detail: { message: "Post not found", hint: "check the link" } },
      "🔍 Post not found — check the link",
    ],
    [429, { detail: "Slow down" }, "⏳ Slow down"],
    [
      400,
      { detail: [{ msg: "bad url" }, { msg: "bad scheme" }] },
      "❌ bad url; bad scheme",
    ],
    [500, {}, "⚠️ An unknown error occurred. Please try again."],
  ];
  for (const [status, body, expected] of cases) {
    const harness = createHarness();
    harness.elements["url-input"].value = REEL_URL;
    harness.setFetch(async () => jsonResponse(body, status));
    await harness.rp.handleFetch();
    assert.equal(
      harness.elements["error-text"].textContent,
      expected,
      String(status),
    );
  }
});
