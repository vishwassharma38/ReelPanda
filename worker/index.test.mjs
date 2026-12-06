import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

import worker from "./index.mjs";

const realFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = realFetch;
});

function makeEnv(overrides = {}) {
  return {
    HOME_API_ORIGIN: "https://home.example.test",
    RENDER_API_ORIGIN: "https://render.example.test",
    ASSETS: {
      fetch: async () => new Response("static frontend"),
    },
    ...overrides,
  };
}

test("non-API requests are served by static assets", async () => {
  let assetRequestSeen = false;
  const env = makeEnv({
    ASSETS: {
      fetch: async (request) => {
        assetRequestSeen = request.url.endsWith("/");
        return new Response("frontend");
      },
    },
  });

  const response = await worker.fetch(
    new Request("https://reelpanda.example/"),
    env,
  );

  assert.equal(response.status, 200);
  assert.equal(await response.text(), "frontend");
  assert.equal(assetRequestSeen, true);
});

test("API requests use the home backend first and preserve method, body, query and headers", async () => {
  let calledUrl;
  let calledMethod;
  let calledBody;
  let calledRange;

  globalThis.fetch = async (request) => {
    calledUrl = request.url;
    calledMethod = request.method;
    calledBody = await request.text();
    calledRange = request.headers.get("range");
    return Response.json({ ok: true });
  };

  const response = await worker.fetch(
    new Request("https://reelpanda.example/api/fetch-info?source=test", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Range: "bytes=0-99",
      },
      body: JSON.stringify({ url: "https://www.instagram.com/p/example/" }),
    }),
    makeEnv(),
  );

  assert.equal(response.status, 200);
  assert.equal(response.headers.get("X-ReelPanda-Backend"), "home");
  assert.equal(new URL(calledUrl).origin, "https://home.example.test");
  assert.equal(new URL(calledUrl).pathname, "/api/fetch-info");
  assert.equal(new URL(calledUrl).search, "?source=test");
  assert.equal(calledMethod, "POST");
  assert.deepEqual(JSON.parse(calledBody), {
    url: "https://www.instagram.com/p/example/",
  });
  assert.equal(calledRange, "bytes=0-99");
});

test("a primary 5xx response falls back to Render", async () => {
  const attemptedHosts = [];

  globalThis.fetch = async (request) => {
    const host = new URL(request.url).host;
    attemptedHosts.push(host);

    if (host === "home.example.test") {
      return new Response("home unavailable", { status: 503 });
    }

    return Response.json({ ok: true, source: "render" });
  };

  const response = await worker.fetch(
    new Request("https://reelpanda.example/api/fetch-info", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url: "https://example.com/video" }),
    }),
    makeEnv(),
  );

  assert.deepEqual(attemptedHosts, [
    "home.example.test",
    "render.example.test",
  ]);
  assert.equal(response.status, 200);
  assert.equal(response.headers.get("X-ReelPanda-Backend"), "render");
  assert.deepEqual(await response.json(), { ok: true, source: "render" });
});

test("a primary network failure falls back to Render", async () => {
  const attemptedHosts = [];

  globalThis.fetch = async (request) => {
    const host = new URL(request.url).host;
    attemptedHosts.push(host);

    if (host === "home.example.test") {
      throw new TypeError("simulated connection failure");
    }

    return new Response("render response", { status: 200 });
  };

  const response = await worker.fetch(
    new Request("https://reelpanda.example/api/download-proxy?media_url=x"),
    makeEnv(),
  );

  assert.deepEqual(attemptedHosts, [
    "home.example.test",
    "render.example.test",
  ]);
  assert.equal(response.headers.get("X-ReelPanda-Backend"), "render");
  assert.equal(await response.text(), "render response");
});

test("a 4xx API response from the home backend is not retried on Render", async () => {
  let calls = 0;

  globalThis.fetch = async () => {
    calls += 1;
    return Response.json({ detail: "invalid URL" }, { status: 422 });
  };

  const response = await worker.fetch(
    new Request("https://reelpanda.example/api/fetch-info", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url: "not-valid" }),
    }),
    makeEnv(),
  );

  assert.equal(calls, 1);
  assert.equal(response.status, 422);
  assert.equal(response.headers.get("X-ReelPanda-Backend"), "home");
});

test("both backends unavailable returns a clear 502 response", async () => {
  globalThis.fetch = async () => {
    throw new TypeError("simulated network failure");
  };

  const response = await worker.fetch(
    new Request("https://reelpanda.example/api/fetch-info"),
    makeEnv(),
  );

  assert.equal(response.status, 502);
  assert.equal(response.headers.get("X-ReelPanda-Backend"), "unavailable");
  assert.match((await response.json()).detail, /temporarily unavailable/i);
});

test("missing primary origin still allows Render to serve as the backend", async () => {
  globalThis.fetch = async (request) => {
    assert.equal(new URL(request.url).origin, "https://render.example.test");
    return new Response("render only");
  };

  const response = await worker.fetch(
    new Request("https://reelpanda.example/health"),
    makeEnv({ HOME_API_ORIGIN: "" }),
  );

  assert.equal(response.status, 200);
  assert.equal(response.headers.get("X-ReelPanda-Backend"), "render");
});

test("invalid home origin does not disable a valid Render fallback", async () => {
  globalThis.fetch = async (request) => {
    assert.equal(new URL(request.url).origin, "https://render.example.test");
    return new Response("render fallback");
  };

  const response = await worker.fetch(
    new Request("https://reelpanda.example/api/fetch-info"),
    makeEnv({ HOME_API_ORIGIN: "not-a-valid-origin" }),
  );

  assert.equal(response.status, 200);
  assert.equal(response.headers.get("X-ReelPanda-Backend"), "render");
  assert.equal(await response.text(), "render fallback");
});

test("the final Render 5xx response is preserved and marked as Render", async () => {
  globalThis.fetch = async (request) => {
    assert.equal(new URL(request.url).origin, "https://render.example.test");
    return Response.json({ detail: "Render error" }, { status: 503 });
  };

  const response = await worker.fetch(
    new Request("https://reelpanda.example/api/fetch-info"),
    makeEnv({ HOME_API_ORIGIN: "" }),
  );

  assert.equal(response.status, 503);
  assert.equal(response.headers.get("X-ReelPanda-Backend"), "render");
  assert.deepEqual(await response.json(), { detail: "Render error" });
});
