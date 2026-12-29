# pg-stallcheck

[![ci](https://github.com/kplaushku/pg-stallcheck/actions/workflows/ci.yml/badge.svg)](https://github.com/kplaushku/pg-stallcheck/actions/workflows/ci.yml)

Predicts how long a PostgreSQL migration blocks other queries. It runs the migration on a temporary database next to
simulated traffic, measures the waits at two table sizes and extrapolates them to the row counts of production. The check
fails if a wait is over the budget.

```console
$ pg-stallcheck --schema schema.sql --tables tables.toml unsafe.sql
PostgreSQL 18.7, budget 500 ms. Longest wait by rows in orders.

      200,000 rows  1,000,000 rows  20,000,000 rows (predicted)  open reader  lock
OVER          1 ms            1 ms                     < 119 ms        5.0 s  ACCESS EXCLUSIVE on orders
      ALTER TABLE orders ADD COLUMN note text
OVER         16 ms           63 ms                        1.2 s        63 ms  SHARE ROW EXCLUSIVE on customers, orders
      ALTER TABLE orders ADD CONSTRAINT orders_customer FOREIGN KEY (customer_id) REFERENCES customers (id)
OVER         30 ms          138 ms                        2.7 s       110 ms  SHARE on orders
      CREATE INDEX orders_customer_id ON orders (customer_id)

unsafe.sql:2 blocks writes to customers, writes to orders. Use ADD CONSTRAINT ... NOT VALID, then VALIDATE CONSTRAINT in a separate transaction.
  https://www.postgresql.org/docs/current/sql-altertable.html#SQL-ALTERTABLE-DESC-VALIDATE-CONSTRAINT
unsafe.sql:3 blocks writes to orders. Use CREATE INDEX CONCURRENTLY, outside a transaction.
  https://www.postgresql.org/docs/current/sql-createindex.html#SQL-CREATEINDEX-CONCURRENTLY
Open reader: Set lock_timeout below the budget and run the migration again when it is cancelled.
  https://www.postgresql.org/docs/current/runtime-config-client.html#GUC-LOCK-TIMEOUT

Over budget.
```

The foreign key and the index block writes while they read the table, so the wait grows with the number of rows.
`ADD COLUMN` is fast, but it has to wait for running queries and blocks all later queries on the table in the meantime.
The column `open reader` shows this wait. [safe.sql](examples/orders/safe.sql) makes the same change within the budget.

## Quick start

Requires Docker and [uv](https://docs.astral.sh/uv/). A check of this example takes 15 to 20 seconds.

```sh
git clone https://github.com/kplaushku/pg-stallcheck
cd pg-stallcheck/examples/orders
docker run -d --name stallcheck -e POSTGRES_PASSWORD=stallcheck -p 127.0.0.1:5439:5432 postgres:18-alpine
until docker exec stallcheck pg_isready -q -h 127.0.0.1; do sleep 1; done
export PGHOST=127.0.0.1 PGPORT=5439 PGUSER=postgres PGPASSWORD=stallcheck

uv run pg-stallcheck --schema schema.sql --tables tables.toml unsafe.sql
uv run pg-stallcheck --schema schema.sql --tables tables.toml safe.sql

docker rm -f -v stallcheck
```

## Usage

The check needs the schema and the size of the tables in production. Both commands only read the catalog, the query is in
[table_sizes.sql](examples/table_sizes.sql):

```sh
pg_dump --schema-only --no-owner --no-privileges "$PRODUCTION" > schema.sql
psql "$PRODUCTION" -At -f table_sizes.sql > tables.toml
```

| Option | Description |
| --- | --- |
| `--schema FILE` | Schema, or the earlier migrations. Can be repeated |
| `--tables FILE` | Production sizes: `orders = 5_000_000` or `orders = { rows = 5_000_000, bytes = 200 }` |
| `--dsn DSN` | Server for the temporary databases, default: the `PG*` variables |
| `--budget TIME` | Longest acceptable wait, default `500ms` |
| `--rows N` | Rows in the largest test table |
| `--seed FILE` | `INSERT` statements for tables that cannot be generated |
| `--traffic FILE` | Own queries instead of reads and updates by primary key |
| `--single-transaction` | Runs each file in one transaction |
| `--format FORMAT` | `text`, `markdown` or `json` |

The exit code is 0 within the budget, 1 over the budget and 2 if the check could not be made.

The role needs `CREATEDB`. The migration runs only in databases that the tool has created, and they are dropped at the
end. Do not use a production server.

### GitHub Actions

```yaml
jobs:
  migrations:
    runs-on: ubuntu-24.04
    services:
      postgres:
        image: postgres:18-alpine
        env: { POSTGRES_PASSWORD: stallcheck }
        ports: ["5432:5432"]
        options: --health-cmd "pg_isready -h 127.0.0.1" --health-interval 2s --health-retries 30
    env: { PGHOST: 127.0.0.1, PGUSER: postgres, PGPASSWORD: stallcheck }
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
      - uses: astral-sh/setup-uv@36300bab3f61b84e19f32b6bd26b7897f3c7e951 # v10.4.2
      - run: >
          uvx --from git+https://github.com/kplaushku/pg-stallcheck@v0.1.0 pg-stallcheck --format markdown
          --schema db/schema.sql --tables db/tables.toml db/migrations/0042_link_orders.sql >> "$GITHUB_STEP_SUMMARY"
```

## How it works

1. The migration runs on empty tables to find out which tables it locks.
2. The schema is created twice and filled with generated rows. The largest table has 250,000 rows, or a twentieth of
   production if that is more. The second copy has a fifth of that.
3. The migration runs five times at each size. Meanwhile one connection reads each locked table, another updates it, and a
   third asks the server which queries wait and for whom.
4. The two waits are extrapolated linearly to the size of production.
5. One more run starts while another transaction reads the tables for five seconds, as a report or a backup would.

A wait is assigned to the statement that took the lock. The design decisions are in [docs/decisions](docs/decisions).

## Benchmark

`uv run bench/operations.py` predicts 14 operations from 50,000 and 250,000 rows and then runs them on 5,000,000 rows.
Median of four rounds, the last one on a busier machine:

| Operation | Predicted | Measured | Error per round |
| --- | ---: | ---: | --- |
| add column, constant default | < 119 ms | 1 ms | below resolution |
| drop column | < 119 ms | 1 ms | below resolution |
| add column, computed default | 4.0 s | 6.0 s | -39%, -28%, -25%, -49% |
| add stored generated column | 2.0 s | 3.0 s | -27%, -36%, -36%, -50% |
| change integer to bigint | 1.9 s | 2.9 s | -23%, -32%, -41%, -39% |
| set not null | 179 ms | 186 ms | -9%, -12%, +7%, +27% |
| add check | 152 ms | 126 ms | +28%, +24%, +15%, +11% |
| add foreign key | 276 ms | 408 ms | -21%, -5%, -34%, -38% |
| add unique constraint | 2.0 s | 4.4 s | -51%, -53%, -54%, -53% |
| create index on bigint | 682 ms | 617 ms | +47%, +2%, +25%, +11% |
| create index on text | 2.6 s | 5.1 s | -38%, -50%, -47%, -56% |
| create gin index on jsonb | 30.7 s | 29.7 s | +0%, +8%, +6%, -16% |
| update every row | 9.1 s | 14.5 s | -27%, -41%, -28%, -46% |
| create index concurrently | < 119 ms | 0 ms | below resolution |

- The predictions are between 0.44 and 1.47 times the measured wait, with an average error of 30%.
- With a budget of 500 ms, 55 of 56 verdicts are correct. With 4 seconds it is 44 of 56, because the prediction was too
  low in the other 12.
- Indexes and unique constraints on text and statements that rewrite the table are predicted too low. If a result is close
  to the budget, treat it as over the budget.

Measured on an Apple M5 with PostgreSQL 18.7 in Docker (5 CPUs, 8 GB). All rounds are in
[bench/results.md](bench/results.md).

## Limitations

- The prediction is valid for the server that runs the check. Slower disks or a cold cache in production are not
  considered.
- The test tables usually fit in memory, so effects that only appear in larger tables are missing.
- With the default sizes, waits below 119 ms cannot be distinguished from zero.
- Other load on the machine increases the measured times.
- Generated rows are evenly distributed, without nulls or dead rows. Tables with complex `CHECK` constraints or range
  partitions usually need `--seed`.
- Only the wait of a single query is measured, not the exhaustion of a connection pool, replication lag or disk space.
- Views and materialized views are not observed. A procedure that commits by itself has to name its tables in a comment:
  `CALL backfill() /* orders */`.
- Supports the syntax of PostgreSQL 18. Tested on PostgreSQL 14 and 18.

## Development

`uv run pytest` runs the tests and requires Docker.

## Related projects

- [squawk](https://github.com/sbdchd/squawk) and [strong_migrations](https://github.com/ankane/strong_migrations) find
  dangerous statements without a database.
- [eugene](https://github.com/kaaveland/eugene) runs a migration on a temporary server and reports the locks of each
  statement.
- [migration-rehearsal](https://github.com/Bishu00102/migration-rehearsal),
  [pg-migration-check](https://github.com/Ahmedabied/pg-migration-check) and
  [pg-blast-radius](https://github.com/stuckanovite/pg-blast-radius) estimate the impact from sampled rows, generated rows
  or statistics.
- [DBLab Migration Checker](https://postgres.ai/docs/database-lab/db-migration-checker) tests migrations on a clone of the
  production database. With real data no prediction is needed.
- [pgroll](https://github.com/xataio/pgroll) avoids the problem by serving both schema versions during the migration.

## License

[MIT](LICENSE). The SQL parser [pglast](https://github.com/lelit/pglast) is GPL-3.0-or-later, which applies when both are
distributed together.
