import pytest

from pg_stallcheck import cli

SCHEMA = "CREATE TABLE orders (id bigserial PRIMARY KEY, amount integer NOT NULL CHECK (amount > 0), note text);"


@pytest.fixture
def stallcheck(dsn, tmp_path, capsys):
    def stallcheck(migration, *flags, schema=SCHEMA, **files):
        arguments = [str(write(tmp_path, "migration", migration)), "--dsn", dsn, "--rows", "1000"]
        for name, text in {"schema": schema, **files}.items():
            arguments += [f"--{name}", str(write(tmp_path, name, text))]
        code = cli.command([*arguments, *flags])
        return code, *capsys.readouterr()

    return stallcheck


def write(folder, name, text):
    path = folder / f"{name}.sql"
    path.write_text(text)
    return path


def test_version_is_the_packaged_one(capsys):
    with pytest.raises(SystemExit) as exit_:
        cli.command(["--version"])
    assert exit_.value.code == 0
    assert capsys.readouterr().out == "0.1.0\n"


def test_each_statement_is_listed_with_its_lock(stallcheck):
    code, out, _ = stallcheck("ALTER TABLE orders ADD x integer; CREATE INDEX CONCURRENTLY ON orders (amount);")
    assert code == 0
    first, second = out.splitlines()
    assert first.endswith("ALTER TABLE orders ADD x integer  AccessExclusiveLock on orders")
    assert second.endswith("CREATE INDEX CONCURRENTLY ON orders (amount)  ShareUpdateExclusiveLock on orders")


def test_a_single_transaction_keeps_the_lock_until_the_file_ends(stallcheck):
    migration = "ALTER TABLE orders ADD x integer; SELECT pg_sleep(0.3);"
    waits = {}
    for flags in ([], ["--single-transaction"]):
        _, out, _ = stallcheck(migration, *flags)
        waits[len(flags)] = next(int(line.split()[0]) for line in out.splitlines() if "ALTER" in line)
    assert waits[0] < 50
    assert waits[1] > 200


def test_your_own_queries_replace_the_generated_ones(stallcheck):
    migration = "BEGIN; ALTER TABLE orders ADD x integer; SELECT pg_sleep(0.3); COMMIT;"
    _, out, _ = stallcheck(migration, traffic="SELECT 'nothing to do with orders'")
    assert all(line.split()[0] == "0" for line in out.splitlines())


@pytest.mark.parametrize(
    ("migration", "message"),
    [
        ("ALTER TABLE nope ADD x integer", 'migration.sql:1: relation "nope" does not exist'),
        ("SELECT 1; SELEC 2", 'migration.sql:1: syntax error at or near "SELEC"'),
    ],
)
def test_errors_go_to_stderr_with_code_2(stallcheck, migration, message):
    code, out, err = stallcheck(migration)
    assert (code, out) == (2, "")
    assert err.startswith("pg-stallcheck: ")
    assert message in err
