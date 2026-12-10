"""Built-in Night Watch facts and history-derived features."""
from __future__ import annotations

from datetime import date, datetime
import re
from typing import Any, Iterable


MONEY_OUT = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
MONEY_TYPES = MONEY_OUT | {"SALARY_CREDIT", "REMITTANCE_IN"}


def get_fact(name: str, event: dict, history: list[dict], balances: dict[str, int],
             confirmed_fraud: set[str]) -> object:
    """Return a keyword value, or None when missing, inapplicable, or unsupported."""
    if name.startswith("event."):
        return _event_field(event, name[6:])

    typ = event.get("type")
    if name == "account.balance":
        account_id = event.get("account_id")
        balance = balances.get(account_id) if isinstance(account_id, str) else None
        return balance if typ in MONEY_OUT and type(balance) is int else None
    if name == "txn.hour":
        if typ not in MONEY_OUT:
            return None
        timestamp = _timestamp(event.get("ts"))
        return timestamp.hour if timestamp else None
    if name == "txn.geo_is_home":
        if typ not in MONEY_OUT or "geo" not in event:
            return None
        geo = event.get("geo")
        home = _path(event, "customer.home_geo")
        if geo is None or home is None:
            return None
        return geo == home
    if name == "txn.amount_pct_of_monthly_avg":
        if typ not in MONEY_OUT:
            return None
        amount = event.get("amount")
        average = _path(event, "customer.avg_monthly_out")
        if type(amount) is not int or type(average) is not int:
            return None
        return amount * 100 // max(1, average)
    if name.startswith("counterparty."):
        return _counterparty_fact(name, event, history, confirmed_fraud)
    if name.startswith("f."):
        return _feature(name, event, history)
    return None


def get_facts(names: Iterable[str], event: dict, history: list[dict],
              balances: dict[str, int], confirmed_fraud: set[str]) -> dict[str, object]:
    """Build response facts, excluding event fields per the API response contract."""
    return {
        name: get_fact(name, event, history, balances, confirmed_fraud)
        for name in names if not name.startswith("event.")
    }


def _path(value: Any, path: str) -> Any:
    current = value
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
        if current is None:
            return None
    return current


def _event_field(event: dict, path: str) -> Any:
    return _path(event, path)


def _timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+06:00", value
    ):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _counterparty_fact(name: str, event: dict, history: list[dict],
                       confirmed_fraud: set[str]) -> object:
    if event.get("type") != "TRANSFER":
        return None
    cp = event.get("counterparty")
    if not isinstance(cp, dict):
        return None
    first_seen = cp.get("first_seen")
    if name == "counterparty.is_new":
        return first_seen is None
    if name == "counterparty.first_seen_days":
        if first_seen is None or not isinstance(first_seen, str):
            return None
        try:
            seen_date = date.fromisoformat(first_seen)
        except ValueError:
            return None
        if seen_date.isoformat() != first_seen:
            return None
        timestamp = _timestamp(event.get("ts"))
        return (timestamp.date() - seen_date).days if timestamp else None
    if name == "counterparty.confirmed_fraud":
        return cp.get("account_id") in confirmed_fraud
    if name == "counterparty.mins_since_beneficiary_add":
        account_id = cp.get("account_id")
        customer_id = _path(event, "customer.id")
        if account_id is None or customer_id is None:
            return None
        match = _latest(
            history,
            lambda old: old.get("type") == "BENEFICIARY_ADD"
            and _path(old, "customer.id") == customer_id
            and _path(old, "beneficiary.account_id") == account_id,
        )
        return _minutes_since(event, match) if match else None
    return None


def _feature(name: str, event: dict, history: list[dict]) -> object:
    if name in {"f.last_memo", "f.last_out_memo", "f.last_reset_method", "f.new_device"}:
        return _latest_value(name, event, history)
    if name in {
        "f.mins_since_device_change", "f.mins_since_fail", "f.mins_since_login",
        "f.mins_since_out", "f.mins_since_reset", "f.mins_since_sim_swap",
    }:
        return _minutes_feature(name, event, history)

    spec = _count_spec(name)
    if spec is not None:
        event_types, key_path, current_path, window, includes_current, predicate, distinct_path = spec
        return _count_feature(event, history, event_types, key_path, current_path, window,
                              includes_current, predicate, distinct_path)

    spec = _sum_spec(name)
    if spec is not None:
        event_types, key_path, window, includes_current, predicate = spec
        return _sum_feature(event, history, event_types, key_path, window,
                            includes_current, predicate)

    spec = _max_spec(name)
    if spec is not None:
        event_types, key_path, window, includes_current = spec
        if _path(event, key_path) is None:
            return None
        values = _matching_history(event, history, event_types, key_path, window, includes_current)
        amounts = [item.get("amount") for item in values if type(item.get("amount")) is int]
        return max(amounts) if amounts else None
    return None


