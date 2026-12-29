import json
import re

from .advice import safer
from .check import Report, Result


def duration(ms: float) -> str:
    if ms < 1000:
        return f"{ms:.0f} ms"
    return f"{ms / 1000:.1f} s" if ms < 120_000 else f"{ms / 60_000:.0f} min"


def lock_names(result: Result) -> str:
    names = {
        table: re.sub(r"(?<!^)(?=[A-Z])", " ", mode.removesuffix("Lock")).upper()
        for table, mode in result.locks.items()
    }
    return ", ".join(f"{mode} on {table}" for table, mode in names.items())


def predicted(report: Report, result: Result) -> str:
    if result.predicted_ms < report.scale.resolution_ms:
        return f"< {duration(report.scale.resolution_ms)}"
    return duration(result.predicted_ms)


def heading(report: Report) -> str:
    small, large = report.scale.rows(report.production)
    table = max(report.production, key=report.production.__getitem__)
    return (
        f"PostgreSQL {report.version}. Longest wait of a query with {small[table]:,} and {large[table]:,} rows in "
        f"{table}, extended to {report.production[table]:,}. Budget {duration(report.budget_ms)}."
    )


def text(report: Report) -> str:
    if not report.results:
        return "The migration locks no table that exists before it."
    lines = [heading(report), ""]
    for result in filter(lambda result: result.locks, report.results):
        verdict = "OVER" if report.over(result) else "ok"
        lines += [
            f"{verdict:>4}  {predicted(report, result):>8}  {' '.join(result.statement.sql.split())}",
            f"{'':16}{result.statement.place}, {lock_names(result)}",
            f"{'':16}measured {duration(result.small_ms)} and {duration(result.large_ms)}"
            + (f", {result.waiting}" if result.waiting else ""),
        ]
        if report.over(result) and (form := safer(result.statement, result.outlived)):
            lines += [f"{'':16}safer: {form[0]}", f"{'':16}{form[1]}"]
        lines += [f"{'':16}from here on this traffic fails, so its waits are unknown: {line}" for line in result.broken]
        lines.append("")
    over = sum(map(report.over, report.results))
    lines.append(f"{over} of {len(report.results)} statements over budget." if over else "Within budget.")
    return "\n".join(lines)


def markdown(report: Report) -> str:
    if not report.results:
        return text(report)
    small, large = report.scale.rows(report.production)
    table = max(report.production, key=report.production.__getitem__)
    lines = [
        f"### pg-stallcheck: {'over budget' if report.failed else 'within budget'}",
        "",
        heading(report),
        "",
        f"| | statement | lock | {small[table]:,} rows | {large[table]:,} rows | {report.production[table]:,} rows |",
        "|---|---|---|--:|--:|--:|",
    ]
    notes = []
    for result in filter(lambda result: result.locks, report.results):
        verdict = "**over**" if report.over(result) else "ok"
        sql = " ".join(result.statement.sql.split()).replace("|", "\\|")
        lines.append(
            f"| {verdict} | `{sql}` | {lock_names(result)} | {duration(result.small_ms)} | {duration(result.large_ms)} "
            f"| {predicted(report, result)} |"
        )
        if report.over(result) and (form := safer(result.statement, result.outlived)):
            notes.append(f"- {result.statement.place}: {form[0]} [Manual]({form[1]})")
        notes += [f"- {result.statement.place}: traffic fails from here on: {line}" for line in result.broken]
    return "\n".join([*lines, "", *notes]).rstrip()


def as_json(report: Report) -> str:
    small, large = report.scale.rows(report.production)
    statements = []
    for result in report.results:
        form = safer(result.statement, result.outlived) if report.over(result) else None
        statements.append(
            {
                "file": result.statement.file,
                "line": result.statement.line,
                "sql": result.statement.sql,
                "locks": result.locks,
                "waiting": result.waiting or None,
                "measured_ms": [round(result.small_ms, 1), round(result.large_ms, 1)],
                "predicted_ms": round(result.predicted_ms, 1),
                "over_budget": report.over(result),
                "safer": form and {"form": form[0], "manual": form[1]},
                "traffic_failures": result.broken,
            }
        )
    return json.dumps(
        {
            "postgres": report.version,
            "budget_ms": report.budget_ms,
            "resolution_ms": round(report.scale.resolution_ms, 1),
            "over_budget": report.failed,
            "rows": {"measured": [small, large], "production": report.production},
            "statements": statements,
        },
        indent=2,
    )


FORMATS = {"text": text, "markdown": markdown, "json": as_json}
