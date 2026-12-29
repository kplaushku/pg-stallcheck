import psycopg
import pytest

from pg_stallcheck.errors import StallcheckError
from pg_stallcheck.scratch import PREFIX, Scratch


def databases(dsn):
    with psycopg.connect(dsn) as connection:
        return {name for (name,) in connection.execute("SELECT datname FROM pg_database")}


def test_databases_are_prefixed_and_dropped_even_after_a_failure(dsn):
    before = databases(dsn)
    with pytest.raises(RuntimeError), Scratch(dsn) as scratch:
        name = scratch.create()
        scratch.connect(name).execute("CREATE TABLE kept_open ()")
        assert databases(dsn) - before == {name}
        assert name.startswith(PREFIX)
        raise RuntimeError
    assert databases(dsn) == before


def test_a_clone_has_the_rows_of_its_template(scratch):
    template = scratch.create()
    with scratch.connect(template) as connection:
        connection.execute("CREATE TABLE t AS SELECT 1 AS x")
    with scratch.connect(scratch.create(template)) as connection:
        assert connection.execute("SELECT x FROM t").fetchall() == [(1,)]


def test_it_refuses_databases_it_did_not_create(scratch, dsn):
    with pytest.raises(StallcheckError, match="connected to postgres, which this run did not create"):
        scratch.connect("postgres")
    with Scratch(dsn) as other:
        name = other.create()
        with pytest.raises(StallcheckError, match="did not create"):
            scratch.connect(name)
        with pytest.raises(StallcheckError, match="refusing to drop"):
            scratch.drop(name)


def test_timeouts_in_the_dsn_reach_the_migration_but_not_the_traffic(dsn):
    with Scratch(dsn + "?options=-c%20lock_timeout%3D400ms") as scratch:
        name = scratch.create()
        with scratch.connect(name) as migration, scratch.connect_unlimited(name) as traffic:
            assert migration.execute("SHOW lock_timeout").fetchone() == ("400ms",)
            assert traffic.execute("SHOW lock_timeout").fetchone() == ("0",)


def test_a_server_that_is_not_there_is_reported():
    with pytest.raises(StallcheckError, match="cannot connect to the server in --dsn"):
        Scratch("postgresql://postgres@127.0.0.1:1/postgres")
