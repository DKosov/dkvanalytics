"""Persist alert rules, the watched address, and the alert log."""

from __future__ import annotations

import copy
import json
import os
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
LOCAL_PATH = ROOT / ".data" / "alerts.json"
MIGRATIONS = ROOT / "migrations"
_PREVIEW = ContextVar("price_alert_preview", default=False)
_preview_state: dict[str, Any] = {"address": "", "rules": [], "alerts": [], "hot": {}}


def set_preview(enabled: bool) -> Any:
    return _PREVIEW.set(enabled)


def reset_preview(token: Any) -> None:
    _PREVIEW.reset(token)


def is_preview() -> bool:
    return bool(_PREVIEW.get())


def _published() -> bool:
    return bool(os.environ.get("CURSOR_APP_ID", "").strip())


def _database_url() -> str:
    return os.environ.get("DATABASE_URL", "").strip()


def load() -> dict[str, Any]:
    if is_preview():
        return copy.deepcopy(_preview_state)
    if _database_url():
        return _pg_load()
    if _published():
        raise RuntimeError("DATABASE_URL is not set: declare the database in cursor-app.json and publish again")
    return _local_load()


def save(
    address: str,
    rules: list[dict[str, Any]],
    alerts: list[dict[str, Any]],
    hot: Optional[dict[str, bool]] = None,
) -> None:
    payload = {"address": address, "rules": rules, "alerts": alerts[-200:], "hot": hot or {}}
    if is_preview():
        _preview_state["address"] = address
        _preview_state["rules"] = copy.deepcopy(rules)
        _preview_state["alerts"] = copy.deepcopy(alerts[-200:])
        _preview_state["hot"] = copy.deepcopy(hot or {})
        return
    if _database_url():
        _pg_save(payload)
        return
    if _published():
        raise RuntimeError("DATABASE_URL is not set: declare the database in cursor-app.json and publish again")
    _local_save(payload)


def _local_load() -> dict[str, Any]:
    if not LOCAL_PATH.is_file():
        return {"address": "", "rules": [], "alerts": [], "hot": {}}
    payload = json.loads(LOCAL_PATH.read_text())
    return {
        "address": str(payload.get("address") or ""),
        "rules": list(payload.get("rules") or []),
        "alerts": list(payload.get("alerts") or []),
        "hot": dict(payload.get("hot") or {}),
    }


def _local_save(payload: dict[str, Any]) -> None:
    LOCAL_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = LOCAL_PATH.with_name(LOCAL_PATH.name + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2))
    tmp.replace(LOCAL_PATH)


def _connect() -> Any:
    import psycopg

    url = _database_url()
    if not url:
        raise RuntimeError("DATABASE_URL is not set")
    return psycopg.connect(url, connect_timeout=8)


def _ensure_schema(conn: Any) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "create table if not exists schema_migrations (name text primary key, applied_at timestamptz not null default now())"
        )
        cur.execute("select name from schema_migrations")
        done = {row[0] for row in cur.fetchall()}
        files = sorted(path for path in MIGRATIONS.glob("*.sql"))
        for path in files:
            if path.name in done:
                continue
            for statement in path.read_text().split(";"):
                sql = statement.strip()
                if sql:
                    cur.execute(sql)
            cur.execute("insert into schema_migrations (name) values (%s)", (path.name,))
    conn.commit()


def _pg_load() -> dict[str, Any]:
    with _connect() as conn:
        _ensure_schema(conn)
        with conn.cursor() as cur:
            cur.execute("select address, rules, hot from alert_state where id = 1")
            row = cur.fetchone()
            cur.execute(
                "select id, rule_id, time_ms, ticker, message, value, threshold from alert_log order by time_ms asc"
            )
            alerts = [
                {
                    "id": item[0],
                    "rule_id": item[1],
                    "time_ms": int(item[2]),
                    "ticker": item[3],
                    "message": item[4],
                    "value": float(item[5]),
                    "threshold": float(item[6]),
                }
                for item in cur.fetchall()
            ]
    if row is None:
        return {"address": "", "rules": [], "alerts": alerts, "hot": {}}
    rules = row[1]
    if isinstance(rules, str):
        rules = json.loads(rules)
    hot = row[2]
    if isinstance(hot, str):
        hot = json.loads(hot)
    return {
        "address": str(row[0] or ""),
        "rules": list(rules or []),
        "alerts": alerts,
        "hot": dict(hot or {}),
    }


def _pg_save(payload: dict[str, Any]) -> None:
    with _connect() as conn:
        _ensure_schema(conn)
        with conn.cursor() as cur:
            cur.execute(
                """
                insert into alert_state (id, address, rules, hot)
                values (1, %s, %s::jsonb, %s::jsonb)
                on conflict (id) do update set address = excluded.address, rules = excluded.rules, hot = excluded.hot
                """,
                (payload["address"], json.dumps(payload["rules"]), json.dumps(payload["hot"])),
            )
            cur.execute("delete from alert_log")
            for alert in payload["alerts"]:
                cur.execute(
                    """
                    insert into alert_log (id, rule_id, time_ms, ticker, message, value, threshold)
                    values (%s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        alert["id"],
                        alert["rule_id"],
                        int(alert["time_ms"]),
                        alert["ticker"],
                        alert["message"],
                        float(alert["value"]),
                        float(alert["threshold"]),
                    ),
                )
        conn.commit()
