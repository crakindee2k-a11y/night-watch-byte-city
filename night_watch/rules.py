"""Deterministic compiler for Night Watch's spoken English rules."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from typing import Any


class CompilationError(ValueError):
    """The rule text is outside the published deterministic grammar."""


_MISSING = object()


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("’", "'").replace("‘", "'")).strip()


def _lower(text: str) -> str:
    return _clean(text).casefold()


# Published meanings, not code names, are the only names accepted by the
# compiler. Unrecognized meanings get stable missing-fact keys.
_ALIASES: dict[str, str] = {}


def _aliases(fact: str, *phrases: str) -> None:
    for phrase in phrases:
        _ALIASES[_lower(phrase)] = fact


# Event fields.
_aliases("event.type", "event type", "kind of event")
_aliases("event.amount", "amount", "transaction amount", "payment amount", "transfer amount")
_aliases("event.account_id", "source account", "customer account", "customer's account", "account belonging to the customer")
_aliases("event.customer.id", "customer id", "customer identifier")
_aliases("event.customer.segment", "customer segment", "customer's segment")
_aliases("event.customer.age_band", "customer age band", "customer's age band", "age band")
_aliases("event.customer.account_age_days", "days since the account was opened", "customer account age in days", "age of the customer's account in days")
_aliases("event.customer.last_active_days", "days since the customer was last active", "customer's days since last activity", "days since last activity")
_aliases("event.customer.avg_monthly_out", "average monthly outgoing amount", "customer's average monthly outgoing amount", "monthly average outgoing amount")
_aliases("event.customer.home_geo", "customer's usual city or district", "customer's home city", "customer's home location", "usual city or district")
_aliases("event.geo", "where this event was made", "event location", "location of this event", "city or district where this event happened")
_aliases("event.device_id", "device used for this event", "device used", "current device")
_aliases("event.rail", "transfer rail", "rail used for the transfer", "payment rail")
_aliases("event.memo", "transfer memo", "payment memo", "memo")
_aliases("event.counterparty.account_id", "payee account", "payee's account", "payee account identifier", "account of the payee")
_aliases("event.counterparty.bank", "payee bank", "payee's bank", "bank of the payee")
_aliases("event.counterparty.name", "payee name", "payee's name", "name of the payee")
_aliases("event.counterparty.first_seen", "date this customer first paid this payee", "date the customer first paid this payee", "first payment date to this payee")
_aliases("event.agent_id", "mfs agent", "cash-out agent", "agent who paid the cash out")
_aliases("event.card_id", "card used", "payment card")
_aliases("event.merchant.id", "merchant id", "merchant identifier")
_aliases("event.merchant.category", "merchant category", "what the merchant sells", "merchant's category")
_aliases("event.merchant.country", "merchant country", "country of the merchant")
_aliases("event.entry_mode", "card entry mode", "how the card was used", "entry mode")
_aliases("event.biller_category", "biller category", "kind of bill", "bill category")
_aliases("event.source", "salary source", "who paid the salary", "salary payer")
_aliases("event.source_country", "remittance source country", "country the remittance came from", "remittance country")
_aliases("event.success", "whether the login worked", "login success", "whether login succeeded")
_aliases("event.old_device_id", "device before the change", "old device", "previous device")
_aliases("event.new_device_id", "device after the change", "new device")
_aliases("event.method", "password reset method", "method used to reset the password", "reset method")
_aliases("event.beneficiary.account_id", "saved payee's account", "beneficiary account", "account saved as a payee")
_aliases("event.beneficiary.bank", "saved payee's bank", "beneficiary bank", "bank of the saved payee")
_aliases("event.beneficiary.name", "saved payee's name", "beneficiary name", "name of the saved payee")
_aliases("event.ref_seq", "sequence number of the earlier event", "sequence of the event the verdict is about", "earlier event's sequence number")
_aliases("event.verdict", "analyst verdict", "verdict on the earlier event", "analysts' verdict", "verdict on the earlier transaction")

# Built-ins.
_aliases("account.balance", "available balance", "available account balance", "remaining account balance", "what the customer could still spend")
_aliases("txn.hour", "hour in dhaka", "dhaka clock hour", "hour when the event happened in dhaka")
_aliases("txn.geo_is_home", "whether geo is exactly the customer's home geo", "whether the event location is the customer's home", "whether geo is the customer's home location", "whether the event was made at home")
_aliases("txn.amount_pct_of_monthly_avg", "amount as a percentage of the average monthly outgoing amount", "amount percentage of monthly average", "amount divided by the monthly outgoing average as a percentage")
_aliases("counterparty.is_new", "whether this payee is new", "whether the payee is new", "payee they have never paid before", "payee this customer has never paid before", "a payee they have never paid before")
_aliases("counterparty.first_seen_days", "days ago the customer first paid this payee", "days since the customer first paid this payee", "how many days ago this payee was first paid")
_aliases("counterparty.confirmed_fraud", "whether this payee is confirmed as a fraudster", "whether analysts confirmed this payee as fraud", "confirmed fraudulent payee")
_aliases("counterparty.mins_since_beneficiary_add", "minutes since this payee was added as a beneficiary", "minutes since the customer added this payee", "time since this payee was last added as a beneficiary")

# Feature aliases. The table's fixed-window wording is deliberately mirrored
# so a fresh paraphrase can still be linked by its distinctive measurement.
_aliases("f.agents_90m", "different agents among earlier mfs cash-outs", "number of different agents among cash-outs")
_aliases("f.bills_20m", "earlier bill payments", "number of earlier bill payments")
_aliases("f.card_30m", "earlier card payments", "number of earlier card payments")
_aliases("f.card_cnt_5m", "card payments in the 5 minutes before this event", "earlier card payments on this card")
_aliases("f.card_count_10m", "card payments in the 10 minutes before this event", "earlier card payments on the same card")
_aliases("f.card_max_120m", "largest card payment in the 120 minutes before this event", "largest earlier card payment")
_aliases("f.card_max_30m", "largest previous card payment in the 30 minutes before this event", "largest earlier card payment on this card")
_aliases("f.card_txn_15m", "card payments in the 15 minutes before this event", "number of card payments in the 15 minutes before this event")
_aliases("f.cash_count_60m", "cash-outs by this customer in the 60 minutes before this event", "earlier mfs cash-outs by this customer")
_aliases("f.cash_max_45m", "largest cash-out in the 45 minutes before this event", "largest earlier mfs cash-out")
_aliases("f.cashouts_10m", "cash-outs from this account in the 10 minutes before this event", "earlier mfs cash-outs from this account")
_aliases("f.cp_senders_30m", "different accounts sending to this payee in the 30 minutes before this event", "different senders to this payee")
_aliases("f.cust_amt_60m", "sum of transfer and login amounts for this customer in the 60 minutes before this event", "amount over earlier transfers or logins by this customer")
_aliases("f.dev_big_60m", "transfers or cash-outs of at least 10000 on this device in the 60 minutes before this event", "earlier large transfers or cash-outs on this device")
_aliases("f.dev_fail_30m", "failed logins on this device in the 30 minutes before this event", "earlier failed logins on this device")
_aliases("f.dev_people_60m", "different customers using this device in the 60 minutes before this event", "different customers using this device")
_aliases("f.devices_60m", "different devices used by this customer in the 60 minutes before this event", "different devices used by this customer")
_aliases("f.failed_25m", "failed logins by this customer in the 25 minutes before this event", "earlier failed logins by this customer")
_aliases("f.last_memo", "memo of the latest earlier transfer", "last transfer memo from this account")
_aliases("f.last_out_memo", "memo of the latest earlier outgoing payment", "last outgoing payment memo")
_aliases("f.last_reset_method", "method of the latest earlier password reset", "last password reset method")
_aliases("f.mins_since_device_change", "minutes since the latest device change", "minutes since this customer changed devices")
_aliases("f.mins_since_fail", "minutes since the latest failed login", "minutes since this customer last failed to log in")
_aliases("f.mins_since_login", "minutes since the latest successful login", "minutes since this customer last logged in successfully")
_aliases("f.mins_since_out", "minutes since the latest outgoing payment", "minutes since this account last sent an outgoing payment")
_aliases("f.mins_since_reset", "minutes since the latest password reset", "minutes since this customer last reset their password")
_aliases("f.mins_since_sim_swap", "minutes since the latest sim swap", "minutes since the customer's latest sim swap", "time since the latest sim card replacement")
_aliases("f.new_device", "new device from the latest device change", "device from the latest device change")
_aliases("f.out_cnt_60m", "outgoing payments in the 60 minutes before this event", "earlier outgoing payments")
_aliases("f.out_new_sum_90m", "sum of transfers to new payees in the 90 minutes before this event", "amount of earlier transfers to payees never paid before")
_aliases("f.out_sum_30m_inc", "sum of outgoing payments in the 30 minutes including this event", "amount of outgoing payments including this one")
_aliases("f.payers_60m", "different senders to this payee in the 60 minutes before this event")
_aliases("f.senders_15m", "different senders to this payee in the 15 minutes before this event", "number of senders to this payee in the 15 minutes including this event")
_aliases("f.senders_to_cp_60m", "different senders to this payee in the 60 minutes including this event", "number of senders to this payee in the 60 minutes including this event")
_aliases("f.small_card_10m", "card payments of at most 100 in the 10 minutes before this event", "earlier small card payments")
_aliases("f.tr_max_60m", "largest transfer in the 60 minutes before this event", "largest earlier transfer from this account")

for n in (20, 30, 45, 60):
    _aliases(f"f.failed_logins_{n}m", f"failed logins in the {n} minutes before this event", f"failed logins in the last {n} minutes", f"failed logins during the previous {n} minutes")
for n in (10, 15, 20, 25, 30):
    _aliases(f"f.out_count_{n}m", f"outgoing payments in the {n} minutes before this event", f"outgoing payments in the last {n} minutes", f"outgoing payments during the previous {n} minutes")
for n in (15, 30, 60, 90):
    _aliases(f"f.out_sum_{n}m", f"sum of outgoing payments in the {n} minutes before this event", f"total outgoing amount in the last {n} minutes")

_ALIAS_ITEMS = sorted(_ALIASES.items(), key=lambda item: len(item[0]), reverse=True)


class _ParseError(Exception):
    pass


def _parse_value(text: str) -> Any:
    value = _clean(text).rstrip(".,;: ")
    numeric = re.fullmatch(r"(-?\d+)(?:\s+(?:Taka|minutes?))?", value, re.I)
    if numeric:
        return int(numeric.group(1))
    if value.startswith('"'):
        if not re.fullmatch(r'"(?:[^"\\]|\\.)*"', value):
            raise _ParseError("malformed quoted value")
        try:
            return json.loads(value)
        except ValueError as exc:
            raise _ParseError("malformed quoted value") from exc
    if re.fullmatch(r"-?\d+", value):
        return int(value)
    low = value.casefold()
    if low == "true":
        return True
    if low == "false":
        return False
    if low == "null":
        return None
    enums = {
        "npsb": "NPSB", "sent by npsb": "NPSB", "beftn": "BEFTN", "sent by beftn": "BEFTN",
        "rtgs": "RTGS", "sent by rtgs": "RTGS", "internal": "INTERNAL", "sent internally": "INTERNAL",
        "student": "STUDENT", "student customers": "STUDENT", "salaried": "SALARIED", "salaried customers": "SALARIED",
        "business": "BUSINESS", "business customers": "BUSINESS", "elderly": "ELDERLY", "elderly customers": "ELDERLY",
        "expat family": "EXPAT_FAMILY", "expat families": "EXPAT_FAMILY", "general": "GENERAL", "general customers": "GENERAL",
        "18-25": "18-25", "aged 18 to 25": "18-25", "26-35": "26-35", "aged 26 to 35": "26-35",
        "36-45": "36-45", "aged 36 to 45": "36-45", "46-59": "46-59", "aged 46 to 59": "46-59",
        "60+": "60+", "aged 60 or more": "60+", "aged 60 and over": "60+",
        "online": "ONLINE", "online card payments": "ONLINE", "pos": "POS", "at a point of sale": "POS",
        "fraud": "FRAUD", "legit": "LEGIT", "login": "LOGIN", "device change": "DEVICE_CHANGE",
        "sim swap": "SIM_SWAP", "password reset": "PASSWORD_RESET", "beneficiary add": "BENEFICIARY_ADD",
        "transfer": "TRANSFER", "mfs cash-out": "MFS_CASHOUT", "card payment": "CARD_TXN", "bill payment": "BILL_PAY",
        "salary credit": "SALARY_CREDIT", "incoming remittance": "REMITTANCE_IN", "analyst verdict": "ANALYST_VERDICT",
    }
    if low in enums:
        return enums[low]
    raise _ParseError(f"unsupported value {text!r}")


def _parse_list(text: str) -> list[Any]:
    raw = _clean(text).rstrip(".,;: ")
    if re.fullmatch(r"(?:one of )?(?:an? )?empty list of values(?:, which is never true)?", raw, re.I):
        return []
    quoted = re.findall(r'"(?:[^"\\]|\\.)*"', raw)
    if quoted:
        if len("".join(quoted)) != len(re.sub(r"\s*(?:,|and)\s*", "", raw)):
            # Anything outside quoted list elements must be harmless list
            # punctuation, not an unrecognized value.
            rest = re.sub(r'"(?:[^"\\]|\\.)*"', "", raw)
            if re.sub(r"[\s,;:and]+", "", rest):
                raise _ParseError("malformed list")
        return [_parse_value(item) for item in quoted]
    parts = [part.strip() for part in re.split(r"\s*,\s*|\s+and\s+", raw) if part.strip()]
    if not parts:
        raise _ParseError("empty list")
    return [_parse_value(part) for part in parts]


def _fact_for_lhs(lhs: str) -> str | None:
    low = _lower(lhs).strip(" ,;:")
    if "payee" in low and ("never paid" in low or "new" in low or "not paid" in low):
        return "counterparty.is_new"
    if "payee" in low and ("confirmed" in low and "fraud" in low):
        return "counterparty.confirmed_fraud"
    if "sim swap" in low or "sim card" in low and ("replaced" in low or "swapped" in low):
        return "f.mins_since_sim_swap"
    # Thresholds described by a measurement rather than a direct alias.
    m = re.search(r"(failed (?:to )?log(?:in|ins)|failed login) .*?\b(\d+) minutes?\b", low)
    if m:
        n = int(m.group(2))
        if n in (20, 30, 45, 60):
            return f"f.failed_logins_{n}m"
    m = re.search(r"(?:outgoing payments?|outgoing transactions?).*?\b(\d+) minutes?\b", low)
    if m:
        n = int(m.group(1))
        if n in (10, 15, 20, 25, 30):
            return f"f.out_count_{n}m"
    m = re.search(r"(?:account|customer) (?:already )?(?:sent|made|completed|processed)\s+\d+\s+or more\s+outgoing payments?[^.]*?\b(\d+) minutes?\b", low)
    if m and int(m.group(1)) in (10, 15, 20, 25, 30):
        return f"f.out_count_{int(m.group(1))}m"
    normalized = re.sub(r"^(?:the|a|an)\s+", "", low)
    for alias, fact in _ALIAS_ITEMS:
        if normalized == alias or low == alias:
            return fact
    return "unknown." + hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _special_leaf(text: str) -> dict[str, Any] | None:
    low = _lower(text).strip(" ,;:")
    # Natural durations are a common way to name the minutes-since facts.
    match = re.fullmatch(r"(?:(?:the )?(?:customer's|their) )?(?:latest |most recent )?sim (?:card )?(?:swap|replacement)(?: was| happened| occurred)?\s+(\d+) minutes? ago(?:\s+(or less|or more))?", low)
    if match:
        return {"fact": "f.mins_since_sim_swap", "op": "lte" if match.group(2) != "or more" else "gte", "value": int(match.group(1))}
    match = re.fullmatch(r"(?:(?:the )?customer's|their) sim was swapped\s+(\d+) minutes? ago(?:\s+(or less|or more))?", low)
    if match:
        return {"fact": "f.mins_since_sim_swap", "op": "lte" if match.group(2) != "or more" else "gte", "value": int(match.group(1))}
    match = re.fullmatch(r"(?:last|latest) (failed login|successful login|login|password reset|device change|sim swap|outgoing payment)\s+(?:was|happened|occurred)\s+(\d+) minutes? ago\s+(or less|or more)", low)
    if match:
        fact = {
            "failed login": "f.mins_since_fail", "successful login": "f.mins_since_login", "login": "f.mins_since_login",
            "password reset": "f.mins_since_reset", "device change": "f.mins_since_device_change", "sim swap": "f.mins_since_sim_swap",
            "outgoing payment": "f.mins_since_out",
        }[match.group(1)]
        return {"fact": fact, "op": "lte" if match.group(3) == "or less" else "gte", "value": int(match.group(2))}
    # The examples use “has failed ... N or more times” and “sent N or more”.
    match = re.fullmatch(r"(?:(?:the )?customer has )?(?:failed to log in|failed logins?)\s+(\d+)\s+or more times?\s+in (?:the )?(\d+) minutes? before this event", low)
    if match and int(match.group(2)) in (20, 30, 45, 60):
        return {"fact": f"f.failed_logins_{int(match.group(2))}m", "op": "gte", "value": int(match.group(1))}
    match = re.fullmatch(r"(?:the )?account has already sent (\d+) or more outgoing payments? \([^)]*\) in the (\d+) minutes? before this one", low)
    if match and int(match.group(2)) in (10, 15, 20, 25, 30):
        return {"fact": f"f.out_count_{int(match.group(2))}m", "op": "gte", "value": int(match.group(1))}
    match = re.fullmatch(r"(?:this )?account (?:has )?already made at least (\d+) outgoing payments?(?: \([^)]*\))? in the (\d+) minutes? before this one", low)
    if match and int(match.group(2)) in (10, 15, 20, 25, 30):
        return {"fact": f"f.out_count_{int(match.group(2))}m", "op": "gte", "value": int(match.group(1))}
    if re.fullmatch(r"(?:it's|it is) a transfer to a payee (?:they have|this customer has) never paid before", low):
        return {"fact": "counterparty.is_new", "op": "eq", "value": True}
    if re.fullmatch(r"(?:a )?payee (?:they|this customer) have never paid before", low):
        return {"fact": "counterparty.is_new", "op": "eq", "value": True}
    if re.fullmatch(r"(?:it's|it is) a transfer to a payee (?:this customer has|they have) paid before", low):
        return {"fact": "counterparty.is_new", "op": "eq", "value": False}
    if re.fullmatch(r"(?:a )?payee (?:they|this customer) have paid before", low):
        return {"fact": "counterparty.is_new", "op": "eq", "value": False}
    if re.fullmatch(r"(?:whether )?(?:the )?login (?:failed|did not work|was unsuccessful)", low):
        return {"fact": "event.success", "op": "eq", "value": False}
    return None


def _comparison(text: str) -> tuple[str, str, str] | None:
    # Threshold phrase can appear as "is 50000 Taka or more"; recognize it
    # before generic equality consumes the "is".
    threshold = re.search(r"\s+(?:is\s+)?(-?\d+)(?:\s+(?:Taka|minutes?))?\s+(or more|or less)\b", text, re.I)
    if threshold:
        return text[:threshold.start()], "gte" if threshold.group(2).casefold() == "or more" else "lte", threshold.group(1)
    # Return lhs, operator, rhs. Long operators precede short ones.
    patterns = (
        (r"\s+contains any of these(?:,? ignoring case)?\s*:\s*", "contains_any"),
        (r"\s+is none of(?: these)?\s*:\s*", "not_in"),
        (r"\s+is not one of(?: these)?\s*:\s*", "not_in"),
        (r"\s+is one of(?: these)?(?:\s*:\s*|\s+)", "in"),
        (r"\s+is any of(?: these)?(?:\s*:\s*|\s+)", "in"),
        (r"\s+is greater than or equal to\s+", "gte"),
        (r"\s+is less than or equal to\s+", "lte"),
        (r"\s+is at least\s+", "gte"),
        (r"\s+is no less than\s+", "gte"),
        (r"\s+is at most\s+", "lte"),
        (r"\s+is no more than\s+", "lte"),
        (r"\s+is more than\s+", "gt"),
        (r"\s+is less than\s+", "lt"),
        (r"\s+is something other than\s+", "neq"),
        (r"\s+is not equal to\s+", "neq"),
        (r"\s+is different from\s+", "neq"),
        (r"\s+is equal to\s+", "eq"),
        (r"\s+equals?\s+", "eq"),
        (r"\s+is\s+", "eq"),
        (r"\s+was\s+", "eq"),
        (r"\s+were\s+", "eq"),
    )
    for pattern, op in patterns:
        match = re.search(pattern, text, re.I)
        if match:
            return text[:match.start()], op, text[match.end():]
    # “X 50000 or more / or less” is used for threshold phrases.
    match = re.search(r"\s+(-?\d+)\s+(or more|or less)\b", text, re.I)
    if match:
        return text[:match.start()], "gte" if match.group(2).casefold() == "or more" else "lte", match.group(1)
    return None


def _parse_leaf(text: str) -> dict[str, Any] | None:
    text = _clean(text).strip(" ,;:. ")
    if not text:
        return None
    special = _special_leaf(text)
    if special is not None:
        return special
    missing = re.match(r"^(.*?)\s+is missing or null$", text, re.I)
    if missing:
        fact = _fact_for_lhs(missing.group(1))
        if fact:
            return {"fact": fact, "op": "is_missing"}
    comparison = _comparison(text)
    if comparison:
        lhs, op, rhs = comparison
        fact = _fact_for_lhs(lhs)
        if fact is None:
            return None
        if op == "contains_any":
            value = _parse_list(rhs)
        elif op in {"in", "not_in"}:
            empty_list = re.fullmatch(r"one of an empty list of values, which is never true", rhs, re.I)
            value = [] if op == "in" and empty_list else _parse_list(rhs)
        else:
            value = _parse_value(rhs)
        return {"fact": fact, "op": op, "value": value}
    # Standalone booleans. These do not guess a fact from an arbitrary noun.
    low = _lower(text)
    if re.fullmatch(r"(?:the )?payee (?:is )?new", low):
        return {"fact": "counterparty.is_new", "op": "eq", "value": True}
    if re.fullmatch(r"(?:the )?payee is not new", low):
        return {"fact": "counterparty.is_new", "op": "eq", "value": False}
    if re.search(r"(?:login|event) (?:did not work|was unsuccessful|failed)$", low):
        return {"fact": "event.success", "op": "eq", "value": False}
    if re.search(r"(?:login|event) (?:worked|was successful|succeeded)$", low):
        return {"fact": "event.success", "op": "eq", "value": True}
    return None


def _split_top(text: str, connector: str) -> list[str]:
    """Split connector outside quotes and parentheses."""
    result: list[str] = []
    start = 0
    depth = 0
    quoted = False
    i = 0
    needle = connector.casefold()
    while i <= len(text) - len(needle):
        char = text[i]
        if char == '"':
            quoted = not quoted
        elif not quoted and char == "(":
            depth += 1
        elif not quoted and char == ")":
            depth = max(depth - 1, 0)
        if not quoted and depth == 0 and text[i:i + len(needle)].casefold() == needle:
            before = text[i - 1] if i else " "
            after = text[i + len(needle)] if i + len(needle) < len(text) else " "
            after_text = text[i + len(needle):].casefold()
            # “or more/less” is one comparison operator, never an any-group.
            threshold_tail = connector.strip() == "or" and re.match(r"(?:more|less)\b", after_text)
            comma_separator = connector == ","
            if not threshold_tail and (comma_separator or ((not before.isalnum() or connector.startswith(" ")) and (not after.isalnum() or connector.endswith(" ")))):
                result.append(text[start:i].strip(" ,;:"))
                start = i + len(needle)
                i = start
                continue
        i += 1
    if result:
        result.append(text[start:].strip(" ,;:"))
        return [item for item in result if item]
    return [text]


def _split_group_items(text: str) -> list[str]:
    parts = _split_top(text, ";")
    if len(parts) == 1:
        parts = _split_top(text, ", and ")
    if len(parts) == 1:
        parts = _split_top(text, ",")
    return [re.sub(r"^(?:and|or)\s+", "", part, flags=re.I) for part in parts]


def _balanced_outer(text: str) -> str:
    text = text.strip()
    if not (text.startswith("(") and text.endswith(")")):
        return text
    depth = 0
    quoted = False
    for index, char in enumerate(text):
        if char == '"':
            quoted = not quoted
        elif not quoted and char == "(":
            depth += 1
        elif not quoted and char == ")":
            depth -= 1
            if depth == 0 and index != len(text) - 1:
                return text
    return text[1:-1].strip()


def _parse_condition(text: str) -> dict[str, Any]:
    original = _clean(text).strip(" ,;:. ")
    text = _balanced_outer(original)
    low = _lower(text)
    if not text:
        raise _ParseError("empty condition")
    if re.search(r"all of an empty list of conditions.*always true", low):
        return {"all": []}
    if re.search(r"(?:any one|any) of an empty list of conditions.*never true", low):
        return {"any": []}
    for prefix in ("it is not the case that ", "it is not true that ", "not the case that "):
        if low.startswith(prefix):
            return {"not": _parse_condition(text[len(prefix):])}
    if low.startswith("not "):
        return {"not": _parse_condition(text[4:])}

    # Explicit groups. Strip contextual wording (“on top of both of those”)
    # before parsing the actual nested group.
    text = re.sub(r"^(?:on top of both of those|in addition to those|in addition|also)\s+", "", text, flags=re.I)
    low = _lower(text)
    group_prefix = None
    for prefix, kind in (("either ", "any"), ("both ", "all"), ("all of these: ", "all"), ("any one of these: ", "any"), ("any of these: ", "any")):
        if low.startswith(prefix):
            group_prefix = (prefix, kind)
            break
    if group_prefix:
        prefix, kind = group_prefix
        rest = text[len(prefix):]
        connector = " or " if kind == "any" else " and "
        parts = _split_top(rest, connector)
        if len(parts) == 1:
            parts = _split_group_items(rest)
        if not parts:
            return {kind: []}
        return {kind: [_parse_condition(part) for part in parts]}
    count_group = re.match(r"^(?:two|three|four|five|\d+) things?\s*(?:come together|are true|are met)?\s*:\s*(.*)$", text, re.I | re.S)
    if count_group:
        parts = _split_group_items(count_group.group(1))
        return {"all": [_parse_condition(part) for part in parts]}

    # Split boolean groups before trying a leaf. Otherwise an `is`/`was`
    # inside the first clause can make a later clause's fact look like the
    # whole condition. `_split_top` ignores quoted values and parentheses, so
    # the `or` in a spoken list of event types remains inside its leaf.
    parts = _split_top(text, " and ")
    if len(parts) > 1:
        return {"all": [_parse_condition(part) for part in parts]}
    parts = _split_top(text, " or ")
    if len(parts) > 1:
        return {"any": [_parse_condition(part) for part in parts]}
    leaf = _parse_leaf(text)
    if leaf is not None:
        return leaf
    # Spoken lists sometimes use “A, B, and C” without a group prefix. Only
    # accept comma splitting when every part independently parses.
    parts = _split_group_items(text)
    if len(parts) > 1:
        try:
            return {"all": [_parse_condition(part) for part in parts]}
        except _ParseError:
            pass
    raise _ParseError(f"unrecognized condition: {original!r}")


def _extract_outcome(text: str) -> tuple[dict[str, Any], bool, int]:
    normalized = _clean(text)
    unquoted = re.sub(r'"(?:[^"\\]|\\.)*"', lambda match: " " * len(match.group()), normalized)
    match = re.search(r"\b(approve|hold|decline)(?:\s+(?:it|this payment|the payment|the transaction))?\b", unquoted, re.I)
    if not match:
        raise _ParseError("missing decision")
    decision = match.group(1).upper()
    low = _lower(normalized)
    reason = None
    for phrase, code in (
        ("account takeover", "ACCOUNT_TAKEOVER"), ("mule activity", "MULE_ACTIVITY"),
        ("social engineering scam", "SOCIAL_ENGINEERING_SCAM"), ("card testing", "CARD_TESTING"),
        ("dormant reactivation", "DORMANT_REACTIVATION"), ("no fraud reason", "NONE"),
    ):
        if re.search(rf"\bas (?:an? )?{re.escape(phrase)}\b|\bwith {re.escape(phrase)}\b", low):
            reason = code
            break
    if reason is None:
        raise _ParseError("missing reason")
    freeze = bool(re.search(r"\bfreeze the account\b", low))
    if freeze and decision != "DECLINE":
        raise _ParseError("freeze is only valid on decline")
    stop = bool(re.search(r"(?:do not|don't|dont) check (?:any )?further rules", low))
    continue_ = bool(re.search(r"keep checking the rest|keep checking (?:the )?(?:remaining|other) rules|continue checking", low))
    if stop == continue_:
        raise _ParseError("missing or conflicting stop instruction")
    return {"decision": decision, "reason": reason, "freeze": freeze}, stop, match.start()


def _condition_text(text: str, outcome_start: int) -> str:
    normalized = _clean(text)
    low = normalized.casefold()
    marker_before = list(re.finditer(r"\b(?:if|when)\b", low[:outcome_start]))
    if marker_before:
        marker = marker_before[-1]
        then = re.search(r"\bthen\b", low[marker.end():])
        end = marker.end() + then.start() if then else outcome_start
        return normalized[marker.end():end].strip(" ,;:. ")
    marker = re.search(r"\bwhen\b", low[outcome_start:])
    if marker:
        start = outcome_start + marker.end()
        tail = normalized[start:]
        tail = re.split(r"\b(?:once that matches|once it matches|after it matches|when it matches)\b", tail, maxsplit=1, flags=re.I)[0]
        tail = re.split(r"\b(?:and )?(?:do not|don't|dont|keep checking|continue checking)\b", tail, maxsplit=1, flags=re.I)[0]
        return tail.strip(" ,;:. ")
    then = re.search(r"\bthen\b", low)
    if then:
        return normalized[:then.start()].strip(" ,;:. ")
    raise _ParseError("missing condition")


def compile_ruleset(ruleset: dict) -> dict:
    """Compile an English ruleset without network or model dependencies."""
    result = {"version": ruleset["version"], "default": ruleset["default"], "rules": []}
    ordered = sorted(ruleset["rules"], key=lambda item: (item["priority"], item["id"]))
    for source in ordered:
        rule = {"id": source["id"], "priority": source["priority"], "enabled": source["enabled"]}
        if not source["enabled"]:
            rule.update({"when": None, "then": None, "stop": None})
            result["rules"].append(rule)
            continue
        try:
            then, stop, outcome_start = _extract_outcome(source["text"])
            when = _parse_condition(_condition_text(source["text"], outcome_start))
        except _ParseError as exc:
            raise CompilationError(f"rule {source['id']!r}: {exc}") from exc
        rule.update({"when": when, "then": then, "stop": stop})
        result["rules"].append(rule)
    return result


def referenced_facts(compiled: dict) -> set[str]:
    """Return all leaves of all enabled rules, including rules after stops."""
    facts: set[str] = set()

    def visit(condition: dict) -> None:
        if "fact" in condition:
            facts.add(condition["fact"])
        elif "not" in condition:
            visit(condition["not"])
        else:
            for child in condition.get("all", condition.get("any", [])):
                visit(child)

    for rule in compiled["rules"]:
        if rule["enabled"] and rule["when"] is not None:
            visit(rule["when"])
    return facts


def _kind(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "number"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "other"


def _same(left: Any, right: Any) -> bool:
    return _kind(left) == _kind(right) and left == right


def _matches(condition: dict, values: dict) -> bool:
    if "all" in condition:
        return all(_matches(child, values) for child in condition["all"])
    if "any" in condition:
        return any(_matches(child, values) for child in condition["any"])
    if "not" in condition:
        return not _matches(condition["not"], values)
    fact = values.get(condition["fact"], _MISSING)
    op = condition["op"]
    if op == "is_missing":
        return fact is _MISSING or fact is None
    if fact is _MISSING or fact is None:
        return False
    target = condition.get("value")
    if op == "eq":
        return _same(fact, target)
    if op == "neq":
        # neq is still false for a type mismatch, per the strict operator rule.
        return _kind(fact) == _kind(target) and not _same(fact, target)
    if op in {"gt", "gte", "lt", "lte"}:
        if type(fact) is not int or type(target) is not int:
            return False
        return {"gt": fact > target, "gte": fact >= target, "lt": fact < target, "lte": fact <= target}[op]
    if op in {"in", "not_in"}:
        if not isinstance(target, list):
            return False
        present = any(_same(fact, item) for item in target)
        return present if op == "in" else not present
    if op == "contains_any":
        if not isinstance(fact, str) or not isinstance(target, list) or not all(isinstance(item, str) for item in target):
            return False
        haystack = unicodedata.normalize("NFC", fact).lower()
        return any(unicodedata.normalize("NFC", item).lower() in haystack for item in target)
    return False


def evaluate_rules(compiled: dict, values: dict) -> dict:
    """Evaluate rules in priority order.

    Among rules matched through the first matching stop, the strictest decision
    wins. Reasons come only from rules with that decision; matched rules retain
    evaluation order. Freeze follows any matched winning DECLINE rule.
    """
    matched: list[dict] = []
    for rule in compiled["rules"]:
        if not rule["enabled"] or rule["when"] is None:
            continue
        if _matches(rule["when"], values):
            matched.append(rule)
            if rule["stop"]:
                break
    if not matched:
        return {
            "decision": compiled["default"]["decision"],
            "reason_codes": [compiled["default"]["reason"]],
            "matched_rules": [],
            "freeze": False,
        }
    rank = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}
    winning_decision = max(matched, key=lambda rule: rank[rule["then"]["decision"]])["then"]["decision"]
    winning_rules = [rule for rule in matched if rule["then"]["decision"] == winning_decision]
    freeze = winning_decision == "DECLINE" and any(rule["then"]["freeze"] for rule in winning_rules)
    reason_codes = [rule["then"]["reason"] for rule in winning_rules]
    if any(reason != "NONE" for reason in reason_codes):
        reason_codes = [reason for reason in reason_codes if reason != "NONE"]
    elif reason_codes:
        reason_codes = ["NONE"]
    return {
        "decision": winning_decision,
        "reason_codes": reason_codes,
        "matched_rules": [rule["id"] for rule in matched],
        "freeze": freeze,
    }
