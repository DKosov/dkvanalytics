import { randomBytes } from "node:crypto";
import { MARGIN_VENUES, normalizeAddress, shortAddress, getMargin, marginSnapshot } from "./margin.js";
import { VENUES, price, resolveKey } from "./prices.js";
import { loadStore, saveStore } from "./store.js";

const MAX_RULES = 100;
const ID_RE = /^[a-f0-9]{10}$/;
const FIELDS = new Set(["mark", "last", "mid", "usage"]);
const OPS = new Set(["above", "below"]);
const KINDS = new Set(["price", "spread", "margin"]);
const MODES = new Set(["any", "all"]);

function newId() {
  return randomBytes(5).toString("hex");
}

export function createEngine(book, margins) {
  return {
    book,
    margins,
    rules: [],
    alerts: [],
    address: "",
    hot: {},
  };
}

export async function loadEngine(engine) {
  const payload = await loadStore();
  engine.rules = (payload.rules || []).map(parseRule);
  try {
    engine.address = payload.address ? normalizeAddress(payload.address) : "";
  } catch {
    engine.address = "";
  }
  engine.alerts = (payload.alerts || []).filter((row) => row && typeof row === "object");
  engine.hot = Object.fromEntries(Object.entries(payload.hot || {}).map(([key, value]) => [String(key), Boolean(value)]));
}

export async function saveEngine(engine) {
  await saveStore(engine.address, engine.rules, engine.alerts, engine.hot);
}

export function snapshot(engine) {
  const error = [engine.book.error, engine.margins.error].filter(Boolean).join("; ");
  const updated = Math.max(engine.book.updated_ms, engine.margins.updated_ms);
  return {
    updated_ms: updated,
    error,
    address: engine.address,
    margin: engine.address ? marginSnapshot(engine.margins, engine.address) : null,
    rules: engine.rules.map((rule) => ruleView(engine, rule)),
    alerts: engine.alerts.slice(-50),
  };
}

export async function watch(engine, address) {
  engine.address = normalizeAddress(address);
  await saveEngine(engine);
  return engine.address;
}

export function watchedAddresses(engine) {
  const found = [];
  const seen = new Set();
  for (const address of [engine.address, ...engine.rules.filter((rule) => rule.kind === "margin").map((rule) => rule.address)]) {
    if (address && !seen.has(address)) {
      seen.add(address);
      found.push(address);
    }
  }
  return found;
}

export async function addRule(engine, payload) {
  if (engine.rules.length >= MAX_RULES) throw new Error("too many rules");
  const rule = parseRule(payload);
  if (rule.kind === "margin") {
    if (!engine.address) engine.address = rule.address;
  } else {
    const key = resolveKey(engine.book, rule.ticker);
    if (!key) throw new Error(`Unknown ticker: ${rule.ticker}`);
    rule.ticker = key;
  }
  engine.rules.push(rule);
  await saveEngine(engine);
  return rule;
}

export async function removeRule(engine, ruleId) {
  const before = engine.rules.length;
  engine.rules = engine.rules.filter((rule) => rule.id !== ruleId);
  if (engine.rules.length === before) throw new Error("unknown rule");
  delete engine.hot[ruleId];
  await saveEngine(engine);
}

export function exportRules(engine) {
  return { rules: engine.rules.map((rule) => ({ ...rule })) };
}

export async function importRules(engine, payload, replace = true) {
  const rows = payload.rules;
  if (!Array.isArray(rows)) throw new Error("import needs a rules list");
  if (rows.length > MAX_RULES) throw new Error("too many rules");
  const imported = [];
  for (const row of rows) {
    if (!row || typeof row !== "object") throw new Error("each imported rule must be an object");
    const rule = parseRule(row);
    if (rule.kind !== "margin" && Object.keys(engine.book.quotes).length) {
      const key = resolveKey(engine.book, rule.ticker);
      if (!key) throw new Error(`Unknown ticker: ${rule.ticker}`);
      rule.ticker = key;
    }
    if (!replace) rule.id = newId();
    imported.push(rule);
  }
  if (replace) {
    engine.rules = imported;
    engine.hot = {};
  } else {
    engine.rules.push(...imported);
  }
  await saveEngine(engine);
  return imported;
}

export async function stopRules(engine, ruleId) {
  let found = false;
  for (const rule of engine.rules) {
    if (ruleId == null || rule.id === ruleId) {
      rule.enabled = false;
      engine.hot[rule.id] = false;
      found = true;
    }
  }
  if (ruleId != null && !found) throw new Error("unknown rule");
  await saveEngine(engine);
}

export async function activateRules(engine, ruleId) {
  let found = false;
  for (const rule of engine.rules) {
    if (ruleId == null || rule.id === ruleId) {
      if (!rule.enabled) {
        rule.enabled = true;
        engine.hot[rule.id] = false;
      }
      found = true;
    }
  }
  if (ruleId != null && !found) throw new Error("unknown rule");
  await saveEngine(engine);
}

export function evaluate(engine) {
  const fired = [];
  for (const rule of engine.rules) {
    if (!rule.enabled) {
      engine.hot[rule.id] = false;
      continue;
    }
    const [hit, value, message] = check(engine, rule);
    const wasHot = Boolean(engine.hot[rule.id]);
    engine.hot[rule.id] = hit;
    if (hit && !wasHot && value !== null) {
      const alert = {
        id: newId(),
        rule_id: rule.id,
        time_ms: Date.now(),
        ticker: rule.ticker,
        message,
        value,
        threshold: rule.threshold,
      };
      engine.alerts.push(alert);
      fired.push(alert);
    }
  }
  engine.alerts = engine.alerts.slice(-200);
  return fired;
}

