"""Thread-safe per-night Night Watch decision engine."""
from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from . import facts, rules


EVENT_FIELDS = {
    "ANALYST_VERDICT": {"ref_seq", "verdict"},
    "BENEFICIARY_ADD": {"customer", "beneficiary"},
    "BILL_PAY": {"customer", "account_id", "amount", "biller_category"},
    "CARD_TXN": {"customer", "account_id", "amount", "card_id", "merchant", "entry_mode"},
    "DEVICE_CHANGE": {"customer", "old_device_id", "new_device_id"},
    "LOGIN": {"customer", "device_id", "geo", "success"},
    "MFS_CASHOUT": {"customer", "account_id", "amount", "agent_id", "geo"},
    "PASSWORD_RESET": {"customer", "device_id", "method"},
    "REMITTANCE_IN": {"customer", "account_id", "amount", "source_country"},
    "RULES_UPDATE": {"rules"},
    "SALARY_CREDIT": {"customer", "account_id", "amount", "source"},
    "SESSION_END": set(),
    "SESSION_START": {"config"},
    "SIM_SWAP": {"customer"},
    "TRANSFER": {"customer", "account_id", "amount", "rail", "device_id", "geo", "counterparty"},
}
ENVELOPE_FIELDS = {"session_id", "seq", "type", "ts", "received_at"}
MONEY_TYPES = {"BILL_PAY", "CARD_TXN", "MFS_CASHOUT", "REMITTANCE_IN", "SALARY_CREDIT", "TRANSFER"}
INCOMING_TYPES = {"REMITTANCE_IN", "SALARY_CREDIT"}
OUTGOING_TYPES = MONEY_TYPES - INCOMING_TYPES


@dataclass
class Night:
    config: dict
    balances: dict[str, int]
    customer_accounts: dict[str, str]
    gap_timeout: float
    ruleset: dict | None
    fallback_default: dict = field(default_factory=lambda: {"decision": "APPROVE", "reason": "NONE"})
    next_seq: int = 2
    responses: dict[int, tuple[bytes, int, dict]] = field(default_factory=dict)
    pending: dict[int, bytes] = field(default_factory=dict)
    history: list[dict] = field(default_factory=list)
    frozen: set[str] = field(default_factory=set)
    holds: dict[int, dict] = field(default_factory=dict)
    held_per_hour: dict[str, int] = field(default_factory=dict)
    confirmed_fraud: set[str] = field(default_factory=set)
    gap_since: float | None = None
    condition: threading.Condition = field(default_factory=threading.Condition)


