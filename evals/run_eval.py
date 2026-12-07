"""Measure how often the app answers correctly.

For every case in datasets/<DATASET>/cases.toml, this runs the app's full
pipeline (Gemini writes SQL -> safety check -> dry run -> BigQuery, with
retries) and compares the result with the hand-written reference SQL.

Run from the project folder:
    python -m evals.run_eval                          # with the data dictionary
    python -m evals.run_eval --no-dictionary          # without it, to measure what it adds
    python -m evals.run_eval --only revenue_2025,aov_2025

Writes a report to evals/results/<dataset>-<label>.md.
"""

from __future__ import annotations

import argparse
import datetime as dt
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from chat_engine import ChatEngine, QueryFailedError, Settings
from evals.compare import results_match

RESULTS_DIR = Path(__file__).parent / "results"


@dataclass
class CaseResult:
    """Outcome of one evaluation question."""

    case_id: str
    question: str
    passed: bool
    attempts: int
    note: str = ""
    tags: list[str] = field(default_factory=list)
    seconds: float = 0.0
    bytes_processed: int = 0
    sql: str = ""  # the app's final SQL, shown in the report for failed cases


def load_cases(path: Path, only: Optional[set[str]] = None) -> list[dict]:
    """Read a cases file, optionally keeping only some case ids."""
    with open(path, "rb") as file:
        cases = tomllib.load(file)["cases"]
    return [c for c in cases if not only or c["id"] in only]


def reference_sql(case: dict, table_names: dict[str, str]) -> str:
    """Fill the table placeholders ({orders}, {users}, ... or {table}) in a case's SQL."""
    first = next(iter(table_names.values()))
    return case["sql"].format(table=first, **table_names)


def run_case(engine: ChatEngine, schema: str, case: dict) -> CaseResult:
    """Run one case through the app and compare with the reference answer."""
    tags = list(case.get("tags", []))
    expected = engine.run_query(reference_sql(case, engine.table_names))
    started = time.perf_counter()
    try:
        result = engine.answer_question(case["question"], schema=schema)
    except QueryFailedError as exc:
        last_error = (exc.attempts[-1].error or "") if exc.attempts else ""
        note = "query failed: " + " ".join(last_error.split())[:120].replace("|", "/")
        last_sql = exc.attempts[-1].sql if exc.attempts else ""
        return CaseResult(case["id"], case["question"], False, len(exc.attempts), note, tags,
                          time.perf_counter() - started, sql=last_sql)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        # For example the Gemini rate limit, even after waiting. Keep going.
        return CaseResult(case["id"], case["question"], False, 0,
                          f"error: {' '.join(str(exc).split())[:80]}", tags)

    passed = results_match(expected, result.rows)
    note = "" if passed else f"wrong answer (expected {len(expected)} rows, got {len(result.rows)})"
    return CaseResult(case["id"], case["question"], passed, len(result.attempts), note, tags,
                      result.seconds, result.bytes_processed or 0, result.sql)


def _pct(part: int, whole: int) -> str:
    return f"{100 * part / whole:.0f}%" if whole else "n/a"


def _by_kind(results: list[CaseResult]) -> list[str]:
    """A small table: accuracy for plain questions, rule questions and join questions."""
    lines = ["| Kind of question | Correct |", "|---|---|"]
    groups = {
        "No join, no special rule": [r for r in results if not r.tags],
        "Needs a data dictionary rule": [r for r in results if "rule" in r.tags],
        "Needs a join": [r for r in results if "join" in r.tags],
    }
    for name, group in groups.items():
        if group:
            ok = sum(r.passed for r in group)
            lines.append(f"| {name} | {ok}/{len(group)} ({_pct(ok, len(group))}) |")
    return lines


def build_report(results: list[CaseResult], model: str, dataset: str, label: str) -> str:
    """Build a markdown report of one evaluation run."""
    total = len(results)
    passed = [r for r in results if r.passed]
    first_try = [r for r in passed if r.attempts == 1]
    answered = [r for r in results if r.seconds]
    lines = [
        f"# Evaluation results: {dataset} ({label})",
        "",
        f"- Date: {dt.date.today().isoformat()}",
        f"- Model: `{model}`",
        f"- **Correct: {len(passed)}/{total} ({_pct(len(passed), total)})**",
        f"- Correct on the first try: {len(first_try)}",
        f"- Correct after a retry fixed the SQL: {len(passed) - len(first_try)}",
    ]
    if answered:
        avg_seconds = sum(r.seconds for r in answered) / len(answered)
        lines.append(f"- Average time per question: {avg_seconds:.1f}s")
    scanned_mb = sum(r.bytes_processed for r in results) / 1e6
    lines.append(f"- Data scanned by the app's queries: {scanned_mb:.0f} MB")

    lines += ["", *_by_kind(results)]

    lines += ["", "| Case | Question | Result | Attempts | Note |", "|---|---|---|---|---|"]
    for r in results:
        lines.append(
            f"| {r.case_id} | {r.question} | {'✅ pass' if r.passed else '❌ fail'} "
            f"| {r.attempts} | {r.note} |"
        )
    failed = [r for r in results if not r.passed and r.sql]
    if failed:
        lines += ["", "## SQL the app wrote for the failed cases"]
        for r in failed:
            lines += ["", f"**{r.case_id}**: {r.question}", "", "```sql", r.sql.strip(), "```"]
    return "\n".join(lines) + "\n"


def main() -> None:
    """Run all (or some) cases and print the report."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--only", help="comma-separated case ids to run")
    parser.add_argument("--no-dictionary", action="store_true",
                        help="leave the data dictionary out of the prompt")
    parser.add_argument("--label", help="name for this run in the report file name")
    args = parser.parse_args()
    only = set(args.only.split(",")) if args.only else None

    settings = Settings.from_env()
    settings.use_data_dictionary = not args.no_dictionary
    engine = ChatEngine(settings)
    schema = engine.get_schema()
    cases = load_cases(engine.dataset.cases_path, only)
    label = args.label or ("no-dictionary" if args.no_dictionary else "with-dictionary")

    results = []
    for number, case in enumerate(cases, start=1):
        print(f"[{number}/{len(cases)}] {case['id']} ...", flush=True)
        results.append(run_case(engine, schema, case))

    report = build_report(results, settings.model_name, engine.dataset.name, label)
    RESULTS_DIR.mkdir(exist_ok=True)
    path = RESULTS_DIR / f"{engine.dataset.name}-{label}.md"
    path.write_text(report, encoding="utf-8")
    print()
    print(report)
    print(f"Saved to {path}")
    print("Tip: the Gemini free tier allows only a few requests a minute, so the run waits "
          "when it hits that limit.")


if __name__ == "__main__":
    main()
