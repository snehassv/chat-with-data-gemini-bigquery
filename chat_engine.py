"""Core logic for "Chat with Your Data".

Turns a plain-English question into BigQuery SQL with Gemini, checks that the
SQL is read-only, runs it on BigQuery (retrying with AI-assisted fixes when a
query fails), and summarizes the results in plain English.

Both the command-line app (app.py) and the Streamlit app (streamlit_app.py)
use this module, so the logic lives in one place.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import time
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional

from dotenv import load_dotenv

# Default cost guard: a single query may scan at most 1 GB.
DEFAULT_MAX_BYTES_BILLED = 1_000_000_000
DEFAULT_MAX_ATTEMPTS = 4
DEFAULT_ROW_LIMIT = 100
# Most rows sent to the model for the summary. Matches the SQL row limit, so
# a normal result is never cut off (cutting it off made answers incomplete).
SUMMARY_ROW_LIMIT = DEFAULT_ROW_LIMIT
# When Gemini says "too many requests" (HTTP 429, common on the free tier) or
# "model overloaded" (HTTP 503), wait and try again this many times.
RATE_LIMIT_RETRIES = 3
MAX_RATE_LIMIT_WAIT_SECONDS = 65
# How many earlier questions are sent to the model for follow-up questions.
HISTORY_TURNS = 3
# Text columns with this many distinct values or fewer get example values in
# the schema, so the model uses exact spellings (for example 'India', not 'IN').
MAX_DISTINCT_FOR_EXAMPLES = 50
EXAMPLE_VALUES = 10
DEFAULT_DATA_DICTIONARY = "data_dictionary.md"

# Keywords that can change data, change permissions or run scripts.
# They are matched as whole words, so a column such as `last_updated`
# or `is_deleted` is still allowed. REPLACE is not listed because it is also
# a normal string function; CREATE OR REPLACE is already caught by CREATE.
FORBIDDEN_KEYWORDS = (
    "INSERT", "UPDATE", "DELETE", "MERGE", "TRUNCATE",
    "CREATE", "DROP", "ALTER",
    "GRANT", "REVOKE",
    "CALL", "EXECUTE", "DECLARE", "BEGIN", "EXPORT", "LOAD",
)

# BigQuery errors that will not be fixed by rewriting the SQL.
NON_RETRYABLE_PATTERNS = (
    "access denied",
    "permission",
    "not authorized",
    "quota exceeded",
    "billing",
    "credentials",
    "authentication",
    "not found: dataset",
    "unsafe sql",
    "bytes billed",
)

# Numeric columns that only number the rows; never worth charting.
RANK_COLUMN_NAMES = {"rn", "rank", "row_num", "row_number", "ranking"}


class UnsafeSQLError(ValueError):
    """Raised when generated SQL could change data. These are never retried."""


class InvalidSQLError(ValueError):
    """Raised when the model's reply is not a usable query. The model gets another try."""


@dataclass
class Settings:
    """App settings, read from environment variables (or a .env file)."""

    model_api_key: str
    model_name: str
    table_name: str
    bq_project_id: Optional[str] = None
    max_bytes_billed: int = DEFAULT_MAX_BYTES_BILLED
    data_dictionary_path: str = DEFAULT_DATA_DICTIONARY

    @classmethod
    def from_env(cls) -> "Settings":
        """Load settings from the environment and fail early if any are missing."""
        load_dotenv()
        required = {
            "MODEL_API_KEY": os.getenv("MODEL_API_KEY"),
            "MODEL_NAME": os.getenv("MODEL_NAME"),
            "TABLE_NAME": os.getenv("TABLE_NAME"),
        }
        missing = [name for name, value in required.items() if not value]
        if missing:
            raise ValueError(
                f"Missing {', '.join(missing)}. Copy .env.example to .env and fill it in."
            )
        return cls(
            model_api_key=required["MODEL_API_KEY"],
            model_name=required["MODEL_NAME"],
            table_name=required["TABLE_NAME"],
            bq_project_id=os.getenv("BQ_PROJECT_ID") or None,
            max_bytes_billed=int(os.getenv("MAX_BYTES_BILLED", str(DEFAULT_MAX_BYTES_BILLED))),
            data_dictionary_path=os.getenv("DATA_DICTIONARY_PATH", DEFAULT_DATA_DICTIONARY),
        )


