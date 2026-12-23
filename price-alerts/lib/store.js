import { sql } from "./db.js";
import { isPreview } from "./guard.js";

const previewStore = globalThis;

function previewState() {
  previewStore.priceAlertPreview ??= { address: "", rules: [], alerts: [], hot: {} };
  return previewStore.priceAlertPreview;
}

export async function loadStore() {
  if (isPreview()) return structuredClone(previewState());
  const state = await sql("select address, rules, hot from alert_state where id = $1", [1]);
  const alerts = await sql(
    "select id, rule_id, time_ms, ticker, message, value, threshold from alert_log order by time_ms asc",
  );
  const row = state[0];
  return {
    address: row ? String(row.address || "") : "",
    rules: row ? asArray(row.rules) : [],
    alerts: alerts.map((item) => ({
      id: item.id,
      rule_id: item.rule_id,
      time_ms: Number(item.time_ms),
      ticker: item.ticker,
      message: item.message,
      value: Number(item.value),
      threshold: Number(item.threshold),
    })),
    hot: row ? asObject(row.hot) : {},
  };
}

export async function saveStore(address, rules, alerts, hot) {
  if (isPreview()) {
    const state = previewState();
    state.address = address;
    state.rules = structuredClone(rules);
    state.alerts = structuredClone(alerts.slice(-200));
    state.hot = structuredClone(hot || {});
    return;
  }
  await sql(
    `insert into alert_state (id, address, rules, hot)
     values ($1, $2, $3::jsonb, $4::jsonb)
     on conflict (id) do update set address = excluded.address, rules = excluded.rules, hot = excluded.hot`,
    [1, address, JSON.stringify(rules), JSON.stringify(hot || {})],
  );
  await sql("delete from alert_log");
  for (const alert of alerts.slice(-200)) {
    await sql(
      `insert into alert_log (id, rule_id, time_ms, ticker, message, value, threshold)
       values ($1, $2, $3, $4, $5, $6, $7)`,
      [alert.id, alert.rule_id, alert.time_ms, alert.ticker, alert.message, alert.value, alert.threshold],
    );
  }
}

function asArray(value) {
  if (Array.isArray(value)) return value;
  if (typeof value === "string") return JSON.parse(value);
  return [];
}

function asObject(value) {
  if (value && typeof value === "object" && !Array.isArray(value)) return value;
  if (typeof value === "string") return JSON.parse(value);
  return {};
}
