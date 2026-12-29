import pytest

from pg_stallcheck.check import create_filled, create_schema, read_counts
from pg_stallcheck.errors import StallcheckError
from pg_stallcheck.schema import read_table, with_parents

SCHEMA = """
CREATE TABLE coupons (code text PRIMARY KEY CHECK (code LIKE 'A-%'));
CREATE TABLE orders (id bigserial PRIMARY KEY, coupon text NOT NULL REFERENCES coupons);
"""
ROWS = {"coupons": 300, "orders": 1000}


@pytest.fixture
def files(tmp_path):
    def write(**texts):
        for name, text in texts.items():
            (tmp_path / f"{name}.sql").write_text(text)
        return [tmp_path / f"{name}.sql" for name in texts]

    return write


def test_the_seed_goes_first_and_the_generator_does_the_rest(scratch, files):
    schema_file, seed_file = files(
        schema=SCHEMA,
        seed="""INSERT INTO coupons SELECT 'A-' || i
                FROM generate_series(1, (SELECT rows FROM stallcheck_rows WHERE name = 'coupons')) AS i""",
    )
    schema = create_schema(scratch, [schema_file])
    with scratch.connect(schema) as connection:
        tables = with_parents(connection, {"orders"}, {})
    with pytest.raises(StallcheckError, match=r'check constraint "coupons_code_check".*--seed'):
        create_filled(scratch, schema, tables, ROWS, {}, None)
    with scratch.connect(create_filled(scratch, schema, tables, ROWS, {}, seed_file)) as connection:
        counts = connection.execute(
            "SELECT (SELECT count(*) FROM coupons), count(DISTINCT coupon), count(*) FROM orders"
        )
        assert counts.fetchone() == (300, pytest.approx(290, abs=10), 1000)


def test_no_statement_pays_for_the_first_reading_of_the_rows(scratch, files):
    schema = create_schema(scratch, files(schema="CREATE TABLE t (id bigserial PRIMARY KEY, note text)"))
    with scratch.connect(schema) as connection:
        tables = with_parents(connection, {"t"}, {})
    with scratch.connect(create_filled(scratch, schema, tables, {"t": 20_000}, {}, None)) as connection:
        query = "SELECT relallvisible, relpages FROM pg_class WHERE relname = 't'"
        visible, pages = connection.execute(query).fetchone()
    assert visible == pages > 100


def test_earlier_migrations_run_in_order_and_may_build_indexes_concurrently(scratch, files):
    paths = files(
        first="SET search_path = ''; CREATE TABLE public.t (x integer);", second="CREATE INDEX CONCURRENTLY i ON t (x);"
    )
    with scratch.connect(create_schema(scratch, paths)) as connection:
        assert connection.execute("SELECT to_regclass('i')::text").fetchone() == ("i",)


def test_a_broken_schema_file_is_reported_with_its_place(scratch, files):
    with pytest.raises(StallcheckError, match=r'broken\.sql:2: relation "nope" does not exist'):
        create_schema(scratch, files(broken="SELECT 1;\nALTER TABLE nope ADD x integer;"))


def test_sizes_can_be_written_by_the_production_server(scratch, tmp_path):
    names = ["plain", '"Order Items"', 'shop."Orders"']
    query = """
        SELECT format('%s = { rows = %s, bytes = %s }', oid::regclass, rows, greatest(pg_table_size(oid) / rows, 1))
        FROM pg_class, greatest(reltuples::bigint, 1) AS rows
        WHERE relkind = 'r' AND relnamespace NOT IN ('pg_catalog'::regnamespace, 'information_schema'::regnamespace)"""
    with scratch.connect(scratch.create()) as connection:
        connection.execute("CREATE SCHEMA shop;" + "".join(f"CREATE TABLE {name} (id integer);" for name in names))
        connection.execute("INSERT INTO plain SELECT generate_series(1, 1234); ANALYZE")
        path = tmp_path / "tables.toml"
        path.write_text("\n".join(line for (line,) in connection.execute(query)))
        rows, widths = read_counts(connection, path, [read_table(connection, name) for name in names])
    assert rows == {"plain": 1234, '"Order Items"': 1, 'shop."Orders"': 1}
    assert 40 < widths["plain"] < 100


def test_a_plain_number_is_a_row_count(scratch, tmp_path):
    path = tmp_path / "tables.toml"
    path.write_text("a = 7\nshop.b = { rows = 8 }")
    with scratch.connect(scratch.create()) as connection:
        connection.execute("CREATE TABLE a (); CREATE SCHEMA shop; CREATE TABLE shop.b ();")
        tables = [read_table(connection, name) for name in ("a", "shop.b")]
        assert read_counts(connection, path, tables) == ({"a": 7, "shop.b": 8}, {})
