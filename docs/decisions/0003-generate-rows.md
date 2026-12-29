# 3. Generate rows instead of copying production

## Context

Waits have to be measured on tables that contain rows. The rows can be copied from production or generated from the schema.

## Decision

Generate them. The tool needs the row count and the average row size of each table, which the catalog provides without exposing data. The generator follows types, enums, foreign keys and unique indexes, including keys added by the migration.

Row size is an input because rewrites and scans depend on it. On 200,000 rows, a type change took 7 to 9 times as long with 1,024 bytes per row as with 78. Generated values are hashed, because indexing sorted values is faster than indexing real ones.

## Consequences

- No access to production data is needed.
- Values are evenly distributed, without nulls or dead tuples.
- `CHECK` constraints and range partitions can require a file with `INSERT` statements (`--seed`).

## Alternatives considered

- A thin clone of production, as used by the DBLab Migration Checker, is more accurate. It needs a clone server and access to production data.
- A sample of production rows needs the same access and has to handle rows whose parents are not in the sample.
