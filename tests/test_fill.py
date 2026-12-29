import pytest

from pg_stallcheck.errors import StallcheckError
from pg_stallcheck.fill import fill
from pg_stallcheck.schema import with_parents

SHOP = """
CREATE TYPE status AS ENUM ('new', 'paid', 'it''s sent');
CREATE DOMAIN email AS varchar(80) CHECK (VALUE <> '');
CREATE SCHEMA shop;
CREATE TABLE countries (code char(2) PRIMARY KEY, name text NOT NULL);
CREATE TABLE customers (
    id uuid PRIMARY KEY, email email NOT NULL UNIQUE, country char(2) NOT NULL REFERENCES countries,
    referred_by uuid REFERENCES customers, tags text[] NOT NULL, seen inet, birthday date, active boolean NOT NULL);
CREATE TABLE shop."Orders" (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, customer_id uuid NOT NULL REFERENCES customers,
    status status NOT NULL, quantity smallint NOT NULL CHECK (quantity > 0), total numeric(5, 2) NOT NULL,
    total_cents bigint GENERATED ALWAYS AS (total * 100) STORED, extra jsonb, created_at timestamptz NOT NULL);
CREATE TABLE lines (
    order_id bigint NOT NULL REFERENCES shop."Orders", line integer NOT NULL, note varchar(20),
    PRIMARY KEY (order_id, line));
CREATE TABLE tags (id serial PRIMARY KEY, label varchar(3) NOT NULL UNIQUE);
CREATE TABLE order_tags (
    order_id bigint REFERENCES shop."Orders", tag_id integer REFERENCES tags, PRIMARY KEY (order_id, tag_id));
CREATE TABLE line_notes (
    order_id bigint, line integer, body text, FOREIGN KEY (order_id, line) REFERENCES lines (order_id, line));
"""
ROWS = {
    "countries": 200,
    "customers": 500,
    'shop."Orders"': 2000,
    "lines": 3000,
    "tags": 7,
    "order_tags": 9000,
    "line_notes": 100,
}


@pytest.fixture
def connection(scratch):
    with scratch.connect(scratch.create()) as connection:
        yield connection


def one(connection, query):
    return connection.execute(query).fetchone()[0]


def test_it_fills_related_tables_to_the_requested_size(connection):
    connection.execute(SHOP)
    tables = with_parents(connection, {"line_notes", "order_tags"}, {})
    assert [table.name for table in tables] == [
        "countries", "customers", 'shop."Orders"', "lines", "line_notes", "tags", "order_tags",
    ]  # fmt: skip
    fill(connection, tables, ROWS, {})
    assert {name: one(connection, f"SELECT count(*) FROM {name}") for name in ROWS} == ROWS
    assert one(connection, 'SELECT count(DISTINCT status) FROM shop."Orders"') == 3
    assert one(connection, 'SELECT count(DISTINCT customer_id) FROM shop."Orders"') > 400


def test_two_runs_generate_the_same_rows(connection, scratch):
    digest = "SELECT md5(string_agg(o::text, ',' ORDER BY id)) FROM shop.\"Orders\" o"
    digests = set()
    for _ in range(2):
        with scratch.connect(scratch.create()) as other:
            other.execute("SET timezone = 'UTC'; " + SHOP)
            fill(other, with_parents(other, {'shop."Orders"'}, {}), ROWS, {})
            digests.add(one(other, digest))
    assert len(digests) == 1


def test_values_of_an_indexed_column_do_not_arrive_sorted(connection):
    connection.execute("CREATE TABLE t (id bigserial PRIMARY KEY, account bigint, code text)")
    fill(connection, with_parents(connection, {"t"}, {}), {"t": 2000}, {})
    connection.execute("ANALYZE t")
    correlation = dict(connection.execute("SELECT attname, abs(correlation) FROM pg_stats WHERE tablename = 't'"))
    assert correlation["account"] < 0.1
    assert correlation["code"] < 0.1


def test_columns_that_only_ride_along_in_a_unique_index_are_not_part_of_the_key(connection):
    connection.execute("CREATE TABLE t (a boolean NOT NULL, b integer NOT NULL, UNIQUE (b) INCLUDE (a))")
    [table] = with_parents(connection, {"t"}, {})
    assert table.unique_keys == [["b"]]


def test_tables_that_have_rows_are_left_alone(connection):
    connection.execute("CREATE TABLE t (id serial PRIMARY KEY, x integer); INSERT INTO t (x) VALUES (42)")
    fill(connection, with_parents(connection, {"t"}, {}), {"t": 1000}, {})
    assert connection.execute("SELECT x FROM t").fetchall() == [(42,)]


@pytest.mark.parametrize(("type_", "width"), [("text", 900), ("jsonb", 900), ("bytea", 900), ("varchar", 5000)])
def test_rows_are_as_wide_as_in_production(connection, type_, width):
    connection.execute(f"CREATE TABLE t (id bigserial PRIMARY KEY, code text UNIQUE, body {type_}, n integer)")
    fill(connection, with_parents(connection, {"t"}, {}), {"t": 2000}, {"t": width})
    assert one(connection, "SELECT pg_table_size('t') / 2000") == pytest.approx(width, rel=0.3)
    assert one(connection, "SELECT max(length(code)) FROM t") == 32


def test_a_table_without_a_column_to_pad_keeps_the_width_of_its_types(connection):
    connection.execute("CREATE TABLE t (id bigserial PRIMARY KEY, n integer)")
    fill(connection, with_parents(connection, {"t"}, {}), {"t": 10}, {"t": 900})
    assert one(connection, "SELECT count(*) FROM t") == 10


@pytest.mark.parametrize(
    ("schema", "message"),
    [
        ("CREATE TABLE t (x integer CHECK (x > 1000))", 'violates check constraint "t_x_check".*--seed'),
        ("CREATE TABLE t (p point NOT NULL)", "p is point NOT NULL, with no value to give it.*--seed"),
        (
            "CREATE TABLE t (id integer PRIMARY KEY, up integer NOT NULL REFERENCES t)",
            "up is integer NOT NULL, with no value to give it",
        ),
        ("CREATE TABLE t (b boolean UNIQUE)", 'duplicate key value violates unique constraint "t_b_key"'),
    ],
)
def test_what_it_cannot_generate_is_explained(connection, schema, message):
    connection.execute(schema)
    with pytest.raises(StallcheckError, match=message):
        fill(connection, with_parents(connection, {"t"}, {}), {"t": 50}, {})
