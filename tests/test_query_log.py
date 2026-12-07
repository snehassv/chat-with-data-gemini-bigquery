"""Tests for the query log. A fake BigQuery client records the load jobs."""

import json
from types import SimpleNamespace

import pytest

from chat_engine import Attempt, QueryFailedError, QueryResult
from query_log import SCHEMA_DIR, QueryLogger, question_record


class FakeBigQuery:
    def __init__(self, fail=False):
        self.loads = []
        self.fail = fail

    def load_table_from_json(self, rows, table, job_config=None):
        if self.fail:
            raise RuntimeError("403 Access Denied")
        self.loads.append((rows, table, job_config))
        return SimpleNamespace(job_id="job-1")


def schema_names(name):
    return {f["name"] for f in json.loads((SCHEMA_DIR / f"{name}.json").read_text())}


def test_success_record_fits_the_table_schema():
    result = QueryResult(sql="SELECT 1", rows=[{"n": 1}], attempts=[Attempt(1, "SELECT 1", True)],
                         bytes_processed=10, bytes_billed=20, estimated_bytes=10, seconds=1.23456)
    record = question_record(question_id="q1", session_id="s1", dataset="shop", model="m",
                             question="How many?", result=result)
    assert record["succeeded"] is True and record["seconds"] == 1.235 and record["attempts"] == 1
    assert set(record) <= schema_names("query_log")


def test_failure_record_keeps_the_error_type_and_last_sql():
    error = QueryFailedError("Query failed", [Attempt(1, "DELETE FROM t", False, "Unsafe SQL")],
                             kind="unsafe")
    record = question_record(question_id="q1", session_id="s1", dataset="shop", model="m",
                             question="Delete it", error=error)
    assert (record["succeeded"], record["error_type"], record["final_sql"]) == (
        False, "unsafe", "DELETE FROM t")
    assert set(record) <= schema_names("query_log")


def test_logger_appends_with_a_load_job():
    bq = FakeBigQuery()
    logger = QueryLogger(bq, "my-project.logs")
    logger.log_question({"question_id": "q1"})
    logger.log_feedback("q1", "s1", "up")

    (rows, table, config), (fb_rows, fb_table, _) = bq.loads
    assert table == "my-project.logs.query_log" and rows == [{"question_id": "q1"}]
    assert config.write_disposition == "WRITE_APPEND"
    assert {f.name for f in config.schema} == schema_names("query_log")
    assert fb_table == "my-project.logs.feedback" and fb_rows[0]["rating"] == "up"
    assert set(fb_rows[0]) == schema_names("feedback")


def test_logging_problems_never_break_the_app(capsys):
    QueryLogger(FakeBigQuery(fail=True), "p.logs").log_question({"question_id": "q1"})
    assert "could not write" in capsys.readouterr().err


def test_feedback_must_be_up_or_down():
    with pytest.raises(ValueError):
        QueryLogger(FakeBigQuery(), "p.logs").log_feedback("q1", "s1", "maybe")