def _count_spec(name: str) -> tuple | None:
    # event types, shared key, key on current event, minutes, include current, filter, distinct value
    exact = {
        "f.agents_90m": ({"MFS_CASHOUT"}, "account_id", "account_id", 90, True, None, "agent_id"),
        "f.bills_20m": ({"BILL_PAY"}, "account_id", "account_id", 20, False, None, None),
        "f.card_30m": ({"CARD_TXN"}, "card_id", "card_id", 30, False, None, None),
        "f.card_cnt_5m": ({"CARD_TXN"}, "card_id", "card_id", 5, False, None, None),
        "f.card_count_10m": ({"CARD_TXN"}, "card_id", "card_id", 10, False, None, None),
        "f.card_txn_15m": ({"CARD_TXN"}, "card_id", "card_id", 15, False, None, None),
        "f.cash_count_60m": ({"MFS_CASHOUT"}, "customer.id", "customer.id", 60, False, None, None),
        "f.cashouts_10m": ({"MFS_CASHOUT"}, "account_id", "account_id", 10, False, None, None),
        "f.cp_senders_30m": ({"TRANSFER"}, "counterparty.account_id", "counterparty.account_id", 30, True, None, "account_id"),
        "f.dev_big_60m": ({"TRANSFER", "MFS_CASHOUT"}, "device_id", "device_id", 60, False, "big_amount", None),
        "f.dev_fail_30m": ({"LOGIN"}, "device_id", "device_id", 30, False, "failed_login", None),
        "f.dev_people_60m": ({"LOGIN", "TRANSFER"}, "device_id", "device_id", 60, False, None, "customer.id"),
        "f.devices_60m": ({"LOGIN"}, "customer.id", "customer.id", 60, False, None, "device_id"),
        "f.failed_25m": ({"LOGIN"}, "customer.id", "customer.id", 25, False, "failed_login", None),
        "f.last": None,
        "f.out_cnt_60m": (MONEY_OUT, "account_id", "account_id", 60, False, None, None),
        "f.payers_60m": ({"TRANSFER"}, "counterparty.account_id", "counterparty.account_id", 60, False, None, "account_id"),
        "f.senders_15m": ({"TRANSFER"}, "counterparty.account_id", "counterparty.account_id", 15, True, None, "account_id"),
        "f.senders_to_cp_60m": ({"TRANSFER"}, "counterparty.account_id", "counterparty.account_id", 60, True, None, "account_id"),
        "f.small_card_10m": ({"CARD_TXN"}, "card_id", "card_id", 10, False, "small_card", None),
    }
    if name in exact:
        return exact[name]
    for prefix, event_types, key_path, current_path, windows in (
        ("f.failed_logins_", {"LOGIN"}, "customer.id", "customer.id", {20, 30, 45, 60}),
        ("f.out_count_", MONEY_OUT, "account_id", "account_id", {10, 15, 20, 25, 30}),
    ):
        window = _window(name, prefix, windows)
        if window is not None:
            return event_types, key_path, current_path, window, False, "failed_login" if prefix.startswith("f.failed") else None, None
    return None


def _sum_spec(name: str) -> tuple | None:
    if name == "f.cust_amt_60m":
        return {"TRANSFER", "LOGIN"}, "customer.id", 60, False, "has_amount"
    if name == "f.out_new_sum_90m":
        return {"TRANSFER"}, "account_id", 90, False, "new_counterparty"
    if name == "f.out_sum_30m_inc":
        return MONEY_OUT, "account_id", 30, True, "has_amount"
    window = _window(name, "f.out_sum_", {15, 30, 60, 90})
    if window is not None:
        return MONEY_OUT, "account_id", window, False, "has_amount"
    return None


def _max_spec(name: str) -> tuple | None:
    return {
        "f.card_max_120m": ({"CARD_TXN"}, "card_id", 120, True),
        "f.card_max_30m": ({"CARD_TXN"}, "card_id", 30, False),
        "f.cash_max_45m": ({"MFS_CASHOUT"}, "account_id", 45, False),
        "f.tr_max_60m": ({"TRANSFER"}, "account_id", 60, False),
    }.get(name)


def _window(name: str, prefix: str, allowed: set[int]) -> int | None:
    match = re.fullmatch(re.escape(prefix) + r"(\d+)m", name)
    if not match:
        return None
    window = int(match.group(1))
    return window if window in allowed else None


def _count_feature(event: dict, history: list[dict], event_types: set[str], key_path: str,
                   current_path: str, window: int, includes_current: bool,
                   predicate: str | None, distinct_path: str | None) -> int | None:
    key = _path(event, current_path)
    if key is None:
        return None
    selected = _matching_history(event, history, event_types, key_path, window, includes_current)
    selected = [old for old in selected if _predicate(predicate, old)]
    if distinct_path is not None:
        values = [_path(old, distinct_path) for old in selected]
        return len({_typed_key(value) for value in values if value is not None})
    return len(selected)


