"""Independent contract tests for the Night Watch engine."""

from __future__ import annotations

import copy
import json
import threading
import time
import unittest
import urllib.error
import urllib.request
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from typing import Iterator
from uuid import uuid4

from night_watch.engine import NightWatch
from night_watch.server import Handler


def customer(customer_id: str = "C-1") -> dict:
    return {
        "id": customer_id,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 1000,
        "last_active_days": 1,
        "avg_monthly_out": 30000,
        "home_geo": "Rajshahi",
    }


def timestamp(seq: int) -> str:
    return f"2026-12-10T22:{30 + seq:02d}:00+06:00"


def event(seq: int, event_type: str, session_id: str = "S-TEST", **fields: object) -> dict:
    result = {
        "session_id": session_id,
        "seq": seq,
        "type": event_type,
        "ts": timestamp(seq),
        "received_at": timestamp(seq),
    }
    result.update(fields)
    return result


def login(seq: int, session_id: str = "S-TEST", success: bool = False) -> dict:
    return event(
        seq,
        "LOGIN",
        session_id,
        customer=customer(),
        device_id="D-1",
        geo="Dhaka",
        success=success,
    )


def transfer(
    seq: int,
    amount: int,
    session_id: str = "S-TEST",
    account_id: str = "A-1",
    customer_id: str = "C-1",
    counterparty_id: str = "X-1",
    rail: str = "NPSB",
) -> dict:
    return event(
        seq,
        "TRANSFER",
        session_id,
        customer=customer(customer_id),
        account_id=account_id,
        amount=amount,
        rail=rail,
        device_id="D-1",
        geo="Dhaka",
        counterparty={
            "account_id": counterparty_id,
            "bank": "Eastern Bank",
            "name": "Test Payee",
            "first_seen": None,
        },
        memo="test payment",
    )


def analyst_verdict(
    seq: int, ref_seq: int, verdict: str, session_id: str = "S-TEST"
) -> dict:
    return event(seq, "ANALYST_VERDICT", session_id, ref_seq=ref_seq, verdict=verdict)


def ruleset(
    text: str | None = None,
    rule_id: str = "R-TEST",
    default_decision: str = "APPROVE",
) -> dict:
    rules = [] if text is None else [
        {"id": rule_id, "priority": 10, "enabled": True, "text": text}
    ]
    return {
        "version": "test",
        "default": {"decision": default_decision, "reason": "NONE"},
        "rules": rules,
    }


def session_start(
    session_id: str = "S-TEST",
    *,
    balance: int = 100,
    accounts: list[dict] | None = None,
    rule_text: str | None = None,
    rule_id: str = "R-TEST",
    hold_capacity_per_hour: int = 5,
    gap_timeout_ms: int = 100,
) -> dict:
    if accounts is None:
        accounts = [{"account_id": "A-1", "customer_id": "C-1", "balance": balance}]
    return event(
        1,
        "SESSION_START",
        session_id,
        config={
            "night_start": "2026-12-10T22:30:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": hold_capacity_per_hour,
            "gap_timeout_ms": gap_timeout_ms,
            "accounts": accounts,
            "rules": ruleset(rule_text, rule_id),
        },
    )


def ack() -> dict:
    return {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }


@contextmanager
def running_http_server() -> Iterator[str]:
    handler = type(f"TestHandler{uuid4().hex}", (Handler,), {"engine": NightWatch()})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


class EngineContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = NightWatch()

    def test_ordered_events_wait_for_missing_predecessor(self) -> None:
        self.assertEqual(self.engine.handle(session_start()), (200, ack()))
        later = login(3)
        earlier = login(2)
        result: dict[str, tuple[int, dict]] = {}
        entered = threading.Event()

        def deliver_later() -> None:
            entered.set()
            result["later"] = self.engine.handle(later)

        thread = threading.Thread(target=deliver_later)
        thread.start()
        self.assertTrue(entered.wait(timeout=1), "later delivery did not start")
        time.sleep(0.03)
        self.assertTrue(thread.is_alive(), "out-of-order delivery did not wait")
        result["earlier"] = self.engine.handle(earlier)
        thread.join(timeout=1)

        self.assertFalse(thread.is_alive(), "waiting delivery did not unblock")
        self.assertEqual(result["earlier"], (200, ack()))
        self.assertEqual(result["later"], (200, ack()))

    def test_gap_wait_is_bounded_and_late_missing_event_is_stale(self) -> None:
        self.assertEqual(
            self.engine.handle(session_start(gap_timeout_ms=40)), (200, ack())
        )
        started = time.monotonic()
        status, body = self.engine.handle(login(3))
        elapsed = time.monotonic() - started

        self.assertEqual((status, body), (200, ack()))
        self.assertGreaterEqual(elapsed, 0.02)
        self.assertLess(elapsed, 1.0)
        self.assertEqual(
            self.engine.handle(login(2)), (409, {"error": "STALE_SEQ"})
        )

    def test_duplicate_returns_exact_saved_response_and_mismatch_is_409(self) -> None:
        self.assertEqual(self.engine.handle(session_start()), (200, ack()))
        original = transfer(2, 10)
        first = self.engine.handle(original)
        duplicate = copy.deepcopy(original)
        duplicate["received_at"] = "2026-12-10T23:59:59+06:00"

        self.assertEqual(self.engine.handle(duplicate), first)
        changed = copy.deepcopy(original)
        changed["amount"] = 11
        self.assertEqual(
            self.engine.handle(changed), (409, {"error": "PAYLOAD_MISMATCH"})
        )
        self.assertEqual(self.engine.handle(transfer(3, 10))[1]["balance_after"], 80)

    def test_session_start_duplicate_ignores_received_at(self) -> None:
        original = session_start()
        self.assertEqual(self.engine.handle(original), (200, ack()))
        duplicate = copy.deepcopy(original)
        duplicate["received_at"] = "2026-12-10T23:59:59+06:00"

        self.assertEqual(self.engine.handle(duplicate), (200, ack()))

    def test_buffered_duplicate_with_changed_received_at_processes_once(self) -> None:
        self.assertEqual(self.engine.handle(session_start()), (200, ack()))
        original = transfer(3, 10)
        duplicate = copy.deepcopy(original)
        duplicate["received_at"] = "2026-12-10T23:59:59+06:00"
        results: dict[str, tuple[int, dict]] = {}
        started = {"original": threading.Event(), "duplicate": threading.Event()}

        def deliver(label: str, payload: dict) -> None:
            started[label].set()
            results[label] = self.engine.handle(payload)

        threads = [
            threading.Thread(target=deliver, args=("original", original)),
            threading.Thread(target=deliver, args=("duplicate", duplicate)),
        ]
        threads[0].start()
        self.assertTrue(started["original"].wait(timeout=1))
        time.sleep(0.03)
        threads[1].start()
        self.assertTrue(started["duplicate"].wait(timeout=1))
        time.sleep(0.03)
        self.assertTrue(all(thread.is_alive() for thread in threads))

        self.assertEqual(self.engine.handle(login(2)), (200, ack()))
        for thread in threads:
            thread.join(timeout=1)
            self.assertFalse(thread.is_alive(), "buffered duplicate did not unblock")

        self.assertEqual(results["original"][0], 200)
        self.assertEqual(results["duplicate"], results["original"])
        self.assertEqual(results["original"][1]["balance_after"], 90)
        self.assertEqual(self.engine.handle(transfer(4, 10))[1]["balance_after"], 80)

    def test_validation_error_does_not_consume_sequence(self) -> None:
        self.assertEqual(self.engine.handle(session_start()), (200, ack()))
        invalid = login(2)
        del invalid["geo"]
        self.assertEqual(
            self.engine.handle(invalid), (400, {"error": "MISSING_FIELD"})
        )
        self.assertEqual(self.engine.handle(login(2)), (200, ack()))

    def test_unknown_account_is_validation_error_and_does_not_consume_sequence(self) -> None:
        self.assertEqual(self.engine.handle(session_start()), (200, ack()))
        invalid = transfer(2, 10, account_id="A-UNKNOWN")
        self.assertEqual(
            self.engine.handle(invalid), (400, {"error": "UNKNOWN_ACCOUNT"})
        )
        self.assertEqual(self.engine.handle(transfer(2, 10))[0], 200)

    def test_wrong_enum_types_are_400_and_do_not_consume_sequence(self) -> None:
        cases = [
            ("TRANSFER", lambda: transfer(2, 1), "rail"),
            ("CARD_TXN", lambda: event(
                2, "CARD_TXN", customer=customer(), account_id="A-1", amount=1,
                card_id="K-1", merchant={"id": "M-1", "category": "GROCERY", "country": "BD"},
                entry_mode="ONLINE",
            ), "entry_mode"),
            ("ANALYST_VERDICT", lambda: analyst_verdict(2, 1, "LEGIT"), "verdict"),
        ]
        for label, make_event, field in cases:
            with self.subTest(field=field):
                engine = NightWatch()
                engine.handle(session_start())
                invalid = make_event()
                invalid[field] = []
                self.assertEqual(engine.handle(invalid), (400, {"error": "INVALID_FIELD"}))
                self.assertEqual(engine.handle(login(2)), (200, ack()))

    def test_required_string_fields_and_invalid_calendar_dates_are_400(self) -> None:
        self.engine.handle(session_start())
        invalid_cases = []
        wrong_device = login(2)
        wrong_device["device_id"] = 17
        invalid_cases.append((wrong_device, "INVALID_FIELD"))
        wrong_biller = event(
            2, "BILL_PAY", customer=customer(), account_id="A-1", amount=1,
            biller_category=17,
        )
        invalid_cases.append((wrong_biller, "INVALID_FIELD"))
        bad_date = transfer(2, 1)
        bad_date["counterparty"]["first_seen"] = "2026-13-40"
        invalid_cases.append((bad_date, "INVALID_FIELD"))
        null_biller = event(
            2, "BILL_PAY", customer=customer(), account_id="A-1", amount=1,
            biller_category=None,
        )
        invalid_cases.append((null_biller, "MISSING_FIELD"))

        for invalid, code in invalid_cases:
            with self.subTest(type=invalid["type"], code=code):
                self.assertEqual(self.engine.handle(invalid), (400, {"error": code}))
        self.assertEqual(self.engine.handle(login(2)), (200, ack()))

    def test_account_must_belong_to_event_customer(self) -> None:
        accounts = [
            {"account_id": "A-1", "customer_id": "C-1", "balance": 100},
            {"account_id": "A-2", "customer_id": "C-2", "balance": 100},
        ]
        self.engine.handle(session_start(accounts=accounts))
        invalid = transfer(2, 1, account_id="A-1", customer_id="C-2")
        self.assertEqual(self.engine.handle(invalid), (400, {"error": "INVALID_FIELD"}))
        valid = transfer(2, 1, account_id="A-2", customer_id="C-2")
        self.assertEqual(self.engine.handle(valid)[0], 200)

    def test_timeout_releases_earliest_buffered_events_across_waiters(self) -> None:
        engine = NightWatch()
        engine.handle(session_start(gap_timeout_ms=40))
        results: dict[int, tuple[int, dict]] = {}
        first_started = threading.Event()

        def deliver(seq: int, started: threading.Event | None = None) -> None:
            if started is not None:
                started.set()
            results[seq] = engine.handle(login(seq))

        first = threading.Thread(target=deliver, args=(5, first_started))
        first.start()
        self.assertTrue(first_started.wait(timeout=1))
        time.sleep(0.01)
        second = threading.Thread(target=deliver, args=(4,))
        second.start()
        first.join(timeout=1)
        second.join(timeout=1)

        self.assertFalse(first.is_alive(), "seq 5 waiter stayed blocked")
        self.assertFalse(second.is_alive(), "earliest buffered waiter stayed blocked")
        self.assertEqual(results, {4: (200, ack()), 5: (200, ack())})

    def test_failed_session_start_uses_ruleset_default(self) -> None:
        start = session_start()
        start["config"]["rules"]["default"] = {"decision": "DECLINE", "reason": "NONE"}
        start["config"]["rules"]["rules"] = [{
            "id": "R-BAD", "priority": 1, "enabled": True, "text": "not a valid rule"
        }]
        self.assertEqual(self.engine.handle(start), (422, {"error": "COMPILATION_FAILED"}))
        status, body = self.engine.handle(transfer(2, 10))
        self.assertEqual(status, 200)
        self.assertEqual(body["decision"], "DECLINE")
        self.assertEqual(body["reason_codes"], ["NONE"])
        self.assertEqual(body["balance_after"], 100)

    def test_sessions_are_isolated(self) -> None:
        freeze = (
            "If the amount is at least 50, then decline it as card testing, "
            "freeze the account, and don't check any further rules."
        )
        self.assertEqual(
            self.engine.handle(session_start("S-A", rule_text=freeze)), (200, ack())
        )
        self.assertEqual(
            self.engine.handle(session_start("S-B", rule_text=None)), (200, ack())
        )

        frozen_status, frozen_body = self.engine.handle(transfer(2, 60, "S-A"))
        open_status, open_body = self.engine.handle(transfer(2, 60, "S-B"))

        self.assertEqual(frozen_status, 200)
        self.assertEqual(frozen_body["decision"], "DECLINE")
        self.assertEqual(
            frozen_body["actions"], [{"type": "FREEZE", "account_id": "A-1"}]
        )
        self.assertEqual(frozen_body["balance_after"], 100)
        self.assertEqual(open_status, 200)
        self.assertEqual(open_body["decision"], "APPROVE")
        self.assertEqual(open_body["balance_after"], 40)

    def test_balances_freeze_and_credits_follow_money_pipeline(self) -> None:
        freeze = (
            "If the amount is at least 50, then decline it as card testing, "
            "freeze the account, and don't check any further rules."
        )
        self.assertEqual(
            self.engine.handle(session_start(rule_text=freeze)), (200, ack())
        )

        status, body = self.engine.handle(transfer(2, 60))
        self.assertEqual(status, 200)
        self.assertEqual(body["decision"], "DECLINE")
        self.assertEqual(body["reason_codes"], ["CARD_TESTING"])
        self.assertEqual(body["matched_rules"], ["R-TEST"])
        self.assertEqual(body["actions"], [{"type": "FREEZE", "account_id": "A-1"}])
        self.assertEqual(body["balance_after"], 100)

        status, body = self.engine.handle(transfer(3, 10))
        self.assertEqual(status, 200)
        self.assertEqual(body["decision"], "DECLINE")
        self.assertEqual(body["reason_codes"], ["ACCOUNT_FROZEN"])
        self.assertEqual(body["matched_rules"], [])
        self.assertEqual(body["balance_after"], 100)

        credit = event(
            4,
            "SALARY_CREDIT",
            customer=customer(),
            account_id="A-1",
            amount=25,
            source="employer",
        )
        status, body = self.engine.handle(credit)
        self.assertEqual((status, body["decision"], body["balance_after"]), (200, "APPROVE", 125))
        self.assertEqual(body["reason_codes"], ["NONE"])

    def test_insufficient_funds_does_not_debit_balance(self) -> None:
        self.assertEqual(self.engine.handle(session_start(balance=10)), (200, ack()))
        status, body = self.engine.handle(transfer(2, 11))
        self.assertEqual(status, 200)
        self.assertEqual(body["decision"], "DECLINE")
        self.assertEqual(body["reason_codes"], ["INSUFFICIENT_FUNDS"])
        self.assertEqual(body["matched_rules"], [])
        self.assertEqual(body["balance_after"], 10)

        status, body = self.engine.handle(transfer(3, 5))
        self.assertEqual((status, body["decision"], body["balance_after"]), (200, "APPROVE", 5))

    def test_holds_verdicts_internal_credit_and_capacity(self) -> None:
        hold = (
            "If the amount is at least 10, then hold it for the analysts "
            "as card testing, and keep checking the rest."
        )
        accounts = [
            {"account_id": "A-1", "customer_id": "C-1", "balance": 100},
            {"account_id": "A-2", "customer_id": "C-2", "balance": 0},
        ]
        self.assertEqual(
            self.engine.handle(
                session_start(
                    accounts=accounts,
                    rule_text=hold,
                    hold_capacity_per_hour=2,
                )
            ),
            (200, ack()),
        )

        first = transfer(2, 60, rail="INTERNAL", counterparty_id="A-2")
        first_status, first_body = self.engine.handle(first)
        self.assertEqual(first_status, 200)
        self.assertEqual(first_body["decision"], "HOLD")
        self.assertEqual(first_body["reason_codes"], ["CARD_TESTING"])
        self.assertEqual(first_body["matched_rules"], ["R-TEST"])
        self.assertEqual(first_body["balance_after"], 40)
        self.assertEqual(first_body["actions"], [])

        self.assertEqual(
            self.engine.handle(analyst_verdict(3, 2, "LEGIT")), (200, ack())
        )
        status, body = self.engine.handle(transfer(4, 5))
        self.assertEqual((status, body["decision"], body["balance_after"]), (200, "APPROVE", 35))
        status, body = self.engine.handle(
            transfer(5, 5, account_id="A-2", customer_id="C-2")
        )
        self.assertEqual((status, body["decision"], body["balance_after"]), (200, "APPROVE", 55))

        second = transfer(6, 20, rail="INTERNAL", counterparty_id="A-2")
        second_status, second_body = self.engine.handle(second)
        self.assertEqual(second_status, 200)
        self.assertEqual(second_body["decision"], "HOLD")
        self.assertEqual(second_body["balance_after"], 15)

        self.assertEqual(
            self.engine.handle(analyst_verdict(7, 6, "FRAUD")), (200, ack())
        )
        released = transfer(8, 30)
        status, body = self.engine.handle(released)
        self.assertEqual(status, 200)
        self.assertEqual(body["decision"], "APPROVE")
        self.assertEqual(body["reason_codes"], ["HOLD_CAPACITY_EXCEEDED"])
        self.assertEqual(body["matched_rules"], ["R-TEST"])
        self.assertEqual(body["balance_after"], 5)

        from_recipient = transfer(
            9,
            50,
            account_id="A-2",
            customer_id="C-2",
            counterparty_id="X-2",
        )
        status, body = self.engine.handle(from_recipient)
        self.assertEqual(status, 200)
        self.assertEqual(body["decision"], "APPROVE")
        self.assertEqual(body["reason_codes"], ["HOLD_CAPACITY_EXCEEDED"])
        self.assertEqual(body["matched_rules"], ["R-TEST"])
        self.assertEqual(body["balance_after"], 5)

    def test_malformed_json_and_non_object_json_are_400(self) -> None:
        for raw in (b"not-json", b"[]", b"null", b'"event"', b"42"):
            with self.subTest(raw=raw):
                self.assertEqual(
                    self.engine.handle_raw(raw), (400, {"error": "MALFORMED_JSON"})
                )


class HTTPContractTests(unittest.TestCase):
    def test_health_and_decide_endpoints(self) -> None:
        start = session_start()
        with running_http_server() as base_url:
            with urllib.request.urlopen(f"{base_url}/health", timeout=2) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(json.loads(response.read()), {"status": "ok"})

            request = urllib.request.Request(
                f"{base_url}/decide",
                data=json.dumps(start).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=2) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(json.loads(response.read()), ack())

    def test_decide_returns_json_malformed_error(self) -> None:
        with running_http_server() as base_url:
            request = urllib.request.Request(
                f"{base_url}/decide",
                data=b"not-json",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(request, timeout=2)
            self.assertEqual(caught.exception.code, 400)
            self.assertEqual(
                json.loads(caught.exception.read()), {"error": "MALFORMED_JSON"}
            )


if __name__ == "__main__":
    unittest.main()
