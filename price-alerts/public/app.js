import { getJson, sendJson } from "./api.js";
import { VENUE_LABELS, esc, fmt, fmtPct, fmtUsd, formatUtc } from "./format.js";

const tickerInput = document.getElementById("ticker");
const board = document.getElementById("board");
const tickers = document.getElementById("tickers");
const rulesEl = document.getElementById("rules");
const alertsEl = document.getElementById("alerts");
const banner = document.getElementById("banner");
const errorEl = document.getElementById("error");
const clock = document.getElementById("clock");
const kindEl = document.getElementById("kind");
const form = document.getElementById("rule-form");
const addressInput = document.getElementById("address");
const marginBoard = document.getElementById("margin-board");

let state = { catalog: [], rules: [], alerts: [], venues: [], address: "", margin: null };
let localError = "";
let seenAlerts = new Set();
let primed = false;
let ringTimer = 0;
let lastNotifyMs = 0;

function showError(message) {
  localError = message || "";
  if (localError) {
    errorEl.textContent = localError;
    errorEl.classList.remove("hidden");
  } else if (!state.error) {
    errorEl.classList.add("hidden");
  }
}

function selectedTicker() {
  const raw = tickerInput.value.trim().toUpperCase();
  if (!raw) return undefined;
  const aliases = { SAMSUNG: "SAMSUNGUSD", SMSN: "SAMSUNGUSD", "XYZ:SMSN": "SAMSUNGUSD" };
  const wanted = aliases[raw] || raw;
  const exact = state.catalog.find((item) => item.key === wanted);
  if (exact) return exact;
  const bySymbol = state.catalog.find((item) =>
    Object.values(item.venues).some((quote) => String(quote.symbol).toUpperCase() === raw)
  );
  if (bySymbol) return bySymbol;
  const partial = state.catalog.filter((item) => {
    if (item.key.includes(wanted)) return true;
    return Object.values(item.venues).some((quote) => String(quote.symbol).toUpperCase().includes(raw));
  });
  return partial.find((item) => item.key.startsWith(wanted)) || (partial.length === 1 ? partial[0] : undefined);
}

function renderBoard() {
  const row = selectedTicker();
  if (!row) {
    board.innerHTML = `<div class="muted">No live market for ${esc(tickerInput.value || "this ticker")}.</div>`;
    return;
  }
  const venues = ["arcus", "hyperliquid", "xyz", "lighter"];
  board.innerHTML = venues.map((venue) => {
    const quote = row.venues[venue];
    if (!quote) {
      return `<div class="quote"><strong>${VENUE_LABELS[venue]}</strong><span>not listed</span><span></span><span></span></div>`;
    }
    return `<div class="quote">
      <strong>${VENUE_LABELS[venue]}<br><span>${esc(quote.symbol)}</span></strong>
      <span>mark<br>${fmt(quote.mark)}</span>
      <span>mid<br>${fmt(quote.mid)}</span>
      <span>last<br>${fmt(quote.last)}</span>
    </div>`;
  }).join("");
}

function renderCatalog() {
  tickers.innerHTML = state.catalog.map((item) => `<option value="${esc(item.key)}"></option>`).join("");
}

function renderMargin() {
  if (state.address && !addressInput.value) addressInput.value = state.address;
  const margin = state.margin;
  if (!state.address) {
    marginBoard.innerHTML = `<div class="muted">Enter an address to check Hyperliquid and Lighter margin usage.</div>`;
    return;
  }
  if (!margin || !margin.venues || !Object.keys(margin.venues).length) {
    marginBoard.innerHTML = `<div class="muted">Loading margin for ${esc(state.address)}.</div>`;
    return;
  }
  marginBoard.innerHTML = ["hyperliquid", "lighter"].map((venue) => {
    const row = margin.venues[venue];
    if (!row) {
      return `<div class="quote"><strong>${VENUE_LABELS[venue]}</strong><span>waiting</span><span></span><span></span></div>`;
    }
    if (row.error) {
      return `<div class="quote"><strong>${VENUE_LABELS[venue]}</strong><span>${esc(row.error)}</span><span></span><span></span></div>`;
    }
    const hot = Number(row.usage_pct) >= 80;
    return `<div class="quote ${hot ? "hot" : ""}">
      <strong>${VENUE_LABELS[venue]}<br><span>${esc(row.mode || "account")}</span></strong>
      <span>usage<br>${fmtPct(row.usage_pct)}</span>
      <span>used / equity<br>${fmtUsd(row.margin_used)} / ${fmtUsd(row.equity)}</span>
      <span>available<br>${fmtUsd(row.available)}</span>
    </div>`;
  }).join("");
}

