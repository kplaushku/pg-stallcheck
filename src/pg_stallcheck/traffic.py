import random
import threading
import time
from bisect import bisect_right
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from math import inf

import psycopg

from .errors import StallcheckError
from .schema import Table, quoted
from .scratch import Scratch

PAUSE_SECONDS = 0.0005
KEY_SAMPLE = 1000

# A query waiting for a row waits for a transaction. Its tuple lock names the table.
BLOCKED_QUERIES = """
SELECT w.pid, w.waitstart::text, extract(epoch FROM clock_timestamp() - w.waitstart)::float8 * 1000,
       coalesce(w.relation, r.relation), CASE WHEN w.locktype = 'relation' THEN w.mode END, pg_blocking_pids(w.pid)
FROM pg_locks w
LEFT JOIN pg_locks r ON r.pid = w.pid AND r.locktype = 'tuple' AND r.granted
WHERE NOT w.granted AND w.waitstart IS NOT NULL AND w.pid = ANY(%s)"""

HELD_LOCKS = "SELECT relation, mode FROM pg_locks WHERE pid = {} AND locktype = 'relation' AND granted"


@dataclass(frozen=True)
class Job:
    label: str
    statements: list[str]
    keys: list[tuple] = field(default_factory=list, repr=False)


@dataclass
class Wait:
    worker: "Worker"
    relation: int | None
    mode: str | None
    statement: int = 0
    waited: float = 0
    asked: float = 0
    answered: float = 0
    gone: float = inf

    @property
    def ms(self) -> float:
        runs, latency = self.worker.runs, 0.0
        position = bisect_right(runs, (self.answered, inf)) - 1
        while position >= 0 and runs[position][1] >= self.asked:
            latency = max(latency, runs[position][1] - runs[position][0])
            position -= 1
        return min(self.waited + (self.gone - self.answered) * 1000, latency * 1000)


def generated_jobs(connection: psycopg.Connection, tables: list[Table], migration: str) -> list[Job]:
    jobs = []
    for table in tables:
        name, where, keys = table.name, "false", []  # still takes the table lock
        if table.unique_keys:
            key = table.unique_keys[0]
            where = " AND ".join(f"{quoted([column])} = %s" for column in key)
            sample = f"SELECT {quoted(key)} FROM {name} ORDER BY random() LIMIT {KEY_SAMPLE}"
            keys = connection.execute(sample).fetchall()
        jobs.append(Job(f"reads of {name}", [f"SELECT 1 FROM {name} WHERE {where}"], keys))
        writable = sorted((c.name for c in table.columns if not c.read_only), key=lambda column: column in migration)
        if writable:
            column = quoted(writable[:1])
            jobs.append(Job(f"writes to {name}", [f"UPDATE {name} SET {column} = {column} WHERE {where}"], keys))
        else:
            jobs.append(Job(f"writes to {name}", [f"DELETE FROM {name} WHERE false"]))
    return jobs


class Worker(threading.Thread):
    def __init__(self, connection: psycopg.Connection, job: Job, traffic: "Traffic"):
        super().__init__(daemon=True)
        self.connection, self.job, self.traffic = connection, job, traffic
        self.runs: list[tuple[float, float]] = []
        self.failure: tuple[int, str] | None = None

    def run(self) -> None:
        draw = random.Random(7)
        while not self.traffic.stopping.is_set() and not self.connection.closed:
            key = draw.choice(self.job.keys) if self.job.keys else None
            started = time.perf_counter()
            try:
                for statement in self.job.statements:
                    self.connection.execute(statement, key)
            except psycopg.Error as error:
                self.failure = self.failure or (self.traffic.statement, str(error).splitlines()[0])
                if not self.connection.closed:
                    self.connection.rollback()
            self.runs.append((started, time.perf_counter()))
            time.sleep(PAUSE_SECONDS)


class Traffic:
    def __init__(self, scratch: Scratch, database: str, jobs: list[Job]):
        self.stopping = threading.Event()
        self.session = 0
        self.statement = 0
        self.waits: list[Wait] = []
        self._recorded: set[tuple[int, str]] | None = None
        self._watch_error: psycopg.Error | None = None
        self._watched = threading.Event()
        self._connection = scratch.connect_unlimited(database)
        workers = [Worker(scratch.connect_unlimited(database), job, self) for job in jobs]
        self.workers = {worker.connection.info.backend_pid: worker for worker in workers}
        self._watcher = threading.Thread(target=self._watch, daemon=True)

    def __enter__(self) -> "Traffic":
        for thread in (*self.workers.values(), self._watcher):
            thread.start()
        while not all(worker.runs for worker in self.workers.values()):
            time.sleep(0.01)
        if failures := [worker.failure[1] for worker in self.workers.values() if worker.failure]:
            self.__exit__()
            raise StallcheckError(f"the traffic fails before the migration starts: {failures[0]}")
        return self

    def __exit__(self, *_: object) -> None:
        self.stopping.set()
        for worker in self.workers.values():
            worker.join()
        self._watched.set()
        self._watcher.join()
        for connection in (self._connection, *(worker.connection for worker in self.workers.values())):
            connection.close()
        if self._watch_error:
            raise StallcheckError(f"lost sight of the locks, so waits may be missing: {self._watch_error}")

    @contextmanager
    def record_locks(self) -> Iterator[set[tuple[int, str]]]:
        self._recorded = locks = set()
        try:
            yield locks
        finally:
            self._recorded = None

    def _watch(self) -> None:
        open_waits: dict[tuple[int, str], Wait] = {}
        try:
            while not self._watched.is_set():
                self._look(open_waits)
                time.sleep(PAUSE_SECONDS)
        except psycopg.Error as error:
            self._watch_error = error

    def _look(self, open_waits: dict[tuple[int, str], Wait]) -> None:
        statement, asked = self.statement, time.perf_counter()
        rows = self._connection.execute(BLOCKED_QUERIES, [list(self.workers)]).fetchall()
        answered = time.perf_counter()
        blockers = {pid: by for pid, *_, by in rows}
        blocked = set()
        for pid, since, waited, relation, mode, _ in rows:
            if is_blocked_by(self.session, pid, blockers):
                blocked.add((pid, since))
                if (pid, since) not in open_waits:
                    open_waits[pid, since] = Wait(self.workers[pid], relation, mode)
                    self.waits.append(open_waits[pid, since])
                wait = open_waits[pid, since]
                wait.statement, wait.waited, wait.asked, wait.answered = statement, waited, asked, answered
        for key in open_waits.keys() - blocked:
            open_waits.pop(key).gone = answered
        if (recorded := self._recorded) is not None:
            recorded.update(self._connection.execute(HELD_LOCKS.format(self.session)).fetchall())


def is_blocked_by(session: int, pid: int, blockers: dict[int, list[int]]) -> bool:
    checked, queue = set(), [pid]
    while queue:
        for blocker in blockers.get(queue.pop(), []):
            if blocker == session:
                return True
            if blocker not in checked:
                checked.add(blocker)
                queue.append(blocker)
    return False
