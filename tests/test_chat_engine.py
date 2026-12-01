"""Tests for chat_engine. They use fake clients, so no API key or BigQuery is needed."""

import datetime as dt
from types import SimpleNamespace

import pytest

from chat_engine import (
    ChatEngine,
    InvalidSQLError,
    QueryFailedError,
    Settings,
    Turn,
    UnsafeSQLError,
    clean_sql,
    format_bytes,
    pick_chart,
    rate_limit_wait_seconds,
    should_retry,
    validate_sql,
)

TABLE = "my-project.netflix.users"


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


class FakeBigQuery:
    """Fails with the given errors first, then returns `rows`."""

    def __init__(self, rows=None, errors=None):
        self.rows = rows or []
        self.errors = list(errors or [])
        self.queries = []

    def query(self, sql, job_config=None):
        self.queries.append((sql, job_config))
        if self.errors:
            raise RuntimeError(self.errors.pop(0))
        rows = self.rows
        return SimpleNamespace(result=lambda: [FakeRow(r) for r in rows], total_bytes_processed=2048)

    def get_table(self, name):  # pylint: disable=unused-argument
        return SimpleNamespace(schema=[
            SimpleNamespace(name="country", field_type="STRING", description="User country"),
            SimpleNamespace(name="avg_watch_time_minutes", field_type="FLOAT", description=None),
        ])


def make_engine(replies, bq, dictionary_path="does-not-exist.md"):
    settings = Settings(
        model_api_key="test", model_name="test-model", table_name=TABLE,
        data_dictionary_path=dictionary_path,
    )
    return ChatEngine(settings, llm_client=FakeLLM(replies), bq_client=bq)


# ---------- validate_sql ----------

@pytest.mark.parametrize("sql", [
    f"SELECT country, COUNT(*) FROM `{TABLE}` GROUP BY country",
    f"WITH t AS (SELECT * FROM `{TABLE}`) SELECT * FROM t",
    f"select last_updated, is_deleted from `{TABLE}`",           # columns that contain keywords
    f"SELECT REPLACE(country, 'US', 'USA') FROM `{TABLE}`",       # REPLACE string function
    f"SELECT * FROM `{TABLE}` WHERE note = 'please delete me';",  # keyword inside a string
])
def test_validate_sql_allows_read_only_queries(sql):
    assert validate_sql(sql, TABLE)


@pytest.mark.parametrize("sql", [
    f"DELETE FROM `{TABLE}` WHERE TRUE",
    f"UPDATE `{TABLE}` SET country = 'x' WHERE TRUE",
    f"CREATE OR REPLACE TABLE x AS SELECT * FROM `{TABLE}`",
    f"SELECT * FROM `{TABLE}`; DROP TABLE `{TABLE}`",
    f"SELECT 1 FROM `{TABLE}` /* hidden */ ; INSERT INTO x VALUES (1)",
])
def test_validate_sql_blocks_unsafe_queries(sql):
    with pytest.raises(UnsafeSQLError):
        validate_sql(sql, TABLE)


@pytest.mark.parametrize("sql", [
    "SELECT * FROM `other.dataset.table`",
    "",
    "Sure! I can help with that.",
])
def test_validate_sql_flags_unusable_replies_for_retry(sql):
    with pytest.raises(InvalidSQLError) as info:
        validate_sql(sql, TABLE)
    assert should_retry(str(info.value))


def test_validate_sql_removes_trailing_semicolon():
    assert validate_sql(f"SELECT 1 FROM `{TABLE}`;", TABLE) == f"SELECT 1 FROM `{TABLE}`"


def test_clean_sql_removes_markdown_fences():
    assert clean_sql("```sql\nSELECT 1\n```") == "SELECT 1"


def test_clean_sql_removes_text_before_the_query():
    reply = "Here is the query you asked for:\n\n```sql\nSELECT 1\nFROM t\n```"
    assert clean_sql(reply) == "SELECT 1\nFROM t"


def test_clean_sql_never_hides_a_dangerous_statement():
    reply = "DELETE FROM t WHERE id IN (\nSELECT id FROM t)"
    assert clean_sql(reply).startswith("DELETE")


def test_reply_without_sql_is_retried():
    bq = FakeBigQuery(rows=[{"n": 1}])
    engine = make_engine(["I need more details.", f"SELECT 1 FROM `{TABLE}`"], bq)
    result = engine.answer_question("q", schema="schema")
    assert [a.succeeded for a in result.attempts] == [False, True]


