"""Save every question, its SQL, cost and outcome, plus thumbs up/down, to BigQuery.

The tables and views are created by Terraform (infra/). Rows are written with
BigQuery *load jobs*, which are free and also work in the BigQuery sandbox
(where INSERT statements and streaming inserts are not allowed).

Logging never breaks the app: if a write fails, the error is printed and the
app carries on.
"""

from __future__ import annotations

import datetime as dt
import json
import sys
import uuid
from pathlib import Path
from typing import Any, Optional

from chat_engine import QueryFailedError, QueryResult

SCHEMA_DIR = Path(__file__).parent / "infra" / "schemas"
MAX_ERROR_CHARS = 1000


def new_id() -> str:
    """A random id for a question or a session."""
    return uuid.uuid4().hex


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def load_schema(name: str):
    """Read a table schema from infra/schemas/<name>.json (shared with Terraform)."""
    from google.cloud import bigquery  # pylint: disable=import-outside-toplevel

    fields = json.loads((SCHEMA_DIR / f"{name}.json").read_text(encoding="utf-8"))
    return [bigquery.SchemaField.from_api_repr(f) for f in fields]


def question_record(
    *, question_id: str, session_id: str, dataset: str, model: str, question: str,
    result: Optional[QueryResult] = None, error: Optional[Exception] = None,
) -> dict[str, Any]:
    """One row for the query_log table, from a result or an error."""
    record: dict[str, Any] = {
        "question_id": question_id,
        "session_id": session_id,
        "asked_at": _now(),
        "dataset": dataset,
        "model": model,
        "question": question,
        "succeeded": result is not None,
    }
    if result is not None:
        record.update(
            final_sql=result.sql,
            attempts=len(result.attempts),
            result_rows=len(result.rows),
            estimated_bytes=result.estimated_bytes,
            bytes_processed=result.bytes_processed,
            bytes_billed=result.bytes_billed,
            cache_hit=result.cache_hit,
            seconds=round(result.seconds, 3),
        )
    elif error is not None:
        attempts = getattr(error, "attempts", []) or []
        record.update(
            final_sql=attempts[-1].sql if attempts else None,
            attempts=len(attempts),
            error_type=error.kind if isinstance(error, QueryFailedError) else "app_error",
            error=str(error)[:MAX_ERROR_CHARS],
        )
    return record


class QueryLogger:
    """Writes rows to <dataset>.query_log and <dataset>.feedback with load jobs."""

    def __init__(self, bq_client: Any, log_dataset: str):
        self.bq = bq_client
        self.log_dataset = log_dataset.strip("`")
        self._schemas: dict[str, Any] = {}

    def table(self, name: str) -> str:
        """Full name of one of the log tables or views."""
        return f"{self.log_dataset}.{name}"

    def _write(self, table: str, row: dict[str, Any]) -> None:
        from google.cloud import bigquery  # pylint: disable=import-outside-toplevel

        if table not in self._schemas:
            self._schemas[table] = load_schema(table)
        config = bigquery.LoadJobConfig(
            schema=self._schemas[table],
            source_format=bigquery.SourceFormat.NEWLINE_DELIMITED_JSON,
            write_disposition=bigquery.WriteDisposition.WRITE_APPEND,
        )
        try:
            # Starts the load job and returns at once; the row appears a few seconds later.
            self.bq.load_table_from_json([row], self.table(table), job_config=config)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            print(f"[query_log] could not write to {self.table(table)}: {exc}", file=sys.stderr)

    def log_question(self, record: dict[str, Any]) -> None:
        """Save one question (see question_record)."""
        self._write("query_log", record)

    def log_feedback(self, question_id: str, session_id: str, rating: str) -> None:
        """Save a thumbs up ("up") or thumbs down ("down") for a question."""
        if rating not in ("up", "down"):
            raise ValueError("rating must be 'up' or 'down'")
        self._write("feedback", {
            "question_id": question_id, "session_id": session_id,
            "rated_at": _now(), "rating": rating,
        })

    def _rows(self, sql: str) -> list[dict[str, Any]]:
        return [dict(row.items()) for row in self.bq.query(sql).result()]

    def daily_usage(self, days: int = 30) -> list[dict[str, Any]]:
        """Questions, success rate, cost and feedback per day (from the daily_usage view)."""
        return self._rows(
            f"SELECT * FROM `{self.table('daily_usage')}` "
            f"WHERE day >= DATE_SUB(CURRENT_DATE(), INTERVAL {int(days)} DAY) ORDER BY day"
        )

    def recent_problems(self, limit: int = 20) -> list[dict[str, Any]]:
        """Latest failed or thumbs-down questions, to see what to improve."""
        return self._rows(
            f"SELECT asked_at, question, error_type, rating, final_sql "
            f"FROM `{self.table('question_feedback')}` "
            f"WHERE NOT succeeded OR rating = 'down' ORDER BY asked_at DESC LIMIT {int(limit)}"
        )
