"""Price, spread, and margin threshold rules."""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any, Optional, TypedDict

from src.alerts.margin import MARGIN_VENUES, MarginBook, normalize_address, short_address
from src.alerts.prices import VENUES, PriceBook, resolve_key
from src.paths import DATA_ROOT

STORE = DATA_ROOT / "alerts.json"
_FIELDS = {"mark", "last", "mid", "usage"}
_OPS = {"above", "below"}
_KINDS = {"price", "spread", "margin"}
_MODES = {"any", "all"}


class Rule(TypedDict):
    id: str
    ticker: str
    kind: str
    venues: list[str]
    field: str
    op: str
    threshold: float
    mode: str
    enabled: bool
    address: str


class Alert(TypedDict):
    id: str
    rule_id: str
    time_ms: int
    ticker: str
    message: str
    value: float
    threshold: float


class AlertEngine:
    def __init__(self, book: PriceBook, margins: MarginBook, path: Path = STORE) -> None:
        self.book = book
        self.margins = margins
        self.path = path
        self.rules: list[Rule] = []
        self.alerts: list[Alert] = []
        self.address = ""
        self._hot: dict[str, bool] = {}
        self.load()

    def load(self) -> None:
        if not self.path.is_file():
            return
        payload = json.loads(self.path.read_text())
        self.rules = [_rule(row) for row in payload.get("rules") or []]
        raw_address = str(payload.get("address") or "")
        if raw_address:
            try:
                self.address = normalize_address(raw_address)
            except ValueError:
                self.address = ""
        for rule in self.rules:
            rule["enabled"] = False
        self._hot = {}
        if self.rules or self.address:
            self.save()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps({"address": self.address, "rules": self.rules}, indent=2))
        tmp.replace(self.path)

    def snapshot(self) -> dict[str, Any]:
        error = "; ".join(part for part in (self.book.error, self.margins.error) if part)
        updated = max(self.book.updated_ms, self.margins.updated_ms)
        margin = self.margins.snapshot(self.address) if self.address else None
        return {
            "updated_ms": updated,
            "error": error,
            "address": self.address,
            "margin": margin,
            "rules": [self._rule_view(rule) for rule in self.rules],
            "alerts": self.alerts[-50:],
        }

    def watch(self, address: str) -> str:
        self.address = normalize_address(address)
        self.save()
        return self.address

    def watched_addresses(self) -> list[str]:
        found: list[str] = []
        seen: set[str] = set()
        for address in [self.address, *[rule["address"] for rule in self.rules if rule["kind"] == "margin"]]:
            if address and address not in seen:
                seen.add(address)
                found.append(address)
        return found

    def add(self, payload: dict[str, Any]) -> Rule:
        rule = _rule(payload)
        if rule["kind"] == "margin":
            if not self.address:
                self.address = rule["address"]
        else:
            key = resolve_key(self.book, rule["ticker"])
            if key is None:
                raise ValueError(f"Unknown ticker: {rule['ticker']}")
            rule["ticker"] = key
        self.rules.append(rule)
        self.save()
        return rule

    def remove(self, rule_id: str) -> None:
        before = len(self.rules)
        self.rules = [rule for rule in self.rules if rule["id"] != rule_id]
        if len(self.rules) == before:
            raise KeyError(rule_id)
        self._hot.pop(rule_id, None)
        self.save()

    def export_rules(self) -> dict[str, Any]:
        return {"rules": [dict(rule) for rule in self.rules]}

    def import_rules(self, payload: dict[str, Any], replace: bool = True) -> list[Rule]:
        rows = payload.get("rules")
        if not isinstance(rows, list):
            raise ValueError("import needs a rules list")
        imported: list[Rule] = []
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("each imported rule must be an object")
            rule = _rule(row)
            if rule["kind"] != "margin" and self.book.quotes:
                key = resolve_key(self.book, rule["ticker"])
                if key is None:
                    raise ValueError(f"Unknown ticker: {rule['ticker']}")
                rule["ticker"] = key
            if not replace:
                rule["id"] = uuid.uuid4().hex[:10]
            imported.append(rule)
        if replace:
            self.rules = imported
            self._hot = {}
        else:
            self.rules.extend(imported)
        self.save()
        return imported

    def stop(self, rule_id: Optional[str] = None) -> None:
        found = False
        for rule in self.rules:
            if rule_id is None or rule["id"] == rule_id:
                rule["enabled"] = False
                self._hot[rule["id"]] = False
                found = True
        if rule_id is not None and not found:
            raise KeyError(rule_id)
        self.save()

    def activate(self, rule_id: Optional[str] = None) -> None:
        found = False
        for rule in self.rules:
            if rule_id is None or rule["id"] == rule_id:
                if not rule["enabled"]:
                    rule["enabled"] = True
                    self._hot[rule["id"]] = False
                found = True
        if rule_id is not None and not found:
            raise KeyError(rule_id)
        self.save()

    def evaluate(self) -> list[Alert]:
        fired: list[Alert] = []
        for rule in self.rules:
            if not rule["enabled"]:
                self._hot[rule["id"]] = False
                continue
            hit, value, message = self._check(rule)
            was_hot = self._hot.get(rule["id"], False)
            self._hot[rule["id"]] = hit
            if hit and not was_hot and value is not None:
                alert: Alert = {
                    "id": uuid.uuid4().hex[:10],
                    "rule_id": rule["id"],
                    "time_ms": int(time.time() * 1000),
                    "ticker": rule["ticker"],
                    "message": message,
                    "value": value,
                    "threshold": rule["threshold"],
                }
                self.alerts.append(alert)
                fired.append(alert)
        self.alerts = self.alerts[-200:]
        return fired

    def _rule_view(self, rule: Rule) -> dict[str, Any]:
        hit, value, message = self._check(rule)
        view: dict[str, Any] = dict(rule)
        ringing = bool(rule["enabled"] and hit)
        view["hot"] = ringing
        view["value"] = value
        view["status"] = message if rule["enabled"] else "stopped"
        return view

    def _check(self, rule: Rule) -> tuple[bool, Optional[float], str]:
        if rule["kind"] == "spread":
            return self._spread(rule)
        if rule["kind"] == "margin":
            return self._margin(rule)
        return self._price(rule)

    def _price(self, rule: Rule) -> tuple[bool, Optional[float], str]:
        hits: list[tuple[str, float]] = []
        missing: list[str] = []
        for venue in rule["venues"]:
            price = self.book.price(rule["ticker"], venue, rule["field"])
            if price is None:
                missing.append(venue)
                continue
            if _crossed(price, rule["op"], rule["threshold"]):
                hits.append((venue, price))
        if rule["mode"] == "all":
            watched = [venue for venue in rule["venues"] if venue not in missing]
            ok = bool(watched) and len(hits) == len(watched) and not missing
            value = hits[0][1] if hits else None
        else:
            ok = bool(hits)
            value = hits[0][1] if hits else None
        if not hits and missing and len(missing) == len(rule["venues"]):
            return False, None, "waiting for prices"
        if ok and value is not None:
            names = ", ".join(venue for venue, _price in hits)
            return True, value, f"{names} {rule['field']} {value:.6g} {rule['op']} {rule['threshold']:.6g}"
        return False, value, "armed"

    def _spread(self, rule: Rule) -> tuple[bool, Optional[float], str]:
        first, second = rule["venues"][0], rule["venues"][1]
        left = self.book.price(rule["ticker"], first, rule["field"])
        right = self.book.price(rule["ticker"], second, rule["field"])
        if left is None or right is None:
            return False, None, "waiting for prices"
        mid = 0.5 * (left + right)
        if mid <= 0.0:
            return False, None, "waiting for prices"
        spread = (left - right) / mid * 1e4
        hit = _crossed(spread, rule["op"], rule["threshold"])
        message = f"{first}-{second} spread {spread:+.2f} bps"
        return hit, spread, message if hit else "armed"

    def _margin(self, rule: Rule) -> tuple[bool, Optional[float], str]:
        hits: list[tuple[str, float]] = []
        missing: list[str] = []
        errors: list[str] = []
        for venue in rule["venues"]:
            row = self.margins.get(rule["address"], venue)
            if row is None or row["usage_pct"] is None:
                missing.append(venue)
                if row is not None and row["error"]:
                    errors.append(f"{venue}: {row['error']}")
                continue
            usage = float(row["usage_pct"])
            if _crossed(usage, rule["op"], rule["threshold"]):
                hits.append((venue, usage))
        if rule["mode"] == "all":
            watched = [venue for venue in rule["venues"] if venue not in missing]
            ok = bool(watched) and len(hits) == len(watched) and not missing
            value = hits[0][1] if hits else None
        else:
            ok = bool(hits)
            value = max((usage for _venue, usage in hits), default=None)
        if not hits and missing and len(missing) == len(rule["venues"]):
            if errors:
                return False, None, "; ".join(errors)
            return False, None, "waiting for margin"
        if ok and value is not None:
            names = ", ".join(f"{venue} {usage:.2f}%" for venue, usage in hits)
            return True, value, f"{names} {rule['op']} {rule['threshold']:.4g}%"
        return False, value, "armed"


