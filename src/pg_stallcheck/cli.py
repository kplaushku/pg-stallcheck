import argparse
import re
import sys
from importlib.metadata import version
from pathlib import Path

from .check import check
from .errors import StallcheckError
from .predict import NOISE_MS
from .report import FORMATS
from .scratch import Scratch

UNITS = {"ms": 1, "s": 1000, "min": 60_000}


def main() -> None:
    sys.exit(command(sys.argv[1:]))


def command(arguments: list[str]) -> int:
    options = parse(arguments)
    try:
        with Scratch(options.dsn) as scratch:
            report = check(
                scratch,
                schema=options.schema,
                counts=options.tables,
                migrations=options.migrations,
                budget_ms=options.budget,
                rows=options.rows,
                seed=options.seed,
                traffic=options.traffic,
                single_transaction=options.single_transaction,
            )
    except StallcheckError as error:
        print(f"pg-stallcheck: {error}", file=sys.stderr)
        return 2
    print(FORMATS[options.format](report))
    return 1 if report.failed else 0


def budget(text: str) -> float:
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(ms|s|min)", text)
    if not match:
        raise argparse.ArgumentTypeError(f"{text!r} is not a duration such as 500ms, 2s or 1min")
    ms = float(match[1]) * UNITS[match[2]]
    if ms < NOISE_MS:
        raise argparse.ArgumentTypeError(f"waits under {NOISE_MS} ms cannot be told from noise")
    return ms


def row_count(text: str) -> int:
    if not text.replace("_", "").isdecimal() or int(text) < 1000:
        raise argparse.ArgumentTypeError(f"{text!r} is not a number of rows of at least 1000")
    return int(text)


def parse(arguments: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="pg-stallcheck",
        description="Runs a migration next to live traffic at two small table sizes and predicts how long queries "
        "would wait in production. Exit code: 0 within budget, 1 over budget, 2 error.",
    )
    add = parser.add_argument
    add("migrations", nargs="+", type=Path, metavar="migration", help="SQL files to check, in order")
    add(
        "--schema",
        action="append",
        type=Path,
        required=True,
        help="SQL to run first, repeatable: a schema dump, or the earlier migrations",
    )
    add("--tables", type=Path, required=True, help="TOML file with production row counts: orders = 5_000_000")
    add("--dsn", default="", help="server where databases may be created and dropped (default: the PG* variables)")
    add("--budget", type=budget, default=500.0, metavar="500ms", help="longest wait to accept (default: 500ms)")
    add(
        "--rows",
        type=row_count,
        help="rows in the largest table at the larger size (default: 250,000, or a "
        "twentieth of production if that is more)",
    )
    add("--seed", type=Path, help="SQL that inserts rows the generator cannot")
    add("--traffic", type=Path, help="SQL with your own queries, instead of generated reads and updates by key")
    add("--single-transaction", action="store_true", help="wrap each file in BEGIN and COMMIT, as many tools do")
    add("--format", choices=FORMATS, default="text", help="default: text")
    add("--version", action="version", version=version("pg-stallcheck"))
    return parser.parse_args(arguments)
