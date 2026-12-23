"""Price, spread, and margin threshold rules."""

from __future__ import annotations

import re
import time
import uuid
from typing import Any, Optional, TypedDict

from alerts.margin import MARGIN_VENUES, MarginBook, normalize_address, short_address
from alerts.prices import VENUES, PriceBook, resolve_key
from alerts.store import load as load_store
from alerts.store import save as save_store

_FIELDS = {"mark", "last", "mid", "usage"}
_OPS = {"above", "below"}
_KINDS = {"price", "spread", "margin"}
_MODES = {"any", "all"}
_MAX_RULES = 100
_ID_RE = re.compile(r"^[a-f0-9]{10}$")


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
    def __init__(self, book: PriceBook, margins: MarginBook) -> None:
        self.book = book
        self.margins = margins
        self.rules: list[Rule] = []
        self.alerts: list[Alert] = []
        self.address = ""
        self._hot: dict[str, bool] = {}

    async def load(self) -> None:
        payload = await load_store()
        self.rules = [_rule(row) for row in payload.get("rules") or []]
        raw_address = str(payload.get("address") or "")
        if raw_address:
            try:
                self.address = normalize_address(raw_address)
            except ValueError:
                self.address = ""
        else:
            self.address = ""
        self.alerts = [row for row in payload.get("alerts") or [] if isinstance(row, dict)]  # type: ignore[misc]
        raw_hot = payload.get("hot") or {}
        self._hot = {str(key): bool(value) for key, value in dict(raw_hot).items()}

    async def save(self) -> None:
        await save_store(
            self.address,
            [dict(rule) for rule in self.rules],
            [dict(alert) for alert in self.alerts],
            dict(self._hot),
        )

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

    async def watch(self, address: str) -> str:
        self.address = normalize_address(address)
        await self.save()
        return self.address

    def watched_addresses(self) -> list[str]:
        found: list[str] = []
        seen: set[str] = set()
        for address in [self.address, *[rule["address"] for rule in self.rules if rule["kind"] == "margin"]]:
            if address and address not in seen:
                seen.add(address)
                found.append(address)
        return found

    async def add(self, payload: dict[str, Any]) -> Rule:
        if len(self.rules) >= _MAX_RULES:
            raise ValueError("too many rules")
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
        await self.save()
        return rule

    async def remove(self, rule_id: str) -> None:
        before = len(self.rules)
        self.rules = [rule for rule in self.rules if rule["id"] != rule_id]
        if len(self.rules) == before:
            raise KeyError(rule_id)
        self._hot.pop(rule_id, None)
        await self.save()

    def export_rules(self) -> dict[str, Any]:
        return {"rules": [dict(rule) for rule in self.rules]}

    async def import_rules(self, payload: dict[str, Any], replace: bool = True) -> list[Rule]:
        rows = payload.get("rules")
        if not isinstance(rows, list):
            raise ValueError("import needs a rules list")
        if len(rows) > _MAX_RULES:
            raise ValueError("too many rules")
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
            if len(self.rules) + len(imported) > _MAX_RULES:
                raise ValueError("too many rules")
            self.rules.extend(imported)
        await self.save()
        return imported

    async def stop(self, rule_id: Optional[str] = None) -> None:
        found = False
        for rule in self.rules:
            if rule_id is None or rule["id"] == rule_id:
                rule["enabled"] = False
                self._hot[rule["id"]] = False
                found = True
        if rule_id is not None and not found:
            raise KeyError(rule_id)
        await self.save()

    async def activate(self, rule_id: Optional[str] = None) -> None:
        found = False
        for rule in self.rules:
            if rule_id is None or rule["id"] == rule_id:
                if not rule["enabled"]:
                    rule["enabled"] = True
                    self._hot[rule["id"]] = False
                found = True
        if rule_id is not None and not found:
            raise KeyError(rule_id)
        await self.save()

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


def _finite_threshold(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("threshold must be a finite number") from exc
    if number != number or abs(number) > 1e12:
        raise ValueError("threshold must be a finite number")
    return number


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
    ticker = str(payload.get("ticker") or "").strip()[:80]
    if kind == "margin":
        address = normalize_address(str(payload.get("address") or ticker))
        ticker = f"{short_address(address)} margin"
        field = "usage"
    elif not ticker:
        raise ValueError("ticker is required")
    raw_id = str(payload.get("id") or "")
    return {
        "id": raw_id if _ID_RE.match(raw_id) else uuid.uuid4().hex[:10],
        "ticker": ticker,
        "kind": kind,
        "venues": venues,
        "field": field,
        "op": op,
        "threshold": _finite_threshold(payload.get("threshold")),
        "mode": mode,
        "enabled": True if payload.get("enabled") is None else bool(payload.get("enabled")),
        "address": address,
    }
