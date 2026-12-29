import argparse
import re
import sys
import traceback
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
    options = vars(parse(arguments))
    dsn, form = options.pop("dsn"), options.pop("format")
    try:
        with Scratch(dsn) as scratch:
            report = check(scratch, **options)
    except StallcheckError as error:
        print(f"pg-stallcheck: {error}", file=sys.stderr)
        return 2
    except Exception:  # Python would exit with 1, which means over budget
        traceback.print_exc()
        return 2
    print(FORMATS[form](report))
    return 1 if report.failed else 0


def milliseconds(text: str) -> float:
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
        "would wait in production. Exits with 0 within budget, 1 over budget, 2 when the check could not be done.",
    )
    add = parser.add_argument
    path = {"type": Path, "metavar": "FILE"}
    add("migrations", nargs="+", **path, help="SQL files to check, in order")
    add("--schema", action="append", required=True, **path, help="SQL to run first: a dump or the earlier migrations")
    add("--tables", dest="counts", required=True, **path, help="TOML with production row counts: orders = 5_000_000")
    add("--dsn", default="", help="server where databases may be created and dropped; the PG* variables fill the gaps")
    add(
        "--budget",
        dest="budget_ms",
        type=milliseconds,
        default="500ms",
        metavar="TIME",
        help="longest wait to accept, 500ms by default",
    )
    add(
        "--rows",
        type=row_count,
        metavar="N",
        help="rows in the largest table, by default 250,000 or production / 20 if more",
    )
    add("--seed", **path, help="SQL that inserts the rows the generator cannot")
    add("--traffic", **path, help="SQL with your own queries, instead of reads and updates by primary key")
    add("--single-transaction", action="store_true", help="wrap each file in BEGIN and COMMIT, as many tools do")
    add("--format", choices=FORMATS, default="text", help="text by default")
    add("--version", action="version", version=version("pg-stallcheck"))
    return parser.parse_args(arguments)