function stoppedRules() {
  return (state.rules || []).filter((rule) => !rule.enabled);
}

function armedRules() {
  return (state.rules || []).filter((rule) => rule.enabled);
}

function renderRules() {
  const activateAll = document.getElementById("activate-all");
  const stopAll = document.getElementById("stop-rules");
  activateAll.classList.toggle("hidden", !stoppedRules().length);
  stopAll.classList.toggle("hidden", !armedRules().length);
  if (!state.rules.length) {
    rulesEl.innerHTML = `<div class="muted">No armed rules.</div>`;
    return;
  }
  rulesEl.innerHTML = state.rules.map((rule) => {
    const venues = rule.venues.map((venue) => VENUE_LABELS[venue] || venue).join(rule.kind === "spread" ? " − " : ", ");
    const ticker = esc(rule.ticker);
    const status = esc(rule.status || "");
    const unit = rule.kind === "spread" ? " bps" : rule.kind === "margin" ? "%" : "";
    const detail = rule.kind === "margin"
      ? `${venues} · usage ${rule.op} ${rule.threshold}${unit}`
      : `${venues} · ${rule.field} ${rule.op} ${rule.threshold}${unit}`;
    return `<div class="rule ${rule.hot ? "hot" : ""} ${rule.enabled ? "" : "stopped"}">
      <div>
        <strong>${ticker} · ${esc(rule.kind)}</strong>
        <div class="muted">${esc(detail)}</div>
        <div>${status}</div>
      </div>
      <div class="rule-actions">
        ${rule.enabled ? `<button type="button" class="stop" data-stop="${esc(rule.id)}">Stop</button>` : `<button type="button" data-activate="${esc(rule.id)}">Activate</button>`}
        <button type="button" data-rule="${esc(rule.id)}">Remove</button>
      </div>
    </div>`;
  }).join("");
}

function renderAlerts() {
  if (!state.alerts.length) {
    alertsEl.innerHTML = `<div class="muted">No alerts yet.</div>`;
    return;
  }
  alertsEl.innerHTML = [...state.alerts].reverse().map((alert) => {
    return `<div class="alert">
      <div>
        <strong>${esc(alert.ticker)}</strong>
        <div>${esc(alert.message)}</div>
        <span>${formatUtc(alert.time_ms)}</span>
      </div>
    </div>`;
  }).join("");
}

let audioContext = null;
let alertAudio = null;
let audioUnlocked = false;
let lastBeepMs = 0;