class NightWatch:
    def __init__(self):
        self._nights: dict[str, Night] = {}
        self._lock = threading.RLock()

    def handle_raw(self, body: bytes) -> tuple[int, dict]:
        try:
            event = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError, TypeError):
            return 400, {"error": "MALFORMED_JSON"}
        if not isinstance(event, dict):
            return 400, {"error": "MALFORMED_JSON"}
        return self.handle(event)

    def handle(self, event: Any) -> tuple[int, dict]:
        error = _validate(event)
        if error:
            return 400, {"error": error}
        raw = _canonical(event)
        session_id = event["session_id"]
        seq = event["seq"]

        if event["type"] == "SESSION_START":
            if seq != 1:
                return 409, {"error": "STALE_SEQ"}
            with self._lock:
                existing = self._nights.get(session_id)
                if existing is None:
                    config = event["config"]
                    accounts = {a["account_id"]: a["balance"] for a in config["accounts"]}
                    customers = {a["customer_id"]: a["account_id"] for a in config["accounts"]}
                    ruleset = None
                    start_status, start_body = 200, _ack()
                    try:
                        ruleset = rules.compile_ruleset(config["rules"])
                    except rules.CompilationError:
                        start_status, start_body = 422, {"error": "COMPILATION_FAILED"}
                    night = Night(
                        config,
                        accounts,
                        customers,
                        config["gap_timeout_ms"] / 1000,
                        ruleset,
                        fallback_default=config["rules"]["default"],
                        responses={1: (raw, start_status, start_body)},
                    )
                    self._nights[session_id] = night
                    return start_status, start_body
            return _duplicate_or_error(existing, seq, raw)

        with self._lock:
            night = self._nights.get(session_id)
        if night is None:
            return 400, {"error": "UNKNOWN_SESSION"}
        if "account_id" in event and event["account_id"] not in night.balances:
            return 400, {"error": "UNKNOWN_ACCOUNT"}
        if event["type"] in MONEY_TYPES:
            account_owner = night.customer_accounts.get(event["customer"]["id"])
            if account_owner != event["account_id"]:
                return 400, {"error": "INVALID_FIELD"}
        if event["type"] == "TRANSFER" and event["rail"] == "INTERNAL":
            recipient = event["counterparty"]["account_id"]
            if recipient not in night.balances or recipient == event["account_id"]:
                return 400, {"error": "UNKNOWN_ACCOUNT"}
        return self._ordered_handle(night, event, raw)

    def _ordered_handle(self, night: Night, event: dict, raw: bytes) -> tuple[int, dict]:
        seq = event["seq"]
        with night.condition:
            saved = night.responses.get(seq)
            if saved:
                if not _same_event(saved[0], raw):
                    return 409, {"error": "PAYLOAD_MISMATCH"}
                return saved[1], saved[2]
            pending = night.pending.get(seq)
            if pending is not None and not _same_event(pending, raw):
                return 409, {"error": "PAYLOAD_MISMATCH"}
            if seq < night.next_seq:
                return 409, {"error": "STALE_SEQ"}
            if pending is None:
                night.pending[seq] = raw
            while seq not in night.responses:
                if seq < night.next_seq:
                    night.pending.pop(seq, None)
                    return 409, {"error": "STALE_SEQ"}
                if seq == night.next_seq:
                    buffered_raw = night.pending.pop(seq)
                    current = self._decode_pending(buffered_raw)
                    status, body = self._process(night, current)
                    night.responses[seq] = (buffered_raw, status, body)
                    night.next_seq += 1
                    night.gap_since = None
                    night.condition.notify_all()
                    return status, body
                now = time.monotonic()
                if night.gap_since is None:
                    night.gap_since = now
                deadline = night.gap_since + night.gap_timeout
                remaining = deadline - now
                if remaining <= 0:
                    # Give up missing slots and process the earliest buffered event.
                    next_buffered = min(night.pending)
                    buffered_raw = night.pending.pop(next_buffered)
                    current = self._decode_pending(buffered_raw)
                    status, body = self._process(night, current)
                    night.responses[next_buffered] = (buffered_raw, status, body)
                    night.next_seq = next_buffered + 1
                    night.gap_since = None
                    night.condition.notify_all()
                    continue
                night.condition.wait(remaining)
            saved = night.responses[seq]
            if not _same_event(saved[0], raw):
                return 409, {"error": "PAYLOAD_MISMATCH"}
            return saved[1], saved[2]

    @staticmethod
    def _decode_pending(raw: bytes) -> dict:
        return json.loads(raw)

    def _process(self, night: Night, event: dict) -> tuple[int, dict]:
        typ = event["type"]
        if typ == "RULES_UPDATE":
            try:
                night.ruleset = rules.compile_ruleset(event["rules"])
                result = _ack()
                night.history.append(event)
                return 200, result
            except rules.CompilationError:
                night.history.append(event)
                return 422, {"error": "COMPILATION_FAILED"}
        if typ == "SESSION_END":
            night.history.append(event)
            return 200, _ack()
        if typ == "ANALYST_VERDICT":
            self._verdict(night, event)
            night.history.append(event)
            return 200, _ack()
        if typ not in MONEY_TYPES:
            night.history.append(event)
            return 200, _ack()

        account_id = event["account_id"]
        amount = event["amount"]
        if typ in INCOMING_TYPES:
            night.balances[account_id] += amount
            response = _money_response("APPROVE", ["NONE"], [], [], night.balances[account_id], {},
                                       f"Approved {amount} Taka credit.")
            night.history.append(event)
            return 200, response

        available = night.balances[account_id]
        if account_id in night.frozen:
            response = _money_response("DECLINE", ["ACCOUNT_FROZEN"], [], [], available, {},
                                       "Declined because account is frozen.")
        elif available < amount:
            response = _money_response("DECLINE", ["INSUFFICIENT_FUNDS"], [], [], available, {},
                                       "Declined because available balance is insufficient.")
        else:
            response = self._evaluate_money(night, event, available)
        decision = response["decision"]
        if decision in {"APPROVE", "HOLD"}:
            night.balances[account_id] -= amount
        if decision == "HOLD":
            ts = _timestamp(event["ts"])
            hour = ts.strftime("%Y-%m-%dT%H")
            night.held_per_hour[hour] = night.held_per_hour.get(hour, 0) + 1
            night.holds[event["seq"]] = {"event": event, "amount": amount, "account_id": account_id,
                                          "open": True, "hour": hour}
        elif decision == "DECLINE" and any(a["type"] == "FREEZE" for a in response["actions"]):
            night.frozen.add(account_id)
        if typ == "TRANSFER" and event["rail"] == "INTERNAL" and decision == "APPROVE":
            night.balances[event["counterparty"]["account_id"]] += amount
        response["balance_after"] = night.balances[account_id]
        night.history.append(event)
        return 200, response

    def _evaluate_money(self, night: Night, event: dict, available: int) -> dict:
        compiled = night.ruleset
        if compiled is None:
            default = night.fallback_default
            evaluated = {"decision": default["decision"], "reason_codes": [default["reason"]],
                         "matched_rules": [], "freeze": False}
            used = set()
        else:
            names = rules.referenced_facts(compiled)
            values = {name: facts.get_fact(name, event, night.history, night.balances,
                                           night.confirmed_fraud) for name in names}
            evaluated = rules.evaluate_rules(compiled, values)
            used = {name for name in names if not name.startswith("event.")}
        codes = evaluated["reason_codes"]
        matched = evaluated["matched_rules"]
        decision = evaluated["decision"]
        actions: list[dict] = []
        if decision == "HOLD":
            ts = _timestamp(event["ts"])
            hour = ts.strftime("%Y-%m-%dT%H")
            if night.held_per_hour.get(hour, 0) >= night.config["hold_capacity_per_hour"]:
                decision, codes = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
        if decision == "DECLINE" and evaluated["freeze"]:
            actions = [{"type": "FREEZE", "account_id": event["account_id"]}]
        current_values = {name: facts.get_fact(name, event, night.history, night.balances,
                                               night.confirmed_fraud) for name in used}
        explanation = f"{decision} by {', '.join(matched) if matched else 'default'} ({', '.join(codes)})."
        rendered = ", ".join(f"{k}={v!r}" for k, v in current_values.items())
        if rendered:
            explanation += f" Facts: {rendered}."
        return _money_response(decision, codes, matched, actions, available, current_values, explanation)

    @staticmethod
    def _verdict(night: Night, event: dict) -> None:
        held = night.holds.get(event["ref_seq"])
        if held and held["open"]:
            held["open"] = False
            if event["verdict"] == "FRAUD":
                night.balances[held["account_id"]] += held["amount"]
            elif held["event"]["type"] == "TRANSFER" and held["event"]["rail"] == "INTERNAL":
                recipient = held["event"]["counterparty"]["account_id"]
                night.balances[recipient] += held["amount"]
        if event["verdict"] == "FRAUD":
            prior = next((e for e in night.history if e.get("seq") == event["ref_seq"]), None)
            if prior and prior.get("type") == "TRANSFER":
                night.confirmed_fraud.add(prior["counterparty"]["account_id"])


