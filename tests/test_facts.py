"""Tests for Night Watch built-in facts and history features."""
from __future__ import annotations

import unittest

from night_watch.facts import get_fact


TS = "2026-12-10T12:00:00+06:00"
CUSTOMER = {
    "id": "C-1",
    "segment": "GENERAL",
    "age_band": "26-35",
    "account_age_days": 100,
    "last_active_days": 1,
    "avg_monthly_out": 20_000,
    "home_geo": "Dhaka",
}


def event(typ: str, seq: int, minute: int, **fields: object) -> dict:
    hour, minute = divmod(minute, 60)
    return {
        "session_id": "S-1",
        "seq": seq,
        "type": typ,
        "ts": f"2026-12-10T{hour:02d}:{minute:02d}:00+06:00",
        "received_at": f"2026-12-10T{hour:02d}:{minute:02d}:00+06:00",
        **fields,
    }


def transfer(seq: int = 100, ts: str = TS, **fields: object) -> dict:
    return {
        "session_id": "S-1",
        "seq": seq,
        "type": "TRANSFER",
        "ts": ts,
        "received_at": ts,
        "customer": CUSTOMER.copy(),
        "account_id": "A-1",
        "amount": 900,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": "X-1",
            "bank": "Bank",
            "name": "Payee",
            "first_seen": None,
        },
        **fields,
    }