@dataclass
class Attempt:
    """One try at running a query, kept so the UI can show what happened."""

    number: int
    sql: str
    succeeded: bool
    error: Optional[str] = None


@dataclass
class QueryResult:
    """The final SQL, its rows, and every attempt made to get there."""

    sql: str
    rows: list[dict[str, Any]]
    attempts: list[Attempt] = field(default_factory=list)
    bytes_processed: Optional[int] = None
    seconds: float = 0.0


@dataclass
class Turn:
    """An earlier question and the SQL that answered it, for follow-up questions."""

    question: str
    sql: str


@dataclass
class ChartSpec:
    """Which columns to chart, chosen from the shape of the results."""

    kind: str  # "bar" or "line"
    x: str
    y: str
    color: Optional[str] = None
    stack: bool = False  # stacked bars instead of side-by-side groups


def clean_sql(text: str) -> str:
    """Remove markdown fences and any sentence the model wrote before the SQL."""
    text = re.sub(r"```(?:sql)?", "", text, flags=re.IGNORECASE).strip()
    if not re.match(r"(SELECT|WITH)\b", text, flags=re.IGNORECASE):
        # For example "Here is the query:\nSELECT ..." -> keep from SELECT on.
        start = re.search(r"^\s*(SELECT|WITH)\b", text, flags=re.IGNORECASE | re.MULTILINE)
        before = text[: start.start()] if start else ""
        # Only drop the lead-in if it is plain text, never if it holds SQL that
        # changes data (that must still reach the safety check and be blocked).
        if start and not any(re.search(rf"\b{k}\b", before, re.IGNORECASE) for k in FORBIDDEN_KEYWORDS):
            text = text[start.start():].strip()
    return text


def _strip_comments_and_strings(sql: str) -> str:
    """Hide comments and quoted text so keyword checks only see real SQL."""
    sql = re.sub(r"--[^\n]*", " ", sql)
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    sql = re.sub(r"'(?:[^'\\]|\\.)*'", "''", sql)
    sql = re.sub(r'"(?:[^"\\]|\\.)*"', '""', sql)
    return sql


def validate_sql(sql: str, table_name: str) -> str:
    """Check that `sql` is one read-only query on the expected table.

    Returns the SQL without a trailing semicolon. Raises UnsafeSQLError if
    the query could change data or reads from the wrong table.
    """
    sql = sql.strip().rstrip(";").strip()
    if not sql:
        raise InvalidSQLError("Invalid SQL: the reply was empty. Return only the SQL query.")

    code = _strip_comments_and_strings(sql)

    if ";" in code:
        raise UnsafeSQLError("Unsafe SQL: only one statement is allowed.")

    # Dangerous keywords are checked first, so they are always blocked (never retried).
    for keyword in FORBIDDEN_KEYWORDS:
        if re.search(rf"\b{keyword}\b", code, flags=re.IGNORECASE):
            raise UnsafeSQLError(f"Unsafe SQL: '{keyword}' is not allowed.")

    if not re.match(r"^\s*(SELECT|WITH)\b", code, flags=re.IGNORECASE):
        raise InvalidSQLError(
            "Invalid SQL: the reply must be only a query starting with SELECT or WITH, "
            "with no other text."
        )

    if table_name.strip("`") not in sql:
        raise InvalidSQLError(
            f"Invalid SQL: the query must read from `{table_name.strip('`')}`."
        )

    return sql


def should_retry(error_message: str) -> bool:
    """Return False for errors that a rewritten query cannot fix."""
    message = error_message.lower()
    return not any(pattern in message for pattern in NON_RETRYABLE_PATTERNS)


