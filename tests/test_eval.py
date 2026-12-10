"""Tests for rule condition AST evaluator, strict operator types, and rule combiner."""

from rules import combine_matched_outcomes, eval_condition, eval_leaf, evaluate_ruleset, extract_live_rule_facts, sort_compiled_rules


def test_strict_types_and_missing_semantics():
    # eq / neq with strict types
    assert eval_leaf(True, "eq", True) is True
    assert eval_leaf(True, "eq", 1) is False  # bool is NOT int
    assert eval_leaf(1, "eq", True) is False
    assert eval_leaf(1, "neq", True) is False  # type mismatch -> False even for neq
    assert eval_leaf("Dhaka", "eq", "dhaka") is False  # case-sensitive
    assert eval_leaf("Dhaka ", "eq", "Dhaka") is False  # no trimming

    # missing fact -> False for every operator except is_missing
    for op, val in [
        ("eq", None),
        ("neq", "X"),
        ("gt", 0),
        ("gte", 0),
        ("lt", 10),
        ("lte", 10),
        ("in", ["X"]),
        ("not_in", ["X"]),
        ("not_in", []),
        ("contains_any", ["x"]),
    ]:
        assert eval_leaf(None, op, val) is False

    assert eval_leaf(None, "is_missing", "anything") is True
    assert eval_leaf("", "is_missing", None) is False

    # not wrapping missing becomes True
    assert eval_condition({"not": {"fact": "f.last_memo", "op": "neq", "value": "x"}}, lambda _: None) is True


def test_numeric_and_big_ints():
    big = 2**70 + 123
    assert eval_leaf(big, "gt", 2**70) is True
    assert eval_leaf(big, "eq", 2**70 + 123) is True
    assert eval_leaf("7000", "gt", 100) is False
    assert eval_leaf(100, "gt", "50") is False
    assert eval_leaf(True, "gte", 1) is False


def test_in_not_in_and_contains_any():
    assert eval_leaf(1, "in", [True, "1", 1]) is True
    assert eval_leaf(True, "in", [1, "true"]) is False
    assert eval_leaf("BD", "not_in", ["US", "UK"]) is True
    assert eval_leaf("BD", "not_in", []) is True
    assert eval_leaf("BD", "in", []) is False

    # Unicode NFC normalization + lowercasing
    nfc_word = "\u0995\u09be\u099c"
    assert eval_leaf("Urgent " + nfc_word + " payment", "contains_any", [nfc_word]) is True
    assert eval_leaf("Hello", "contains_any", [""]) is True
    assert eval_leaf("Hello", "contains_any", []) is False
    assert eval_leaf(123, "contains_any", ["12"]) is False


def test_empty_all_any_and_rule_combining():
    assert eval_condition({"all": []}, lambda _: None) is True
    assert eval_condition({"any": []}, lambda _: None) is False

    rules = [
        {
            "id": "R-B",
            "priority": 10,
            "enabled": True,
            "when": {"all": []},
            "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False},
            "stop": False,
        },
        {
            "id": "R-A",
            "priority": 10,
            "enabled": True,
            "when": {"all": []},
            "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False},
            "stop": False,
        },
        {
            "id": "R-C",
            "priority": 20,
            "enabled": True,
            "when": {"all": []},
            "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
            "stop": True,
        },
        {
            "id": "R-DISABLED",
            "priority": 1,
            "enabled": False,
            "when": {"fact": "f.agents_90m", "op": "gte", "value": 1},
            "then": {"decision": "DECLINE", "reason": "CARD_TESTING", "freeze": True},
            "stop": True,
        },
    ]
    sorted_r = sort_compiled_rules(rules)
    assert [r["id"] for r in sorted_r] == ["R-A", "R-B", "R-C"]  # R-A < R-B tie-break
    assert extract_live_rule_facts(sorted_r) == []  # disabled rule's fact excluded

    dec, reasons, matched_ids, freeze = evaluate_ruleset(
        sorted_r, {"decision": "APPROVE", "reason": "NONE"}, lambda _: None
    )
    assert dec == "DECLINE"
    assert reasons == ["ACCOUNT_TAKEOVER"]  # only reasons from winning decision (DECLINE)
    assert matched_ids == ["R-A", "R-B", "R-C"]
    assert freeze is True


def test_combine_multiple_winning_reasons_only():
    dec, reasons, freeze = combine_matched_outcomes(
        [
            {"then": {"decision": "APPROVE", "reason": "NONE", "freeze": False}},
            {"then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False}},
            {"then": {"decision": "HOLD", "reason": "CARD_TESTING", "freeze": False}},
            {"then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False}},
        ],
        {"decision": "APPROVE", "reason": "NONE"},
    )
    assert (dec, reasons, freeze) == ("HOLD", ["MULE_ACTIVITY", "CARD_TESTING"], False)


def test_combine_all_none_reasons():
    dec, reasons, freeze = combine_matched_outcomes(
        [{"then": {"decision": "HOLD", "reason": "NONE", "freeze": False}}],
        {"decision": "APPROVE", "reason": "NONE"},
    )
    assert (dec, reasons, freeze) == ("HOLD", ["NONE"], False)