function beepUrl() {
  const sampleRate = 22050;
  const samples = Math.floor(sampleRate * 0.22);
  const bytes = new ArrayBuffer(44 + samples * 2);
  const view = new DataView(bytes);
  const write = (offset, text) => {
    for (let i = 0; i < text.length; i += 1) view.setUint8(offset + i, text.charCodeAt(i));
  };
  write(0, "RIFF");
  view.setUint32(4, 36 + samples * 2, true);
  write(8, "WAVE");
  write(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  write(36, "data");
  view.setUint32(40, samples * 2, true);
  for (let i = 0; i < samples; i += 1) {
    const sample = Math.sin((2 * Math.PI * 880 * i) / sampleRate) * 0.35 * 32767;
    view.setInt16(44 + i * 2, sample, true);
  }
  return URL.createObjectURL(new Blob([bytes], { type: "audio/wav" }));
}

async function unlockAudio() {
  try {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (AudioCtx) {
      audioContext = audioContext || new AudioCtx();
      if (audioContext.state === "suspended") await audioContext.resume();
    }
    if (!alertAudio) {
      alertAudio = new Audio(beepUrl());
      alertAudio.preload = "auto";
    }
    alertAudio.muted = true;
    await alertAudio.play();
    alertAudio.pause();
    alertAudio.currentTime = 0;
    alertAudio.muted = false;
    audioUnlocked = true;
  } catch (err) {
    audioUnlocked = false;
  }
}

async function beep() {
  const now = Date.now();
  if (now - lastBeepMs < 400) return;
  lastBeepMs = now;
  try {
    if (!alertAudio) alertAudio = new Audio(beepUrl());
    if (audioContext && audioContext.state === "suspended") await audioContext.resume();
    alertAudio.currentTime = 0;
    await alertAudio.play();
    return;
  } catch (err) {
    // Fall through to the oscillator if the audio element cannot play.
  }
  try {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return;
    audioContext = audioContext || new AudioCtx();
    if (audioContext.state === "suspended") await audioContext.resume();
    const osc = audioContext.createOscillator();
    const gain = audioContext.createGain();
    osc.frequency.value = 880;
    gain.gain.value = 0.35;
    osc.connect(gain);
    gain.connect(audioContext.destination);
    osc.start();
    osc.stop(audioContext.currentTime + 0.22);
  } catch (err) {
    // The browser still has to allow sound for this tab.
  }
}

function notify(title, body) {
  if (window.Notification && Notification.permission === "granted") {
    new Notification(title, { body });
    lastNotifyMs = Date.now();
  }
}

function ringingRules() {
  return (state.rules || []).filter((rule) => rule.hot);
}

function stopRinging() {
  if (ringTimer) {
    clearInterval(ringTimer);
    ringTimer = 0;
  }
}

function ringOnce(forceNotify) {
  const hot = ringingRules();
  if (!hot.length) {
    banner.classList.add("hidden");
    stopRinging();
    return;
  }
  const rule = hot[0];
  document.getElementById("banner-text").textContent = `${rule.ticker}: ${rule.status}`;
  banner.classList.remove("hidden");
  beep();
  const now = Date.now();
  if ((forceNotify && now - lastNotifyMs > 1000) || (!forceNotify && now - lastNotifyMs > 10000)) {
    notify(`${rule.ticker} alert`, rule.status);
  }
}

function syncRinging() {
  if (!ringingRules().length) {
    banner.classList.add("hidden");
    stopRinging();
    return;
  }
  if (!ringTimer) {
    ringOnce(true);
    ringTimer = setInterval(() => ringOnce(false), 1500);
  } else {
    const rule = ringingRules()[0];
    document.getElementById("banner-text").textContent = `${rule.ticker}: ${rule.status}`;
    banner.classList.remove("hidden");
  }
}

function applyState(next) {
  state = next;
  clock.textContent = next.updated_ms ? `updated ${formatUtc(next.updated_ms)}` : "waiting for prices";
  if (next.error) {
    errorEl.textContent = next.error;
    errorEl.classList.remove("hidden");
  } else if (localError) {
    errorEl.textContent = localError;
    errorEl.classList.remove("hidden");
  } else {
    errorEl.classList.add("hidden");
  }
  renderCatalog();
  renderBoard();
  renderMargin();
  renderRules();
  renderAlerts();
  const fresh = (next.alerts || []).filter((alert) => !seenAlerts.has(alert.id));
  fresh.forEach((alert) => seenAlerts.add(alert.id));
  if (primed && fresh.length && document.hidden) {
    const alert = fresh[fresh.length - 1];
    notify(`${alert.ticker} alert`, alert.message);
  }
  primed = true;
  syncRinging();
}

function syncKind() {
  const spread = kindEl.value === "spread";
  document.getElementById("price-venues").classList.toggle("hidden", spread);
  document.getElementById("spread-venues").classList.toggle("hidden", !spread);
  document.getElementById("mode-wrap").classList.toggle("hidden", spread);
}

kindEl.addEventListener("change", syncKind);
tickerInput.addEventListener("input", renderBoard);
document.getElementById("notify").addEventListener("click", async () => {
  await unlockAudio();
  if (window.Notification) await Notification.requestPermission();
});
document.addEventListener("pointerdown", () => {
  if (!audioUnlocked) unlockAudio();
}, { once: true });

rulesEl.addEventListener("click", async (event) => {
  const stop = event.target.closest("button[data-stop]");
  if (stop) {
    await fetch(`/api/rules/${stop.dataset.stop}/stop`, { method: "POST" });
    return;
  }
  const activate = event.target.closest("button[data-activate]");
  if (activate) {
    await fetch(`/api/rules/${activate.dataset.activate}/activate`, { method: "POST" });
    return;
  }
  const button = event.target.closest("button[data-rule]");
  if (!button) return;
  await fetch(`/api/rules/${button.dataset.rule}`, { method: "DELETE" });
});

document.getElementById("stop-all").addEventListener("click", async () => {
  await fetch("/api/stop", { method: "POST" });
});

document.getElementById("stop-rules").addEventListener("click", async () => {
  await fetch("/api/stop", { method: "POST" });
});

document.getElementById("activate-all").addEventListener("click", async () => {
  await fetch("/api/activate", { method: "POST" });
});

document.getElementById("export-rules").addEventListener("click", async () => {
  const response = await fetch("/api/rules/export");
  if (!response.ok) {
    showError("Could not export rules");
    return;
  }
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = "alert-rules.json";
  link.click();
  URL.revokeObjectURL(url);
});

document.getElementById("import-rules").addEventListener("click", () => {
  document.getElementById("import-file").click();
});

document.getElementById("import-file").addEventListener("change", async (event) => {
  const file = event.target.files && event.target.files[0];
  event.target.value = "";
  if (!file) return;
  try {
    const payload = JSON.parse(await file.text());
    const body = Array.isArray(payload) ? { rules: payload } : payload;
    body.replace = document.getElementById("replace-rules").checked;
    const { response, payload: result } = await sendJson("/api/rules/import", "POST", body);
    if (!response.ok) {
      showError(result.error || "Could not import rules");
    } else {
      showError("");
    }
  } catch (err) {
    showError("Import file is not valid JSON");
  }
});

document.getElementById("margin-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const { response, payload: body } = await sendJson("/api/margin", "POST", {
    address: addressInput.value.trim(),
  });
  if (!response.ok) {
    showError(body.error || "Could not check margin");
    return;
  }
  showError("");
  state.address = body.address;
  state.margin = body;
  renderMargin();
});

