/**
 * ReelPanda Cloudflare Worker
 *
 * Static files are served by Workers Static Assets. Only backend routes enter
 * this Worker: the home Debian server is primary and Render is the fallback.
 */

const BACKEND_HEADER = "X-ReelPanda-Backend";

function isBackendPath(pathname) {
  return (
    pathname === "/api" ||
    pathname.startsWith("/api/") ||
    pathname === "/health" ||
    pathname === "/ping"
  );
}

function getOrigin(value, name) {
  if (typeof value !== "string" || value.trim() === "") {
    return null;
  }

  let parsed;
  try {
    parsed = new URL(value);
  } catch {
    throw new Error(`${name} must be a valid absolute URL.`);
  }

  const isLocalHttp =
    parsed.protocol === "http:" &&
    (parsed.hostname === "localhost" || parsed.hostname === "127.0.0.1");

  if (parsed.protocol !== "https:" && !isLocalHttp) {
    throw new Error(`${name} must use HTTPS (except for local development).`);
  }

  if (
    parsed.pathname !== "/" ||
    parsed.search ||
    parsed.hash ||
    parsed.username ||
    parsed.password
  ) {
    throw new Error(`${name} must contain only an origin, without a path or credentials.`);
  }

  return parsed.origin;
}

function tagBackend(response, backend) {
  const headers = new Headers(response.headers);
  headers.set(BACKEND_HEADER, backend);

  // Keep the upstream response body streaming. This is important for large
  // media downloads and HTTP Range requests.
  return new Response(response.body, {
    status: response.status,
    statusText: response.statusText,
    headers,
  });
}

async function fetchFromBackend(request, origin) {
  const incomingUrl = new URL(request.url);
  const upstreamUrl = new URL(
    `${incomingUrl.pathname}${incomingUrl.search}`,
    `${origin}/`,
  );

  // Clone for each attempt so POST request bodies can be retried on Render
  // when the primary backend fails before returning a usable response.
  const upstreamRequest = new Request(upstreamUrl, request.clone());
  return fetch(upstreamRequest);
}

export default {
  async fetch(request, env) {
    const incomingUrl = new URL(request.url);

    // Defensive fallback for any request that reaches the Worker but is not
    // an API/health route. The static frontend remains on Workers Assets.
    if (!isBackendPath(incomingUrl.pathname)) {
      return env.ASSETS.fetch(request);
    }

    // Validate each origin independently. A bad primary URL must not prevent
    // a valid Render fallback from serving the request (and vice versa).
    let homeOrigin = null;
    let renderOrigin = null;

    try {
      homeOrigin = getOrigin(env.HOME_API_ORIGIN, "HOME_API_ORIGIN");
    } catch (error) {
      console.error("[ReelPanda] Invalid home backend configuration:", error.message);
    }

    try {
      renderOrigin = getOrigin(env.RENDER_API_ORIGIN, "RENDER_API_ORIGIN");
    } catch (error) {
      console.error("[ReelPanda] Invalid Render backend configuration:", error.message);
    }

    const backends = [];
    if (homeOrigin) backends.push({ name: "home", origin: homeOrigin });
    if (renderOrigin && renderOrigin !== homeOrigin) {
      backends.push({ name: "render", origin: renderOrigin });
    }

    if (backends.length === 0) {
      return Response.json(
        { detail: "No ReelPanda backend is configured." },
        {
          status: 503,
          headers: {
            "Cache-Control": "no-store",
            [BACKEND_HEADER]: "unavailable",
          },
        },
      );
    }

    for (let index = 0; index < backends.length; index += 1) {
      const backend = backends[index];
      const hasFallback = index < backends.length - 1;
      try {
        const response = await fetchFromBackend(request, backend.origin);

        // A 5xx response indicates an unhealthy upstream. Discard its body
        // and try the next backend. Client/application errors (4xx) are real
        // API responses and should be returned without failover.
        if (response.status >= 500 && hasFallback) {
          try {
            await response.body?.cancel();
          } catch {
            // Ignore cancellation errors; the fallback attempt is still valid.
          }

          console.warn(
            `[ReelPanda] ${backend.name} backend returned HTTP ${response.status} for ${incomingUrl.pathname}; trying fallback.`,
          );
          continue;
        }

        // Return the final backend's own response (including a 5xx) so its
        // status and diagnostic payload are not hidden by a generic 502.
        return tagBackend(response, backend.name);
      } catch (error) {
        const message = error instanceof Error ? error.message : String(error);
        if (hasFallback) {
          console.warn(
            `[ReelPanda] ${backend.name} backend request failed for ${incomingUrl.pathname}; trying fallback.`,
            message,
          );
        } else {
          console.error(
            `[ReelPanda] ${backend.name} backend request failed for ${incomingUrl.pathname}; no fallback remains.`,
            message,
          );
        }
      }
    }

    return Response.json(
      {
        detail:
          "ReelPanda is temporarily unavailable. Please try again in a little while.",
      },
      {
        status: 502,
        headers: {
          "Cache-Control": "no-store",
          [BACKEND_HEADER]: "unavailable",
        },
      },
    );
  },
};
