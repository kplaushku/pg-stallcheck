import json
import re
import textwrap

from .advice import MANUAL, TIMEOUT, safer
from .check import Report, Result
from .runner import Reader

NOTHING = "The migration locks no table that exists before it. Views and materialized views are not watched."


def duration(ms: float) -> str:
    if ms < 1000:
        return f"{ms:.0f} ms"
    return f"{ms / 1000:.1f} s" if ms < 120_000 else f"{ms / 60_000:.0f} min"


def heading(report: Report) -> str:
    table = max(report.production, key=report.production.__getitem__)
    return (
        f"PostgreSQL {report.version}, budget {duration(report.budget_ms)}. The longest wait of a query, by rows in "
        f"{table}: measured at two sizes, predicted for production, and measured at the small size behind a reader "
        f"that was there first and stays for {Reader.seconds} s."
    )


def lock_names(locks: dict[str, str]) -> str:
    tables: dict[str, list[str]] = {}
    for table, mode in sorted(locks.items()):
        tables.setdefault(re.sub(r"\B(?=[A-Z])", " ", mode[:-4]).upper(), []).append(table)
    return "; ".join(f"{mode} on {', '.join(names)}" for mode, names in tables.items())


def table(report: Report) -> list[list[str]]:
    small, large = (max(rows.values()) for rows in report.scale.rows(report.production))
    header = ["", f"{small:,} rows", f"{large:,} rows", f"{max(report.production.values()):,} rows", "behind a reader"]
    lines = [[*header, "lock", "statement"]]
    limit = report.scale.resolution_ms
    for result in filter(lambda result: result.locks, report.results):
        lines.append(
            [
                "OVER" if report.over(result) or report.queue_over(result) else "ok",
                duration(result.small_ms),
                duration(result.large_ms),
                f"< {duration(limit)}" if result.predicted_ms < limit else duration(result.predicted_ms),
                duration(result.queued_ms),
                lock_names(result.locks),
                " ".join(result.statement.sql.split()),
            ]
        )
    return lines


def notes(report: Report) -> list[str]:
    lines, stopped = [], {}
    for result in report.results:
        place = result.statement.place
        if report.over(result):
            advice = safer(result.statement, result.outlived)
            lines.append(f"{place} blocks {result.waiting}." + (f" {advice[0]} {MANUAL}{advice[1]}" if advice else ""))
        if result.gave_up:
            stopped.setdefault(result.gave_up, []).append(place)
        lines += [f"{place}: from here on this traffic fails, its waits are unknown: {line}" for line in result.broken]
    lines += [f"{', '.join(places)} gave up behind the reader: {reason}." for reason, places in stopped.items()]
    if any(map(report.queue_over, report.results)):
        lines.append(f"Behind a reader: {TIMEOUT[0]} {MANUAL}{TIMEOUT[1]}")
    return lines


def text(report: Report) -> str:
    if not report.results:
        return NOTHING
    header, *rows = table(report)
    widths = [4, *(max(map(len, column)) for column in list(zip(header, *rows, strict=True))[1:5])]

    def aligned(cells: list[str]) -> str:
        return "  ".join([*map(str.rjust, cells, widths), cells[5]])

    lines = [aligned(header)]
    for row in rows:
        lines += [aligned(row), f"      {row[6]}"]
    paragraphs = [
        textwrap.fill(paragraph, 116, break_long_words=False, break_on_hyphens=False)
        for paragraph in (heading(report), *notes(report), "Over budget." if report.failed else "Within budget.")
    ]
    return "\n\n".join([paragraphs[0], "\n".join(lines), *paragraphs[1:]])


def markdown(report: Report) -> str:
    if not report.results:
        return NOTHING
    header, *rows = table(report)
    lines = [f"### pg-stallcheck: {'over' if report.failed else 'within'} budget", "", heading(report), ""]
    lines += [f"| {' | '.join(header)} |", "|---|--:|--:|--:|--:|---|---|"]
    lines += [f"| {' | '.join([*cells, f'`{statement}`'.replace('|', '\\|')])} |" for *cells, statement in rows]
    return "\n".join([*lines, "", *(f"- {note}" for note in notes(report))]).rstrip()


def as_json(report: Report) -> str:
    def entry(result: Result) -> dict:
        advice = report.over(result) and safer(result.statement, result.outlived)
        return {
            "file": result.statement.file,
            "line": result.statement.line,
            "sql": result.statement.sql,
            "locks": result.locks,
            "waiting": result.waiting,
            "measured_ms": [round(result.small_ms, 1), round(result.large_ms, 1)],
            "predicted_ms": round(result.predicted_ms, 1),
            "over_budget": report.over(result),
            "safer": advice[0] if advice else None,
            "manual": MANUAL + advice[1] if advice else None,
            "behind_reader_ms": round(result.queued_ms, 1),
            "behind_reader_over_budget": report.queue_over(result),
            "gave_up": result.gave_up,
            "failing_traffic": result.broken,
        }

    summary = {
        "postgres": report.version,
        "over_budget": report.failed,
        "budget_ms": report.budget_ms,
        "resolution_ms": round(report.scale.resolution_ms, 1),
        "rows": [*report.scale.rows(report.production), report.production],
        "statements": [entry(result) for result in report.results],
    }
    return json.dumps(summary, indent=2)


FORMATS = {"text": text, "markdown": markdown, "json": as_json}
