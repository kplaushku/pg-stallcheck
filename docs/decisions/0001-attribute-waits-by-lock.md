# 1. Attribute waits to the statement that took the lock

## Context

The report has to name the statement to change. The statement that runs while a query waits is not always the cause. In `BEGIN; ALTER TABLE a ...; UPDATE b ...; COMMIT`, queries on `a` wait during the `UPDATE` because of the `ALTER`. Queries can also wait for each other.

## Decision

A separate session polls `pg_locks` and `pg_blocking_pids` about every two milliseconds. A wait counts if its chain of blockers ends at the migration. It is attributed to the first statement of the open transaction that took a conflicting lock on the same table.

The locks of a statement are read by a second query in the same string, before they are released. Statements that cannot run in a transaction (`CONCURRENTLY`, `VACUUM`, loops that commit) are observed from the polling session instead.

## Consequences

- Waits shorter than the polling interval can be missed.
- Waits for rows locked by an `UPDATE` are covered as well as waits for tables.
- Polling adds a small load to the server.

## Alternatives considered

- Query latency alone cannot tell a wait for the migration from a wait for another query.
- Lock duration per statement needs no traffic, but it does not cover rows locked by an `UPDATE`, where the wait depends on which rows the queries use.
