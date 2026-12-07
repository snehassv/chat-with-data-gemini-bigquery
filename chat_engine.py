"""Core logic for "Chat with Your Data".

Turns a plain-English question into BigQuery SQL with Gemini, checks that the
SQL is safe (sql_guard.py), checks its cost with a BigQuery dry run, runs it
(retrying with AI-assisted fixes when a query fails) and summarizes the
results in plain English.

The app works on a *dataset*: a folder in datasets/ with
- dataset.toml        the tables, personal (PII) columns and example questions
- data_dictionary.md  what the columns mean, how tables join, business rules
- cases.toml          evaluation questions with hand-written reference SQL

Both the command-line app (app.py) and the Streamlit app (streamlit_app.py)
use this module, so the logic lives in one place.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import time
import tomllib
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional

from dotenv import load_dotenv

from sql_guard import (
    InvalidSQLError,
    PersonalDataError,
    TableInfo,
    UnsafeSQLError,
    validate_sql,
)

HERE = Path(__file__).parent
DATASETS_DIR = HERE / "datasets"
DEFAULT_DATASET = "thelook_ecommerce"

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
# the schema, so the model uses exact spellings (for example 'Brasil', not 'Brazil').
MAX_DISTINCT_FOR_EXAMPLES = 50
EXAMPLE_VALUES = 10
# Label added to every BigQuery job, so the app's cost is easy to find in billing.
JOB_LABELS = {"app": "chat-with-data"}

# Words that mean the model's lead-in text holds a statement, not just prose.
# clean_sql never removes such text, so the safety check still sees it.
_STATEMENT_WORDS = (
    "INSERT", "UPDATE", "DELETE", "MERGE", "TRUNCATE", "CREATE", "DROP", "ALTER",
    "GRANT", "REVOKE", "CALL", "EXECUTE", "DECLARE", "BEGIN", "EXPORT", "LOAD",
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
    "cost limit",
)

# Numeric columns that only number the rows; never worth charting.
RANK_COLUMN_NAMES = {"rn", "rank", "row_num", "row_number", "ranking"}

__all__ = [
    "Attempt", "ChartSpec", "ChatEngine", "CostLimitError", "DailyLimitError", "Dataset",
    "InvalidSQLError", "PersonalDataError", "QueryFailedError", "QueryResult", "Settings",
    "Turn", "UnsafeSQLError", "clean_sql", "error_type", "format_bytes", "pick_chart",
    "rate_limit_wait_seconds", "should_retry",
]


class CostLimitError(ValueError):
    """The dry run says the query would scan more than MAX_BYTES_BILLED. Never retried."""


class DailyLimitError(RuntimeError):
    """Raised when the Gemini daily request limit is used up; retrying today won't help."""


class QueryFailedError(RuntimeError):
    """Raised when no attempt produced a working query."""

    def __init__(self, message: str, attempts: list[Attempt], kind: str = "query_error"):
        super().__init__(message)
        self.attempts = attempts
        self.kind = kind  # see error_type()


# ---------- settings and datasets ----------

def _int_env(name: str, default: int) -> int:
    value = os.getenv(name, "").strip()
    return int(value) if value else default


@dataclass
class Settings:
    """App settings, read from environment variables (or a .env file)."""

    model_api_key: str
    model_name: str
    bq_project_id: Optional[str] = None
    dataset: str = DEFAULT_DATASET
    max_bytes_billed: int = DEFAULT_MAX_BYTES_BILLED
    use_data_dictionary: bool = True
    # project.dataset where questions and feedback are logged (see infra/). Empty = off.
    query_log_dataset: str = ""
    # Limits for a public demo. 0 = no limit.
    max_questions_per_session: int = 0
    max_questions_per_day: int = 0

    @classmethod
    def from_env(cls) -> "Settings":
        """Load settings from the environment and fail early if any are missing."""
        load_dotenv()
        required = {
            "MODEL_API_KEY": os.getenv("MODEL_API_KEY"),
            "MODEL_NAME": os.getenv("MODEL_NAME"),
        }
        missing = [name for name, value in required.items() if not value]
        if missing:
            raise ValueError(
                f"Missing {', '.join(missing)}. Copy .env.example to .env and fill it in "
                "(on Streamlit Community Cloud, add it in the app's Settings -> Secrets)."
            )
        return cls(
            model_api_key=required["MODEL_API_KEY"],
            model_name=required["MODEL_NAME"],
            bq_project_id=os.getenv("BQ_PROJECT_ID") or None,
            dataset=os.getenv("DATASET") or DEFAULT_DATASET,
            max_bytes_billed=_int_env("MAX_BYTES_BILLED", DEFAULT_MAX_BYTES_BILLED),
            query_log_dataset=os.getenv("QUERY_LOG_DATASET", "").strip(),
            max_questions_per_session=_int_env("MAX_QUESTIONS_PER_SESSION", 0),
            max_questions_per_day=_int_env("MAX_QUESTIONS_PER_DAY", 0),
        )


