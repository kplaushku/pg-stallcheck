import json
import re

from .advice import MANUAL, TIMEOUT, safer_form
from .check import Report, Result

NO_LOCKS = "The migration locks no existing table. Views and materialized views are not checked."


def duration(ms: float) -> str:
    if ms < 1000:
        return f"{ms:.0f} ms"
    return f"{ms / 1000:.1f} s" if ms < 120_000 else f"{ms / 60_000:.0f} min"


def heading(report: Report) -> str:
    table = max(report.production, key=report.production.__getitem__)
    return f"PostgreSQL {report.version}, budget {duration(report.budget_ms)}. Longest wait by rows in {table}."


def lock_names(locks: dict[str, str]) -> str:
    tables: dict[str, list[str]] = {}
    for table, mode in sorted(locks.items()):
        tables.setdefault(re.sub(r"\B(?=[A-Z])", " ", mode[:-4]).upper(), []).append(table)
    return "; ".join(f"{mode} on {', '.join(names)}" for mode, names in tables.items())


def table(report: Report) -> list[list[str]]:
    small, large = (max(rows.values()) for rows in report.scale.rows(report.production))
    production = max(report.production.values())
    header = ["", f"{small:,} rows", f"{large:,} rows", f"{production:,} rows (predicted)", "open reader"]
    lines = [[*header, "lock", "statement"]]
    limit = report.scale.resolution_ms
    for result in filter(lambda result: result.locks, report.results):
        lines.append(
            [
                "OVER" if report.over(result) or report.over_behind_reader(result) else "ok",
                duration(result.small_ms),
                duration(result.large_ms),
                f"< {duration(limit)}" if result.predicted_ms < limit else duration(result.predicted_ms),
                duration(result.behind_reader_ms),
                lock_names(result.locks),
                " ".join(result.statement.sql.split()),
            ]
        )
    return lines


def notes(report: Report) -> list[tuple[str, str]]:
    found, stopped = [], {}
    for result in report.results:
        place = result.statement.place
        if report.over(result):
            advice, page = safer_form(result.statement, result.held_by_transaction) or ("", "")
            found.append((f"{place} blocks {', '.join(result.waiting)}. {advice}".rstrip(), page and MANUAL + page))
        if result.gave_up:
            stopped.setdefault(result.gave_up, []).append(place)
        for failure in result.failing_traffic:
            found.append((f"{place} breaks this traffic, its waits are unknown: {failure}", ""))
    for reason, places in stopped.items():
        found.append((f"{', '.join(places)} gave up behind the open reader: {reason}.", ""))
    if any(map(report.over_behind_reader, report.results)):
        found.append((f"Open reader: {TIMEOUT[0]}", MANUAL + TIMEOUT[1]))
    return found


def text(report: Report) -> str:
    if not report.results:
        return NO_LOCKS
    header, *rows = table(report)
    widths = [4, *(max(map(len, column)) for column in list(zip(header, *rows, strict=True))[1:5])]

    def aligned(cells: list[str]) -> str:
        return "  ".join([*map(str.rjust, cells, widths), cells[5]])

    lines = [aligned(header)]
    for row in rows:
        lines += [aligned(row), f"      {row[6]}"]
    remarks = [f"{message}\n  {link}" if link else message for message, link in notes(report)]
    verdict = "Over budget." if report.failed else "Within budget."
    return "\n\n".join(filter(None, [heading(report), "\n".join(lines), "\n".join(remarks), verdict]))


def markdown(report: Report) -> str:
    if not report.results:
        return NO_LOCKS
    header, *rows = table(report)
    lines = [f"### pg-stallcheck: {'over' if report.failed else 'within'} budget", "", heading(report), ""]
    lines += [f"| {' | '.join(header)} |", "|---|--:|--:|--:|--:|---|---|"]
    lines += [f"| {' | '.join([*cells, f'`{statement}`'.replace('|', '\\|')])} |" for *cells, statement in rows]
    return "\n".join([*lines, "", *(f"- {message} {link}".rstrip() for message, link in notes(report))]).rstrip()


def as_json(report: Report) -> str:
    def entry(result: Result) -> dict:
        advice = report.over(result) and safer_form(result.statement, result.held_by_transaction)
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
            "behind_reader_ms": round(result.behind_reader_ms, 1),
            "behind_reader_over_budget": report.over_behind_reader(result),
            "gave_up": result.gave_up,
            "failing_traffic": result.failing_traffic,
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