def test_should_retry():
    assert should_retry("Unrecognized name: contry at [1:8]")
    assert not should_retry("403 Access Denied: Table my-project.netflix.users")
    assert not should_retry("Unsafe SQL: 'DELETE' is not allowed.")


# ---------- answer_question ----------

def test_query_runs_once_on_success():
    bq = FakeBigQuery(rows=[{"country": "US", "users": 10}])
    engine = make_engine([f"SELECT country FROM `{TABLE}`"], bq)

    result = engine.answer_question("Users by country?", schema="schema")

    assert result.rows == [{"country": "US", "users": 10}]
    assert len(bq.queries) == 1
    assert bq.queries[0][1].maximum_bytes_billed == engine.settings.max_bytes_billed
    assert [a.succeeded for a in result.attempts] == [True]
    assert result.bytes_processed == 2048


def test_failed_query_is_fixed_and_retried():
    bq = FakeBigQuery(rows=[{"n": 1}], errors=["Unrecognized name: contry"])
    engine = make_engine([
        f"SELECT contry FROM `{TABLE}`",   # first try, has a typo
        f"SELECT country FROM `{TABLE}`",  # fixed by the model
    ], bq)

    result = engine.answer_question("Users by country?", schema="schema")

    assert result.sql == f"SELECT country FROM `{TABLE}`"
    assert [a.succeeded for a in result.attempts] == [False, True]
    assert "Unrecognized name: contry" in engine.llm.models.prompts[1]


def test_permission_error_is_not_retried():
    bq = FakeBigQuery(errors=["403 Access Denied"])
    engine = make_engine([f"SELECT 1 FROM `{TABLE}`"], bq)

    with pytest.raises(QueryFailedError) as info:
        engine.answer_question("anything", schema="schema")

    assert len(info.value.attempts) == 1
    assert len(bq.queries) == 1


def test_unsafe_sql_is_never_sent_to_bigquery():
    bq = FakeBigQuery()
    engine = make_engine([f"DELETE FROM `{TABLE}` WHERE TRUE"], bq)

    with pytest.raises(QueryFailedError):
        engine.answer_question("delete everything", schema="schema")

    assert not bq.queries


def test_stops_after_max_attempts():
    bq = FakeBigQuery(errors=["Syntax error"] * 5)
    engine = make_engine([f"SELECT bad FROM `{TABLE}`"] * 3, bq)

    with pytest.raises(QueryFailedError) as info:
        engine.answer_question("q", schema="schema", max_attempts=3)

    assert len(info.value.attempts) == 3


def test_summary_includes_all_rows():
    rows = [{"country": f"C{i}", "genre": "Drama"} for i in range(30)]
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
    engine = make_engine([f"SELECT 1 FROM `{TABLE}`"], bq)
    history = [Turn("Users by country?", f"SELECT country, COUNT(*) FROM `{TABLE}` GROUP BY 1")]

    engine.answer_question("now only for India", schema="schema", history=history)

    prompt = engine.llm.models.prompts[0]
    assert "Earlier in this conversation" in prompt
    assert "Users by country?" in prompt
    assert prompt.rstrip().endswith("now only for India")


# ---------- schema ----------

def test_schema_has_descriptions_examples_and_dictionary(tmp_path):
    dictionary = tmp_path / "dict.md"
    dictionary.write_text("- avg_watch_time_minutes is an average; do not SUM it.")
    stats = {
        "country__n": 3,
        "country__top": [{"value": "India", "count": 9}, {"value": "Brazil", "count": 7}],
    }
    engine = make_engine([], FakeBigQuery(rows=[stats]), dictionary_path=str(dictionary))

    schema = engine.get_table_schema()

    assert "- country (STRING): User country | example values: India, Brazil" in schema
    assert "- avg_watch_time_minutes (FLOAT)" in schema
    assert "do not SUM it" in schema


def test_schema_works_when_example_query_fails():
    engine = make_engine([], FakeBigQuery(errors=["boom"]))
    assert "- country (STRING): User country" in engine.get_table_schema()


def test_high_cardinality_columns_get_no_examples():
    stats = {"country__n": 5000, "country__top": [{"value": "x", "count": 1}]}
    engine = make_engine([], FakeBigQuery(rows=[stats]))
    assert "example values" not in engine.get_table_schema()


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
        return SimpleNamespace(text=f"SELECT 1 FROM `{TABLE}`")

    engine.llm.models.generate_content = generate_content
    assert engine.generate_sql("q", "schema") == f"SELECT 1 FROM `{TABLE}`"
    assert waits == [3.0]
