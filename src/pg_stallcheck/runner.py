import re
import threading
import time
from collections.abc import Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass, field

import psycopg
from pglast import ast
from psycopg import errors

from .errors import StallcheckError
from .schema import Relation, Table, read_table, relations
from .scratch import Scratch
from .sql import Statement
from .traffic import HELD_LOCKS, Job, Traffic, Wait

# Weakest to strongest, each with the index of the weakest mode it conflicts with. SHARE is compatible with itself.
BLOCKED_FROM = {
    "AccessShareLock": 7,
    "RowShareLock": 6,
    "RowExclusiveLock": 4,
    "ShareUpdateExclusiveLock": 3,
    "ShareLock": 2,
    "ShareRowExclusiveLock": 2,
    "ExclusiveLock": 1,
    "AccessExclusiveLock": 0,
}
MODES = list(BLOCKED_FROM)
ATTEMPTS = 5
ROW_LOCK = MODES.index("RowShareLock")


@dataclass
class Outcome:
    statement: Statement
    transaction_start: int
    locks: dict[str, str]
    seconds: float
    commits: int = 1
    held_ms: float = 0
    wait_ms: float = 0
    waiting: dict[str, float] = field(default_factory=dict)
    failing_traffic: list[str] = field(default_factory=list)
    gave_up: str = ""


class Migration:
    def __init__(self, files: list[list[list[Statement]]]):
        self.files = files
        self.outside_transaction: set[Statement] = set()


@dataclass(frozen=True)
class Reader:
    tables: set[str]
    seconds: float = 5

    @contextmanager
    def hold_open(self, scratch: Scratch, database: str, known: dict[int, Relation]) -> Iterator[None]:
        with scratch.connect_unlimited(database) as session:
            wanted = [relation.oid for relation in known.values() if relation.table in self.tables]
            tables = "SELECT oid::regclass::text FROM pg_class WHERE oid = ANY(%s) AND relkind IN ('r', 'p')"
            names = session.execute(tables, [wanted]).fetchall()
            session.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
            for (name,) in names:
                session.execute(f"SELECT 1 FROM {name} LIMIT 1")
            end = threading.Timer(self.seconds, session.close)
            end.start()
            try:
                yield
            finally:
                end.cancel()


def discover(scratch: Scratch, schema: str, migration: Migration) -> dict[str, Table]:
    database = scratch.create(schema)
    with scratch.connect(database) as catalog:
        run = Run(migration, relations(catalog))
        try:
            outcomes = run.play(scratch, database)
        except StallcheckError as error:
            raise StallcheckError(f"{error}\nThe migration fails on empty tables.") from error
        locked = set().union(*(outcome.locks for outcome in outcomes))
        # Their locks on empty tables are too short to observe.
        for statement in migration.outside_transaction:
            words = set(re.findall(r"\w+", statement.sql.lower()))
            named = {relation.table for relation in run.known.values() if relation.name.lower() in words}
            if not named and isinstance(statement.node, ast.CallStmt | ast.DoStmt):
                raise StallcheckError(
                    f"{statement.place}: this statement commits by itself, which hides the tables it locks. "
                    "Name them in a comment: CALL backfill() /* orders */;"
                )
            locked |= named
        left = {name: read_table(catalog, name) for name in locked}
    scratch.drop(database)
    return left


def measure(
    scratch: Scratch, template: str, migration: Migration, jobs: list[Job], reader: Reader | None = None
) -> list[Outcome]:
    database = scratch.create(template)
    with scratch.connect(database) as catalog:
        known = relations(catalog)
    try:
        with Traffic(scratch, database, jobs) as traffic:
            run = Run(migration, known, traffic, reader)
            run.play(scratch, database)
    except StallcheckError as error:
        if isinstance(error.__cause__, errors.IntegrityError | errors.DataError):
            raise StallcheckError(
                f"{error}\nThe migration works on empty tables, not on the generated rows. Provide rows with --seed."
            ) from error
        raise
    for wait in traffic.waits:
        outcome = run.attribute(wait)
        label = wait.worker.job.label
        outcome.waiting[label] = max(outcome.waiting.get(label, 0), wait.ms)
        outcome.wait_ms = max(outcome.wait_ms, wait.ms)
    for worker in traffic.workers.values():
        if worker.failure:
            statement, message = worker.failure
            run.outcomes[statement].failing_traffic.append(f"{worker.job.label}: {message}")
    scratch.drop(database)
    return run.outcomes


