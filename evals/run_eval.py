"""Measure how often the app answers correctly.

For every case in evals/cases.toml, this runs the app's full pipeline
(Gemini writes SQL -> safety check -> BigQuery, with retries) and compares the
result with the hand-written reference SQL.

Run from the project folder:
    python -m evals.run_eval
    python -m evals.run_eval --only top_country,india_genres

Writes a report to evals/results.md.
"""

from __future__ import annotations

import argparse
import datetime as dt
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from chat_engine import ChatEngine, QueryFailedError, Settings
from evals.compare import results_match

HERE = Path(__file__).parent


@dataclass
class CaseResult:
    """Outcome of one evaluation question."""

    case_id: str
    question: str
    passed: bool
    attempts: int
    note: str = ""


def load_cases(only: Optional[set[str]] = None) -> list[dict]:
    """Read the cases file, optionally keeping only some case ids."""
    with open(HERE / "cases.toml", "rb") as file:
        cases = tomllib.load(file)["cases"]
    return [c for c in cases if not only or c["id"] in only]


def run_case(engine: ChatEngine, schema: str, case: dict) -> CaseResult:
    """Run one case through the app and compare with the reference answer."""
    expected = engine.run_query(case["sql"].format(table=engine.table_name))
    try:
        result = engine.answer_question(case["question"], schema=schema)
    except QueryFailedError as exc:
        last_error = (exc.attempts[-1].error or "") if exc.attempts else ""
        note = "query failed: " + " ".join(last_error.split())[:120].replace("|", "/")
        return CaseResult(case["id"], case["question"], False, len(exc.attempts), note)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        # For example the Gemini rate limit, even after waiting. Keep going.
        return CaseResult(case["id"], case["question"], False, 0, f"error: {str(exc)[:80]}")

    passed = results_match(expected, result.rows)
    note = "" if passed else f"expected {len(expected)} rows, got {len(result.rows)}"
    return CaseResult(case["id"], case["question"], passed, len(result.attempts), note)


def write_report(results: list[CaseResult], model: str) -> str:
    """Build a markdown report and save it to evals/results.md."""
    total = len(results)
    passed = [r for r in results if r.passed]
    first_try = [r for r in passed if r.attempts == 1]
    lines = [
        "# Evaluation results",
        "",
        f"- Date: {dt.date.today().isoformat()}",
        f"- Model: `{model}`",
        f"- **Correct: {len(passed)}/{total} ({100 * len(passed) / max(total, 1):.0f}%)**",
        f"- Correct on the first try: {len(first_try)}",
        f"- Correct after a retry fixed the SQL: {len(passed) - len(first_try)}",
        "",
        "| Case | Question | Result | Attempts | Note |",
        "|---|---|---|---|---|",
    ]
    for r in results:
        lines.append(
            f"| {r.case_id} | {r.question} | {'✅ pass' if r.passed else '❌ fail'} "
            f"| {r.attempts} | {r.note} |"
        )
    report = "\n".join(lines) + "\n"
    (HERE / "results.md").write_text(report, encoding="utf-8")
    return report


def main() -> None:
    """Run all (or some) cases and print the report."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--only", help="comma-separated case ids to run")
    args = parser.parse_args()
    only = set(args.only.split(",")) if args.only else None

    engine = ChatEngine(Settings.from_env())
    schema = engine.get_table_schema()
    cases = load_cases(only)

    results = []
    for number, case in enumerate(cases, start=1):
        print(f"[{number}/{len(cases)}] {case['id']} ...", flush=True)
        results.append(run_case(engine, schema, case))

    print()
    print(write_report(results, engine.settings.model_name))
    print(f"Saved to {HERE / 'results.md'}")
    print("Tip: the Gemini free tier allows about 5 requests a minute, so the run waits "
          "when it hits that limit.")


if __name__ == "__main__":
    main()
