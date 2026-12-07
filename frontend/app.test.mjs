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

  remove() {}

  get innerHTML() {
    return this._innerHTML;
  }

  set innerHTML(value) {
    this._innerHTML = String(value);
    this.children = [];
  }
}

function createHarness() {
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
  body.setAttribute("data-platform-key", "home");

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
    clearTimeout() {},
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
    consoleErrors,
    objectUrlCalls,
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
    jsonResponse({ platform: "instagram", title: "Reel", media: [videoItem()] }),
  );

  await harness.rp.handleFetch();

  assert.equal(harness.requests.length, 1);
  assert.equal(String(harness.requests[0][0]), "/api/fetch-info");
  assert.equal(harness.requests[0][1].method, "POST");

  assert.equal(downloadAnchors(harness.elements).length, 1);
  assert.equal(harness.elements["results-section"].classList.contains("show"), true);
  assert.equal(harness.elements["results-count"].textContent, "1 item");

  assert.equal(harness.elements["fetch-spinner"].classList.contains("hidden"), true);
  assert.equal(harness.elements["fetch-btn"].disabled, false);
  assert.equal(harness.rp.state.loading, false);

  assert.equal(
    harness.requests.some(([url]) => String(url).includes("/api/download-instagram")),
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
  harness.setFetch(async () => jsonResponse({ platform: "instagram", media: [videoItem()] }));
  await harness.rp.handleFetch();

  const anchor = downloadAnchors(harness.elements)[0];
  const card = walk(harness.elements["media-feed"]).find((element) => element.className === "media-card");
  anchor.listeners.get("click").forEach((handler) => handler({}));

  const notice = card.children.find((element) => element.className === "download-wait-notice");
  assert.ok(notice);
  assert.match(notice.children[0].textContent, /Please wait for 40 seconds/);
  assert.match(notice.children[0].textContent, /donate to support my life/);
  assert.equal(notice.children[1].textContent, "Estimated time remaining: 00:40");
  assert.equal(anchor.href.includes("/api/download-instagram"), true);
  assert.equal(harness.requests.length, 1, "click must not start a JavaScript download request");
});

test("Instagram combined audio video metadata uses the direct proxy", async () => {
  const harness = createHarness();
  harness.elements["url-input"].value = REEL_URL;
  harness.setFetch(async () => jsonResponse({ platform: "instagram", media: [videoItem({ has_audio: true })] }));
  await harness.rp.handleFetch();
  const url = new URL(downloadAnchors(harness.elements)[0].href, "https://reelpanda.online");
  assert.equal(url.pathname, "/api/download-proxy");
  assert.equal(url.searchParams.get("media_url"), videoItem().url);
});

test("Instagram separate streams use the merge route", async () => {
  const harness = createHarness();
  harness.elements["url-input"].value = REEL_URL;
  harness.setFetch(async () => jsonResponse({ platform: "instagram", media: [videoItem({ has_audio: false, audio_url: "https://cdn.example.test/audio.m4a" })] }));
  await harness.rp.handleFetch();
  const url = new URL(downloadAnchors(harness.elements)[0].href, "https://reelpanda.online");
  assert.equal(url.pathname, "/api/download-merge");
  assert.equal(url.searchParams.get("audio_url"), "https://cdn.example.test/audio.m4a");
});

test("legacy Instagram metadata without audio status keeps the yt-dlp fallback", async () => {
  const harness = createHarness();
  harness.elements["url-input"].value = REEL_URL;
  harness.setFetch(async () => jsonResponse({ platform: "instagram", media: [videoItem()] }));
  await harness.rp.handleFetch();
  const url = new URL(downloadAnchors(harness.elements)[0].href, "https://reelpanda.online");
  assert.equal(url.pathname, "/api/download-instagram");
});

test("carousel cards preserve each item's original media index", async () => {
  const harness = createHarness();
  const carouselUrl = "https://www.instagram.com/p/CAROUSEL1/";
  harness.elements["url-input"].value = carouselUrl;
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
    anchors.map((anchor) =>
      new URL(anchor.href, "https://reelpanda.online").searchParams.get("media_index"),
    ),
    ["2", "0"],
  );
  assert.equal(
    harness.requests.some(([url]) => String(url).includes("/api/download-instagram")),
    false,
  );
});

test("Instagram photo cards keep using the proxy download URL", async () => {
  const harness = createHarness();
  const postUrl = "https://www.instagram.com/p/PHOTO123/";
  harness.elements["url-input"].value = postUrl;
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
    harness.requests.some(([url]) => String(url).includes("/api/download-instagram")),
    false,
  );
});

test("Twitter/X video cards keep their existing proxy workflow", async () => {
  const harness = createHarness();
  harness.elements["url-input"].value = "https://x.com/example/status/1234567890";
  harness.setFetch(async () =>
    jsonResponse({ platform: "generic", media: [videoItem()] }),
  );

  await harness.rp.handleFetch();
  const anchor = downloadAnchors(harness.elements)[0];
  const downloadUrl = new URL(anchor.href, "https://reelpanda.online");

  assert.equal(downloadUrl.pathname, "/api/download-proxy");
  assert.equal(downloadUrl.searchParams.get("media_url"), videoItem().url);
  assert.equal(
    harness.requests.some(([url]) => String(url).includes("/api/download-instagram")),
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
  assert.equal(harness.elements["fetch-spinner"].classList.contains("hidden"), true);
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
  assert.equal(harness.elements["fetch-spinner"].classList.contains("hidden"), true);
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
