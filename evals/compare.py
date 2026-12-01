"""Compare the app's query results with a hand-written reference answer.

Two results match when they hold the same data, even if:
- the columns have different names or come in a different order,
- the app returns extra columns (for example a rank column),
- the rows come in a different order,
- numbers differ only after the first decimal place.
"""

from __future__ import annotations

from collections import Counter
from decimal import Decimal
from itertools import permutations
from typing import Any

DECIMALS = 1


def normalize(value: Any) -> Any:
    """Make values comparable: round numbers, trim and lowercase text."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float, Decimal)):
        return round(float(value), DECIMALS)
    if isinstance(value, str):
        return value.strip().lower()
    return str(value)


def _column(rows: list[dict[str, Any]], name: str) -> list[Any]:
    return [normalize(row.get(name)) for row in rows]


def results_match(expected: list[dict[str, Any]], actual: list[dict[str, Any]]) -> bool:
    """True when `actual` contains the same data as `expected` (see module docstring)."""
    if len(expected) != len(actual):
        return False
    if not expected:
        return True

    exp_cols = list(expected[0].keys())
    act_cols = list(actual[0].keys())
    if len(act_cols) < len(exp_cols):
        return False

    # For each expected column, the actual columns holding the same values.
    candidates = []
    for exp_col in exp_cols:
        values = Counter(_column(expected, exp_col))
        options = [c for c in act_cols if Counter(_column(actual, c)) == values]
        if not options:
            return False
        candidates.append(options)

    expected_rows = Counter(tuple(normalize(r[c]) for c in exp_cols) for r in expected)
    # Try each way of pairing expected columns with actual columns.
    for mapping in permutations(act_cols, len(exp_cols)):
        if all(m in opts for m, opts in zip(mapping, candidates)):
            actual_rows = Counter(tuple(normalize(r.get(c)) for c in mapping) for r in actual)
            if actual_rows == expected_rows:
                return True
    return False
