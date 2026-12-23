const RETRY = new Set([405, 418, 429, 500, 502, 503, 504]);
const REQUESTS_PER_SEC = 5;

const limiter = {
  tokens: REQUESTS_PER_SEC,
  updated: Date.now(),
};

async function take() {
  while (true) {
    const now = Date.now();
    limiter.tokens = Math.min(REQUESTS_PER_SEC, limiter.tokens + ((now - limiter.updated) / 1000) * REQUESTS_PER_SEC);
    limiter.updated = now;
    if (limiter.tokens >= 1) {
      limiter.tokens -= 1;
      return;
    }
    const waitMs = ((1 - limiter.tokens) / REQUESTS_PER_SEC) * 1000;
    await new Promise((resolve) => setTimeout(resolve, waitMs));
  }
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export async function requestJson(method, url, { params, body } = {}) {
  let last;
  for (let attempt = 0; attempt < 5; attempt += 1) {
    try {
      await take();
      const target = new URL(url);
      if (params) {
        for (const [key, value] of Object.entries(params)) {
          if (value !== undefined && value !== null) target.searchParams.set(key, String(value));
        }
      }
      const response = await fetch(target, {
        method,
        headers: {
          "User-Agent": "price-alerts/1.0",
          ...(body ? { "Content-Type": "application/json" } : {}),
        },
        body: body ? JSON.stringify(body) : undefined,
      });
      if (RETRY.has(response.status)) {
        throw new Error(`${response.status} ${url}`);
      }
      if (!response.ok) {
        const text = await response.text();
        throw new Error(`${response.status} ${url}: ${text.slice(0, 400)}`);
      }
      return await response.json();
    } catch (error) {
      last = error;
      let delay = 400 * (attempt + 1);
      const status = String(error);
      if (status.startsWith("429") || status.startsWith("405")) delay = 12000 * (attempt + 1);
      await sleep(delay);
    }
  }
  throw new Error(`request failed: ${url}${last ? `: ${last}` : ""}`);
}
