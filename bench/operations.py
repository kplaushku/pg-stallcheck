import json
import sys
import tempfile
from math import log2
from pathlib import Path

import psycopg

from pg_stallcheck.check import REPEATS, check, create_filled, create_schema, read_migration, undisturbed
from pg_stallcheck.report import duration, lock_names
from pg_stallcheck.runner import discover, measure
from pg_stallcheck.schema import with_parents
from pg_stallcheck.scratch import PREFIX, Scratch
from pg_stallcheck.traffic import Job, generated_jobs

BIG = PREFIX + "bench"
PRODUCTION = {"customers": 500_000, "orders": 5_000_000}
SCHEMA = """
CREATE TABLE customers (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, email text NOT NULL);
CREATE TABLE orders (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, customer_id bigint NOT NULL, amount integer NOT NULL,
    note text, attributes jsonb, created_at timestamptz NOT NULL
);
"""
OPERATIONS = {
    "add column, constant default": "ALTER TABLE orders ADD x integer NOT NULL DEFAULT 1",
    "drop column": "ALTER TABLE orders DROP note",
    "add column, computed default": "ALTER TABLE orders ADD x uuid DEFAULT gen_random_uuid()",
    "add stored generated column": "ALTER TABLE orders ADD x bigint GENERATED ALWAYS AS (amount * 2) STORED",
    "change integer to bigint": "ALTER TABLE orders ALTER amount TYPE bigint",
    "set not null": "ALTER TABLE orders ALTER note SET NOT NULL",
    "add check": "ALTER TABLE orders ADD CONSTRAINT positive CHECK (amount > 0)",
    "add foreign key": "ALTER TABLE orders ADD CONSTRAINT customer FOREIGN KEY (customer_id) REFERENCES customers",
    "add unique constraint": "ALTER TABLE orders ADD CONSTRAINT one_note UNIQUE (note)",
    "create index on bigint": "CREATE INDEX ON orders (customer_id)",
    "create index on text": "CREATE INDEX ON orders (note)",
    "create gin index on jsonb": "CREATE INDEX ON orders USING gin (attributes)",
    "update every row": "UPDATE orders SET amount = amount + 1",
    "create index concurrently": "CREATE INDEX CONCURRENTLY ON orders (customer_id)",
}
RESULTS = Path(__file__).with_name("results.json")


def main(names: list[str]) -> None:
    if "--drop" in names:
        with psycopg.connect("", autocommit=True) as connection:
            connection.execute(f"DROP DATABASE IF EXISTS {BIG}")
        return
    if unknown := set(names) - OPERATIONS.keys():
        sys.exit(f"no such operation: {', '.join(unknown)}. There are: {', '.join(OPERATIONS)}")
    results = json.loads(RESULTS.read_text()) if RESULTS.exists() else {}
    with tempfile.TemporaryDirectory() as folder, Scratch("") as scratch:
        files = {name: Path(folder, name) for name in ("schema.sql", "tables.toml", "migration.sql")}
        files["schema.sql"].write_text(SCHEMA)
        files["tables.toml"].write_text("\n".join(f"{table} = {rows}" for table, rows in PRODUCTION.items()))
        schema = create_schema(scratch, [files["schema.sql"]])
        jobs = build_big_table(scratch, schema, files["migration.sql"])
        for name in names or OPERATIONS:
            files["migration.sql"].write_text(f"SET lock_timeout = '1s'; {OPERATIONS[name]}")
            results[name] = compare(scratch, schema, files, jobs)
            print(f"{name}: {results[name]}", flush=True)
            RESULTS.write_text(json.dumps(results, indent=1) + "\n")
    tables = (
        f"{table(results)}\nThe error when the same two waits are extended in other ways:\n\n{other_models(results)}"
    )
    RESULTS.with_suffix(".md").write_text(tables)
    print(f"\n{tables}")


