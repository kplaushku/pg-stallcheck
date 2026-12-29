import secrets
from contextlib import suppress

import psycopg
from psycopg import errors, sql

from .errors import StallcheckError

PREFIX = "pg_stallcheck_"
OLDEST_VERSION = 14  # first with pg_locks.waitstart


class Scratch:
    def __init__(self, dsn: str):
        self._dsn = dsn
        self._owned: set[str] = set()
        self._admin = self._open()
        self.version = self._admin.info.parameter_status("server_version") or ""
        if self._admin.info.server_version < OLDEST_VERSION * 10000:
            raise StallcheckError(f"PostgreSQL {self.version} is too old, {OLDEST_VERSION} or later is needed.")

    def __enter__(self) -> "Scratch":
        return self

    def __exit__(self, *_: object) -> None:
        for name in list(self._owned):
            with suppress(psycopg.Error):
                self.drop(name)
        self._admin.close()

    def create(self, template: str | None = None) -> str:
        name = PREFIX + secrets.token_hex(4)
        copy = sql.SQL(" TEMPLATE {}").format(sql.Identifier(template)) if template else sql.SQL("")
        try:
            self._admin.execute(sql.SQL("CREATE DATABASE {}{}").format(sql.Identifier(name), copy))
        except errors.InsufficientPrivilege as error:
            raise StallcheckError(
                f"{error}. The role in the DSN must be allowed to create databases: ALTER ROLE ... CREATEDB."
            ) from error
        self._owned.add(name)
        return name

    def drop(self, name: str) -> None:
        if name not in self._owned:
            raise StallcheckError(f"refusing to drop {name}: this run did not create it.")
        self._admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
        self._owned.remove(name)

    def connect(self, name: str) -> psycopg.Connection:
        connection = self._open(dbname=name)
        row = connection.execute("SELECT current_database()").fetchone()
        if row is None or row[0] not in self._owned:
            connection.close()
            raise StallcheckError(
                f"asked for the scratch database {name} but was connected to {row and row[0]}, which this run did not "
                "create. Connect straight to the server, not through a pooler."
            )
        return connection

    def connect_unlimited(self, name: str) -> psycopg.Connection:
        connection = self.connect(name)
        connection.execute(
            "SET lock_timeout = 0; SET statement_timeout = 0; SET idle_in_transaction_session_timeout = 0"
        )
        return connection

    def _open(self, **override: str) -> psycopg.Connection:
        try:
            # Prepared statements fail once the migration changes their columns.
            return psycopg.connect(self._dsn, autocommit=True, prepare_threshold=None, **override)
        except psycopg.ProgrammingError:
            # psycopg quotes the invalid part, which can be the password.
            raise StallcheckError("--dsn is not a valid connection string.") from None
        except psycopg.OperationalError as error:
            raise StallcheckError(f"cannot connect to the server in --dsn: {error}") from error