def _validate(event: Any) -> str | None:
    if not isinstance(event, dict):
        return "MALFORMED_JSON"
    for key in ENVELOPE_FIELDS:
        if key not in event or event[key] is None:
            return "MISSING_FIELD"
    if not isinstance(event["session_id"], str) or not event["session_id"]:
        return "INVALID_FIELD"
    if type(event["seq"]) is not int or event["seq"] < 1:
        return "INVALID_FIELD"
    if not isinstance(event["type"], str):
        return "INVALID_FIELD"
    typ = event["type"]
    if typ not in EVENT_FIELDS:
        return "UNKNOWN_TYPE"
    for key in ("ts", "received_at"):
        try:
            _timestamp(event[key])
        except (ValueError, TypeError, AttributeError):
            return "INVALID_FIELD"
    required = EVENT_FIELDS[typ] | ENVELOPE_FIELDS
    if any(key not in event or event[key] is None for key in required):
        return "MISSING_FIELD"
    if typ == "MFS_CASHOUT" and event.get("memo") is None:
        pass
    if typ == "TRANSFER" and event.get("memo") is None:
        pass
    if "customer" in required:
        customer = event["customer"]
        if not isinstance(customer, dict):
            return "INVALID_FIELD"
        for key in ("id", "segment", "age_band", "account_age_days", "last_active_days", "avg_monthly_out", "home_geo"):
            if key not in customer or customer[key] is None:
                return "MISSING_FIELD"
        if not all(isinstance(customer[k], str) for k in ("id", "segment", "age_band", "home_geo")):
            return "INVALID_FIELD"
        if customer["segment"] not in {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"} or customer["age_band"] not in {"18-25", "26-35", "36-45", "46-59", "60+"}:
            return "INVALID_FIELD"
        for key in ("account_age_days", "last_active_days", "avg_monthly_out"):
            if type(customer[key]) is not int or customer[key] < 0:
                return "INVALID_FIELD"
    string_fields = {
        "BILL_PAY": ("biller_category",),
        "CARD_TXN": ("card_id",),
        "DEVICE_CHANGE": ("old_device_id", "new_device_id"),
        "LOGIN": ("device_id", "geo"),
        "MFS_CASHOUT": ("agent_id", "geo"),
        "PASSWORD_RESET": ("device_id", "method"),
        "REMITTANCE_IN": ("source_country",),
        "SALARY_CREDIT": ("source",),
        "SIM_SWAP": (),
        "TRANSFER": ("device_id", "geo"),
    }.get(typ, ())
    if any(not isinstance(event.get(key), str) for key in string_fields):
        return "INVALID_FIELD"
    if "memo" in event and event["memo"] is not None and not isinstance(event["memo"], str):
        return "INVALID_FIELD"
    if typ in MONEY_TYPES:
        if not isinstance(event["account_id"], str) or type(event["amount"]) is not int or event["amount"] <= 0:
            return "INVALID_FIELD"
    if typ == "TRANSFER":
        if not isinstance(event["rail"], str) or event["rail"] not in {"NPSB", "BEFTN", "RTGS", "INTERNAL"}:
            return "INVALID_FIELD"
        cp = event["counterparty"]
        if not isinstance(cp, dict) or any(k not in cp for k in ("account_id", "bank", "name", "first_seen")):
            return "MISSING_FIELD"
        if not all(isinstance(cp[k], str) for k in ("account_id", "bank", "name")):
            return "INVALID_FIELD"
        if cp["first_seen"] is not None:
            if not isinstance(cp["first_seen"], str):
                return "INVALID_FIELD"
            try:
                parsed_first_seen = date.fromisoformat(cp["first_seen"])
            except ValueError:
                return "INVALID_FIELD"
            if parsed_first_seen.isoformat() != cp["first_seen"]:
                return "INVALID_FIELD"
    if typ == "CARD_TXN":
        if not isinstance(event["entry_mode"], str) or event["entry_mode"] not in {"ONLINE", "POS"} or not _block(event["merchant"], ("id", "category", "country")):
            return "INVALID_FIELD"
    if typ == "BENEFICIARY_ADD" and not _block(event["beneficiary"], ("account_id", "bank", "name")):
        return "INVALID_FIELD"
    if typ == "LOGIN" and type(event["success"]) is not bool:
        return "INVALID_FIELD"
    if typ == "ANALYST_VERDICT" and (type(event["ref_seq"]) is not int or event["ref_seq"] < 1 or not isinstance(event["verdict"], str) or event["verdict"] not in {"FRAUD", "LEGIT"}):
        return "INVALID_FIELD"
    if typ == "SESSION_START":
        cfg = event["config"]
        if not isinstance(cfg, dict):
            return "INVALID_FIELD"
        for key in ("night_start", "night_end", "hold_capacity_per_hour", "gap_timeout_ms", "accounts", "rules"):
            if key not in cfg or cfg[key] is None:
                return "MISSING_FIELD"
        if type(cfg["hold_capacity_per_hour"]) is not int or cfg["hold_capacity_per_hour"] < 0 or type(cfg["gap_timeout_ms"]) is not int or cfg["gap_timeout_ms"] <= 0 or not isinstance(cfg["accounts"], list) or not isinstance(cfg["rules"], dict):
            return "INVALID_FIELD"
        try:
            _timestamp(cfg["night_start"]); _timestamp(cfg["night_end"])
        except (ValueError, TypeError, AttributeError):
            return "INVALID_FIELD"
        seen = set()
        for account in cfg["accounts"]:
            if not isinstance(account, dict) or any(k not in account for k in ("account_id", "customer_id", "balance")):
                return "MISSING_FIELD"
            if not isinstance(account["account_id"], str) or not isinstance(account["customer_id"], str) or type(account["balance"]) is not int or account["balance"] < 0 or account["account_id"] in seen:
                return "INVALID_FIELD"
            seen.add(account["account_id"])
    return None


def _block(value: Any, keys: tuple[str, ...]) -> bool:
    return isinstance(value, dict) and all(k in value and isinstance(value[k], str) for k in keys)


def _timestamp(value: Any) -> datetime:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+06:00", value):
        raise ValueError("timestamp must be whole seconds with +06:00 offset")
    return datetime.fromisoformat(value)


def _canonical(event: dict) -> bytes:
    return json.dumps(event, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def _same_event(first: bytes, second: bytes) -> bool:
    first_event = json.loads(first)
    second_event = json.loads(second)
    first_event.pop("received_at", None)
    second_event.pop("received_at", None)
    return _canonical(first_event) == _canonical(second_event)


def _ack() -> dict:
    return {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}


def _money_response(decision: str, codes: list[str], matched: list[str], actions: list[dict],
                    balance: int, used: dict, explanation: str) -> dict:
    return {"decision": decision, "reason_codes": codes, "matched_rules": matched,
            "actions": actions, "balance_after": balance, "facts": used,
            "explanation": explanation}


def _duplicate_or_error(night: Night, seq: int, raw: bytes) -> tuple[int, dict]:
    with night.condition:
        saved = night.responses.get(seq)
        if saved:
            return (saved[1], saved[2]) if _same_event(saved[0], raw) else (409, {"error": "PAYLOAD_MISMATCH"})
        return 409, {"error": "STALE_SEQ" if seq < night.next_seq else "PAYLOAD_MISMATCH"}