function ruleView(engine, rule) {
  const [hit, value, message] = check(engine, rule);
  return {
    ...rule,
    hot: Boolean(rule.enabled && hit),
    value,
    status: rule.enabled ? message : "stopped",
  };
}

function check(engine, rule) {
  if (rule.kind === "spread") return checkSpread(engine, rule);
  if (rule.kind === "margin") return checkMargin(engine, rule);
  return checkPrice(engine, rule);
}

function checkPrice(engine, rule) {
  const hits = [];
  const missing = [];
  for (const venue of rule.venues) {
    const value = price(engine.book, rule.ticker, venue, rule.field);
    if (value === null) {
      missing.push(venue);
      continue;
    }
    if (crossed(value, rule.op, rule.threshold)) hits.push([venue, value]);
  }
  let ok;
  let value;
  if (rule.mode === "all") {
    const watched = rule.venues.filter((venue) => !missing.includes(venue));
    ok = watched.length > 0 && hits.length === watched.length && missing.length === 0;
    value = hits[0]?.[1] ?? null;
  } else {
    ok = hits.length > 0;
    value = hits[0]?.[1] ?? null;
  }
  if (!hits.length && missing.length && missing.length === rule.venues.length) {
    return [false, null, "waiting for prices"];
  }
  if (ok && value !== null) {
    return [true, value, `${hits.map(([venue]) => venue).join(", ")} ${rule.field} ${formatNum(value)} ${rule.op} ${formatNum(rule.threshold)}`];
  }
  return [false, value, "armed"];
}

function checkSpread(engine, rule) {
  const left = price(engine.book, rule.ticker, rule.venues[0], rule.field);
  const right = price(engine.book, rule.ticker, rule.venues[1], rule.field);
  if (left === null || right === null) return [false, null, "waiting for prices"];
  const mid = 0.5 * (left + right);
  if (mid <= 0) return [false, null, "waiting for prices"];
  const spread = ((left - right) / mid) * 1e4;
  const hit = crossed(spread, rule.op, rule.threshold);
  const message = `${rule.venues[0]}-${rule.venues[1]} spread ${spread >= 0 ? "+" : ""}${spread.toFixed(2)} bps`;
  return [hit, spread, hit ? message : "armed"];
}

function checkMargin(engine, rule) {
  const hits = [];
  const missing = [];
  const errors = [];
  for (const venue of rule.venues) {
    const row = getMargin(engine.margins, rule.address, venue);
    if (!row || row.usage_pct === null || row.usage_pct === undefined) {
      missing.push(venue);
      if (row?.error) errors.push(`${venue}: ${row.error}`);
      continue;
    }
    const usage = Number(row.usage_pct);
    if (crossed(usage, rule.op, rule.threshold)) hits.push([venue, usage]);
  }
  let ok;
  let value;
  if (rule.mode === "all") {
    const watched = rule.venues.filter((venue) => !missing.includes(venue));
    ok = watched.length > 0 && hits.length === watched.length && missing.length === 0;
    value = hits[0]?.[1] ?? null;
  } else {
    ok = hits.length > 0;
    value = hits.length ? Math.max(...hits.map(([, usage]) => usage)) : null;
  }
  if (!hits.length && missing.length && missing.length === rule.venues.length) {
    if (errors.length) return [false, null, errors.join("; ")];
    return [false, null, "waiting for margin"];
  }
  if (ok && value !== null) {
    const names = hits.map(([venue, usage]) => `${venue} ${usage.toFixed(2)}%`).join(", ");
    return [true, value, `${names} ${rule.op} ${rule.threshold}%`];
  }
  return [false, value, "armed"];
}

function crossed(value, op, threshold) {
  return op === "above" ? value >= threshold : value <= threshold;
}

function formatNum(value) {
  return Number(value).toPrecision(6).replace(/\.?0+$/, "");
}

function finiteThreshold(value) {
  const number = Number(value);
  if (!Number.isFinite(number) || Math.abs(number) > 1e12) throw new Error("threshold must be a finite number");
  return number;
}

function parseRule(payload) {
  const kind = String(payload.kind || "price");
  let field = String(payload.field || (kind === "margin" ? "usage" : "mark"));
  const op = String(payload.op || "above");
  const mode = String(payload.mode || "any");
  const allowed = kind === "margin" ? MARGIN_VENUES : VENUES;
  const venues = (payload.venues || []).map(String).filter((venue) => allowed.includes(venue));
  if (!KINDS.has(kind)) throw new Error("kind must be price, spread, or margin");
  if (!FIELDS.has(field)) throw new Error("field must be mark, last, mid, or usage");
  if (!OPS.has(op)) throw new Error("op must be above or below");
  if (!MODES.has(mode)) throw new Error("mode must be any or all");
  if (kind === "spread" && venues.length !== 2) throw new Error("spread rules need two venues");
  if (kind === "price" && !venues.length) throw new Error("pick at least one venue");
  if (kind === "margin" && !venues.length) throw new Error("pick Hyperliquid and/or Lighter");
  let address = "";
  let ticker = String(payload.ticker || "").trim().slice(0, 80);
  if (kind === "margin") {
    address = normalizeAddress(String(payload.address || ticker));
    ticker = `${shortAddress(address)} margin`;
    field = "usage";
  } else if (!ticker) {
    throw new Error("ticker is required");
  }
  return {
    id: ID_RE.test(String(payload.id || "")) ? String(payload.id) : newId(),
    ticker,
    kind,
    venues,
    field,
    op,
    threshold: finiteThreshold(payload.threshold),
    mode,
    enabled: payload.enabled === undefined ? true : Boolean(payload.enabled),
    address,
  };
}
