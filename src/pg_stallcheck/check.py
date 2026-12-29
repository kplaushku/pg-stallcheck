import tomllib
from dataclasses import dataclass
from pathlib import Path

import psycopg
from pglast import parse_sql

from .errors import StallcheckError
from .fill import fill
from .predict import Scale
from .runner import Migration, Outcome, discover, measure
from .schema import Table, table_name, with_parents
from .scratch import Scratch
from .sql import Statement, read_statements, transactions
from .traffic import Job, generated_jobs

REPEATS = 3


@dataclass(frozen=True)
class Result:
    number: int
    statement: Statement
    locks: dict[str, str]
    waiting: str
    small_ms: float
    large_ms: float
    predicted_ms: float
    outlived: bool
    broken: list[str]


@dataclass(frozen=True)
class Report:
    version: str
    budget_ms: float
    scale: Scale
    production: dict[str, int]
    results: list[Result]

    def over(self, result: Result) -> bool:
        return result.predicted_ms > self.budget_ms

    @property
    def failed(self) -> bool:
        return any(map(self.over, self.results))


def check(
    scratch: Scratch,
    *,
    schema: list[Path],
    counts: Path,
    migrations: list[Path],
    budget_ms: float,
    rows: int | None = None,
    seed: Path | None = None,
    traffic: Path | None = None,
    single_transaction: bool = False,
) -> Report:
    migration = read_migration(migrations, single_transaction)
    empty = create_schema(scratch, schema)
    locked = discover(scratch, empty, migration)
    if not locked:
        return Report(scratch.version, budget_ms, Scale(1), {}, [])
    with scratch.connect(empty) as connection:
        tables = with_parents(connection, set(locked), locked)
        production = read_counts(connection, counts, tables)
    scale = Scale.choose(production, rows)
    scale.check_budget(budget_ms, production)
    text = " ".join(path.read_text() for path in migrations)
    sizes = []
    for size in scale.rows(production):
        database = create_filled(scratch, empty, tables, size, seed)
        with scratch.connect(database) as connection:
            busy = [table for table in tables if table.name in locked]
            jobs = read_jobs(traffic) if traffic else generated_jobs(connection, busy, text)
        sizes.append((database, jobs))
    # Alternate the sizes so that a slow spell affects both.
    passes = [[measure(scratch, database, migration, jobs) for database, jobs in sizes] for _ in range(REPEATS)]
    small, large = zip(*passes, strict=True)
    return Report(scratch.version, budget_ms, scale, production, extend(scale, small, large))


def extend(scale: Scale, small: tuple[list[Outcome], ...], large: tuple[list[Outcome], ...]) -> list[Result]:
    results = []
    for number, (smalls, larges) in enumerate(zip(zip(*small, strict=True), zip(*large, strict=True), strict=True), 1):
        typical = min(larges, key=lambda outcome: outcome.wait_ms or float("inf"))
        small_ms, large_ms = least(smalls), least(larges)
        batches = larges[0].commits > 2 * smalls[0].commits
        results.append(
            Result(
                number,
                typical.statement,
                {table: mode for outcome in (*smalls, *larges) for table, mode in outcome.locks.items()},
                typical.waiting,
                small_ms,
                large_ms,
                max(small_ms, large_ms) if batches else scale.predict(small_ms, large_ms),
                typical.wait_ms > typical.seconds * 1000 + 50,
                sorted({failure for outcome in (*smalls, *larges) for failure in outcome.broken}),
            )
        )
    return results


def least(outcomes: tuple[Outcome, ...]) -> float:
    return min((outcome.wait_ms for outcome in outcomes if outcome.wait_ms), default=0)


def read_counts(connection: psycopg.Connection, path: Path, tables: list[Table]) -> dict[str, int]:
    try:
        given = tomllib.loads(path.read_text())
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise StallcheckError(f"cannot read {path}: {error}") from error
    counts = {}
    for name, count in flatten(given):
        if type(count) is not int or count < 1:
            raise StallcheckError(f"{path}: {name} must be a number of rows, at least 1, not {count!r}.")
        counts[table_name(connection, name)] = count
    if missing := [table.name for table in tables if table.name not in counts]:
        raise StallcheckError(
            f"{path} has no row count for {', '.join(missing)}. The migration locks them or needs their rows. "
            f"Add for example: {missing[0]} = 1_000_000"
        )
    return {table.name: counts[table.name] for table in tables}


def flatten(table: dict, prefix: str = "") -> list[tuple[str, object]]:
    pairs = []
    for key, value in table.items():
        pairs += flatten(value, f"{prefix}{key}.") if isinstance(value, dict) else [(prefix + key, value)]
    return pairs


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
