from types import SimpleNamespace

import pytest

from pg_stallcheck.errors import StallcheckError
from pg_stallcheck.fill import fill
from pg_stallcheck.runner import Migration, Outcome, Reader, Run, discover, drop_invalid_indexes, measure
from pg_stallcheck.schema import Relation, with_parents
from pg_stallcheck.sql import read_statements, transactions
from pg_stallcheck.traffic import Job, Wait, generated_jobs, is_blocked_by

SCHEMA = """
CREATE TABLE orders (id bigserial PRIMARY KEY, amount integer NOT NULL, note text);
CREATE TABLE stock (id bigserial PRIMARY KEY, units integer NOT NULL);
CREATE TABLE units (id serial PRIMARY KEY);
CREATE INDEX orders_amount ON orders (amount);
CREATE FUNCTION slow(integer) RETURNS integer IMMUTABLE LANGUAGE plpgsql
AS $$ BEGIN PERFORM pg_sleep(0.3); RETURN $1; END $$;
"""


@pytest.fixture
def check(scratch, tmp_path):

    def check(text, jobs=None, reader=None):
        path = tmp_path / "migration.sql"
        path.write_text(text)
        migration = Migration([transactions(read_statements(path))])
        template = scratch.create()
        with scratch.connect(template) as connection:
            connection.execute(SCHEMA)
        later = discover(scratch, template, migration)
        with scratch.connect(template) as connection:
            tables = with_parents(connection, {"orders", "stock"}, later)
            fill(connection, tables, {"orders": 1000, "stock": 1000, "units": 50}, {})
            jobs = jobs or generated_jobs(connection, tables, text)
        return measure(scratch, template, migration, jobs, reader)

    return check


def test_rewrite_blocks_reads_and_writes(check):
    rewrite = "ALTER TABLE orders ALTER amount TYPE bigint USING CASE id WHEN 1 THEN slow(amount) ELSE amount END"
    [outcome] = check(rewrite)
    assert outcome.locks == {"orders": "AccessExclusiveLock"}
    assert 200 < outcome.wait_ms <= outcome.seconds * 1000 + 50
    assert outcome.waiting.keys() == {"reads of orders", "writes to orders"}


def test_index_build_blocks_writes_only(check):
    [outcome] = check("CREATE INDEX ON orders (slow(amount)) WHERE id = 1")
    assert outcome.locks == {"orders": "ShareLock"}
    assert outcome.wait_ms > 200
    assert outcome.waiting.keys() == {"writes to orders"}


def test_concurrent_index_build_blocks_nobody(check):
    [outcome] = check("CREATE INDEX CONCURRENTLY ON orders (slow(amount)) WHERE id = 1")
    assert outcome.locks == {"orders": "ShareUpdateExclusiveLock"}
    assert outcome.seconds > 0.28
    assert outcome.wait_ms == 0


def test_loop_that_commits_after_every_batch(check):
    [batches] = check("""DO $$ BEGIN FOR batch IN 0..9 LOOP
        UPDATE orders SET note = 'x' WHERE id > batch * 100 AND id <= batch * 100 + 100; PERFORM pg_sleep(0.03); COMMIT;
    END LOOP; END $$""")
    assert batches.locks == {"orders": "RowExclusiveLock"}
    assert batches.commits == 11
    assert batches.seconds > 0.28
    assert batches.wait_ms < 200


def test_the_longest_of_several_waits_counts(check):
    [batches] = check("""DO $$ BEGIN
        UPDATE orders SET note = 'x'; PERFORM pg_sleep(0.3); COMMIT;
        UPDATE orders SET note = 'y'; PERFORM pg_sleep(0.05); COMMIT;
    END $$""")
    assert batches.wait_ms > 200


def test_wait_is_attributed_to_the_statement_that_took_the_lock(check):
    begin, alter, sleep, commit = check("BEGIN; ALTER TABLE orders ADD x integer; SELECT pg_sleep(0.3); COMMIT;")
    assert alter.wait_ms > 200
    assert alter.held_ms > 280 > alter.seconds * 1000
    assert [begin.wait_ms, sleep.wait_ms, commit.wait_ms] == [0, 0, 0]
    assert sleep.locks == {}


