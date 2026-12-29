import argparse
import sys
from importlib.metadata import version
from pathlib import Path

from .check import create_filled, create_schema, read_jobs, read_migration
from .errors import StallcheckError
from .runner import Outcome, discover, measure
from .schema import with_parents
from .scratch import Scratch
from .traffic import generated_jobs


def main() -> None:
    sys.exit(command(sys.argv[1:]))


def command(arguments: list[str]) -> int:
    options = parse(arguments)
    try:
        with Scratch(options.dsn) as scratch:
            outcomes = check(scratch, options)
    except StallcheckError as error:
        print(f"pg-stallcheck: {error}", file=sys.stderr)
        return 2
    for outcome in outcomes:
        locks = ", ".join(f"{mode} on {table}" for table, mode in outcome.locks.items())
        print(f"{outcome.wait_ms:8.0f} ms  {outcome.statement.sql.splitlines()[0][:70]}  {locks}")
    return 0


def parse(arguments: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="pg-stallcheck", description="Measure how long a migration blocks queries.")
    parser.add_argument("migrations", nargs="+", type=Path, metavar="migration", help="SQL files, in order")
    parser.add_argument("--dsn", default="", help="server where databases may be created; default: the PG* variables")
    parser.add_argument("--schema", action="append", type=Path, required=True, help="SQL to run before; repeatable")
    parser.add_argument("--rows", type=int, default=100_000, help="rows in every table the migration touches")
    parser.add_argument("--seed", type=Path, help="SQL that inserts what the generator cannot")
    parser.add_argument("--traffic", type=Path, help="your own queries, instead of generated reads and updates")
    parser.add_argument("--single-transaction", action="store_true", help="wrap each file in BEGIN and COMMIT")
    parser.add_argument("--version", action="version", version=version("pg-stallcheck"))
    return parser.parse_args(arguments)


def check(scratch: Scratch, options: argparse.Namespace) -> list[Outcome]:
    migration = read_migration(options.migrations, options.single_transaction)
    schema = create_schema(scratch, options.schema)
    locked = discover(scratch, schema, migration)
    with scratch.connect(schema) as connection:
        tables = with_parents(connection, set(locked), locked)
    filled = create_filled(scratch, schema, tables, {table.name: options.rows for table in tables}, options.seed)
    if options.traffic:
        jobs = read_jobs(options.traffic)
    else:
        text = " ".join(path.read_text() for path in options.migrations)
        with scratch.connect(filled) as connection:
            jobs = generated_jobs(connection, [table for table in tables if table.name in locked], text)
    return measure(scratch, filled, migration, jobs)
