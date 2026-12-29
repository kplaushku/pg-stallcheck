import json
import sys
import tempfile
from collections.abc import Callable
from math import log2
from pathlib import Path
from statistics import mean, median

import psycopg

from pg_stallcheck.check import check, create_filled, create_schema, estimate_wait, read_migration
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
RUNS = 3
BUDGETS = (200, 500, 1000, 2000, 4000)


def main(names: list[str]) -> None:
    if "--drop" in names:
        with psycopg.connect("", autocommit=True) as connection:
            connection.execute(f"DROP DATABASE IF EXISTS {BIG}")
        return
    if unknown := set(names) - OPERATIONS.keys():
        sys.exit(f"no such operation: {', '.join(unknown)}. There are: {', '.join(OPERATIONS)}")
    names = names or list(OPERATIONS)
    results = json.loads(RESULTS.read_text()) if RESULTS.exists() else {}
    with tempfile.TemporaryDirectory() as folder, Scratch("") as scratch:
        predictions = {name: predict(scratch, Path(folder), OPERATIONS[name]) for name in names}
        schema = create_schema(scratch, [Path(folder, "schema.sql")])
        jobs = build_big_table(scratch, schema, Path(folder, "migration.sql"))
        for name in names:
            real = run_for_real(scratch, schema, Path(folder, "migration.sql"), OPERATIONS[name], jobs)
            results.setdefault(name, []).append(predictions[name] | real)
            print(f"{name}: {results[name][-1]}", flush=True)
            RESULTS.write_text(json.dumps(results, indent=1) + "\n")
    report = f"{table(results)}\n{summary(results)}\nError per round with other growth models:\n\n{models(results)}"
    RESULTS.with_suffix(".md").write_text(report)
    print(f"\n{report}")


def predict(scratch: Scratch, folder: Path, operation: str) -> dict:
    sizes = "\n".join(f"{table} = {rows}" for table, rows in PRODUCTION.items())
    migration = f"SET lock_timeout = '1s'; {operation}"
    for name, content in {"schema.sql": SCHEMA, "tables.toml": sizes, "migration.sql": migration}.items():
        (folder / name).write_text(content)
    report = check(
        scratch,
        schema=[folder / "schema.sql"],
        counts=folder / "tables.toml",
        migrations=[folder / "migration.sql"],
        budget_ms=500,
    )
    result = report.results[-1]
    return {
        "postgres": report.version,
        "lock": lock_names(result.locks),
        "small_ms": round(result.small_ms, 1),
        "large_ms": round(result.large_ms, 1),
        "predicted_ms": round(result.predicted_ms, 1),
        "resolution_ms": round(report.scale.resolution_ms, 1),
    }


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


def run_for_real(scratch: Scratch, schema: str, file: Path, operation: str, jobs: list[Job]) -> dict:
    file.write_text(operation)
    migration = read_migration([file], False)
    locked = discover(scratch, schema, migration)
    jobs = [job for job in jobs if job.label.split()[-1] in locked]
    runs = [measure(scratch, BIG, migration, jobs)[0] for _ in range(RUNS)]
    return {"real_ms": round(estimate_wait(runs), 1), "real_runs_ms": [round(run.held_ms, 1) for run in runs]}


def table(results: dict[str, list[dict]]) -> str:
    lines = ["| operation | predicted | measured | error per round |", "|---|--:|--:|---|"]
    for name, rounds in in_order(results):
        predicted, real = (median(result[f"{key}_ms"] for result in rounds) for key in ("predicted", "real"))
        limit = rounds[0]["resolution_ms"]
        shown = f"< {duration(limit)}" if predicted < limit else duration(predicted)
        lines.append(f"| {name} | {shown} | {duration(real)} | {errors(rounds, line)} |")
    return "\n".join(lines) + "\n"


def summary(results: dict[str, list[dict]]) -> str:
    rounds = [result for _, rounds in in_order(results) for result in rounds]
    ratios = [result["predicted_ms"] / result["real_ms"] for result in rounds if measurable(result)]
    lines = ["| budget | correct | missed | false alarms |", "|---|--:|--:|--:|"]
    for budget in BUDGETS:
        missed = sum(result["predicted_ms"] <= budget < result["real_ms"] for result in rounds)
        false_alarms = sum(result["real_ms"] <= budget < result["predicted_ms"] for result in rounds)
        correct = len(rounds) - missed - false_alarms
        lines.append(f"| {duration(budget)} | {correct} | {missed} | {false_alarms} |")
    if ratios:
        lines += ["", f"Predicted divided by measured: {min(ratios):.2f} to {max(ratios):.2f}."]
    return "\n".join(lines) + "\n"


def models(results: dict[str, list[dict]]) -> str:
    growth = {"line": line, "proportional": proportional, "n log n": n_log_n}
    lines = [f"| operation | {' | '.join(growth)} |", "|---|---|---|---|"]
    for name, rounds in in_order(results):
        lines.append(f"| {' | '.join([name, *(errors(rounds, model) for model in growth.values())])} |")
    told = [result for _, rounds in in_order(results) for result in rounds if measurable(result)]
    if told:
        averages = [mean(abs(model(result) / result["real_ms"] - 1) for result in told) for model in growth.values()]
        lines.append(f"| average | {' | '.join(f'{100 * average:.0f}%' for average in averages)} |")
    return "\n".join(lines) + "\n"


def measurable(result: dict) -> bool:
    return result["real_ms"] >= result["resolution_ms"]


def line(result: dict) -> float:
    return result["predicted_ms"]


def proportional(result: dict) -> float:
    return result["large_ms"] / 0.05


def n_log_n(result: dict) -> float:
    small, large, production = (share * log2(share * PRODUCTION["orders"]) for share in (0.01, 0.05, 1))
    growth = max(0, result["large_ms"] - result["small_ms"]) / (large - small)
    return result["large_ms"] + growth * (production - large)


def errors(rounds: list[dict], model: Callable[[dict], float]) -> str:
    if max(result["real_ms"] for result in rounds) < rounds[0]["resolution_ms"]:
        highest = max(map(model, rounds))
        return "below resolution" if highest < rounds[0]["resolution_ms"] else f"up to {duration(highest)} predicted"
    return ", ".join(f"{100 * (model(result) / result['real_ms'] - 1):+.0f}%" for result in rounds)


def in_order(results: dict[str, list[dict]]) -> list[tuple[str, list[dict]]]:
    return [(name, results[name]) for name in OPERATIONS if name in results]


if __name__ == "__main__":
    main(sys.argv[1:])
