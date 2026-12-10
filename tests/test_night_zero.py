"""Fixture-driven expected-response checks for public Night 0."""

from __future__ import annotations

import copy
import json
import threading
import time
import unittest
from pathlib import Path

from night_watch.engine import NightWatch


FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "problem_set"
    / "Night_Watch_Night_0.json"
)


class NightZeroFixtureTests(unittest.TestCase):
    def test_every_delivery_matches_fixture_status_and_body(self) -> None:
        with FIXTURE.open(encoding="utf-8") as stream:
            night_zero = json.load(stream)

        engine = NightWatch()
        deliveries = night_zero["deliveries"]
        by_seq = {delivery["event"]["seq"]: delivery for delivery in deliveries}
        handled: set[int] = set()
        out_of_order = {
            frozenset(wave["order"]): wave["order"]
            for wave in night_zero.get("waves", [])
            if wave["kind"] == "ooo"
        }

        for delivery in deliveries:
            seq = delivery["event"]["seq"]
            if seq in handled:
                continue
            if delivery.get("wave") == "ooo":
                block = delivery["block"]
                block_seqs = {
                    item["event"]["seq"]
                    for item in deliveries
                    if item.get("wave") == "ooo" and item.get("block") == block
                }
                order = out_of_order.get(frozenset(block_seqs))
                self.assertIsNotNone(order, f"undeclared out-of-order block {block}")
                wave_deliveries = [by_seq[wave_seq] for wave_seq in order]
                self._deliver_out_of_order_block(engine, wave_deliveries)
                handled.update(order)
            else:
                status, body = engine.handle(copy.deepcopy(delivery["event"]))
                self._assert_response(delivery, status, body)
                handled.add(seq)

        self.assertEqual(handled, set(by_seq))

    def _assert_response(self, delivery: dict, status: int, body: dict) -> None:
        seq = delivery["event"]["seq"]
        self.assertEqual(status, delivery["status"], f"seq {seq} status")
        expected = dict(delivery["body"])
        actual = dict(body)
        expected.pop("explanation", None)
        explanation = actual.pop("explanation", None)
        self.assertEqual(actual, expected, f"seq {seq} body")
        if "balance_after" in body:
            self.assertIsInstance(explanation, str, f"seq {seq} explanation")
            self.assertTrue(explanation.strip(), f"seq {seq} explanation")
            self.assertIn(body["decision"], explanation, f"seq {seq} explanation decision")
            for rule_id in body["matched_rules"]:
                self.assertIn(rule_id, explanation, f"seq {seq} explanation rule")

    def _deliver_out_of_order_block(
        self, engine: NightWatch, deliveries: list[dict]
    ) -> None:
        # Fixture wave order is the arrival order. The first call must wait while
        # the later missing sequence is delivered by the main test thread.
        first, second = deliveries
        result: dict[int, tuple[int, dict]] = {}
        first_seq = first["event"]["seq"]

        def deliver_first() -> None:
            result[first_seq] = engine.handle(copy.deepcopy(first["event"]))

        thread = threading.Thread(target=deliver_first)
        thread.start()
        time.sleep(0.03)
        second_seq = second["event"]["seq"]
        result[second_seq] = engine.handle(copy.deepcopy(second["event"]))
        thread.join(timeout=2)

        self.assertFalse(thread.is_alive(), f"out-of-order seq {first_seq} did not unblock")
        for delivery in deliveries:
            seq = delivery["event"]["seq"]
            self._assert_response(delivery, *result[seq])


def out_of_order_order(deliveries: list[dict], block: int) -> list[int]:
    return [
        delivery["event"]["seq"]
        for delivery in deliveries
        if delivery.get("wave") == "ooo" and delivery.get("block") == block
    ][::-1]


if __name__ == "__main__":
    unittest.main()
