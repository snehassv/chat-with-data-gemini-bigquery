"""Tests for chat_engine. They use fake clients, so no API key or BigQuery is needed."""

import datetime as dt
from pathlib import Path
from types import SimpleNamespace

import pytest

from chat_engine import (
    ChatEngine,
    CostLimitError,
    Dataset,
    QueryFailedError,
    Settings,
    Turn,
    UnsafeSQLError,
    clean_sql,
    error_type,
    format_bytes,
    pick_chart,
    rate_limit_wait_seconds,
    should_retry,
)

USERS = "my-project.shop.users"
ORDERS = "my-project.shop.orders"


# ---------- fakes ----------

class FakeModels:
    """Returns the given replies in order, one per generate_content call."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.prompts = []

    def generate_content(self, model, contents):  # pylint: disable=unused-argument
        self.prompts.append(contents)
        return SimpleNamespace(text=self.replies.pop(0))


class FakeLLM:
    def __init__(self, replies):
        self.models = FakeModels(replies)


class FakeRow(dict):
    def items(self):  # BigQuery Row has .items()
        return super().items()


SCHEMAS = {
    USERS: [
        SimpleNamespace(name="id", field_type="INTEGER", description=None),
        SimpleNamespace(name="country", field_type="STRING", description="Customer country"),
        SimpleNamespace(name="email", field_type="STRING", description="Email address"),
    ],
    ORDERS: [
        SimpleNamespace(name="order_id", field_type="INTEGER", description=None),
        SimpleNamespace(name="user_id", field_type="INTEGER", description=None),
        SimpleNamespace(name="status", field_type="STRING", description=None),
    ],
}


class FakeBigQuery:
    """Fails with the given errors first, then returns `rows`.

    Dry runs (job_config.dry_run) are recorded separately and report
    `dry_bytes`, `statement_type` and the tables named in the SQL.
    """

    def __init__(self, rows=None, errors=None, dry_bytes=1_000_000, statement_type="SELECT"):
        self.rows = rows or []
        self.errors = list(errors or [])
        self.dry_bytes = dry_bytes
        self.statement_type = statement_type
        self.extra_tables = []
        self.queries = []   # real runs
        self.dry_runs = []

    def query(self, sql, job_config=None):
        is_dry = bool(job_config is not None and getattr(job_config, "dry_run", False))
        (self.dry_runs if is_dry else self.queries).append((sql, job_config))
        if self.errors:
            raise RuntimeError(self.errors.pop(0))
        if is_dry:
            names = [t for t in SCHEMAS if t in sql] + self.extra_tables
            refs = [SimpleNamespace(project=n.split(".")[0], dataset_id=n.split(".")[1],
                                    table_id=n.split(".")[2]) for n in names]
            return SimpleNamespace(total_bytes_processed=self.dry_bytes,
                                   statement_type=self.statement_type, referenced_tables=refs)
        rows = self.rows
        return SimpleNamespace(result=lambda: [FakeRow(r) for r in rows],
                               total_bytes_processed=2048, total_bytes_billed=10_485_760,
                               cache_hit=False)

    def get_table(self, name):
        return SimpleNamespace(schema=SCHEMAS[name])


def make_dataset(tmp_path=None, dictionary=None):
    if tmp_path is not None and dictionary is not None:
        (tmp_path / "data_dictionary.md").write_text(dictionary, encoding="utf-8")
    return Dataset(
        name="shop", folder=tmp_path or Path("does-not-exist"), title="Test shop",
        tables=[USERS, ORDERS], pii_columns={"users": {"email"}}, example_questions=["q1"],
    )


def make_engine(replies, bq, tmp_path=None, dictionary=None, **settings):
    config = Settings(model_api_key="test", model_name="test-model", **settings)
    return ChatEngine(config, llm_client=FakeLLM(replies), bq_client=bq,
                      dataset=make_dataset(tmp_path, dictionary))


# ---------- clean_sql / should_retry ----------

def test_clean_sql_removes_markdown_fences():
    assert clean_sql("```sql\nSELECT 1\n```") == "SELECT 1"
    assert clean_sql("```googlesql\nSELECT 1\n```") == "SELECT 1"


def test_clean_sql_removes_text_before_the_query():
    reply = "Here is the query you asked for:\n\n```sql\nSELECT 1\nFROM t\n```"
    assert clean_sql(reply) == "SELECT 1\nFROM t"


def test_clean_sql_never_hides_a_dangerous_statement():
    reply = "DELETE FROM t WHERE id IN (\nSELECT id FROM t)"
    assert clean_sql(reply).startswith("DELETE")


def test_should_retry():
    assert should_retry("Unrecognized name: contry at [1:8]")
    assert should_retry("Invalid SQL: column `users.email` holds personal data")
    assert not should_retry("403 Access Denied: Table my-project.shop.users")
    assert not should_retry("Unsafe SQL: only SELECT queries are allowed, not DELETE.")
    assert not should_retry("Cost limit: this query would scan 5.0 GB")


# ---------- answer_question ----------

def test_query_is_dry_run_then_run_once():
    bq = FakeBigQuery(rows=[{"status": "Complete", "orders": 10}])
    engine = make_engine([f"SELECT status, COUNT(*) AS orders FROM `{ORDERS}` GROUP BY 1"], bq)

    result = engine.answer_question("Orders by status?", schema="schema")

    assert result.rows == [{"status": "Complete", "orders": 10}]
    assert len(bq.dry_runs) == 1 and len(bq.queries) == 1
    config = bq.queries[0][1]
    assert config.maximum_bytes_billed == engine.settings.max_bytes_billed
    assert config.labels == {"app": "chat-with-data"}
    assert [a.succeeded for a in result.attempts] == [True]
    assert (result.estimated_bytes, result.bytes_processed, result.bytes_billed) == (
        1_000_000, 2048, 10_485_760)


def test_join_across_tables_is_allowed():
    sql = (f"SELECT u.country, COUNT(*) AS n FROM `{ORDERS}` o "
           f"JOIN `{USERS}` u ON u.id = o.user_id GROUP BY 1")
    bq = FakeBigQuery(rows=[{"country": "Spain", "n": 3}])
    engine = make_engine([sql], bq)
    assert engine.answer_question("Orders by country?", schema="schema").rows


def test_too_expensive_query_is_stopped_by_the_dry_run():
    bq = FakeBigQuery(dry_bytes=5_000_000_000)
    engine = make_engine([f"SELECT status FROM `{ORDERS}`"], bq, max_bytes_billed=1_000_000_000)

    with pytest.raises(QueryFailedError) as info:
        engine.answer_question("everything", schema="schema")

    assert "would scan 5.0 GB" in info.value.attempts[0].error
    assert info.value.kind == "cost_limit"
    assert len(info.value.attempts) == 1  # not retried
    assert not bq.queries  # never really run


def test_dry_run_is_a_second_safety_guard():
    bq = FakeBigQuery(statement_type="SCRIPT")
    with pytest.raises(UnsafeSQLError):
        make_engine([], bq).dry_run(f"SELECT 1 FROM `{ORDERS}`")

    bq = FakeBigQuery()
    bq.extra_tables = ["my-project.secret.salaries"]  # e.g. a view that reads another table
    with pytest.raises(UnsafeSQLError, match="secret.salaries"):
        make_engine([], bq).dry_run(f"SELECT 1 FROM `{ORDERS}`")


def test_personal_column_is_rewritten_by_the_model():
    bq = FakeBigQuery(rows=[{"country": "Spain"}])
    engine = make_engine([
        f"SELECT email, country FROM `{USERS}`",   # uses a personal column
        f"SELECT country FROM `{USERS}`",          # rewritten without it
    ], bq)

    result = engine.answer_question("Where are customers?", schema="schema")

    assert [a.succeeded for a in result.attempts] == [False, True]
    assert "personal data" in engine.llm.models.prompts[1]
    assert len(bq.queries) == 1 and "email" not in bq.queries[0][0]


def test_unsafe_sql_is_never_sent_to_bigquery():
    bq = FakeBigQuery()
    engine = make_engine([f"DELETE FROM `{ORDERS}` WHERE TRUE"], bq)

    with pytest.raises(QueryFailedError) as info:
        engine.answer_question("delete everything", schema="schema")

    assert info.value.kind == "unsafe"
    assert not bq.queries and not bq.dry_runs


def test_reply_without_sql_is_retried():
    bq = FakeBigQuery(rows=[{"n": 1}])
    engine = make_engine(["I need more details.", f"SELECT 1 FROM `{ORDERS}`"], bq)
    result = engine.answer_question("q", schema="schema")
    assert [a.succeeded for a in result.attempts] == [False, True]


def test_failed_query_is_fixed_and_retried():
    bq = FakeBigQuery(rows=[{"n": 1}], errors=["Unrecognized name: stauts"])
    engine = make_engine([
        f"SELECT stauts FROM `{ORDERS}`",   # first try, has a typo (caught by the dry run)
        f"SELECT status FROM `{ORDERS}`",   # fixed by the model
    ], bq)

    result = engine.answer_question("Orders by status?", schema="schema")

    assert result.sql == f"SELECT status FROM `{ORDERS}`"
    assert [a.succeeded for a in result.attempts] == [False, True]
    assert "Unrecognized name: stauts" in engine.llm.models.prompts[1]


def test_permission_error_is_not_retried():
    bq = FakeBigQuery(errors=["403 Access Denied"])
    engine = make_engine([f"SELECT 1 FROM `{ORDERS}`"], bq)

    with pytest.raises(QueryFailedError) as info:
        engine.answer_question("anything", schema="schema")

    assert len(info.value.attempts) == 1
    assert info.value.kind == "query_error"


def test_stops_after_max_attempts():
    bq = FakeBigQuery(errors=["Syntax error"] * 5)
    engine = make_engine([f"SELECT bad FROM `{ORDERS}`"] * 3, bq)

    with pytest.raises(QueryFailedError) as info:
        engine.answer_question("q", schema="schema", max_attempts=3)

    assert len(info.value.attempts) == 3


def test_error_type_labels():
    assert error_type(CostLimitError("x")) == "cost_limit"
    assert error_type(UnsafeSQLError("x")) == "unsafe"
    assert error_type(RuntimeError("x")) == "query_error"


def test_summary_includes_all_rows():
    rows = [{"country": f"C{i}", "orders": i} for i in range(30)]
    engine = make_engine(["Answer"], FakeBigQuery())

    engine.summarize("q", rows)

    prompt = engine.llm.models.prompts[0]
    assert "All 30 rows are included" in prompt
    assert '"C29"' in prompt  # the last row is not cut off


def test_summary_skips_model_when_no_rows():
    engine = make_engine([], FakeBigQuery())
    assert engine.summarize("q", []) == "No matching data was found."


# ---------- follow-up questions ----------

def test_follow_up_question_includes_earlier_turns():
    bq = FakeBigQuery(rows=[{"n": 1}])
    engine = make_engine([f"SELECT 1 FROM `{ORDERS}`"], bq)
    history = [Turn("Orders by status?", f"SELECT status, COUNT(*) FROM `{ORDERS}` GROUP BY 1")]

    engine.answer_question("now only for 2025", schema="schema", history=history)

    prompt = engine.llm.models.prompts[0]
    assert "Earlier in this conversation" in prompt
    assert "Orders by status?" in prompt
    assert prompt.rstrip().endswith("now only for 2025")


# ---------- schema ----------

def test_schema_lists_every_table_and_hides_personal_columns(tmp_path):
    stats = {"country__n": 3, "country__top": [{"value": "Spain", "count": 9}],
             "status__n": 5, "status__top": [{"value": "Complete", "count": 7}]}
    engine = make_engine([], FakeBigQuery(rows=[stats]), tmp_path,
                         dictionary="Revenue excludes Cancelled items.")

    schema = engine.get_schema()

    assert f"Table `{USERS}`" in schema and f"Table `{ORDERS}`" in schema
    assert "- country (STRING): Customer country | example values: Spain" in schema
    assert "- status (STRING) | example values: Complete" in schema
    assert "- email" not in schema
    assert "Personal columns hidden and not allowed: email" in schema
    assert "Revenue excludes Cancelled items." in schema


def test_example_values_never_read_personal_columns():
    bq = FakeBigQuery(rows=[{}])
    engine = make_engine([], bq)
    engine.get_schema()
    example_sql = " ".join(sql for sql, _ in bq.queries)
    assert "country" in example_sql and "email" not in example_sql


def test_schema_without_the_data_dictionary(tmp_path):
    engine = make_engine([], FakeBigQuery(rows=[{}]), tmp_path, dictionary="Secret rule.",
                         use_data_dictionary=False)
    assert "Secret rule." not in engine.get_schema()
    assert "Secret rule." in engine.get_schema(include_dictionary=True)


def test_schema_works_when_example_query_fails():
    engine = make_engine([], FakeBigQuery(errors=["boom", "boom"]))
    assert "- country (STRING): Customer country" in engine.get_schema()


def test_high_cardinality_columns_get_no_examples():
    stats = {"country__n": 5000, "country__top": [{"value": "x", "count": 1}]}
    engine = make_engine([], FakeBigQuery(rows=[stats]))
    assert "example values" not in engine.get_schema()


def test_list_columns_marks_personal_columns():
    columns = make_engine([], FakeBigQuery()).list_columns()
    assert ("users", "email", "STRING", True) in columns
    assert ("orders", "status", "STRING", False) in columns


# ---------- datasets and settings ----------

def test_thelook_dataset_loads():
    dataset = Dataset.load("thelook_ecommerce")
    assert dataset.table_names["users"] == "bigquery-public-data.thelook_ecommerce.users"
    assert "email" in dataset.pii_columns["users"]
    assert dataset.dictionary_path.is_file() and dataset.cases_path.is_file()
    assert dataset.example_questions


def test_project_placeholder_is_filled_in():
    assert Dataset.load("netflix", "my-proj").tables == ["my-proj.raw.netflix_user_behavior"]
    with pytest.raises(ValueError, match="BQ_PROJECT_ID"):
        Dataset.load("netflix")


def test_unknown_dataset_lists_the_choices():
    with pytest.raises(ValueError, match="thelook_ecommerce"):
        Dataset.load("nope")


def test_settings_from_env(monkeypatch):
    monkeypatch.setattr("chat_engine.load_dotenv", lambda: None)
    for name, value in {"MODEL_API_KEY": "k", "MODEL_NAME": "m", "DATASET": "netflix",
                        "MAX_QUESTIONS_PER_DAY": "50", "MAX_QUESTIONS_PER_SESSION": ""}.items():
        monkeypatch.setenv(name, value)
    settings = Settings.from_env()
    assert (settings.dataset, settings.max_questions_per_day, settings.max_questions_per_session) == (
        "netflix", 50, 0)

    monkeypatch.delenv("MODEL_API_KEY")
    with pytest.raises(ValueError, match="MODEL_API_KEY"):
        Settings.from_env()


# ---------- charts ----------

def test_chart_bar_for_category_and_number():
    rows = [{"country": "India", "users": 5}, {"country": "Brazil", "users": 3}]
    spec = pick_chart(rows)
    assert (spec.kind, spec.x, spec.y, spec.color) == ("bar", "country", "users", None)


def test_chart_grouped_bar_and_rank_column_ignored():
    rows = [
        {"country": c, "favorite_genre": g, "rn": i, "users": 10 - i}
        for c in ("India", "Brazil") for i, g in enumerate(("Drama", "Comedy", "Horror"), 1)
    ]
    spec = pick_chart(rows)
    assert (spec.kind, spec.x, spec.y, spec.color) == ("bar", "country", "users", "favorite_genre")
    assert spec.stack is False  # every country has every genre: side-by-side is fine


def test_chart_stacks_when_groups_would_have_gaps():
    genres = ["Drama", "Comedy", "Horror", "Action", "Sci-Fi", "Romance"]
    rows = [
        {"country": c, "favorite_genre": genres[(i + j) % 6], "users": 10 - j}
        for i, c in enumerate(["India", "Brazil", "Japan", "Spain"]) for j in range(3)
    ]
    spec = pick_chart(rows)
    assert spec.color == "favorite_genre" and spec.stack is True


def test_chart_skips_text_column_with_one_value():
    rows = [{"country": "India", "favorite_genre": g, "users": n} for g, n in (("Drama", 5), ("Horror", 3))]
    spec = pick_chart(rows)
    assert (spec.x, spec.color) == ("favorite_genre", None)


def test_chart_line_for_dates():
    rows = [{"day": dt.date(2026, 1, d), "users": d} for d in (1, 2, 3)]
    assert pick_chart(rows).kind == "line"


@pytest.mark.parametrize("rows", [
    [{"users": 10}],                                   # one row
    [{"a": "x", "b": "y"}, {"a": "z", "b": "w"}],      # no numbers
    [{"id": i, "users": i} for i in range(5)],         # numbers only
])
def test_no_chart_when_it_would_not_help(rows):
    assert pick_chart(rows) is None


def test_format_bytes():
    assert format_bytes(512) == "512 B"
    assert format_bytes(2_100_000) == "2.1 MB"
    assert format_bytes(None) == "unknown"


# ---------- Gemini rate limit ----------

class RateLimitError(Exception):
    code = 429


def test_rate_limit_wait_is_read_from_error():
    error = RateLimitError("429 RESOURCE_EXHAUSTED ... Please retry in 37.39s.")
    assert rate_limit_wait_seconds(error) == pytest.approx(38.39)
    assert rate_limit_wait_seconds(ValueError("bad request")) is None


def test_daily_limit_stops_right_away():
    engine = make_engine([], FakeBigQuery())
    waits = []
    engine.sleep = waits.append

    def generate_content(model, contents):  # pylint: disable=unused-argument
        raise RateLimitError(
            "429 RESOURCE_EXHAUSTED quotaId: GenerateRequestsPerDayPerProjectPerModel-FreeTier "
            "Please retry in 20s."
        )

    engine.llm.models.generate_content = generate_content
    with pytest.raises(Exception, match="daily free limit"):
        engine.generate_sql("q", "schema")
    assert not waits


def test_model_busy_error_is_retried():
    busy = Exception("503 UNAVAILABLE. This model is currently experiencing high demand.")
    assert rate_limit_wait_seconds(busy) == 15.0


def test_model_call_waits_and_retries_on_rate_limit():
    engine = make_engine([], FakeBigQuery())
    waits = []
    engine.sleep = waits.append
    calls = {"n": 0}

    def generate_content(model, contents):  # pylint: disable=unused-argument
        calls["n"] += 1
        if calls["n"] == 1:
            raise RateLimitError("RESOURCE_EXHAUSTED. Please retry in 2s.")
        return SimpleNamespace(text=f"SELECT 1 FROM `{ORDERS}`")

    engine.llm.models.generate_content = generate_content
    assert engine.generate_sql("q", "schema") == f"SELECT 1 FROM `{ORDERS}`"
    assert waits == [3.0]