class Run:
    def __init__(
        self,
        migration: Migration,
        known: dict[int, Relation],
        traffic: Traffic | None = None,
        reader: Reader | None = None,
    ):
        self.migration, self.known, self.traffic, self.reader = migration, known, traffic, reader
        self.outcomes: list[Outcome] = []

    def play(self, scratch: Scratch, database: str) -> list[Outcome]:
        for file in self.migration.files:
            with scratch.connect(database) as session:
                if self.traffic:
                    self.traffic.session = session.info.backend_pid
                for transaction in file:
                    behind = self.reader.hold_open(scratch, database, self.known) if self.reader else nullcontext()
                    self.run_with_retries(session, transaction, behind)
        return self.outcomes

    def run_with_retries(
        self, session: psycopg.Connection, transaction: list[Statement], behind: AbstractContextManager[None]
    ) -> None:
        first, gave_up = len(self.outcomes), {}
        for attempt in range(ATTEMPTS):
            try:
                with behind if attempt == 0 else nullcontext():
                    self.run_transaction(session, transaction)
                break
            except StallcheckError as error:
                if not isinstance(error.__cause__, errors.LockNotAvailable | errors.QueryCanceled):
                    raise
                if attempt == ATTEMPTS - 1:
                    raise StallcheckError(f"{error}, after {ATTEMPTS} attempts.") from error
                gave_up[len(self.outcomes)] = str(error.__cause__) + drop_invalid_indexes(session)
                del self.outcomes[first:]
        for number, reason in gave_up.items():
            self.outcomes[number].gave_up = reason

    def run_transaction(self, session: psycopg.Connection, transaction: list[Statement]) -> None:
        first, held, starts = len(self.outcomes), {}, []
        for statement in transaction:
            if self.traffic:
                self.traffic.statement = len(self.outcomes)
            starts.append(time.perf_counter())
            try:
                found, commits = self.execute(session, statement, only=len(transaction) == 1)
            except psycopg.Error as error:
                raise StallcheckError(f"{statement.place}: {str(error).strip()}") from error
            seconds = time.perf_counter() - starts[-1]
            locks = strongest((self.known[oid].table, mode) for oid, mode in found if oid in self.known)
            added = {table: mode for table, mode in locks.items() if held.get(table) != mode}
            self.outcomes.append(Outcome(statement, first, added, seconds, commits))
            held = locks
        for outcome, start in zip(self.outcomes[first:], starts, strict=True):
            outcome.held_ms = (time.perf_counter() - start) * 1000

    def execute(
        self, session: psycopg.Connection, statement: Statement, only: bool
    ) -> tuple[Iterable[tuple[int, str]], int]:
        if statement not in self.migration.outside_transaction:
            try:
                # One string is one transaction, so the locks are still held.
                cursor = session.execute(f"{statement.sql}\n;{HELD_LOCKS.format('pg_backend_pid()')}")
                while cursor.nextset():
                    pass
                return cursor.fetchall(), 1
            except (errors.ActiveSqlTransaction, errors.InvalidTransactionTermination):
                if not only:
                    raise
                self.migration.outside_transaction.add(statement)
        before = transactions_so_far(session)
        with self.traffic.record_locks() if self.traffic else nullcontext([]) as locks:
            session.execute(statement.sql)
        return locks, transactions_so_far(session) - before - 1

    def attribute(self, wait: Wait) -> Outcome:
        running = self.outcomes[wait.statement]
        needed = BLOCKED_FROM[wait.mode] if wait.mode else ROW_LOCK
        if relation := self.known.get(wait.relation or 0):
            for outcome in self.outcomes[running.transaction_start : wait.statement + 1]:
                mode = outcome.locks.get(relation.table)
                if mode and MODES.index(mode) >= needed and not wait.mode == mode == "ShareLock":
                    return outcome
        return running


def strongest(locks: Iterable[tuple[str, str]]) -> dict[str, str]:
    modes: dict[str, str] = {}
    for table, mode in locks:
        modes[table] = max(modes.get(table, mode), mode, key=MODES.index)
    return modes


def drop_invalid_indexes(session: psycopg.Connection) -> str:
    session.rollback()
    leftovers = "SELECT oid::regclass::text FROM pg_class JOIN pg_index ON indexrelid = oid"
    invalid = session.execute(f"{leftovers} WHERE NOT indisvalid AND relkind = 'i'").fetchall()
    for (index,) in invalid:
        session.execute(f"DROP INDEX CONCURRENTLY {index}")
    return "".join(f", leaving the invalid index {index} to drop before the next try" for (index,) in invalid)


def transactions_so_far(session: psycopg.Connection) -> int:
    query = "SELECT split_part(virtualtransaction, '/', 2)::bigint FROM pg_locks WHERE pid = pg_backend_pid() LIMIT 1"
    return session.execute(query).fetchone()[0]
