from pathlib import Path

import psycopg
from pglast import parse_sql

from .errors import StallcheckError
from .fill import fill
from .runner import Migration
from .schema import Table
from .scratch import Scratch
from .sql import Statement, read_statements, transactions
from .traffic import Job


def read_migration(paths: list[Path], single_transaction: bool) -> Migration:
    files = [read_statements(path) for path in paths]
    if single_transaction:
        begin, commit = (Statement("", 0, word, parse_sql(word)[0].stmt) for word in ("BEGIN", "COMMIT"))
        files = [[begin, *statements, commit] for statements in files]
    return Migration([transactions(statements) for statements in files])


def read_jobs(path: Path) -> list[Job]:
    groups = [[statement.sql for statement in group] for group in transactions(read_statements(path))]
    return [Job("; ".join(statements), statements) for statements in groups]


def load(connection: psycopg.Connection, path: Path) -> None:
    for statement in read_statements(path):
        try:
            connection.execute(statement.sql)
        except psycopg.Error as error:
            raise StallcheckError(f"{statement.place}: {str(error).strip()}") from error


def create_schema(scratch: Scratch, paths: list[Path]) -> str:
    database = scratch.create()
    for path in paths:
        with scratch.connect(database) as connection:
            load(connection, path)
    return database


def create_filled(scratch: Scratch, schema: str, tables: list[Table], rows: dict[str, int], seed: Path | None) -> str:
    database = scratch.create(schema)
    with scratch.connect_unlimited(database) as connection:
        if seed:
            connection.execute("CREATE TEMPORARY TABLE stallcheck_rows (name text, rows bigint)")
            connection.cursor().executemany("INSERT INTO stallcheck_rows VALUES (%s, %s)", list(rows.items()))
            load(connection, seed)
        fill(connection, tables, rows)
        connection.execute("VACUUM ANALYZE")
    return database