def _sum_feature(event: dict, history: list[dict], event_types: set[str], key_path: str,
                 window: int, includes_current: bool, predicate: str) -> int | None:
    if _path(event, key_path) is None:
        return None
    selected = _matching_history(event, history, event_types, key_path, window, includes_current)
    amounts = [old.get("amount") for old in selected
               if _predicate(predicate, old) and type(old.get("amount")) is int]
    return sum(amounts)


def _matching_history(event: dict, history: list[dict], event_types: set[str], key_path: str,
                       window: int, includes_current: bool) -> list[dict]:
    current_key = _path(event, key_path)
    current_ts = _timestamp(event.get("ts"))
    if current_key is None or current_ts is None:
        return []
    start = current_ts.timestamp() - window * 60
    end = current_ts.timestamp()
    selected = [old for old in history
                if old.get("type") in event_types
                and _same_value(_path(old, key_path), current_key)
                and _within_window(old, start, end)]
    if includes_current and event.get("type") in event_types and _same_value(
        _path(event, key_path), current_key
    ):
        selected.append(event)
    return selected


def _within_window(event: dict, start: float, end: float) -> bool:
    timestamp = _timestamp(event.get("ts"))
    if timestamp is None:
        return False
    epoch = timestamp.timestamp()
    return start <= epoch <= end


def _same_value(left: Any, right: Any) -> bool:
    return type(left) is type(right) and left == right


def _typed_key(value: Any) -> Any:
    """Return a hashable, JSON-type-sensitive key for distinct feature values."""
    if isinstance(value, list):
        return (list, tuple(_typed_key(item) for item in value))
    if isinstance(value, dict):
        return (dict, tuple(sorted((key, _typed_key(item)) for key, item in value.items())))
    try:
        hash(value)
    except TypeError:
        return (type(value), repr(value))
    return type(value), value


def _predicate(predicate: str | None, event: dict) -> bool:
    if predicate is None:
        return True
    if predicate == "failed_login":
        return event.get("success") is False
    if predicate == "successful_login":
        return event.get("success") is True
    if predicate == "big_amount":
        amount = event.get("amount")
        return type(amount) is int and amount >= 10_000
    if predicate == "small_card":
        amount = event.get("amount")
        return type(amount) is int and amount <= 100
    if predicate == "has_amount":
        return type(event.get("amount")) is int
    if predicate == "new_counterparty":
        return _path(event, "counterparty.first_seen") is None
    return False


def _latest_value(name: str, event: dict, history: list[dict]) -> object:
    if name == "f.last_memo":
        event_types, key_path, value_path = {"TRANSFER"}, "account_id", "memo"
    elif name == "f.last_out_memo":
        event_types, key_path, value_path = {"TRANSFER", "MFS_CASHOUT"}, "account_id", "memo"
    elif name == "f.last_reset_method":
        event_types, key_path, value_path = {"PASSWORD_RESET"}, "customer.id", "method"
    elif name == "f.new_device":
        event_types, key_path, value_path = {"DEVICE_CHANGE"}, "customer.id", "new_device_id"
    else:
        return None
    key = _path(event, key_path)
    if key is None:
        return None
    latest = _latest(history, lambda old: old.get("type") in event_types
                     and _same_value(_path(old, key_path), key))
    return _path(latest, value_path) if latest else None


def _minutes_feature(name: str, event: dict, history: list[dict]) -> int | None:
    if name == "f.mins_since_device_change":
        event_types, key_path, predicate = {"DEVICE_CHANGE"}, "customer.id", None
    elif name == "f.mins_since_fail":
        event_types, key_path, predicate = {"LOGIN"}, "customer.id", "failed_login"
    elif name == "f.mins_since_login":
        event_types, key_path, predicate = {"LOGIN"}, "customer.id", "successful_login"
    elif name == "f.mins_since_out":
        event_types, key_path, predicate = MONEY_OUT, "account_id", None
    elif name == "f.mins_since_reset":
        event_types, key_path, predicate = {"PASSWORD_RESET"}, "customer.id", None
    elif name == "f.mins_since_sim_swap":
        event_types, key_path, predicate = {"SIM_SWAP"}, "customer.id", None
    else:
        return None
    key = _path(event, key_path)
    if key is None:
        return None
    latest = _latest(history, lambda old: old.get("type") in event_types
                     and _same_value(_path(old, key_path), key)
                     and _predicate(predicate, old))
    return _minutes_since(event, latest) if latest else None


def _latest(history: list[dict], predicate) -> dict | None:
    matches = [old for old in history if predicate(old)]
    if not matches:
        return None
    return max(matches, key=lambda old: old.get("seq", -1))


def _minutes_since(current: dict, past: dict) -> int | None:
    current_ts = _timestamp(current.get("ts"))
    past_ts = _timestamp(past.get("ts"))
    if current_ts is None or past_ts is None:
        return None
    seconds = (current_ts - past_ts).total_seconds()
    return int(seconds // 60) if seconds >= 0 else None


def _event_timestamp(event: dict) -> datetime | None:
    return _timestamp(event.get("ts"))
