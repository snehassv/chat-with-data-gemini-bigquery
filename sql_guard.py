"""Safety checks for the SQL that Gemini writes.

The SQL is read with a real SQL parser (sqlglot, BigQuery dialect), not with
text matching, so tricks like comments, odd spacing or keywords inside quotes
don't fool it. A query is allowed only when:

1. it is exactly one statement,
2. it only reads data (a SELECT, maybe with WITH / UNION),
3. it only reads the tables this app is set up for, and
4. it does not use any personal (PII) column, for example `users.email`,
   not even through `SELECT *`, `SELECT * EXCEPT (...)` or a whole-row
   reference like `TO_JSON_STRING(u)`.

chat_engine.py runs a BigQuery dry run after this check as a second guard.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

import logging

import sqlglot
from sqlglot import exp
from sqlglot.errors import OptimizeError, ParseError, TokenError
from sqlglot.optimizer.qualify import qualify
from sqlglot.tokens import TokenType

# sqlglot logs a warning for statements it reads as a generic "command"
# (for example CALL); they are blocked anyway, so keep the console quiet.
logging.getLogger("sqlglot").setLevel(logging.ERROR)

DIALECT = "bigquery"

# Statement types that can change data, change permissions or run scripts.
_WRITE_NODES = (exp.DML, exp.DDL, exp.Command, exp.Export)
# A reply that starts with one of these is prose or a stray value, not a statement.
_PROSE_TOKENS = {TokenType.VAR, TokenType.STRING, TokenType.NUMBER, TokenType.IDENTIFIER}


class UnsafeSQLError(ValueError):
    """The SQL could change data or read data it must not. Never retried."""


class InvalidSQLError(ValueError):
    """The model's reply is not a usable query. The model gets another try."""


class PersonalDataError(InvalidSQLError):
    """The query uses a personal (PII) column. The model can rewrite it without it."""


@dataclass
class TableInfo:
    """A table the app may read: its full name, columns and personal columns."""

    full_name: str  # project.dataset.table
    columns: dict[str, str] = field(default_factory=dict)  # name -> BigQuery type
    pii_columns: set[str] = field(default_factory=set)
    descriptions: dict[str, str] = field(default_factory=dict)  # name -> column description

    @property
    def short_name(self) -> str:
        """The table name without project and dataset, for example `users`."""
        return self.full_name.split(".")[-1]


def _full_name(table: exp.Table) -> str:
    return ".".join(part for part in (table.catalog, table.db, table.name) if part).lower()


def _cte_names(tree: exp.Expression) -> set[str]:
    return {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}


def parse_one_statement(sql: str) -> exp.Expression:
    """Parse `sql`; raise if it is not exactly one statement."""
    try:
        statements = [s for s in sqlglot.parse(sql, read=DIALECT) if s is not None]
    except ParseError as exc:
        raise InvalidSQLError(f"Invalid SQL: it could not be parsed ({_short(exc)}).") from exc
    if len(statements) != 1:
        raise UnsafeSQLError("Unsafe SQL: only one statement is allowed.")
    return statements[0]


def _short(exc: Exception) -> str:
    return " ".join(str(exc).split())[:200]


def check_read_only(tree: exp.Expression) -> None:
    """Raise UnsafeSQLError if any part of the statement could write or run code."""
    for node in tree.walk():
        if isinstance(node, _WRITE_NODES):
            kind = node.key.upper()
            raise UnsafeSQLError(f"Unsafe SQL: '{kind}' statements are not allowed.")
    if not isinstance(tree, exp.Query):
        raise InvalidSQLError(
            "Invalid SQL: the reply must be only a SELECT query (WITH is fine), with no other text."
        )


def _first_keyword(sql: str) -> str:
    """The first word if the SQL starts with a statement keyword other than SELECT/WITH.

    For example 'DROP' or 'GRANT'. Returns '' for SELECT, WITH, '(' and for
    plain text (which is retried, not blocked).
    """
    try:
        tokens = sqlglot.tokenize(sql, read=DIALECT)
    except TokenError:
        return ""
    if not tokens:
        return ""
    first = tokens[0]
    if first.token_type in _PROSE_TOKENS or first.token_type in (
        TokenType.SELECT, TokenType.WITH, TokenType.L_PAREN,
    ):
        return ""
    return first.text.upper()


