import pytest

from pg_stallcheck.errors import StallcheckError
from pg_stallcheck.sql import read_statements, transactions


@pytest.fixture
def read(tmp_path):
    def read(text):
        path = tmp_path / "migration.sql"
        path.write_text(text)
        return read_statements(path)

    return read


def test_statements_keep_their_text_and_line(read):
    statements = read(
        "-- perché\nSET lock_timeout = '1s';\n\nALTER TABLE \"Órdenes\"\n  ADD x int; -- done\nSELECT ';'"
    )
    assert [(s.line, s.sql) for s in statements] == [
        (2, "SET lock_timeout = '1s'"),
        (4, 'ALTER TABLE "Órdenes"\n  ADD x int'),
        (6, "SELECT ';'"),
    ]


def test_psql_lines_of_pg_dump_are_ignored(read):
    [create] = read("\\restrict LoSU6lm6\n\nCREATE TABLE public.orders (id bigint);\n\n\\unrestrict LoSU6lm6\n")
    assert (create.line, create.sql) == (3, "CREATE TABLE public.orders (id bigint)")


def test_statements_are_grouped_by_transaction(read):
    groups = transactions(read("SELECT 1; BEGIN; SELECT 2; SELECT 3; COMMIT; SELECT 4; START TRANSACTION; ROLLBACK;"))
    assert [[s.sql for s in group] for group in groups] == [
        ["SELECT 1"],
        ["BEGIN", "SELECT 2", "SELECT 3", "COMMIT"],
        ["SELECT 4"],
        ["START TRANSACTION", "ROLLBACK"],
    ]


def test_open_transaction_is_an_error(read):
    with pytest.raises(StallcheckError, match=r"migration\.sql:2: this transaction is never committed"):
        transactions(read("SELECT 1;\nBEGIN;\nSELECT 2;"))


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("SELECT 1;\nALTER TABEL x;", r"migration\.sql:2: syntax error at or near \"TABEL\"$"),
        ("SELECT 1;\n\\i other.sql", r"migration\.sql:2: .*psql commands"),
        ("CREATE ROLE app;", r"migration\.sql:1: this statement affects the whole server"),
        ("ALTER SYSTEM SET wal_level = logical;", "affects the whole server"),
        ("GRANT admin TO app;", "affects the whole server"),
    ],
)
def test_unsupported_statements_are_refused(read, text, message):
    with pytest.raises(StallcheckError, match=message):
        read(text)
