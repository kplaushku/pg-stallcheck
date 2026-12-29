import pytest

from pg_stallcheck.check import create_filled, create_schema
from pg_stallcheck.errors import StallcheckError
from pg_stallcheck.schema import with_parents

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
        create_filled(scratch, schema, tables, ROWS, None)
    with scratch.connect(create_filled(scratch, schema, tables, ROWS, seed_file)) as connection:
        counts = connection.execute(
            "SELECT (SELECT count(*) FROM coupons), count(DISTINCT coupon), count(*) FROM orders"
        )
        assert counts.fetchone() == (300, pytest.approx(290, abs=10), 1000)


def test_earlier_migrations_run_in_order_and_may_build_indexes_concurrently(scratch, files):
    paths = files(
        first="SET search_path = ''; CREATE TABLE public.t (x integer);", second="CREATE INDEX CONCURRENTLY i ON t (x);"
    )
    with scratch.connect(create_schema(scratch, paths)) as connection:
        assert connection.execute("SELECT to_regclass('i')::text").fetchone() == ("i",)


def test_a_broken_schema_file_is_reported_with_its_place(scratch, files):
    with pytest.raises(StallcheckError, match=r'broken\.sql:2: relation "nope" does not exist'):
        create_schema(scratch, files(broken="SELECT 1;\nALTER TABLE nope ADD x integer;"))
