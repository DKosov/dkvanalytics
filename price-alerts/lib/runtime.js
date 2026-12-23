import { createBook, refresh, catalog, VENUE_LABELS, VENUES, resolveKey } from "./prices.js";
import { createMargins, fetchAddress, marginSnapshot, normalizeAddress, refreshMargins } from "./margin.js";
import {
  activateRules,
  addRule,
  createEngine,
  evaluate,
  exportRules,
  importRules,
  loadEngine,
  removeRule,
  saveEngine,
  snapshot,
  stopRules,
  watch,
  watchedAddresses,
} from "./engine.js";

const PRICE_TTL_MS = 2000;
const cache = globalThis;

function runtime() {
  cache.alertRuntime ??= {
    book: createBook(),
    margins: createMargins(),
    engine: null,
    lastRefresh: 0,
    lock: Promise.resolve(),
  };
  cache.alertRuntime.engine ??= createEngine(cache.alertRuntime.book, cache.alertRuntime.margins);
  return cache.alertRuntime;
}

async function withLock(fn) {
  const state = runtime();
  const previous = state.lock;
  let release;
  state.lock = new Promise((resolve) => {
    release = resolve;
  });
  await previous;
  try {
    return await fn(state);
  } finally {
    release();
  }
}

export async function refreshState(force = false) {
  return withLock(async (state) => {
    await loadEngine(state.engine);
    const now = Date.now();
    if (force || now - state.lastRefresh >= PRICE_TTL_MS || !Object.keys(state.book.quotes).length) {
      await refresh(state.book);
      const addresses = watchedAddresses(state.engine);
      if (addresses.length) await refreshMargins(state.margins, addresses);
      evaluate(state.engine);
      await saveEngine(state.engine);
      state.lastRefresh = Date.now();
    }
    return statePayload(state);
  });
}

export async function currentState() {
  return withLock(async (state) => {
    await loadEngine(state.engine);
    return statePayload(state);
  });
}

export async function pricesFor(ticker) {
  const state = await refreshState();
  const key = resolveKey(runtime().book, ticker);
  if (!key) {
    const error = new Error(`unknown ticker ${ticker}`);
    error.status = 404;
    throw error;
  }
  return { key, venues: runtime().book.quotes[key] || {}, state };
}

export async function marginFor(address) {
  const watched = normalizeAddress(address);
  const state = runtime();
  const cached = marginSnapshot(state.margins, watched);
  if (Object.keys(cached.venues).length) return cached;
  const fetched = await fetchAddress(watched);
  state.margins.rows[watched] = fetched;
  state.margins.updated_ms = Date.now();
  return marginSnapshot(state.margins, watched);
}

export async function watchAddress(address) {
  return withLock(async (state) => {
    await loadEngine(state.engine);
    const watched = await watch(state.engine, address);
    return watched;
  });
}

export async function addAlertRule(payload) {
  await refreshState();
  return withLock(async (state) => {
    await loadEngine(state.engine);
    const rule = await addRule(state.engine, payload);
    evaluate(state.engine);
    await saveEngine(state.engine);
    return rule;
  });
}

export async function deleteAlertRule(ruleId) {
  return withLock(async (state) => {
    await loadEngine(state.engine);
    await removeRule(state.engine, ruleId);
  });
}

export async function stopAlertRules(ruleId) {
  return withLock(async (state) => {
    await loadEngine(state.engine);
    await stopRules(state.engine, ruleId);
  });
}

export async function activateAlertRules(ruleId) {
  await refreshState(true);
  return withLock(async (state) => {
    await loadEngine(state.engine);
    await activateRules(state.engine, ruleId);
  });
}

export async function exportAlertRules() {
  return withLock(async (state) => {
    await loadEngine(state.engine);
    return exportRules(state.engine);
  });
}

export async function importAlertRules(payload) {
  await refreshState();
  return withLock(async (state) => {
    await loadEngine(state.engine);
    const imported = await importRules(state.engine, payload, payload.replace !== false);
    evaluate(state.engine);
    await saveEngine(state.engine);
    return imported;
  });
}

function statePayload(state) {
  const payload = snapshot(state.engine);
  payload.venues = VENUES.map((venue) => ({ id: venue, label: VENUE_LABELS[venue] }));
  payload.catalog = catalog(state.book);
  return payload;
}

export function jsonError(error, fallback = "request failed") {
  const status = error.status || (String(error.message || "").includes("unknown") ? 404 : 400);
  return Response.json({ error: error.message || fallback }, { status });
}