@dataclass
class Dataset:
    """A dataset folder: which tables to use and how to describe them."""

    name: str
    folder: Path
    title: str
    tables: list[str]  # full names: project.dataset.table
    pii_columns: dict[str, set[str]] = field(default_factory=dict)  # short table -> columns
    example_questions: list[str] = field(default_factory=list)

    @property
    def dictionary_path(self) -> Path:
        """The data dictionary file for this dataset."""
        return self.folder / "data_dictionary.md"

    @property
    def cases_path(self) -> Path:
        """The evaluation cases file for this dataset."""
        return self.folder / "cases.toml"

    @property
    def table_names(self) -> dict[str, str]:
        """Short name -> full name, for example users -> bigquery-public-data.thelook_ecommerce.users."""
        return {name.split(".")[-1]: name for name in self.tables}

    @classmethod
    def load(cls, name: str, project: Optional[str] = None) -> "Dataset":
        """Read datasets/<name>/dataset.toml (or a folder path)."""
        folder = Path(name) if Path(name).is_dir() else DATASETS_DIR / name
        config_path = folder / "dataset.toml"
        if not config_path.is_file():
            choices = sorted(p.name for p in DATASETS_DIR.iterdir() if (p / "dataset.toml").is_file())
            raise ValueError(f"Unknown DATASET '{name}'. Choose one of: {', '.join(choices)}.")
        with open(config_path, "rb") as file:
            config = tomllib.load(file)

        tables = []
        for table in config["tables"]:
            if "{project}" in table and not project:
                raise ValueError(f"Set BQ_PROJECT_ID in .env; dataset '{name}' needs it.")
            tables.append(table.replace("{project}", project or ""))

        pii: dict[str, set[str]] = {}
        for item in config.get("pii_columns", []):
            table, column = item.split(".")
            pii.setdefault(table.lower(), set()).add(column.lower())

        return cls(
            name=folder.name,
            folder=folder,
            title=config.get("title", folder.name),
            tables=tables,
            pii_columns=pii,
            example_questions=list(config.get("example_questions", [])),
        )


# ---------- results ----------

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
    bytes_billed: Optional[int] = None
    estimated_bytes: Optional[int] = None  # from the dry run, before running
    cache_hit: bool = False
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


# ---------- helpers ----------

def clean_sql(text: str) -> str:
    """Remove markdown fences and any sentence the model wrote before the SQL."""
    text = re.sub(r"```(?:sql|googlesql|bigquery)?", "", text, flags=re.IGNORECASE).strip()
    if not re.match(r"(SELECT|WITH)\b", text, flags=re.IGNORECASE):
        # For example "Here is the query:\nSELECT ..." -> keep from SELECT on.
        start = re.search(r"^\s*(SELECT|WITH)\b", text, flags=re.IGNORECASE | re.MULTILINE)
        before = text[: start.start()] if start else ""
        # Only drop the lead-in if it is plain text, never if it holds SQL that
        # changes data (that must still reach the safety check and be blocked).
        if start and not any(re.search(rf"\b{k}\b", before, re.IGNORECASE) for k in _STATEMENT_WORDS):
            text = text[start.start():].strip()
    return text


def should_retry(error_message: str) -> bool:
    """Return False for errors that a rewritten query cannot fix."""
    message = error_message.lower()
    return not any(pattern in message for pattern in NON_RETRYABLE_PATTERNS)