def _crossed(value: float, op: str, threshold: float) -> bool:
    if op == "above":
        return value >= threshold
    return value <= threshold


def _rule(payload: dict[str, Any]) -> Rule:
    kind = str(payload.get("kind") or "price")
    field = str(payload.get("field") or ("usage" if kind == "margin" else "mark"))
    op = str(payload.get("op") or "above")
    mode = str(payload.get("mode") or "any")
    allowed = MARGIN_VENUES if kind == "margin" else VENUES
    venues = [str(venue) for venue in payload.get("venues") or [] if str(venue) in allowed]
    if kind not in _KINDS:
        raise ValueError("kind must be price, spread, or margin")
    if field not in _FIELDS:
        raise ValueError("field must be mark, last, mid, or usage")
    if op not in _OPS:
        raise ValueError("op must be above or below")
    if mode not in _MODES:
        raise ValueError("mode must be any or all")
    if kind == "spread" and len(venues) != 2:
        raise ValueError("spread rules need two venues")
    if kind == "price" and not venues:
        raise ValueError("pick at least one venue")
    if kind == "margin" and not venues:
        raise ValueError("pick Hyperliquid and/or Lighter")
    address = ""
    ticker = str(payload.get("ticker") or "").strip()
    if kind == "margin":
        address = normalize_address(str(payload.get("address") or ticker))
        ticker = f"{short_address(address)} margin"
        field = "usage"
    elif not ticker:
        raise ValueError("ticker is required")
    return {
        "id": str(payload.get("id") or uuid.uuid4().hex[:10]),
        "ticker": ticker,
        "kind": kind,
        "venues": venues,
        "field": field,
        "op": op,
        "threshold": float(payload["threshold"]),
        "mode": mode,
        "enabled": bool(payload.get("enabled", True)),
        "address": address,
    }
