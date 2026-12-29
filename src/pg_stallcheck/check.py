import tomllib
from dataclasses import dataclass
from pathlib import Path

import psycopg
from pglast import parse_sql

from .errors import StallcheckError
from .fill import fill
from .predict import Scale
from .runner import Migration, Outcome, Reader, discover, measure, strongest
from .schema import Table, read_table, table_name, with_parents
from .scratch import Scratch
from .sql import Statement, read_statements, transactions
from .traffic import Job, generated_jobs

REPEATS = 5


@dataclass(frozen=True)
class Result:
    statement: Statement
    locks: dict[str, str]
    waiting: list[str]
    small_ms: float
    large_ms: float
    predicted_ms: float
    held_by_transaction: bool
    failing_traffic: list[str]
    behind_reader_ms: float
    gave_up: str


@dataclass(frozen=True)
class Report:
    version: str
    budget_ms: float
    scale: Scale
    production: dict[str, int]
    results: list[Result]

    def over(self, result: Result) -> bool:
        return result.predicted_ms > self.budget_ms

    def over_behind_reader(self, result: Result) -> bool:
        return result.behind_reader_ms > self.budget_ms

    @property
    def failed(self) -> bool:
        return any(self.over(result) or self.over_behind_reader(result) for result in self.results)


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
    text = " ".join(path.read_text() for path in migrations)
    while True:
        with scratch.connect(empty) as connection:
            tables = with_parents(connection, set(locked), locked)
            production, widths = read_counts(connection, counts, tables)
        scale = Scale.choose(production, rows)
        scale.check_budget(budget_ms, production)
        sizes = []
        for size in scale.rows(production):
            database = create_filled(scratch, empty, tables, size, widths, seed)
            with scratch.connect(database) as connection:
                busy = [table for table in tables if table.name in locked]
                jobs = read_jobs(traffic) if traffic else generated_jobs(connection, busy, text)
            sizes.append((database, jobs))
        queued = measure(scratch, sizes[0][0], migration, sizes[0][1], Reader(set(locked)))
        # Triggers and loops can lock more tables once there are rows.
        missed = {table for outcome in queued for table in outcome.locks} - locked.keys()
        if not missed:
            break
        with scratch.connect(empty) as connection:
            locked |= {name: read_table(connection, name) for name in missed}
    passes = []
    for _ in range(2):
        # Alternate the sizes so that a slow spell affects both.
        passes += [[measure(scratch, database, migration, jobs) for database, jobs in sizes] for _ in range(REPEATS)]
        report = Report(scratch.version, budget_ms, scale, production, merge_runs(scale, passes, queued))
        if not any(map(report.over, report.results)):
            break
    return report


def merge_runs(scale: Scale, passes: list[list[list[Outcome]]], queued: list[Outcome]) -> list[Result]:
    results = []
    for number, behind in enumerate(queued):
        smalls, larges = ([outcomes[number] for outcomes in runs] for runs in zip(*passes, strict=True))
        small_ms, large_ms = estimate_wait(smalls), estimate_wait(larges)
        longest = max(larges, key=lambda run: run.wait_ms)
        runs = (*smalls, *larges)
        waits = {label: max(run.waiting.get(label, 0) for run in larges) for run in larges for label in run.waiting}
        batches = larges[0].commits > 2 * smalls[0].commits
        results.append(
            Result(
                statement=longest.statement,
                locks=strongest(lock for run in runs for lock in run.locks.items()),
                waiting=sorted(label for label, ms in waits.items() if ms > longest.wait_ms / 2),
                small_ms=small_ms,
                large_ms=large_ms,
                predicted_ms=max(small_ms, large_ms) if batches else scale.predict(small_ms, large_ms),
                held_by_transaction=longest.wait_ms > longest.seconds * 1000 + 50,
                failing_traffic=sorted({failure for run in runs for failure in run.failing_traffic}),
                behind_reader_ms=behind.wait_ms,
                gave_up=behind.gave_up,
            )
        )
    return results


def estimate_wait(runs: list[Outcome]) -> float:
    return min(run.held_ms for run in runs) * max(min(1, run.wait_ms / run.held_ms) for run in runs)


def read_counts(
    connection: psycopg.Connection, path: Path, tables: list[Table]
) -> tuple[dict[str, int], dict[str, int]]:
    try:
        given = tomllib.loads(path.read_text())
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise StallcheckError(f"cannot read {path}: {error}") from error
    rows, widths = {}, {}
    for name, size in flatten(given):
        size = size if isinstance(size, dict) else {"rows": size}
        if any(type(number) is not int or number < 1 for number in size.values()):
            raise StallcheckError(f"{path}: {'.'.join(name)} must have at least 1 row, as a whole number, not {size}.")
        table = table_name(connection, name)
        rows[table] = size["rows"]
        if "bytes" in size:
            widths[table] = size["bytes"]
    if missing := [table.name for table in tables if table.name not in rows]:
        raise StallcheckError(
            f"{path} has no row count for {', '.join(missing)}. The migration locks them or needs their rows. "
            f"Add for example: {missing[0]} = 1_000_000"
        )
    return {table.name: rows[table.name] for table in tables}, widths


def flatten(table: dict, *prefix: str) -> list[tuple[tuple[str, ...], object]]:
    pairs = []
    for key, value in table.items():
        nested = isinstance(value, dict) and value.keys() not in ({"rows"}, {"rows", "bytes"})
        pairs += flatten(value, *prefix, key) if nested else [((*prefix, key), value)]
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


def create_filled(
    scratch: Scratch, schema: str, tables: list[Table], rows: dict[str, int], widths: dict[str, int], seed: Path | None
) -> str:
    database = scratch.create(schema)
    with scratch.connect_unlimited(database) as connection:
        if seed:
            connection.execute("CREATE TEMPORARY TABLE stallcheck_rows (name text, rows bigint)")
            connection.cursor().executemany("INSERT INTO stallcheck_rows VALUES (%s, %s)", list(rows.items()))
            load(connection, seed)
        fill(connection, tables, rows, widths)
        connection.execute("VACUUM ANALYZE")
    return database