def error_type(exc: Exception) -> str:
    """A short label for the query log: unsafe, personal_data, cost_limit, ..."""
    if isinstance(exc, UnsafeSQLError):
        return "unsafe"
    if isinstance(exc, PersonalDataError):
        return "personal_data"
    if isinstance(exc, CostLimitError):
        return "cost_limit"
    if isinstance(exc, DailyLimitError):
        return "model_daily_limit"
    if isinstance(exc, InvalidSQLError):
        return "invalid_sql"
    return "query_error"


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
      or stacked bars when most groups would have gaps (for example "top 3
      categories per department")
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
    # Text columns with a single value (for example country = 'Spain' after a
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


# ---------- the engine ----------

class ChatEngine:
    """Answers questions about the tables of one dataset using Gemini."""

    def __init__(
        self, settings: Settings, llm_client: Any = None, bq_client: Any = None,
        dataset: Optional[Dataset] = None,
    ):
        self.settings = settings
        self.dataset = dataset or Dataset.load(settings.dataset, settings.bq_project_id)
        if llm_client is None:
            from google import genai  # pylint: disable=import-outside-toplevel
            llm_client = genai.Client(api_key=settings.model_api_key)
        if bq_client is None:
            from google.cloud import bigquery  # pylint: disable=import-outside-toplevel
            bq_client = bigquery.Client(project=settings.bq_project_id)
        self.llm = llm_client
        self.bq = bq_client
        self.sleep = time.sleep  # replaced in tests so they don't really wait
        self._tables: Optional[dict[str, TableInfo]] = None

    @property
    def table_names(self) -> dict[str, str]:
        """Short name -> full table name, for the eval cases and the UI."""
        return self.dataset.table_names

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

    def tables(self) -> dict[str, TableInfo]:
        """Columns and personal columns of every table, read once from BigQuery."""
        if self._tables is None:
            tables = {}
            for full_name in self.dataset.tables:
                bq_table = self.bq.get_table(full_name)
                short = full_name.split(".")[-1].lower()
                tables[full_name.lower()] = TableInfo(
                    full_name=full_name,
                    columns={c.name: c.field_type for c in bq_table.schema},
                    pii_columns=self.dataset.pii_columns.get(short, set()),
                    descriptions={c.name: c.description or "" for c in bq_table.schema},
                )
            self._tables = tables
        return self._tables

    def list_columns(self) -> list[tuple[str, str, str, bool]]:
        """(table, column, type, is_personal) for every column, for the sidebar."""
        rows = []
        for info in self.tables().values():
            for name, kind in info.columns.items():
                rows.append((info.short_name, name, kind, name.lower() in info.pii_columns))
        return rows

    def _example_values(self, info: TableInfo) -> dict[str, list[str]]:
        """Most common values of low-cardinality text columns, in one small query."""
        text_cols = [
            name for name, kind in info.columns.items()
            if kind == "STRING" and name.lower() not in info.pii_columns
        ]
        if not text_cols:
            return {}
        parts = []
        for name in text_cols:
            parts.append(f"APPROX_COUNT_DISTINCT(`{name}`) AS `{name}__n`")
            parts.append(f"APPROX_TOP_COUNT(`{name}`, {EXAMPLE_VALUES}) AS `{name}__top`")
        sql = f"SELECT {', '.join(parts)} FROM `{info.full_name}`"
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
        """Read the dataset's data dictionary (column meanings, joins and business rules)."""
        path = self.dataset.dictionary_path
        return path.read_text(encoding="utf-8").strip() if path.is_file() else ""

    def get_schema(self, include_dictionary: Optional[bool] = None) -> str:
        """Describe the tables so the model knows their columns, values and rules.

        Personal (PII) columns are left out, so the model never sees them.
        """
        if include_dictionary is None:
            include_dictionary = self.settings.use_data_dictionary
        lines = []
        for info in self.tables().values():
            examples = self._example_values(info)
            descriptions = info.descriptions
            lines += ["", f"Table `{info.full_name}`", "Columns:"]
            for name, kind in info.columns.items():
                if name.lower() in info.pii_columns:
                    continue
                line = f"- {name} ({kind})"
                if descriptions.get(name):
                    line += f": {descriptions[name]}"
                if examples.get(name):
                    line += f" | example values: {', '.join(examples[name])}"
                lines.append(line)
            hidden = sorted(info.pii_columns & {c.lower() for c in info.columns})
            if hidden:
                lines.append(f"(Personal columns hidden and not allowed: {', '.join(hidden)})")
        if include_dictionary:
            dictionary = self.load_data_dictionary()
            if dictionary:
                lines += ["", "Data dictionary (follow these rules):", dictionary]
        return "\n".join(lines).strip()

    # ---------- SQL ----------

    def _sql_rules(self) -> str:
        names = ", ".join(f"`{name}`" for name in self.dataset.tables)
        return f"""Rules:
1. Return ONLY one valid BigQuery (GoogleSQL) SELECT query. No markdown fences, no explanation.
2. Use ONLY these tables: {names}. Always write the full table name in backticks.
3. Use ONLY columns listed in the schema. Personal columns are not available; never use SELECT *.
4. Follow the data dictionary: its join keys, metric definitions and value rules.
5. Limit results to {DEFAULT_ROW_LIMIT} rows unless the question asks for a single aggregate.
6. If the question is ambiguous, make the most reasonable assumption.
7. For "top N" questions, use ROW_NUMBER() or RANK() (with QUALIFY) or ORDER BY ... LIMIT.
8. Match text values exactly as shown in the example values.
9. Give result columns short, clear names. Round averages and percentages to 1 decimal place
   and money to 2 decimal places."""

    @staticmethod
    def _history_text(history: Optional[list[Turn]]) -> str:
        if not history:
            return ""
        recent = history[-HISTORY_TURNS:]
        blocks = [f"Q: {turn.question}\nSQL:\n{turn.sql}" for turn in recent]
        return (
            "Earlier in this conversation (the new question may be a follow-up, "
            "for example 'now only for 2025'):\n\n" + "\n\n".join(blocks) + "\n\n"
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
        """Ask the model to repair a query, using the error BigQuery (or the checker) returned."""
        prompt = f"""You are an expert data analyst fixing BigQuery SQL.

{self._history_text(history)}The user question was:
{question}

{schema}

This SQL failed:
{failed_sql}

It returned this error:
{error}

Fix the SQL so it answers the question.

{self._sql_rules()}"""
        return clean_sql(self._ask_model(prompt))

    def _job_config(self, **kwargs):
        from google.cloud import bigquery  # pylint: disable=import-outside-toplevel

        return bigquery.QueryJobConfig(
            maximum_bytes_billed=self.settings.max_bytes_billed, labels=dict(JOB_LABELS), **kwargs
        )

    def dry_run(self, sql: str) -> int:
        """Ask BigQuery what the query would scan, without running it (free).

        Also a second safety guard: BigQuery itself must agree that the query is
        a SELECT that reads only the allowed tables. Returns the bytes it would scan.
        """
        job = self.bq.query(sql, job_config=self._job_config(dry_run=True, use_query_cache=False))
        statement = getattr(job, "statement_type", "SELECT") or "SELECT"
        if statement != "SELECT":
            raise UnsafeSQLError(f"Unsafe SQL: BigQuery reports a {statement} statement.")
        allowed = {name.lower() for name in self.dataset.tables}
        for ref in getattr(job, "referenced_tables", None) or []:
            name = f"{ref.project}.{ref.dataset_id}.{ref.table_id}".lower()
            if name not in allowed:
                raise UnsafeSQLError(f"Unsafe SQL: BigQuery reports it reads `{name}`.")
        estimate = int(job.total_bytes_processed or 0)
        if estimate > self.settings.max_bytes_billed:
            raise CostLimitError(
                f"Cost limit: this query would scan {format_bytes(estimate)}, more than the "
                f"limit of {format_bytes(self.settings.max_bytes_billed)} (MAX_BYTES_BILLED). "
                "Try a narrower question, for example one year or one category."
            )
        return estimate

    def _run_job(self, sql: str):
        """Run a query with a cap on how many bytes it may scan; return the job."""
        return self.bq.query(sql, job_config=self._job_config())

    def run_query(self, sql: str) -> list[dict[str, Any]]:
        """Run a trusted query (schema lookups, eval reference SQL) and return its rows."""
        return [dict(row.items()) for row in self._run_job(sql).result()]

    def check_and_run(self, sql: str) -> QueryResult:
        """Safety check, dry run, then the real run. Raises on any problem."""
        safe_sql = validate_sql(sql, self.tables())
        estimate = self.dry_run(safe_sql)
        job = self._run_job(safe_sql)
        rows = [dict(row.items()) for row in job.result()]
        return QueryResult(
            sql=safe_sql,
            rows=rows,
            bytes_processed=getattr(job, "total_bytes_processed", None),
            bytes_billed=getattr(job, "total_bytes_billed", None),
            estimated_bytes=estimate,
            cache_hit=bool(getattr(job, "cache_hit", False)),
        )

    def answer_question(
        self,
        question: str,
        schema: Optional[str] = None,
        history: Optional[list[Turn]] = None,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    ) -> QueryResult:
        """Generate SQL, check and run it, and retry with fixes if it fails."""
        started = time.perf_counter()
        schema = schema or self.get_schema()
        sql = self.generate_sql(question, schema, history)
        attempts: list[Attempt] = []
        last_exc: Optional[Exception] = None

        for number in range(1, max_attempts + 1):
            try:
                result = self.check_and_run(sql)
            except Exception as exc:  # pylint: disable=broad-exception-caught
                # BigQuery and the checks raise many error types; all are
                # recorded and, when it makes sense, sent back to the model.
                last_exc = exc
                error = str(exc)
                attempts.append(Attempt(number, sql, succeeded=False, error=error))
                if number == max_attempts or not should_retry(error):
                    break
                sql = self.fix_sql(question, schema, sql, error, history)
            else:
                attempts.append(Attempt(number, result.sql, succeeded=True))
                result.attempts = attempts
                result.seconds = time.perf_counter() - started
                return result

        last_error = attempts[-1].error if attempts else "unknown error"
        raise QueryFailedError(
            f"Query failed after {len(attempts)} attempt(s). Last error: {last_error}",
            attempts,
            kind=error_type(last_exc) if last_exc else "query_error",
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