def build_big_table(scratch: Scratch, schema: str, migration: Path) -> list[Job]:
    migration.write_text(f"{OPERATIONS['add foreign key']}; {OPERATIONS['add unique constraint']}")
    keys = discover(scratch, schema, read_migration([migration], False))
    with scratch.connect(schema) as connection:
        tables = with_parents(connection, set(keys), keys)
    with psycopg.connect("", autocommit=True) as connection:
        if not connection.execute("SELECT 1 FROM pg_database WHERE datname = %s", [BIG]).fetchone():
            filled = create_filled(scratch, schema, tables, PRODUCTION, {}, None)
            connection.execute(f"CREATE DATABASE {BIG} TEMPLATE {filled}")
    with scratch.connect(scratch.create(BIG)) as connection:
        return generated_jobs(connection, tables, " ".join(OPERATIONS.values()))


def compare(scratch: Scratch, schema: str, files: dict[str, Path], jobs: list[Job]) -> dict:
    report = check(
        scratch,
        schema=[files["schema.sql"]],
        counts=files["tables.toml"],
        migrations=[files["migration.sql"]],
        budget_ms=500,
    )
    result = report.results[-1]
    migration = read_migration([files["migration.sql"]], False)
    locked = discover(scratch, schema, migration)
    jobs = [job for job in jobs if job.label.split()[-1] in locked]
    runs = [measure(scratch, BIG, migration, jobs)[-1] for _ in range(REPEATS)]
    return {
        "postgres": report.version,
        "lock": lock_names(result.locks),
        "small_ms": round(result.small_ms, 1),
        "large_ms": round(result.large_ms, 1),
        "predicted_ms": round(result.predicted_ms, 1),
        "resolution_ms": round(report.scale.resolution_ms, 1),
        "real_ms": round(undisturbed(runs), 1),
        "real_runs_ms": [round(run.wait_ms, 1) for run in runs],
    }


def table(results: dict[str, dict]) -> str:
    lines = [
        "| operation | lock | 50,000 rows | 250,000 rows | predicted, 5,000,000 | measured, 5,000,000 | error |",
        "|---|---|--:|--:|--:|--:|--:|",
    ]
    for name, result in in_order(results):
        predicted, limit = result["predicted_ms"], result["resolution_ms"]
        cells = [name, result["lock"], duration(result["small_ms"]), duration(result["large_ms"])]
        cells.append(f"< {duration(limit)}" if predicted < limit else duration(predicted))
        lines.append(f"| {' | '.join([*cells, duration(result['real_ms']), error(predicted, result)])} |")
    return "\n".join(lines) + "\n"


def other_models(results: dict[str, dict]) -> str:
    lines = ["| operation | line | proportional | n log n |", "|---|--:|--:|--:|"]
    small, large, production = (share * log2(share * PRODUCTION["orders"]) for share in (0.01, 0.05, 1))
    sizes = []
    for name, result in in_order(results):
        growth = max(0, result["large_ms"] - result["small_ms"]) / (large - small)
        models = result["predicted_ms"], result["large_ms"] / 0.05, result["large_ms"] + growth * (production - large)
        lines.append(f"| {' | '.join([name, *(error(predicted, result) for predicted in models)])} |")
        if result["real_ms"] >= result["resolution_ms"]:
            sizes.append([abs(predicted / result["real_ms"] - 1) for predicted in models])
    means = [f"{100 * sum(column) / len(sizes):.0f}%" for column in zip(*sizes, strict=True)]
    lines.append(f"| average, ignoring the sign and what is too short to tell | {' | '.join(means)} |")
    return "\n".join(lines) + "\n"


def in_order(results: dict[str, dict]) -> list[tuple[str, dict]]:
    return [(name, results[name]) for name in OPERATIONS if name in results]


def error(predicted: float, result: dict) -> str:
    if max(predicted, result["real_ms"]) < result["resolution_ms"]:
        return "too short to tell"
    return f"{100 * (predicted / result['real_ms'] - 1):+.0f}%" if result["real_ms"] else "no wait"


if __name__ == "__main__":
    main(sys.argv[1:])