def test_wait_is_attributed_to_the_first_conflicting_lock():
    run = Run(Migration([]), {1: Relation(1, "orders", "orders")})
    index, alter = (Outcome(None, 0, {"orders": mode}, 0) for mode in ("ShareLock", "AccessExclusiveLock"))
    run.outcomes = [index, alter]
    assert run.attribute(Wait(None, 1, "RowExclusiveLock", statement=1)) is index
    assert run.attribute(Wait(None, 1, "ShareLock", statement=1)) is alter
    assert run.attribute(Wait(None, 1, "AccessShareLock", statement=1)) is alter


def test_autocommit_releases_the_lock_after_each_statement(check):
    alter, sleep = check("ALTER TABLE orders ADD x integer; SELECT pg_sleep(0.3);")
    assert alter.wait_ms < 150
    assert sleep.wait_ms == 0


def test_row_locks_are_attributed_to_the_update(check):
    _, backfill, _, _ = check("BEGIN; UPDATE orders SET note = 'x'; SELECT pg_sleep(0.3); COMMIT;")
    assert backfill.locks == {"orders": "RowExclusiveLock"}
    assert backfill.wait_ms > 200
    assert backfill.waiting.keys() == {"writes to orders"}


def test_indirect_waits_are_counted(check):
    hot = [Job("hot row", ["UPDATE stock SET units = 1 WHERE id = 1"])] * 2
    _, update, _, _ = check("BEGIN; UPDATE stock SET units = 2 WHERE id = 1; SELECT pg_sleep(0.3); COMMIT;", hot)
    assert update.wait_ms > 200
    assert is_blocked_by(1, 3, {3: [2], 2: [1]})
    assert not is_blocked_by(1, 3, {3: [2], 2: [3]})


def test_wait_length_is_the_lower_of_both_bounds():
    worker = SimpleNamespace(runs=[(0.0, 0.1), (1.0, 1.5), (1.6, 1.7), (2.0, 9.0)])
    seen = {"waited": 300, "asked": 1.3, "answered": 1.31}
    assert Wait(worker, 1, None, **seen, gone=1.6).ms == pytest.approx(500)
    assert Wait(worker, 1, None, **seen, gone=1.33).ms == pytest.approx(320)
    assert Wait(worker, 1, None, **seen).ms == pytest.approx(500)


def test_waits_between_other_queries_are_not_attributed(check):
    turn = Job("turn", ["SELECT pg_advisory_lock(1)", "SELECT pg_sleep(0.1)", "SELECT pg_advisory_unlock(1)"])
    [sleep] = check("SELECT pg_sleep(0.5)", [turn, turn])
    assert sleep.wait_ms == 0


def test_queue_behind_a_reader_without_lock_timeout(check):
    first, second = check(
        "ALTER TABLE orders ADD x integer; ALTER TABLE stock ADD x integer;",
        reader=Reader({"orders", "stock"}, seconds=0.8),
    )
    for outcome in (first, second):
        assert 500 < outcome.wait_ms < 1500
        assert outcome.gave_up == ""


def test_lock_timeout_behind_a_reader(check):
    _, add, _, drop, _ = check(
        "SET lock_timeout = '200ms'; ALTER TABLE orders ADD x integer; BEGIN; ALTER TABLE orders DROP x; COMMIT;",
        reader=Reader({"orders"}, seconds=2),
    )
    for outcome in (add, drop):
        assert outcome.gave_up == "canceling statement due to lock timeout"
        assert 100 < outcome.wait_ms < 600


def test_statement_is_retried_after_a_lock_timeout(check):
    report = Job(
        "report", ["BEGIN", "SELECT count(*) FROM orders", "SELECT pg_sleep(0.3)", "COMMIT", "SELECT pg_sleep(0.3)"]
    )
    _, alter = check("SET lock_timeout = '100ms'; ALTER TABLE orders ADD x integer", [report])
    assert alter.locks == {"orders": "AccessExclusiveLock"}


def test_reader_does_not_delay_index_builds(check):
    [index] = check("CREATE INDEX ON orders (note)", reader=Reader({"orders"}, seconds=5))
    assert index.seconds < 1


