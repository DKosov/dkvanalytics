import { requestJson } from "./http.js";

export const VENUES = ["arcus", "hyperliquid", "xyz", "lighter"];
export const VENUE_LABELS = {
  arcus: "Arcus",
  hyperliquid: "Hyperliquid",
  xyz: "Hyperliquid xyz",
  lighter: "Lighter",
};

const HL = "https://api.hyperliquid.xyz/info";
const ARCUS = "https://api.arcus.xyz/v1/markets";
const LIGHTER = "https://mainnet.zklighter.elliot.ai/api/v1/orderBookDetails";

const TICKER_ALIASES = {
  "xyz:CL": "WTI",
  "xyz:GOLD": "XAU",
  "GLD-USD": "XAU",
  GLD: "XAU",
  "xyz:SILVER": "XAG",
  "xyz:COPPER": "XCU",
  "xyz:PLATINUM": "XPT",
  "xyz:PALLADIUM": "XPD",
  "xyz:XYZ100": "US100",
  "xyz:SP500": "US500",
  "mkts:US500": "SPY",
  "mkts:USTECH": "QQQ",
  "mkts:SMALL2000": "IWM",
  "xyz:EUR": "EURUSD",
  "xyz:GBP": "GBPUSD",
  "xyz:JPY": "USDJPY",
  "xyz:SKHX": "SKHYNIXUSD",
  "xyz:SMSN": "SAMSUNGUSD",
  "xyz:HYUNDAI": "HYUNDAIUSD",
  "xyz:NATGAS": "NATGAS",
  "io:TCNT": "TENCENT",
  "io:OAI": "OPENAI",
  "io:ANTH": "ANTHROPIC",
  kPEPE: "1000PEPE",
  kSHIB: "1000SHIB",
  kBONK: "1000BONK",
  kFLOKI: "1000FLOKI",
  "KBONK-USD": "1000BONK",
  NOT: "1000NOT",
  SAMSUNG: "SAMSUNGUSD",
  SMSN: "SAMSUNGUSD",
};

export function createBook() {
  return { quotes: {}, updated_ms: 0, error: "" };
}

export function catalog(book) {
  return Object.keys(book.quotes)
    .sort()
    .map((key) => ({
      key,
      venues: Object.fromEntries(
        Object.entries(book.quotes[key]).map(([venue, quote]) => [
          venue,
          { symbol: quote.symbol, mark: quote.mark, last: quote.last, mid: quote.mid },
        ]),
      ),
    }));
}

export function price(book, key, venue, field) {
  const quote = book.quotes[key]?.[venue];
  if (!quote) return null;
  let value = null;
  if (field === "mark") value = quote.mark;
  else if (field === "last") value = quote.last;
  else if (field === "mid") value = quote.mid ?? quote.mark;
  if (value === null || value === undefined) return null;
  const number = Number(value);
  return Number.isFinite(number) && number > 0 ? number : null;
}

export function sharedKey(symbol) {
  const raw = String(symbol || "").trim();
  if (TICKER_ALIASES[raw]) return TICKER_ALIASES[raw];
  const upper = raw.toUpperCase();
  if (TICKER_ALIASES[upper]) return TICKER_ALIASES[upper];
  if (raw.includes(":")) {
    const [dex, name] = raw.split(":", 2);
    const tagged = `${dex}:${name.toUpperCase()}`;
    if (TICKER_ALIASES[tagged]) return TICKER_ALIASES[tagged];
    return name.toUpperCase();
  }
  if (upper.endsWith("-USD")) return upper.slice(0, -4);
  return upper;
}

export function resolveKey(book, ticker) {
  const key = sharedKey(ticker);
  if (book.quotes[key]) return key;
  const needle = String(ticker || "").trim().toUpperCase();
  for (const [candidate, venues] of Object.entries(book.quotes)) {
    if (needle === candidate || candidate.includes(needle)) return candidate;
    for (const quote of Object.values(venues)) {
      const symbol = String(quote.symbol || "").toUpperCase();
      if (needle === symbol || symbol.includes(needle)) return candidate;
    }
  }
  return null;
}

function asPrice(value) {
  if (value === null || value === undefined || value === "") return null;
  const number = Number(value);
  return Number.isFinite(number) && number > 0 ? number : null;
}

function put(book, quote) {
  book[quote.key] ??= {};
  book[quote.key][quote.venue] = quote;
}

async function arcus() {
  const payload = await requestJson("GET", ARCUS, { params: {} });
  const rows = [];
  for (const row of payload.markets || []) {
    if (String(row.status) !== "ONLINE" || String(row.type) !== "PERPETUAL") continue;
    const symbol = String(row.marketDisplayName);
    rows.push({
      venue: "arcus",
      symbol,
      key: sharedKey(symbol),
      mark: asPrice(row.markPrice),
      last: asPrice(row.lastTradePrice),
      mid: asPrice(row.markPrice),
    });
  }
  return rows;
}

async function hyperliquid(venue, dex) {
  const body = { type: "metaAndAssetCtxs" };
  if (dex) body.dex = dex;
  const [meta, ctxs] = await requestJson("POST", HL, { body });
  const universe = meta.universe || [];
  if (universe.length !== ctxs.length) {
    throw new Error(`Hyperliquid meta/context length mismatch for ${dex || "main"}`);
  }
  const rows = [];
  universe.forEach((asset, index) => {
    if (asset.isDelisted) return;
    const symbol = String(asset.name);
    const ctx = ctxs[index] || {};
    rows.push({
      venue,
      symbol,
      key: sharedKey(symbol),
      mark: asPrice(ctx.markPx),
      last: null,
      mid: asPrice(ctx.midPx),
    });
  });
  return rows;
}

async function lighter() {
  const payload = await requestJson("GET", LIGHTER, { params: {} });
  const rows = [];
  for (const row of payload.order_book_details || []) {
    if (String(row.status) !== "active" || String(row.market_type) !== "perp") continue;
    const symbol = String(row.symbol);
    const mark = asPrice(row.mark_price);
    rows.push({
      venue: "lighter",
      symbol,
      key: sharedKey(symbol),
      mark,
      last: asPrice(row.last_trade_price),
      mid: mark,
    });
  }
  return rows;
}

export async function refresh(book) {
  const groups = await Promise.allSettled([arcus(), hyperliquid("hyperliquid", ""), hyperliquid("xyz", "xyz"), lighter()]);
  const next = {};
  const errors = [];
  for (const group of groups) {
    if (group.status === "rejected") {
      errors.push(String(group.reason).slice(0, 200));
      continue;
    }
    for (const quote of group.value) put(next, quote);
  }
  if (Object.keys(next).length) {
    book.quotes = next;
    book.updated_ms = Date.now();
  }
  book.error = errors.join("; ");
}
