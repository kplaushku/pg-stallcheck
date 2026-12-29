import json

import pytest

from pg_stallcheck.check import Report, Result, estimate_wait, merge_runs
from pg_stallcheck.predict import Scale
from pg_stallcheck.report import as_json, duration, lock_names, markdown, text
from pg_stallcheck.runner import Outcome
from pg_stallcheck.sql import read_statements

CREATE_INDEX = "https://www.postgresql.org/docs/current/sql-createindex.html#SQL-CREATEINDEX-CONCURRENTLY"
LOCK_TIMEOUT = "https://www.postgresql.org/docs/current/runtime-config-client.html#GUC-LOCK-TIMEOUT"


@pytest.fixture
def report(tmp_path):
    path = tmp_path / "m.sql"
    path.write_text("CREATE INDEX i ON orders (a);\nALTER TABLE orders\n  ADD x integer DEFAULT 1 | 2;\nSELECT 1;")
    index, column, select = read_statements(path)
    share, exclusive = {"orders": "ShareLock"}, {"orders": "AccessExclusiveLock", "items": "ShareRowExclusiveLock"}
    results = [
        Result(index, share, ["writes to orders"], 60.2, 300, 6000, False, [], 61, ""),
        Result(column, exclusive, ["reads of orders"], 2, 3, 26.75, False, ['reads: no "a"'], 5003, "lock timeout"),
        Result(select, {}, [], 0, 0, 0, False, [], 0, ""),
    ]
    return Report("18.7", 500, Scale(0.05), {"orders": 5_000_000, "items": 9_000}, results)


def test_text_report(report):
    heading, table, *_, verdict = text(report).split("\n\n")
    assert heading == "PostgreSQL 18.7, budget 500 ms. Longest wait by rows in orders."
    assert table.splitlines() == [
        "      50,000 rows  250,000 rows  5,000,000 rows (predicted)  open reader  lock",
        "OVER        60 ms        300 ms                       6.0 s        61 ms  SHARE on orders",
        "      CREATE INDEX i ON orders (a)",
        "OVER         2 ms          3 ms                    < 119 ms        5.0 s  "
        "SHARE ROW EXCLUSIVE on items; ACCESS EXCLUSIVE on orders",
        "      ALTER TABLE orders ADD x integer DEFAULT 1 | 2",
    ]
    assert verdict == "Over budget."


def test_lock_names_are_grouped():
    locks = {"orders": "ShareRowExclusiveLock", "items": "AccessShareLock", "customers": "ShareRowExclusiveLock"}
    assert lock_names(locks) == "SHARE ROW EXCLUSIVE on customers, orders; ACCESS SHARE on items"


@pytest.mark.parametrize("form", [text, markdown])
def test_notes(report, form):
    notes = " ".join(form(report).split())
    assert "m.sql:1 blocks writes to orders. Use CREATE INDEX CONCURRENTLY, outside a transaction." in notes
    assert CREATE_INDEX in notes
    assert "m.sql:2 gave up behind the open reader: lock timeout." in notes
    assert 'm.sql:2 breaks this traffic, its waits are unknown: reads: no "a"' in notes
    assert "Open reader: Set lock_timeout below the budget" in notes
    assert LOCK_TIMEOUT in notes


def test_markdown_table_escapes_pipes(report):
    rows = [line for line in markdown(report).splitlines() if line.startswith("|")]
    assert rows[2] == "| OVER | 60 ms | 300 ms | 6.0 s | 61 ms | SHARE on orders | `CREATE INDEX i ON orders (a)` |"
    assert rows[3].endswith("| `ALTER TABLE orders ADD x integer DEFAULT 1 \\| 2` |")
    assert len(rows) == 4


def test_json_report(report):
    data = json.loads(as_json(report))
    assert data["over_budget"] is True
    index, column, _ = data["statements"]
    assert (index["over_budget"], index["behind_reader_over_budget"]) == (True, False)
    assert (column["over_budget"], column["behind_reader_over_budget"]) == (False, True)
    assert (index["measured_ms"], index["manual"], column["safer"]) == ([60.2, 300], CREATE_INDEX, None)
    assert data["rows"][1] == {"orders": 250_000, "items": 1000}


@pytest.mark.parametrize(("ms", "shown"), [(0, "0 ms"), (999.4, "999 ms"), (1250, "1.2 s"), (600_000, "10 min")])
def test_duration_format(ms, shown):
    assert duration(ms) == shown


def test_estimate_uses_the_shortest_hold_and_the_largest_share():
    slow_machine, late_query = run(held=90, wait=90), run(held=60, wait=1)
    assert estimate_wait([run(held=50, wait=48), slow_machine, late_query]) == pytest.approx(50)
    assert estimate_wait([late_query, run(held=60, wait=57)]) == pytest.approx(57)
    assert estimate_wait([run(held=50, wait=0), run(held=60, wait=60)]) == 50
    assert estimate_wait([run(held=50, wait=0), run(held=60, wait=0)]) == 0


def test_all_blocked_traffic_is_named():
    first, second = run(held=300, wait=290), run(held=300, wait=280)
    first.waiting, second.waiting = {"reads": 290, "late": 40}, {"writes": 280}
    [result] = merge_runs(Scale(0.05), [[[first], [first]], [[second], [second]]], [run(held=1, wait=0)])
    assert result.waiting == ["reads", "writes"]


def test_batched_loops_are_not_extrapolated():
    assert predicted(run(held=300, wait=30, commits=26), run(held=1500, wait=70, commits=126)) == 70
    assert predicted(run(held=300, wait=30, commits=3), run(held=1500, wait=70, commits=3)) == pytest.approx(1020)


def run(held, wait, commits=1):
    return Outcome(None, 0, {}, held / 1000, commits, held_ms=held, wait_ms=wait)


def predicted(small, large):
    [result] = merge_runs(Scale(0.05), [[[small], [large]]], [run(held=1, wait=0)])
    return result.predicted_ms