def check_tables(tree: exp.Expression, allowed: Iterable[str]) -> set[str]:
    """Return the tables the query reads; raise if any is not allowed."""
    allowed = {name.lower() for name in allowed}
    ctes = _cte_names(tree)
    used = set()
    for table in tree.find_all(exp.Table):
        name = _full_name(table)
        if not table.db and name in ctes:
            continue  # a CTE defined in this query
        if name not in allowed:
            raise InvalidSQLError(
                f"Invalid SQL: table `{name}` is not allowed. Use only: "
                + ", ".join(f"`{t}`" for t in sorted(allowed))
                + ". Always write the full table name."
            )
        used.add(name)
    if not used:
        raise InvalidSQLError("Invalid SQL: the query must read from one of the allowed tables.")
    return used


def _schema_for(tables: Iterable[TableInfo]) -> dict:
    schema: dict = {}
    for info in tables:
        project, dataset, table = info.full_name.split(".")
        schema.setdefault(project, {}).setdefault(dataset, {})[table] = dict(info.columns)
    return schema


def check_personal_columns(tree: exp.Expression, tables: dict[str, TableInfo], used: set[str]) -> None:
    """Raise PersonalDataError if the query uses a PII column of a table it reads."""
    pii_tables = {name: tables[name] for name in used if tables[name].pii_columns}
    if not pii_tables:
        return

    # Which table each alias (or bare table name) points to.
    alias_to_table: dict[str, set[str]] = {}
    for table in tree.find_all(exp.Table):
        alias_to_table.setdefault(table.alias_or_name.lower(), set()).add(_full_name(table))

    def blocked(alias: str, column: str) -> bool:
        sources = alias_to_table.get(alias.lower(), set(pii_tables)) if alias else set(pii_tables)
        return any(column.lower() in pii_tables[s].pii_columns for s in sources if s in pii_tables)

    def fail(column: str) -> None:
        raise PersonalDataError(
            f"Invalid SQL: column `{column}` holds personal data and cannot be used. "
            "Answer without it (and don't use SELECT * on that table)."
        )

    try:
        # Expands SELECT * (and * EXCEPT) into real columns and adds the table
        # to every column, so `email` becomes `users.email`.
        qualified = qualify(
            tree.copy(), schema=_schema_for(tables.values()), dialect=DIALECT,
            validate_qualify_columns=False, quote_identifiers=False,
        )
    except (OptimizeError, ParseError, ValueError, KeyError):
        qualified = None

    if qualified is None:
        # Fallback when the query can't be fully resolved: block any column
        # whose name is a personal column, and any SELECT * on such a table.
        names = set().union(*(t.pii_columns for t in pii_tables.values()))
        for column in tree.find_all(exp.Column):
            if column.name.lower() in names:
                fail(column.name)
        if any(isinstance(node, exp.Star) and not isinstance(node.parent, exp.Count)
               for node in tree.walk()):
            fail("*")
        return

    for node in qualified.walk():
        if isinstance(node, exp.TableColumn):
            # A whole row used as a value, for example TO_JSON_STRING(u).
            if alias_to_table.get(node.name.lower(), set()) & set(pii_tables):
                fail(f"{node.name} (the whole row)")
        elif isinstance(node, exp.Column) and blocked(node.table, node.name):
            fail(f"{node.table}.{node.name}" if node.table else node.name)


def validate_sql(sql: str, tables: dict[str, TableInfo]) -> str:
    """Check that `sql` is one read-only query on the allowed tables, without PII.

    `tables` maps full table names (lower case) to TableInfo. Returns the SQL
    without a trailing semicolon.
    """
    sql = sql.strip().rstrip(";").strip()
    if not sql:
        raise InvalidSQLError("Invalid SQL: the reply was empty. Return only the SQL query.")
    first = _first_keyword(sql)
    if first:
        raise UnsafeSQLError(f"Unsafe SQL: only SELECT queries are allowed, not {first}.")
    tree = parse_one_statement(sql)
    check_read_only(tree)
    used = check_tables(tree, tables.keys())
    check_personal_columns(tree, tables, used)
    return sql