def rate_limit_wait_seconds(exc: Exception) -> Optional[float]:
    """Seconds to wait if `exc` is a temporary Gemini error, otherwise None.

    429 = too many requests (wait as long as Gemini asks); 503 = model busy.
    """
    message = str(exc)
    code = getattr(exc, "code", None)
    if code == 503 or "503 UNAVAILABLE" in message:
        return 15.0
    if code != 429 and "RESOURCE_EXHAUSTED" not in message:
        return None
    if "PerDay" in message:
        return None  # the daily limit: waiting a minute will not help
    match = re.search(r"retry in ([0-9.]+)s", message, flags=re.IGNORECASE) or re.search(
        r"retryDelay'?\"?:\s*'?\"?([0-9.]+)s", message
    )
    wait = float(match.group(1)) + 1 if match else 30.0
    return min(wait, MAX_RATE_LIMIT_WAIT_SECONDS)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float, Decimal)) and not isinstance(value, bool)


def _is_date(value: Any) -> bool:
    return isinstance(value, (dt.date, dt.datetime))


def pick_chart(rows: list[dict[str, Any]]) -> Optional[ChartSpec]:
    """Choose a simple chart for the results, or None if a chart would not help.

    - dates + a number            -> line chart
    - a category + a number       -> bar chart
    - two categories + a number   -> grouped bar chart (second category as color),
      or stacked bars when most groups would have gaps (for example "top 3 genres
      per country" out of 8 genres)
    """
    if not 2 <= len(rows) <= 60:
        return None

    columns = list(rows[0].keys())

    def every(check) -> list[str]:
        return [
            col for col in columns
            if all(row.get(col) is None or check(row.get(col)) for row in rows)
            and any(row.get(col) is not None for row in rows)
        ]

    numbers = [c for c in every(_is_number) if c.lower() not in RANK_COLUMN_NAMES]
    dates = every(_is_date)
    # Text columns with a single value (for example country = 'India' after a
    # filter) add nothing to a chart, so skip them.
    texts = [c for c in every(lambda v: isinstance(v, str)) if len({r.get(c) for r in rows}) > 1]
    if not numbers:
        return None

    if dates:
        color = texts[0] if texts and len({r.get(texts[0]) for r in rows}) <= 10 else None
        return ChartSpec(kind="line", x=dates[0], y=numbers[0], color=color)

    if not texts or len({r.get(texts[0]) for r in rows}) > 30:
        return None

    color, stack = None, False
    if len(texts) > 1 and len({r.get(texts[1]) for r in rows}) <= 12:
        color = texts[1]
        groups = len({r.get(texts[0]) for r in rows})
        colors = len({r.get(color) for r in rows})
        pairs = len({(r.get(texts[0]), r.get(color)) for r in rows})
        # Side-by-side bars leave empty slots when each group has only some colors.
        stack = pairs < 0.75 * groups * colors
    return ChartSpec(kind="bar", x=texts[0], y=numbers[0], color=color, stack=stack)