def test_cancelled_concurrent_index_is_dropped_and_reported(check):
    _, index = check(
        "SET lock_timeout = '200ms'; CREATE INDEX CONCURRENTLY orders_note ON orders (note)",
        reader=Reader({"orders"}, seconds=2),
    )
    assert index.gave_up.endswith("leaving the invalid index orders_note to drop before the next try")
    assert index.wait_ms == 0


def test_partitioned_index_is_not_dropped(scratch):
    with scratch.connect(scratch.create()) as session:
        session.execute("CREATE TABLE events (day date) PARTITION BY RANGE (day)")
        session.execute("CREATE TABLE events_2026 PARTITION OF events FOR VALUES FROM ('2026-01-01') TO ('2027-01-01')")
        session.execute("CREATE INDEX days ON ONLY events (day)")
        assert session.execute("SELECT count(*) FROM pg_index WHERE NOT indisvalid").fetchone() == (1,)
        assert drop_invalid_indexes(session) == ""
        assert session.execute("SELECT count(*) FROM pg_index WHERE NOT indisvalid").fetchone() == (1,)


def test_index_locks_belong_to_the_table(check):
    drop, create, index = check("DROP INDEX orders_amount; CREATE TABLE fresh (id integer); CREATE INDEX ON fresh (id)")
    assert drop.locks == {"orders": "AccessExclusiveLock"}
    assert create.locks == index.locks == {}


def test_rows_satisfy_keys_added_by_the_migration(check):
    schema_has_no_such_keys = """
        ALTER TABLE orders ADD FOREIGN KEY (amount) REFERENCES units (id);
        CREATE UNIQUE INDEX CONCURRENTLY ON stock (units);
        ALTER TABLE orders ADD PRIMARY KEY (note), DROP CONSTRAINT orders_pkey;"""
    assert [outcome.locks.keys() for outcome in check(schema_has_no_such_keys)] == [
        {"orders", "units"},
        {"stock"},
        {"orders"},
    ]


def test_procedure_must_name_its_tables(scratch, tmp_path):
    template = scratch.create()
    with scratch.connect(template) as connection:
        connection.execute(SCHEMA)
        connection.execute("""CREATE PROCEDURE backfill() LANGUAGE plpgsql
                              AS $$ BEGIN UPDATE orders SET note = 'x'; COMMIT; END $$""")
    path = tmp_path / "migration.sql"
    path.write_text("CALL backfill();")
    with pytest.raises(StallcheckError, match=r"migration\.sql:1: .* hides the tables it locks"):
        discover(scratch, template, Migration([transactions(read_statements(path))]))
    path.write_text("CALL backfill() /* orders */;")
    assert discover(scratch, template, Migration([transactions(read_statements(path))])).keys() == {"orders"}


def test_statement_errors_name_the_file_and_line(check):
    with pytest.raises(StallcheckError, match=r'migration\.sql:2: column "nope" of relation "orders" does not exist'):
        check("SELECT 1;\nALTER TABLE orders DROP COLUMN nope;")


def test_concurrently_inside_a_transaction_fails(check):
    with pytest.raises(StallcheckError, match="cannot run inside a transaction block"):
        check("BEGIN; CREATE INDEX CONCURRENTLY ON orders (amount); COMMIT;")


def test_discovery_finds_every_locked_table(scratch, tmp_path):
    path = tmp_path / "migration.sql"
    path.write_text(
        "SET search_path = shop; CREATE INDEX CONCURRENTLY ON items (id); DROP INDEX CONCURRENTLY public.orders_amount;"
        "DROP TABLE public.stock CASCADE; CREATE TABLE fresh (id integer);"
        "DO $$ BEGIN UPDATE public.units SET id = id; COMMIT; END $$;"
    )
    template = scratch.create()
    with scratch.connect(template) as connection:
        connection.execute(SCHEMA + "CREATE SCHEMA shop; CREATE TABLE shop.items (id bigint REFERENCES stock);")
        connection.execute("CREATE TABLE untouched ()")
    locked = discover(scratch, template, Migration([transactions(read_statements(path))]))
    assert locked.keys() == {"orders", "shop.items", "stock", "units"}
