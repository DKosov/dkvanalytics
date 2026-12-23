import { requestJson } from "./http.js";

export const MARGIN_VENUES = ["hyperliquid", "lighter"];

const HL = "https://api.hyperliquid.xyz/info";
const LIGHTER = "https://mainnet.zklighter.elliot.ai/api/v1/account";

export function createMargins() {
  return { rows: {}, updated_ms: 0, error: "" };
}

export function getMargin(book, address, venue) {
  return book.rows[address]?.[venue] ?? null;
}

export function marginSnapshot(book, address) {
  const venues = book.rows[address] || {};
  return {
    address,
    updated_ms: book.updated_ms,
    error: book.error,
    venues: Object.fromEntries(Object.entries(venues).map(([venue, row]) => [venue, { ...row }])),
  };
}

export function normalizeAddress(address) {
  const text = String(address || "").trim();
  const body = text.slice(0, 2).toLowerCase() === "0x" ? text.slice(2) : text;
  if (body.length !== 40 || /[^0-9a-fA-F]/.test(body)) {
    throw new Error("address must be 20 hex bytes");
  }
  return `0x${body.toLowerCase()}`;
}

export function shortAddress(address) {
  if (address.length < 12) return address;
  return `${address.slice(0, 6)}…${address.slice(-4)}`;
}

function asNumber(value) {
  if (value === null || value === undefined || value === "") return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

function usage(used, equity) {
  if (used === null || used === undefined) return null;
  if (used <= 0) return 0;
  if (equity === null || equity === undefined || equity <= 0) return 100;
  return (100 * used) / equity;
}

function empty(venue, address, error) {
  return {
    venue,
    address,
    mode: "",
    equity: null,
    margin_used: null,
    maintenance: null,
    available: null,
    usage_pct: null,
    error,
  };
}

async function hlInfo(body) {
  return requestJson("POST", HL, { body });
}

function hlPositions(state) {
  const summary = state.marginSummary || {};
  let used = asNumber(summary.totalMarginUsed) || 0;
  const equity = asNumber(summary.accountValue) || 0;
  let upnl = 0;
  for (const row of state.assetPositions || []) {
    const position = row.position || {};
    upnl += asNumber(position.unrealizedPnl) || 0;
    if (used === 0) used += asNumber(position.marginUsed) || 0;
  }
  return [used, equity, upnl];
}

function spotUsdc(spot) {
  let usdc = 0;
  let available = null;
  for (const row of spot.balances || []) {
    if (String(row.coin) === "USDC") {
      usdc = asNumber(row.total) || 0;
      break;
    }
  }
  for (const pair of spot.tokenToAvailableAfterMaintenance || []) {
    if (Array.isArray(pair) && pair.length && Number(pair[0]) === 0) {
      available = asNumber(pair[1]);
    }
  }
  return [usdc, available, Boolean(spot.portfolioMarginEnabled), asNumber(spot.portfolioMarginRatio)];
}

export async function fetchHyperliquid(address) {
  try {
    const [abstraction, main, xyz, spot] = await Promise.all([
      hlInfo({ type: "userAbstraction", user: address }),
      hlInfo({ type: "clearinghouseState", user: address }),
      hlInfo({ type: "clearinghouseState", user: address, dex: "xyz" }),
      hlInfo({ type: "spotClearinghouseState", user: address }),
    ]);
    let mode = String(abstraction || "default");
    const [mainUsed, mainEquity, mainUpnl] = hlPositions(main || {});
    const [xyzUsed, xyzEquity, xyzUpnl] = hlPositions(xyz || {});
    const [usdc, availableStart, pmEnabled, pmRatio] = spotUsdc(spot || {});
    const used = mainUsed + xyzUsed;
    const maintenance =
      (asNumber(main?.crossMaintenanceMarginUsed) || 0) + (asNumber(xyz?.crossMaintenanceMarginUsed) || 0);
    let available = availableStart;
    let equity;
    let usagePct;
    if (pmEnabled || mode === "portfolioMargin") {
      mode = "portfolioMargin";
      equity = usdc + mainUpnl + xyzUpnl;
      if (equity <= 0) equity = mainEquity + xyzEquity;
      usagePct = pmRatio !== null ? (pmRatio <= 1.5 ? pmRatio * 100 : pmRatio) : usage(maintenance || used, equity);
    } else if (mode === "unifiedAccount") {
      equity = usdc + mainUpnl + xyzUpnl;
      if (equity <= 0) equity = usdc;
      usagePct = usage(used, equity);
      if (available === null) available = asNumber(main?.withdrawable);
    } else {
      equity = mainEquity + xyzEquity;
      usagePct = usage(used, equity);
      available = (asNumber(main?.withdrawable) || 0) + (asNumber(xyz?.withdrawable) || 0);
    }
    return {
      venue: "hyperliquid",
      address,
      mode,
      equity,
      margin_used: used,
      maintenance,
      available,
      usage_pct: usagePct,
      error: "",
    };
  } catch (error) {
    return empty("hyperliquid", address, String(error).slice(0, 200));
  }
}

function lighterAccountView(account) {
  let equity = asNumber(account.total_asset_value);
  if (equity === null) equity = asNumber(account.collateral) || 0;
  const used = asNumber(account.cross_initial_margin_requirement) || 0;
  const maintenance = asNumber(account.cross_maintenance_margin_requirement) || 0;
  const available = asNumber(account.available_balance) || 0;
  return [equity, used, maintenance, available, usage(used, equity) || 0];
}

export async function fetchLighter(address) {
  try {
    const payload = await requestJson("GET", LIGHTER, { params: { by: "l1_address", value: address } });
    const accounts = payload.accounts || [];
    if (!accounts.length) return empty("lighter", address, "no Lighter account for this address");
    let equity = 0;
    let used = 0;
    let maintenance = 0;
    let available = 0;
    let worst = 0;
    for (const account of accounts) {
      const [rowEquity, rowUsed, rowMaint, rowAvail, rowUsage] = lighterAccountView(account);
      equity += rowEquity;
      used += rowUsed;
      maintenance += rowMaint;
      available += rowAvail;
      worst = Math.max(worst, rowUsage);
    }
    return {
      venue: "lighter",
      address,
      mode: accounts.length === 1 ? "cross" : `${accounts.length} accounts`,
      equity,
      margin_used: used,
      maintenance,
      available,
      usage_pct: accounts.length > 1 ? worst : usage(used, equity) || 0,
      error: "",
    };
  } catch (error) {
    return empty("lighter", address, String(error).slice(0, 200));
  }
}

export async function fetchAddress(address) {
  const [hyperliquid, lighter] = await Promise.all([fetchHyperliquid(address), fetchLighter(address)]);
  return { hyperliquid, lighter };
}

export async function refreshMargins(book, addresses) {
  const unique = [];
  const seen = new Set();
  for (const raw of addresses) {
    try {
      const address = normalizeAddress(raw);
      if (!seen.has(address)) {
        seen.add(address);
        unique.push(address);
      }
    } catch {
      continue;
    }
  }
  if (!unique.length) return;
  const groups = await Promise.allSettled(unique.map((address) => fetchAddress(address)));
  const errors = [];
  const next = { ...book.rows };
  unique.forEach((address, index) => {
    const group = groups[index];
    if (group.status === "rejected") {
      errors.push(String(group.reason).slice(0, 200));
      return;
    }
    next[address] = group.value;
    for (const row of Object.values(group.value)) {
      if (row.error) errors.push(`${row.venue}: ${row.error}`);
    }
  });
  book.rows = next;
  book.updated_ms = Date.now();
  book.error = errors.join("; ");
}