class ChatEngine:
    """Answers questions about one BigQuery table using Gemini."""

    def __init__(self, settings: Settings, llm_client: Any = None, bq_client: Any = None):
        self.settings = settings
        if llm_client is None:
            from google import genai  # pylint: disable=import-outside-toplevel
            llm_client = genai.Client(api_key=settings.model_api_key)
        if bq_client is None:
            from google.cloud import bigquery  # pylint: disable=import-outside-toplevel
            bq_client = bigquery.Client(project=settings.bq_project_id)
        self.llm = llm_client
        self.bq = bq_client
        self.sleep = time.sleep  # replaced in tests so they don't really wait

    @property
    def table_name(self) -> str:
        """The fully qualified table name, for example project.dataset.table."""
        return self.settings.table_name

    def _ask_model(self, prompt: str) -> str:
        """Call Gemini, waiting and retrying if the rate limit is hit."""
        for retry in range(RATE_LIMIT_RETRIES + 1):
            try:
                response = self.llm.models.generate_content(
                    model=self.settings.model_name, contents=prompt
                )
                return (response.text or "").strip()
            except Exception as exc:  # pylint: disable=broad-exception-caught
                if "PerDay" in str(exc):
                    raise DailyLimitError(
                        f"Gemini's daily free limit for {self.settings.model_name} is used up. "
                        "It resets at midnight Pacific time. To keep going today, set "
                        "MODEL_NAME in .env to another model."
                    ) from exc
                wait = rate_limit_wait_seconds(exc)
                if wait is None or retry == RATE_LIMIT_RETRIES:
                    raise
                self.sleep(wait)
        raise RuntimeError("unreachable")  # the loop always returns or raises

    # ---------- schema ----------

    def list_columns(self) -> list[tuple[str, str, str]]:
        """Return (name, type, description) for each column in the table."""
        table = self.bq.get_table(self.table_name)
        return [(c.name, c.field_type, c.description or "") for c in table.schema]

    def _example_values(self, columns: list[tuple[str, str, str]]) -> dict[str, list[str]]:
        """Most common values of low-cardinality text columns, in one small query."""
        text_cols = [name for name, kind, _ in columns if kind == "STRING"]
        if not text_cols:
            return {}
        parts = []
        for name in text_cols:
            parts.append(f"APPROX_COUNT_DISTINCT(`{name}`) AS `{name}__n`")
            parts.append(f"APPROX_TOP_COUNT(`{name}`, {EXAMPLE_VALUES}) AS `{name}__top`")
        sql = f"SELECT {', '.join(parts)} FROM `{self.table_name}`"
        try:
            row = self.run_query(sql)[0]
        except Exception:  # pylint: disable=broad-exception-caught
            return {}  # examples are a nice extra; the app works without them
        examples = {}
        for name in text_cols:
            if (row.get(f"{name}__n") or 0) <= MAX_DISTINCT_FOR_EXAMPLES:
                top = row.get(f"{name}__top") or []
                examples[name] = [str(item["value"]) for item in top if item["value"] is not None]
        return examples

    def load_data_dictionary(self) -> str:
        """Read the optional data dictionary (column meanings and business rules)."""
        path = Path(self.settings.data_dictionary_path)
        return path.read_text(encoding="utf-8").strip() if path.is_file() else ""

    def get_table_schema(self) -> str:
        """Describe the table so the model knows its columns, values and rules."""
        columns = self.list_columns()
        examples = self._example_values(columns)
        lines = [f"Table: {self.table_name}", "", "Columns:"]
        for name, kind, description in columns:
            line = f"- {name} ({kind})"
            if description:
                line += f": {description}"
            if examples.get(name):
                line += f" | example values: {', '.join(examples[name])}"
            lines.append(line)
        dictionary = self.load_data_dictionary()
        if dictionary:
            lines += ["", "Data dictionary (follow these rules):", dictionary]
        return "\n".join(lines)

    # ---------- SQL ----------

    def _sql_rules(self) -> str:
        return f"""Rules:
1. Return ONLY one valid BigQuery SELECT query. No markdown fences, no explanation.
2. Use ONLY the table and columns in the schema, and follow the data dictionary.
3. Always write the table name as `{self.table_name}` (with backticks).
4. Limit results to {DEFAULT_ROW_LIMIT} rows unless the question asks for a single aggregate.
5. Never use INSERT, UPDATE, DELETE, MERGE, CREATE, DROP, ALTER or TRUNCATE.
6. If the question is ambiguous, make the most reasonable assumption.
7. If the question mentions age groups, create age buckets with CASE.
8. If the question defines a metric (for example an engagement score), calculate it explicitly.
9. For "top N" questions, use ROW_NUMBER() or RANK() and filter on it.
10. If a column is boolean or categorical, convert it with CASE instead of a direct CAST.
11. Match text values exactly as shown in the example values.
12. Give result columns short, clear names."""

    @staticmethod
    def _history_text(history: Optional[list[Turn]]) -> str:
        if not history:
            return ""
        recent = history[-HISTORY_TURNS:]
        blocks = [f"Q: {turn.question}\nSQL:\n{turn.sql}" for turn in recent]
        return (
            "Earlier in this conversation (the new question may be a follow-up, "
            "for example 'now only for India'):\n\n" + "\n\n".join(blocks) + "\n\n"
        )

    def generate_sql(self, question: str, schema: str, history: Optional[list[Turn]] = None) -> str:
        """Ask the model to write SQL for the user's question."""
        prompt = f"""You are an expert data analyst writing BigQuery SQL.

{schema}

{self._sql_rules()}

{self._history_text(history)}User question:
{question}"""
        return clean_sql(self._ask_model(prompt))

    def fix_sql(
        self, question: str, schema: str, failed_sql: str, error: str,
        history: Optional[list[Turn]] = None,
    ) -> str:
        """Ask the model to repair a query, using the error BigQuery returned."""
        prompt = f"""You are an expert data analyst fixing BigQuery SQL.

{self._history_text(history)}The user question was:
{question}

{schema}

This SQL failed:
{failed_sql}

BigQuery returned this error:
{error}

Fix the SQL so it answers the question.

{self._sql_rules()}"""
        return clean_sql(self._ask_model(prompt))

    def _run_job(self, sql: str):
        """Run a query with a cap on how many bytes it may scan; return the job."""
        from google.cloud import bigquery  # pylint: disable=import-outside-toplevel

        job_config = bigquery.QueryJobConfig(maximum_bytes_billed=self.settings.max_bytes_billed)
        return self.bq.query(sql, job_config=job_config)

    def run_query(self, sql: str) -> list[dict[str, Any]]:
        """Run a read-only query and return its rows as dictionaries."""
        return [dict(row.items()) for row in self._run_job(sql).result()]

    def answer_question(
        self,
        question: str,
        schema: Optional[str] = None,
        history: Optional[list[Turn]] = None,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    ) -> QueryResult:
        """Generate SQL, run it once, and retry with fixes if it fails."""
        started = time.perf_counter()
        schema = schema or self.get_table_schema()
        sql = self.generate_sql(question, schema, history)
        attempts: list[Attempt] = []

        for number in range(1, max_attempts + 1):
            try:
                safe_sql = validate_sql(sql, self.table_name)
                job = self._run_job(safe_sql)
                rows = [dict(row.items()) for row in job.result()]
            except Exception as exc:  # pylint: disable=broad-exception-caught
                # BigQuery and the safety check raise many error types; all are
                # recorded and, when it makes sense, sent back to the model.
                error = str(exc)
                attempts.append(Attempt(number, sql, succeeded=False, error=error))
                if number == max_attempts or not should_retry(error):
                    break
                sql = self.fix_sql(question, schema, sql, error, history)
            else:
                attempts.append(Attempt(number, safe_sql, succeeded=True))
                return QueryResult(
                    sql=safe_sql,
                    rows=rows,
                    attempts=attempts,
                    bytes_processed=getattr(job, "total_bytes_processed", None),
                    seconds=time.perf_counter() - started,
                )

        last_error = attempts[-1].error if attempts else "unknown error"
        raise QueryFailedError(
            f"Query failed after {len(attempts)} attempt(s). Last error: {last_error}",
            attempts,
        )

    def summarize(
        self, question: str, rows: list[dict[str, Any]], history: Optional[list[Turn]] = None
    ) -> str:
        """Explain the query results in plain English."""
        if not rows:
            return "No matching data was found."
        shown = rows[:SUMMARY_ROW_LIMIT]
        note = (
            f"Only the first {len(shown)} of {len(rows)} rows are included below; "
            "say so in your answer."
            if len(rows) > len(shown)
            else f"All {len(rows)} rows are included below."
        )
        earlier = ""
        if history:
            recent = " | ".join(t.question for t in history[-HISTORY_TURNS:])
            earlier = f"Earlier questions: {recent}\n\n"
        prompt = f"""You are a helpful data assistant.

{earlier}A user asked:
{question}

The SQL query returned this JSON. {note}
{json.dumps(shown, default=str)}

Write a short, clear answer in plain English. Lead with the main finding."""
        return self._ask_model(prompt)


class DailyLimitError(RuntimeError):
    """Raised when the Gemini daily request limit is used up; retrying today won't help."""


class QueryFailedError(RuntimeError):
    """Raised when no attempt produced a working query."""

    def __init__(self, message: str, attempts: list[Attempt]):
        super().__init__(message)
        self.attempts = attempts


def format_bytes(num: Optional[int]) -> str:
    """Human-friendly size, for example 2.1 MB."""
    if num is None:
        return "unknown"
    size = float(num)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1000 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1000
    return f"{size:.1f} GB"