document.getElementById("margin-rule-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const venues = [...document.querySelectorAll("input[name=margin-venue]:checked")].map((input) => input.value);
  const payload = {
    kind: "margin",
    address: addressInput.value.trim() || state.address,
    venues,
    field: "usage",
    op: "above",
    threshold: Number(document.getElementById("margin-threshold").value),
    mode: document.getElementById("margin-mode").value,
  };
  const { response, payload: body } = await sendJson("/api/rules", "POST", payload);
  if (!response.ok) {
    showError(body.error || "Could not arm margin alert");
  } else {
    showError("");
  }
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const kind = kindEl.value;
  const venues = kind === "spread"
    ? [document.getElementById("first-venue").value, document.getElementById("second-venue").value]
    : [...document.querySelectorAll("input[name=venue]:checked")].map((input) => input.value);
  const payload = {
    ticker: tickerInput.value.trim(),
    kind,
    venues,
    field: document.getElementById("field").value,
    op: document.getElementById("op").value,
    threshold: Number(document.getElementById("threshold").value),
    mode: document.getElementById("mode").value,
  };
  const { response, payload: body } = await sendJson("/api/rules", "POST", payload);
  if (!response.ok) {
    showError(body.error || "Could not arm alert");
  } else {
    showError("");
  }
});

syncKind();

let pulling = false;

async function pullState() {
  if (pulling) return;
  pulling = true;
  try {
    const { response, payload } = await getJson("/api/state");
    if (!response.ok) {
      showError(payload.error || "Could not load prices");
      return;
    }
    applyState(payload);
  } catch (err) {
    showError(err.message && err.message.startsWith("Could not load prices")
      ? err.message
      : "Could not load prices");
  } finally {
    pulling = false;
  }
}

function startPolling() {
  pullState();
  try {
    const worker = new Worker("/poll-worker.js");
    worker.onmessage = () => {
      pullState().then(() => {
        if (document.hidden && ringingRules().length) beep();
      });
    };
    worker.onerror = () => {
      worker.terminate();
      setInterval(pullState, 2000);
    };
  } catch (err) {
    setInterval(pullState, 2000);
  }
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) pullState();
  });
}

startPolling();
