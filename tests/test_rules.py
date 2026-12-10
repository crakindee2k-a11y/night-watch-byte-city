"""Regression tests for organizer rule-language compilation."""

from __future__ import annotations

import unittest

from night_watch.rules import compile_ruleset, evaluate_rules


class RuleCompilerTests(unittest.TestCase):
    def test_official_ato_paraphrases_keep_all_three_conditions(self) -> None:
        texts = [
            (
                "If the customer's SIM was swapped 60 minutes ago or less, and "
                "it's a transfer to a payee they have never paid before, and on top "
                "of both of those either the amount is 50000 Taka or more or the "
                "account has already sent 1 or more outgoing payments (transfers, "
                "MFS cash-outs, card payments or bill payments) in the 10 minutes "
                "before this one, then decline it as an account takeover, freeze the "
                "account, and don't check any further rules."
            ),
            (
                "Decline it as an account takeover and freeze the account when three "
                "things come together: the customer's latest SIM swap was 60 minutes "
                "ago or less, it's a transfer to a payee this customer has never paid "
                "before, and either the amount is at least 50000 Taka or this account "
                "already made at least 1 outgoing payment (a transfer, MFS cash-out, "
                "card payment or bill payment) in the 10 minutes before this one. Once "
                "that matches, don't check any further rules."
            ),
        ]
        expected = {
            "all": [
                {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
                {"fact": "counterparty.is_new", "op": "eq", "value": True},
                {
                    "any": [
                        {"fact": "event.amount", "op": "gte", "value": 50000},
                        {"fact": "f.out_count_10m", "op": "gte", "value": 1},
                    ]
                },
            ]
        }

        for text in texts:
            with self.subTest(text=text[:30]):
                compiled = compile_ruleset({
                    "version": "test",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": [{
                        "id": "R-ATO-02",
                        "priority": 10,
                        "enabled": True,
                        "text": text,
                    }],
                })
                self.assertEqual(compiled["rules"][0]["when"], expected)

    def test_undefined_feature_is_missing_and_cannot_alias_known_subphrase(self) -> None:
        def compile_condition(lhs: str) -> dict:
            text = (
                f'If {lhs} is at least 50000, then hold it for the analysts '
                'as an account takeover, and keep checking the rest.'
            )
            compiled = compile_ruleset({
                "version": "test",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [{"id": "R-UNKNOWN", "priority": 1, "enabled": True, "text": text}],
            })
            return compiled

        plain = compile_condition("the risk score")
        unknown = plain["rules"][0]["when"]["fact"]
        self.assertTrue(unknown.startswith("unknown."))
        self.assertEqual(plain["rules"][0]["when"]["op"], "gte")
        self.assertEqual(evaluate_rules(plain, {unknown: None, "event.amount": 60000})["decision"], "APPROVE")

        derived = compile_condition("the risk score derived from the amount")
        derived_fact = derived["rules"][0]["when"]["fact"]
        self.assertTrue(derived_fact.startswith("unknown."))
        self.assertNotEqual(derived_fact, "event.amount")
        self.assertEqual(evaluate_rules(derived, {derived_fact: None, "event.amount": 60000})["decision"], "APPROVE")

    def test_quoted_decision_word_is_condition_data(self) -> None:
        text = (
            'If the transfer memo is "decline", then hold it for the analysts '
            'as card testing, and keep checking the rest.'
        )
        compiled = compile_ruleset({
            "version": "test",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [{"id": "R-QUOTED", "priority": 1, "enabled": True, "text": text}],
        })
        self.assertEqual(compiled["rules"][0]["then"]["decision"], "HOLD")
        self.assertEqual(compiled["rules"][0]["when"], {
            "fact": "event.memo", "op": "eq", "value": "decline"
        })

    def test_empty_value_list_compiles_to_never_true_condition(self) -> None:
        text = (
            "If the event type is one of an empty list of values, which is never true, "
            "then hold it for the analysts as an account takeover, and keep checking the rest."
        )
        compiled = compile_ruleset({
            "version": "test",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [{"id": "R-EMPTY", "priority": 1, "enabled": True, "text": text}],
        })
        self.assertEqual(compiled["rules"][0]["when"], {
            "fact": "event.type", "op": "in", "value": []
        })
        self.assertEqual(evaluate_rules(compiled, {"event.type": "TRANSFER"})["decision"], "APPROVE")

    def test_minutes_suffix_maps_to_numeric_boundary(self) -> None:
        text = (
            "If minutes since the latest password reset is 30 minutes or less, "
            "then hold it for the analysts as an account takeover, and keep checking the rest."
        )
        compiled = compile_ruleset({
            "version": "test",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [{"id": "R-MINUTES", "priority": 1, "enabled": True, "text": text}],
        })
        self.assertEqual(compiled["rules"][0]["when"], {
            "fact": "f.mins_since_reset", "op": "lte", "value": 30
        })

    def test_amount_threshold_is_inclusive_at_50000(self) -> None:
        text = (
            "If the amount is 50000 Taka or more, then decline it as card testing, "
            "and don't check any further rules."
        )
        compiled = compile_ruleset({
            "version": "test",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [{"id": "R-THRESHOLD", "priority": 1, "enabled": True, "text": text}],
        })

        self.assertEqual(evaluate_rules(compiled, {"event.amount": 49999})["decision"], "APPROVE")
        self.assertEqual(evaluate_rules(compiled, {"event.amount": 50000})["decision"], "DECLINE")

    def test_strictest_matched_decision_wins_and_only_winner_reasons_are_returned(self) -> None:
        condition = {"fact": "event.amount", "op": "gte", "value": 10}
        compiled = {
            "default": {"decision": "APPROVE", "reason": "DEFAULT"},
            "rules": [
                {
                    "id": "R-APPROVE",
                    "enabled": True,
                    "when": condition,
                    "then": {"decision": "APPROVE", "reason": "APPROVE_REASON", "freeze": False},
                    "stop": False,
                },
                {
                    "id": "R-HOLD",
                    "enabled": True,
                    "when": condition,
                    "then": {"decision": "HOLD", "reason": "HOLD_REASON", "freeze": False},
                    "stop": False,
                },
                {
                    "id": "R-DECLINE-1",
                    "enabled": True,
                    "when": condition,
                    "then": {"decision": "DECLINE", "reason": "DECLINE_REASON_1", "freeze": False},
                    "stop": False,
                },
                {
                    "id": "R-DECLINE-2",
                    "enabled": True,
                    "when": condition,
                    "then": {"decision": "DECLINE", "reason": "DECLINE_REASON_2", "freeze": False},
                    "stop": False,
                },
            ],
        }

        result = evaluate_rules(compiled, {"event.amount": 20})

        self.assertEqual(result["decision"], "DECLINE")
        self.assertEqual(
            result["reason_codes"], ["DECLINE_REASON_1", "DECLINE_REASON_2"]
        )
        self.assertEqual(
            result["matched_rules"],
            ["R-APPROVE", "R-HOLD", "R-DECLINE-1", "R-DECLINE-2"],
        )

    def test_hold_wins_over_approve_and_only_hold_reason_is_returned(self) -> None:
        condition = {"fact": "event.amount", "op": "gte", "value": 10}
        compiled = {
            "default": {"decision": "APPROVE", "reason": "DEFAULT"},
            "rules": [
                {
                    "id": "R-APPROVE",
                    "enabled": True,
                    "when": condition,
                    "then": {"decision": "APPROVE", "reason": "APPROVE_REASON", "freeze": False},
                    "stop": False,
                },
                {
                    "id": "R-HOLD",
                    "enabled": True,
                    "when": condition,
                    "then": {"decision": "HOLD", "reason": "HOLD_REASON", "freeze": False},
                    "stop": False,
                },
            ],
        }

        result = evaluate_rules(compiled, {"event.amount": 20})

        self.assertEqual(result["decision"], "HOLD")
        self.assertEqual(result["reason_codes"], ["HOLD_REASON"])
        self.assertEqual(result["matched_rules"], ["R-APPROVE", "R-HOLD"])

    def test_none_reason_is_omitted_when_other_reason_exists(self) -> None:
        condition = {"fact": "event.amount", "op": "gte", "value": 10}

        def rule(rule_id: str, reason: str) -> dict:
            return {
                "id": rule_id,
                "enabled": True,
                "when": condition,
                "then": {"decision": "DECLINE", "reason": reason, "freeze": False},
                "stop": False,
            }

        compiled = {
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [rule("R-NONE", "NONE"), rule("R-CARD", "CARD_TESTING")],
        }
        self.assertEqual(
            evaluate_rules(compiled, {"event.amount": 20})["reason_codes"],
            ["CARD_TESTING"],
        )

        compiled["rules"] = [rule("R-NONE-1", "NONE"), rule("R-NONE-2", "NONE")]
        self.assertEqual(
            evaluate_rules(compiled, {"event.amount": 20})["reason_codes"],
            ["NONE"],
        )

    def test_ato_does_not_match_existing_payee_even_above_amount_threshold(self) -> None:
        text = (
            "Decline it as an account takeover and freeze the account when three "
            "things come together: the customer's latest SIM swap was 60 minutes "
            "ago or less, it's a transfer to a payee this customer has never paid "
            "before, and either the amount is at least 50000 Taka or this account "
            "already made at least 1 outgoing payment in the 10 minutes before this "
            "one. Once that matches, don't check any further rules."
        )
        compiled = compile_ruleset({
            "version": "test",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [{
                "id": "R-ATO-02",
                "priority": 10,
                "enabled": True,
                "text": text,
            }],
        })
        result = evaluate_rules(compiled, {
            "f.mins_since_sim_swap": 15,
            "counterparty.is_new": False,
            "event.amount": 60000,
            "f.out_count_10m": 0,
        })
        self.assertEqual(result["decision"], "APPROVE")
        self.assertEqual(result["matched_rules"], [])


if __name__ == "__main__":
    unittest.main()
