import time
from collections.abc import Iterable
from dataclasses import dataclass

import psycopg
from psycopg import errors, sql

from .errors import StallcheckError
from .schema import relations
from .scratch import Scratch
from .sql import Statement
from .traffic import HELD, Job, Traffic, Wait

# Weakest to strongest, each with the weakest mode it conflicts with.
MODES = [
    "AccessShareLock",
    "RowShareLock",
    "RowExclusiveLock",
    "ShareUpdateExclusiveLock",
    "ShareLock",
    "ShareRowExclusiveLock",
    "ExclusiveLock",
    "AccessExclusiveLock",
]
BLOCKED_FROM = dict(zip(MODES, [7, 6, 4, 3, 2, 2, 1, 0], strict=True))
ROW_WAIT = 1


@dataclass
class Outcome:
    statement: Statement
    transaction: int
    locks: dict[str, str]
    seconds: float
    wait_ms: float = 0
    waiting: str = ""


class Migration:
    def __init__(self, files: list[list[list[Statement]]]):
        self.files = files
        self.alone: dict[Statement, list[int]] = {}


def discover(scratch: Scratch, template: str, migration: Migration) -> set[str]:
    database = scratch.create(template)
    with scratch.connect(database) as catalog:
        tables = relations(catalog)
    outcomes = run(scratch, database, migration, tables)
    scratch.drop(database)
    named = {tables[relation] for named in migration.alone.values() for relation in named if relation in tables}
    return named.union(*(outcome.locks for outcome in outcomes))


def measure(scratch: Scratch, template: str, migration: Migration, jobs: list[Job]) -> list[Outcome]:
    database = scratch.create(template)
    with scratch.connect(database) as catalog:
        tables = relations(catalog)
    with Traffic(scratch, database, jobs) as traffic:
        outcomes = run(scratch, database, migration, tables, traffic)
    charge(traffic.waits, outcomes, tables)
    scratch.drop(database)
    return outcomes


def run(
    scratch: Scratch, database: str, migration: Migration, tables: dict[int, str], traffic: Traffic | None = None
) -> list[Outcome]:
    outcomes: list[Outcome] = []
    for file in migration.files:
        with scratch.connect(database) as session:
            if traffic:
                traffic.session = session.info.backend_pid
            for transaction in file:
                run_transaction(session, transaction, migration, tables, outcomes, traffic)
    return outcomes


def run_transaction(
    session: psycopg.Connection,
    transaction: list[Statement],
    migration: Migration,
    tables: dict[int, str],
    outcomes: list[Outcome],
    traffic: Traffic | None,
) -> None:
    first, held = len(outcomes), {}
    for statement in transaction:
        if traffic:
            traffic.statement, traffic.spied = len(outcomes), set()
            traffic.spying = statement in migration.alone
        started = time.perf_counter()
        try:
            locks = execute(session, statement, migration, only=len(transaction) == 1)
        except psycopg.Error as error:
            raise StallcheckError(f"{statement.place}: {str(error).strip()}") from error
        seconds = time.perf_counter() - started
        if traffic and traffic.spying:
            traffic.spying = False
            locks = traffic.spied
        now = strongest(locks, tables)
        added = {table: mode for table, mode in now.items() if held.get(table) != mode}
        outcomes.append(Outcome(statement, first, added, seconds))
        held = now


def execute(
    session: psycopg.Connection, statement: Statement, migration: Migration, only: bool
) -> set[tuple[int, str]]:
    if statement not in migration.alone:
        try:
            # One string is one transaction, so the locks are still held.
            cursor = session.execute(f"{statement.sql}\n;{HELD.format('pg_backend_pid()')}")
            while cursor.nextset():
                pass
            return set(cursor.fetchall())
        except errors.ActiveSqlTransaction:
            if not only:
                raise
            names = [sql.Identifier(*name).as_string(session) for name in statement.named_relations()]
            found = session.execute("SELECT to_regclass(name)::oid FROM unnest(%s::text[]) AS name", [names])
            migration.alone[statement] = [relation for (relation,) in found if relation]
    session.execute(statement.sql)
    return set()


def strongest(locks: Iterable[tuple[int, str]], tables: dict[int, str]) -> dict[str, str]:
    modes: dict[str, str] = {}
    for relation, mode in locks:
        if table := tables.get(relation):
            modes[table] = max(modes.get(table, mode), mode, key=MODES.index)
    return modes


def charge(waits: list[Wait], outcomes: list[Outcome], tables: dict[int, str]) -> None:
    for wait in waits:
        outcome = culprit(wait, outcomes, tables)
        if wait.ms > outcome.wait_ms:
            outcome.wait_ms, outcome.waiting = wait.ms, wait.worker.job.label


def culprit(wait: Wait, outcomes: list[Outcome], tables: dict[int, str]) -> Outcome:
    running = outcomes[wait.statement]
    needed = BLOCKED_FROM[wait.mode] if wait.mode else ROW_WAIT
    for outcome in outcomes[running.transaction : wait.statement + 1]:
        mode = outcome.locks.get(tables.get(wait.relation or 0, ""))
        if mode and MODES.index(mode) >= needed:
            return outcome
    return running
