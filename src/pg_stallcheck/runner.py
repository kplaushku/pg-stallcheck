import re
import time
from collections.abc import Iterable
from contextlib import nullcontext
from dataclasses import dataclass, field

import psycopg
from psycopg import errors

from .errors import StallcheckError
from .schema import Relation, Table, read_table, relations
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
    commits: int = 1
    wait_ms: float = 0
    waiting: str = ""
    broken: list[str] = field(default_factory=list)


class Migration:
    def __init__(self, files: list[list[list[Statement]]]):
        self.files = files
        self.alone: set[Statement] = set()


def discover(scratch: Scratch, schema: str, migration: Migration) -> dict[str, Table]:
    database = scratch.create(schema)
    with scratch.connect(database) as catalog:
        run = Run(migration, relations(catalog))
        try:
            outcomes = run.play(scratch, database)
        except StallcheckError as error:
            raise StallcheckError(
                f"{error}\nThis was the first run, on empty tables, as in any new environment."
            ) from error
        locked = set().union(*(outcome.locks for outcome in outcomes))
        for statement in migration.alone:  # too short to observe on empty tables
            words = set(re.findall(r"\w+", statement.sql.lower()))
            locked |= {relation.table for relation in run.known.values() if relation.name.lower() in words}
        left = {name: read_table(catalog, name) for name in locked}
    scratch.drop(database)
    return left


def measure(scratch: Scratch, template: str, migration: Migration, jobs: list[Job]) -> list[Outcome]:
    database = scratch.create(template)
    with scratch.connect(database) as catalog:
        known = relations(catalog)
    try:
        with Traffic(scratch, database, jobs) as traffic:
            run = Run(migration, known, traffic)
            run.play(scratch, database)
    except StallcheckError as error:
        if isinstance(error.__cause__, errors.IntegrityError | errors.DataError):
            raise StallcheckError(
                f"{error}\nIt worked on empty tables, so the generated rows are the reason. Pass others with --seed."
            ) from error
        raise
    for wait in traffic.waits:
        outcome = run.culprit(wait)
        if wait.ms > outcome.wait_ms:
            outcome.wait_ms, outcome.waiting = wait.ms, wait.worker.job.label
    for worker in traffic.workers.values():
        if worker.failure:
            statement, message = worker.failure
            run.outcomes[statement].broken.append(f"{worker.job.label}: {message}")
    scratch.drop(database)
    return run.outcomes


class Run:
    def __init__(self, migration: Migration, known: dict[int, Relation], traffic: Traffic | None = None):
        self.migration, self.known, self.traffic = migration, known, traffic
        self.outcomes: list[Outcome] = []

    def play(self, scratch: Scratch, database: str) -> list[Outcome]:
        for file in self.migration.files:
            with scratch.connect(database) as session:
                if self.traffic:
                    self.traffic.session = session.info.backend_pid
                for transaction in file:
                    self.run_transaction(session, transaction)
        return self.outcomes

    def run_transaction(self, session: psycopg.Connection, transaction: list[Statement]) -> None:
        first, held = len(self.outcomes), {}
        for statement in transaction:
            if self.traffic:
                self.traffic.statement = len(self.outcomes)
            started = time.perf_counter()
            try:
                found, commits = self.execute(session, statement, only=len(transaction) == 1)
            except psycopg.Error as error:
                raise StallcheckError(f"{statement.place}: {str(error).strip()}") from error
            seconds, locks = time.perf_counter() - started, self.strongest(found)
            added = {table: mode for table, mode in locks.items() if held.get(table) != mode}
            self.outcomes.append(Outcome(statement, first, added, seconds, commits))
            held = locks

    def execute(
        self, session: psycopg.Connection, statement: Statement, only: bool
    ) -> tuple[Iterable[tuple[int, str]], int]:
        if statement not in self.migration.alone:
            try:
                # One string is one transaction, so the locks are still held.
                cursor = session.execute(f"{statement.sql}\n;{HELD.format('pg_backend_pid()')}")
                while cursor.nextset():
                    pass
                return cursor.fetchall(), 1
            except (errors.ActiveSqlTransaction, errors.InvalidTransactionTermination):
                if not only:
                    raise
                self.migration.alone.add(statement)
        before = transactions_so_far(session)
        with self.traffic.spy() if self.traffic else nullcontext([]) as locks:
            session.execute(statement.sql)
        return locks, transactions_so_far(session) - before - 1

    def strongest(self, locks: Iterable[tuple[int, str]]) -> dict[str, str]:
        modes: dict[str, str] = {}
        for oid, mode in locks:
            if relation := self.known.get(oid):
                modes[relation.table] = max(modes.get(relation.table, mode), mode, key=MODES.index)
        return modes

    def culprit(self, wait: Wait) -> Outcome:
        running = self.outcomes[wait.statement]
        needed = BLOCKED_FROM[wait.mode] if wait.mode else ROW_WAIT
        if relation := self.known.get(wait.relation or 0):
            for outcome in self.outcomes[running.transaction : wait.statement + 1]:
                if (mode := outcome.locks.get(relation.table)) and MODES.index(mode) >= needed:
                    return outcome
        return running


def transactions_so_far(session: psycopg.Connection) -> int:
    query = "SELECT split_part(virtualtransaction, '/', 2)::bigint FROM pg_locks WHERE pid = pg_backend_pid() LIMIT 1"
    return session.execute(query).fetchone()[0]