class GetFactTests(unittest.TestCase):
    def fact(self, name: str, current: dict, history: list[dict] | None = None,
             balances: dict[str, int] | None = None,
             confirmed_fraud: set[str] | None = None):
        return get_fact(name, current, history or [], balances or {}, confirmed_fraud or set())

    def test_event_fields_support_dotted_paths_and_preserve_empty_strings(self):
        current = transfer()
        current["memo"] = ""
        self.assertEqual(self.fact("event.customer.segment", current), "GENERAL")
        self.assertEqual(self.fact("event.counterparty.account_id", current), "X-1")
        self.assertEqual(self.fact("event.memo", current), "")
        self.assertIsNone(self.fact("event.merchant.category", current))
        current["memo"] = None
        self.assertIsNone(self.fact("event.memo", current))

    def test_built_ins_obey_applicability_and_strict_integer_types(self):
        current = transfer(amount=1234, geo="Dhaka")
        self.assertEqual(self.fact("account.balance", current, balances={"A-1": 4567}), 4567)
        self.assertEqual(self.fact("txn.hour", current), 12)
        self.assertIs(self.fact("txn.geo_is_home", current), True)
        self.assertEqual(self.fact("txn.amount_pct_of_monthly_avg", current), 6)
        self.assertIs(self.fact("counterparty.is_new", current), True)
        self.assertIs(self.fact("counterparty.confirmed_fraud", current,
                                confirmed_fraud={"X-1"}), True)
        self.assertIsNone(self.fact("account.balance", current, balances={"A-1": True}))
        self.assertIsNone(self.fact("account.balance", event("SALARY_CREDIT", 2, 10,
                                                               account_id="A-1", amount=10),
                                    balances={"A-1": 100}))
        self.assertIsNone(self.fact("txn.geo_is_home", event("LOGIN", 2, 10,
                                                               customer=CUSTOMER, geo="Dhaka")))
        self.assertIsNone(self.fact("counterparty.is_new", event("LOGIN", 2, 10)))

    def test_counterparty_calendar_days_and_full_minutes_use_dhaka_time(self):
        current = transfer(ts="2026-12-11T00:01:00+06:00")
        current["counterparty"]["first_seen"] = "2026-12-10"
        added = event("BENEFICIARY_ADD", 3, 23 * 60 + 58,
                      customer=CUSTOMER.copy(),
                      beneficiary={"account_id": "X-1", "bank": "Bank", "name": "Payee"})
        self.assertEqual(self.fact("counterparty.first_seen_days", current), 1)
        self.assertEqual(self.fact("counterparty.mins_since_beneficiary_add", current, [added]), 3)

    def test_night_zero_seq_six_facts(self):
        current = transfer(ts="2026-12-10T23:20:00+06:00")
        current["amount"] = 15_000
        current["customer"].update(avg_monthly_out=30_000)
        history = [
            event("LOGIN", 2, 22 * 60 + 40, customer=CUSTOMER.copy(), device_id="D-1",
                  geo="Dhaka", success=False),
            event("LOGIN", 3, 23 * 60 + 3, customer=CUSTOMER.copy(), device_id="D-1",
                  geo="Dhaka", success=False),
            event("SIM_SWAP", 4, 23 * 60 + 5, customer=CUSTOMER.copy()),
        ]
        self.assertEqual(self.fact("f.mins_since_sim_swap", current, history), 15)
        self.assertIs(self.fact("counterparty.is_new", current, history), True)
        self.assertEqual(self.fact("f.out_count_10m", current, history), 0)
        self.assertEqual(self.fact("f.failed_logins_45m", current, history), 2)

    def test_all_feature_families_and_windows(self):
        history = [
            event("MFS_CASHOUT", 1, 11 * 60, customer=CUSTOMER.copy(), account_id="A-1",
                  device_id="D-1", agent_id="AG-1", amount=12_000, memo="old cash"),
            event("TRANSFER", 2, 11 * 60 + 5, customer=CUSTOMER.copy(), account_id="A-1",
                  device_id="D-1", amount=200,
                  counterparty={"account_id": "P-1", "first_seen": None}, memo="old transfer"),
            event("DEVICE_CHANGE", 3, 11 * 60 + 10, customer=CUSTOMER.copy(),
                  old_device_id="D-0", new_device_id="D-1"),
            event("MFS_CASHOUT", 4, 11 * 60 + 30, customer=CUSTOMER.copy(), account_id="A-1",
                  device_id="D-1", agent_id="AG-2", amount=16_000, memo="cash"),
            event("CARD_TXN", 5, 11 * 60 + 35, customer=CUSTOMER.copy(), account_id="A-1",
                  card_id="K-1", amount=1_000),
            event("TRANSFER", 6, 11 * 60 + 40, customer=CUSTOMER.copy(), account_id="A-1",
                  device_id="D-1", amount=300,
                  counterparty={"account_id": "P-2", "first_seen": "2026-01-01"}, memo="middle"),
            event("BILL_PAY", 7, 11 * 60 + 42, customer=CUSTOMER.copy(), account_id="A-1",
                  amount=400, biller_category="UTILITIES"),
            event("LOGIN", 8, 11 * 60 + 44, customer=CUSTOMER.copy(), device_id="D-1",
                  success=False),
            event("LOGIN", 9, 11 * 60 + 46, customer=CUSTOMER.copy(), device_id="D-2",
                  success=True),
            event("SIM_SWAP", 10, 11 * 60 + 48, customer=CUSTOMER.copy()),
            event("TRANSFER", 11, 11 * 60 + 50, customer={**CUSTOMER, "id": "C-2"},
                  account_id="A-2", device_id="D-2", amount=500,
                  counterparty={"account_id": "X-1", "first_seen": None}),
            event("TRANSFER", 12, 11 * 60 + 51, customer={**CUSTOMER, "id": "C-3"},
                  account_id="A-3", device_id="D-3", amount=600,
                  counterparty={"account_id": "X-1", "first_seen": None}),
            event("LOGIN", 13, 11 * 60 + 52, customer=CUSTOMER.copy(), device_id="D-1",
                  success=False),
            event("MFS_CASHOUT", 14, 11 * 60 + 53, customer=CUSTOMER.copy(), account_id="A-1",
                  device_id="D-1", agent_id="AG-1", amount=9_000, memo="recent cash"),
            event("CARD_TXN", 15, 11 * 60 + 54, customer=CUSTOMER.copy(), account_id="A-1",
                  card_id="K-1", amount=100),
            event("TRANSFER", 16, 11 * 60 + 55, customer=CUSTOMER.copy(), account_id="A-1",
                  device_id="D-1", amount=700,
                  counterparty={"account_id": "P-1", "first_seen": None}, memo="last"),
            event("PASSWORD_RESET", 17, 11 * 60 + 56, customer=CUSTOMER.copy(),
                  device_id="D-1", method="SMS_OTP"),
            event("BENEFICIARY_ADD", 18, 11 * 60 + 57, customer=CUSTOMER.copy(),
                  beneficiary={"account_id": "X-1", "bank": "Bank", "name": "Payee"}),
        ]
        current = transfer()
        current["card_id"] = "K-1"
        current["counterparty"]["account_id"] = "X-1"

        expected = {
            "f.agents_90m": 2,
            "f.bills_20m": 1,
            "f.card_30m": 2,
            "f.card_cnt_5m": 0,
            "f.card_count_10m": 1,
            "f.card_max_120m": 1_000,
            "f.card_max_30m": 1_000,
            "f.card_txn_15m": 1,
            "f.cash_count_60m": 3,
            "f.cash_max_45m": 16_000,
            "f.cashouts_10m": 1,
            "f.cp_senders_30m": 3,
            "f.cust_amt_60m": 1_200,
            "f.dev_big_60m": 2,
            "f.dev_fail_30m": 2,
            "f.dev_people_60m": 1,
            "f.devices_60m": 2,
            "f.failed_25m": 2,
            "f.failed_logins_20m": 2,
            "f.failed_logins_30m": 2,
            "f.failed_logins_45m": 2,
            "f.failed_logins_60m": 2,
            "f.last_memo": "last",
            "f.last_out_memo": "last",
            "f.last_reset_method": "SMS_OTP",
            "f.mins_since_device_change": 50,
            "f.mins_since_fail": 8,
            "f.mins_since_login": 14,
            "f.mins_since_out": 5,
            "f.mins_since_reset": 4,
            "f.mins_since_sim_swap": 12,
            "f.new_device": "D-1",
            "f.out_cnt_60m": 9,
            "f.out_count_10m": 3,
            "f.out_count_15m": 3,
            "f.out_count_20m": 5,
            "f.out_count_25m": 6,
            "f.out_count_30m": 7,
            "f.out_new_sum_90m": 900,
            "f.out_sum_30m_inc": 28_400,
            "f.out_sum_15m": 9_800,
            "f.out_sum_30m": 27_500,
            "f.out_sum_60m": 39_700,
            "f.out_sum_90m": 39_700,
            "f.payers_60m": 2,
            "f.senders_15m": 3,
            "f.senders_to_cp_60m": 3,
            "f.small_card_10m": 1,
            "f.tr_max_60m": 700,
        }
        for name, value in expected.items():
            with self.subTest(name=name):
                self.assertEqual(self.fact(name, current, history), value)

    def test_windows_include_exact_start_and_exclude_one_second_earlier(self):
        current = transfer()
        exact = event("TRANSFER", 1, 11 * 60 + 50, customer=CUSTOMER.copy(),
                      account_id="A-1", amount=70,
                      counterparty={"account_id": "X-1", "first_seen": "2026-01-01"})
        too_old = event("TRANSFER", 2, 11 * 60 + 49, customer=CUSTOMER.copy(),
                        account_id="A-1", amount=90,
                        counterparty={"account_id": "X-1", "first_seen": "2026-01-01"})
        exact["ts"] = "2026-12-10T11:50:00+06:00"
        exact["received_at"] = exact["ts"]
        too_old["ts"] = "2026-12-10T11:49:59+06:00"
        too_old["received_at"] = too_old["ts"]
        self.assertEqual(self.fact("f.out_count_10m", current, [exact, too_old]), 1)
        self.assertEqual(self.fact("f.out_sum_30m_inc", current, [exact, too_old]), 1_060)
        self.assertEqual(self.fact("f.senders_to_cp_60m", current, [exact, too_old]), 1)

    def test_current_event_inclusion_differs_by_feature(self):
        current = transfer()
        current["amount"] = 900
        current["counterparty"]["account_id"] = "X-1"
        self.assertEqual(self.fact("f.out_count_10m", current), 0)
        self.assertEqual(self.fact("f.out_sum_30m_inc", current), 900)
        self.assertEqual(self.fact("f.senders_to_cp_60m", current), 1)
        self.assertEqual(self.fact("f.cp_senders_30m", current), 1)
        self.assertEqual(self.fact("f.card_max_120m", current), None)

    def test_zero_null_missing_and_latest_event_semantics(self):
        current = transfer()
        history = [
            event("TRANSFER", 1, 11 * 60, customer=CUSTOMER.copy(), account_id="A-1",
                  counterparty={"account_id": "X-1", "first_seen": None}, memo="older"),
            event("TRANSFER", 2, 11 * 60 + 30, customer=CUSTOMER.copy(), account_id="A-1",
                  counterparty={"account_id": "X-1", "first_seen": None}, memo=None),
        ]
        self.assertEqual(self.fact("f.out_count_10m", current, history), 0)
        self.assertEqual(self.fact("f.out_sum_30m", current, history), 0)
        self.assertIsNone(self.fact("f.tr_max_60m", current, []))
        self.assertIsNone(self.fact("f.last_memo", current, history))
        self.assertIsNone(self.fact("f.unknown_feature", current, history))
        self.assertIsNone(self.fact("f.failed_logins_99m", current, history))
        self.assertIsNone(self.fact("counterparty.first_seen_days", current))

    def test_latest_empty_value_is_present_and_boolean_amount_is_skipped(self):
        current = transfer()
        latest = event("TRANSFER", 1, 11 * 60 + 50, customer=CUSTOMER.copy(), account_id="A-1",
                       amount=True, counterparty={"account_id": "X-1", "first_seen": None}, memo="")
        self.assertEqual(self.fact("f.last_memo", current, [latest]), "")
        self.assertEqual(self.fact("f.out_sum_30m", current, [latest]), 0)
        self.assertIsNone(self.fact("f.tr_max_60m", current, [latest]))
        self.assertEqual(self.fact("f.failed_logins_30m", current, [
            event("LOGIN", 2, 11 * 60 + 50, customer=CUSTOMER.copy(), success=0)
        ]), 0)


if __name__ == "__main__":
    unittest.main()
