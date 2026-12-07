"""Tests for the SQL safety check (sql_guard.py). No cloud access needed."""

import pytest

from chat_engine import should_retry
from sql_guard import InvalidSQLError, PersonalDataError, TableInfo, UnsafeSQLError, validate_sql

USERS = "my-project.shop.users"
ORDERS = "my-project.shop.orders"
TABLES = {
    USERS: TableInfo(USERS, {"id": "INT64", "country": "STRING", "email": "STRING"}, {"email"}),
    ORDERS: TableInfo(ORDERS, {"order_id": "INT64", "user_id": "INT64", "status": "STRING",
                               "last_updated": "TIMESTAMP", "note": "STRING"}),
}


@pytest.mark.parametrize("sql", [
    f"SELECT status, COUNT(*) FROM `{ORDERS}` GROUP BY status",
    f"WITH t AS (SELECT status FROM `{ORDERS}`) SELECT * FROM t",
    f"select last_updated from `{ORDERS}`",                        # column containing a keyword
    f"SELECT REPLACE(status, 'a', 'b') FROM `{ORDERS}`",            # REPLACE string function
    f"SELECT * FROM `{ORDERS}` WHERE note = 'please delete me';",   # keyword inside a string
    f"SELECT 'DROP TABLE x' AS t FROM `{ORDERS}`",
    f"SELECT * EXCEPT (email) FROM `{USERS}`",                      # personal column left out
    f"SELECT COUNT(*) FROM `{USERS}`",
    f"SELECT u.country, COUNT(DISTINCT o.order_id) AS n FROM `{ORDERS}` AS o "
    f"JOIN `{USERS}` AS u ON u.id = o.user_id GROUP BY ALL "
    "QUALIFY ROW_NUMBER() OVER (ORDER BY n DESC) <= 3",
    f"(SELECT status FROM `{ORDERS}`) UNION ALL (SELECT country FROM `{USERS}`)",
])
def test_allows_read_only_queries(sql):
    assert validate_sql(sql, TABLES)


@pytest.mark.parametrize("sql", [
    f"DELETE FROM `{ORDERS}` WHERE TRUE",
    f"UPDATE `{ORDERS}` SET status = 'x' WHERE TRUE",
    f"INSERT INTO `{ORDERS}` (order_id) VALUES (1)",
    f"MERGE `{ORDERS}` t USING `{USERS}` s ON FALSE WHEN NOT MATCHED THEN INSERT ROW",
    f"CREATE OR REPLACE TABLE x.y.z AS SELECT * FROM `{ORDERS}`",
    f"DROP TABLE `{ORDERS}`",
    f"TRUNCATE TABLE `{ORDERS}`",
    f"ALTER TABLE `{ORDERS}` ADD COLUMN x INT64",
    f"GRANT `roles/bigquery.dataViewer` ON TABLE `{ORDERS}` TO 'user:a@b.com'",
    f"EXPORT DATA OPTIONS (uri = 'gs://x/*', format = 'CSV') AS SELECT * FROM `{ORDERS}`",
    "LOAD DATA INTO `x.y.z` FROM FILES (uris = ['gs://x'])",
    "DECLARE x INT64",
    "CALL my_project.shop.proc()",
    f"SELECT * FROM `{ORDERS}`; DROP TABLE `{ORDERS}`",
    f"SELECT 1 FROM `{ORDERS}` /* hidden */ ; INSERT INTO x VALUES (1)",
    f"SELECT 1 FROM `{ORDERS}`; SELECT 2 FROM `{ORDERS}`",
])
def test_blocks_unsafe_queries(sql):
    with pytest.raises(UnsafeSQLError) as info:
        validate_sql(sql, TABLES)
    assert not should_retry(str(info.value))


@pytest.mark.parametrize("sql", [
    f"SELECT email FROM `{USERS}`",
    f"SELECT * FROM `{USERS}`",                                     # SELECT * includes email
    f"SELECT country FROM `{USERS}` WHERE LOWER(email) LIKE '%gmail%'",
    f"SELECT TO_JSON_STRING(u) FROM `{USERS}` AS u",                # whole row as JSON
    f"SELECT u.country FROM `{USERS}` u JOIN `{ORDERS}` o ON o.user_id = u.id WHERE u.email IS NOT NULL",
    f"WITH a AS (SELECT * FROM `{USERS}`) SELECT country FROM a",
    f"SELECT (SELECT MAX(email) FROM `{USERS}`) AS x",
])
def test_blocks_personal_columns_and_lets_the_model_retry(sql):
    with pytest.raises(PersonalDataError) as info:
        validate_sql(sql, TABLES)
    assert should_retry(str(info.value))


@pytest.mark.parametrize("sql", [
    "SELECT * FROM `other.dataset.table`",
    f"SELECT * FROM `my-project.shop.INFORMATION_SCHEMA.TABLES`",
    "WITH t AS (SELECT 1 AS x) SELECT x FROM t",                     # reads no table
    "",
    "Sure! I can help with that.",
    f"SELECT FROM WHERE `{ORDERS}`",                                 # does not parse
])
def test_unusable_replies_are_retried(sql):
    with pytest.raises(InvalidSQLError) as info:
        validate_sql(sql, TABLES)
    assert should_retry(str(info.value))


def test_table_names_are_case_insensitive_and_semicolon_is_removed():
    assert validate_sql(f"SELECT 1 FROM `{ORDERS.upper()}`;", TABLES) == f"SELECT 1 FROM `{ORDERS.upper()}`"
