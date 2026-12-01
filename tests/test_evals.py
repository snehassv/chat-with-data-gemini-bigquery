"""Tests for the evaluation helpers (no cloud access needed)."""

from decimal import Decimal

from evals.compare import results_match
from evals.run_eval import load_cases


def test_same_data_with_different_names_order_and_extra_columns():
    expected = [{"country": "India", "users": 5}, {"country": "Brazil", "users": 3}]
    actual = [
        {"rank": 2, "total_users": 3, "Country": "Brazil"},
        {"rank": 1, "total_users": 5, "Country": "India"},
    ]
    assert results_match(expected, actual)


def test_numbers_match_after_rounding():
    expected = [{"genre": "Drama", "avg": Decimal("101.2")}]
    actual = [{"genre": "drama ", "avg_watch": 101.2345}]
    assert results_match(expected, actual)


def test_different_values_do_not_match():
    expected = [{"country": "India", "users": 5}]
    assert not results_match(expected, [{"country": "India", "users": 6}])


def test_row_pairing_must_match_not_just_columns():
    expected = [{"c": "A", "n": 1}, {"c": "B", "n": 2}]
    swapped = [{"c": "A", "n": 2}, {"c": "B", "n": 1}]
    assert not results_match(expected, swapped)


def test_different_row_counts_do_not_match():
    assert not results_match([{"n": 1}], [{"n": 1}, {"n": 1}])


def test_cases_file_is_valid():
    cases = load_cases()
    assert len(cases) >= 10
    assert len({c["id"] for c in cases}) == len(cases)
    for case in cases:
        assert case["question"].strip()
        assert "`{table}`" in case["sql"]
