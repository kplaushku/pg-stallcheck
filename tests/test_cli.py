import json

import pytest

from pg_stallcheck import cli
from pg_stallcheck.runner import measure

SCHEMA = "CREATE TABLE orders (id bigserial PRIMARY KEY, amount integer NOT NULL CHECK (amount > 0), note text);"
HOLDS_THE_LOCK = "SET lock_timeout = '100ms'; BEGIN; ALTER TABLE orders ADD x integer; SELECT pg_sleep(0.3); COMMIT;"


@pytest.fixture
def stallcheck(dsn, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr("pg_stallcheck.check.REPEATS", 2)

    def stallcheck(migration, *flags, tables="orders = 1000", schema=SCHEMA, **files):
        arguments = [str(write(tmp_path, "migration.sql", migration)), "--dsn", dsn, *flags]
        arguments += ["--tables", str(write(tmp_path, "tables.toml", tables))]
        for name, text in {"schema": schema, **files}.items():
            arguments += [f"--{name}", str(write(tmp_path, f"{name}.sql", text))]
        code = cli.command(arguments)
        return code, *capsys.readouterr()

    return stallcheck


def write(folder, name, text):
    path = folder / name
    path.write_text(text)
    return path


def test_version(capsys):
    with pytest.raises(SystemExit) as exit_:
        cli.command(["--version"])
    assert exit_.value.code == 0
    assert capsys.readouterr().out == "0.1.0\n"


def test_exit_code_depends_on_the_budget(stallcheck):
    code, out, _ = stallcheck(HOLDS_THE_LOCK, "--budget", "200ms")
    assert code == 1
    assert "OVER" in out
    assert "ALTER TABLE orders ADD x integer" in out
    assert "Commit right after this statement" in out
    code, out, _ = stallcheck(HOLDS_THE_LOCK, "--budget", "1s")
    assert code == 0
    assert out.endswith("Within budget.\n")


def test_results_over_the_budget_are_confirmed_with_more_runs(stallcheck, monkeypatch):
    runs = []
    monkeypatch.setattr("pg_stallcheck.check.measure", lambda *args: runs.append(args) or measure(*args))
    stallcheck(HOLDS_THE_LOCK, "--budget", "1s")
    within = len(runs)
    stallcheck(HOLDS_THE_LOCK, "--budget", "200ms")
    assert (within, len(runs) - within) == (5, 9)


def test_single_transaction_holds_the_lock_until_the_end(stallcheck):
    migration = "SET lock_timeout = '100ms'; ALTER TABLE orders ADD x integer; SELECT pg_sleep(0.3);"
    assert stallcheck(migration, "--budget", "200ms")[0] == 0
    assert stallcheck(migration, "--budget", "200ms", "--single-transaction")[0] == 1


def test_queue_behind_an_open_reader_fails_the_check(stallcheck):
    code, out, _ = stallcheck("ALTER TABLE orders ADD x integer", "--format", "json")
    [statement] = json.loads(out)["statements"]
    assert (code, statement["over_budget"], statement["behind_reader_over_budget"]) == (1, False, True)
    assert 4500 < statement["behind_reader_ms"] < 7000
    assert stallcheck("SET lock_timeout = '300ms'; ALTER TABLE orders ADD x integer")[0] == 0


def test_lock_timeout_in_the_dsn_applies_to_the_migration_only(stallcheck, dsn):
    limited = dsn + "?options=-c%20lock_timeout%3D100ms"
    migration = "BEGIN; ALTER TABLE orders ADD x integer; SELECT pg_sleep(0.3); COMMIT;"
    _, out, _ = stallcheck(migration, "--dsn", limited, "--format", "json")
    alter = json.loads(out)["statements"][1]
    assert min(alter["measured_ms"]) > 200
    assert alter["behind_reader_ms"] < 1000
    assert "lock timeout" in alter["gave_up"]


def test_custom_traffic_replaces_the_generated_queries(stallcheck):
    assert stallcheck(HOLDS_THE_LOCK, "--budget", "200ms", traffic="SELECT 'orders are not involved'")[0] == 0
    code, out, _ = stallcheck(HOLDS_THE_LOCK, "--budget", "200ms", traffic="SELECT max(amount) FROM orders;")
    assert code == 1
    assert "blocks SELECT max(amount) FROM orders." in out


def test_traffic_broken_by_the_migration_is_reported(stallcheck):
    rename = "SET lock_timeout = '100ms'; ALTER TABLE orders RENAME note TO memo"
    code, out, _ = stallcheck(rename, traffic="SELECT note FROM orders WHERE id = 1")
    assert code == 0
    assert 'breaks this traffic, its waits are unknown: SELECT note FROM orders WHERE id = 1: column "note"' in out


def test_tables_locked_only_when_there_are_rows_are_measured(stallcheck):
    schema = SCHEMA + "CREATE TABLE items (id bigserial PRIMARY KEY);"
    migration = """DO $$ DECLARE item record; BEGIN
        FOR item IN SELECT id FROM items LOOP UPDATE orders SET note = 'x' WHERE id = item.id; END LOOP;
        PERFORM pg_sleep(0.3);
    END $$"""
    code, out, _ = stallcheck(migration, "--budget", "200ms", schema=schema, tables="orders = 1000\nitems = 1000")
    assert code == 1
    assert "blocks writes to orders" in out


def test_json_output(stallcheck):
    _, out, err = stallcheck("SET lock_timeout = '100ms'; ALTER TABLE orders ADD x integer", "--format", "json")
    assert json.loads(out)["statements"][1]["locks"] == {"orders": "AccessExclusiveLock"}
    assert err == ""


def test_migration_without_locks_passes(stallcheck):
    code, out, _ = stallcheck("CREATE TABLE fresh (id integer)", tables="")
    assert code == 0
    assert out.startswith("The migration locks no existing table.")


@pytest.mark.parametrize(
    ("migration", "files", "message"),
    [
        ("ALTER TABLE nope ADD x integer", {}, 'migration.sql:1: relation "nope" does not exist'),
        ("SELECT 1; SELEC 2", {}, 'migration.sql:1: syntax error at or near "SELEC"'),
        ("ALTER TABLE orders ADD x integer", {"tables": ""}, "has no row count for orders."),
        ("ALTER TABLE orders ADD x integer", {"tables": "orders = '5M'"}, "orders must have at least 1 row"),
        ("ALTER TABLE orders ADD x integer", {"tables": "shop.orders = 5"}, "no table named shop.orders"),
        ("ALTER TABLE orders ADD x integer", {"tables": "orders 5"}, "tables.toml: Expected '='"),
        (
            "ALTER TABLE orders ADD x integer",
            {"traffic": "SELECT nope"},
            "the traffic fails before the migration starts",
        ),
        (
            "ALTER TABLE orders ALTER note TYPE integer USING note::integer",
            {},
            "works on empty tables, not on",
        ),
    ],
)
def test_errors_exit_with_2(stallcheck, migration, files, message):
    code, out, err = stallcheck(migration, **files)
    assert (code, out) == (2, "")
    assert err.startswith("pg-stallcheck: ")
    assert message in err


def test_unexpected_errors_exit_with_2(stallcheck, monkeypatch):
    monkeypatch.setattr(cli, "check", lambda *_, **__: 1 / 0)
    code, out, err = stallcheck("SELECT 1")
    assert (code, out) == (2, "")
    assert "ZeroDivisionError" in err


@pytest.mark.parametrize("budget", ["fast", "-1s", "500", "1ms"])
def test_invalid_budgets(budget, capsys):
    with pytest.raises(SystemExit) as exit_:
        cli.command(["m.sql", "--schema", "s.sql", "--tables", "t.toml", f"--budget={budget}"])
    assert exit_.value.code == 2
    assert "argument --budget" in capsys.readouterr().err
