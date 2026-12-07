"""Tests for the evaluation helpers (no cloud access needed)."""

from decimal import Decimal

import pytest

from chat_engine import Dataset
from evals.compare import results_match
from evals.run_eval import CaseResult, build_report, load_cases, reference_sql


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


@pytest.mark.parametrize("name", ["thelook_ecommerce", "netflix"])
def test_cases_files_are_valid(name):
    dataset = Dataset.load(name, "my-project")
    cases = load_cases(dataset.cases_path)
    assert len(cases) >= 10
    assert len({c["id"] for c in cases}) == len(cases)
    for case in cases:
        assert case["question"].strip()
        sql = reference_sql(case, dataset.table_names)  # every placeholder can be filled in
        assert "{" not in sql and "`" in sql


def test_thelook_cases_cover_joins_and_rules():
    cases = load_cases(Dataset.load("thelook_ecommerce").cases_path)
    assert sum("join" in c["tags"] for c in cases) >= 5
    assert sum("rule" in c["tags"] for c in cases) >= 5


def test_report_groups_by_kind_of_question():
    results = [
        CaseResult("a", "q", True, 1, tags=[], seconds=2.0),
        CaseResult("b", "q", False, 2, "wrong answer", tags=["join", "rule"], seconds=4.0,
                   sql="SELECT bad"),
        CaseResult("c", "q", True, 2, tags=["rule"], seconds=3.0),
    ]
    report = build_report(results, "m", "shop", "with-dictionary")
    assert "**Correct: 2/3 (67%)**" in report
    assert "Correct after a retry fixed the SQL: 1" in report
    assert "| Needs a data dictionary rule | 1/2 (50%) |" in report
    assert "| Needs a join | 0/1 (0%) |" in report
    assert "Average time per question: 3.0s" in report
    assert "**b**: q" in report and "SELECT bad" in report
