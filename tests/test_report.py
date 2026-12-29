import json

import pytest

from pg_stallcheck.check import Report, Result, extend
from pg_stallcheck.predict import Scale
from pg_stallcheck.report import as_json, duration, markdown, text
from pg_stallcheck.runner import Outcome
from pg_stallcheck.sql import read_statements

MANUAL = "https://www.postgresql.org/docs/current/"


@pytest.fixture
def report(tmp_path):
    path = tmp_path / "m.sql"
    path.write_text("CREATE INDEX i ON orders (a);\nALTER TABLE orders\n  ADD x integer DEFAULT 1 | 2;\nSELECT 1;")
    index, column, select = read_statements(path)
    share, exclusive = {"orders": "ShareLock"}, {"orders": "AccessExclusiveLock", "items": "ShareRowExclusiveLock"}
    results = [
        Result(1, index, share, "writes to orders", 60.2, 300, 6000, False, []),
        Result(2, column, exclusive, "reads of orders", 2, 3, 26.75, False, ['reads of orders: no column "a"']),
        Result(3, select, {}, "", 0, 0, 0, False, []),
    ]
    return Report("18.7", 500, Scale(0.05), {"orders": 5_000_000, "items": 9_000}, results)


def test_text_shows_what_was_measured_and_what_to_do_about_it(report):
    lines = [" ".join(line.split()) for line in text(report).splitlines()]
    assert lines[0] == (
        "PostgreSQL 18.7. Longest wait of a query with 50,000 and 250,000 rows in orders, extended to 5,000,000. "
        "Budget 500 ms."
    )
    assert "OVER 6.0 s CREATE INDEX i ON orders (a)" in lines
    assert "measured 60 ms and 300 ms, writes to orders" in lines
    assert MANUAL + "sql-createindex.html#SQL-CREATEINDEX-CONCURRENTLY" in lines
    assert "ok < 119 ms ALTER TABLE orders ADD x integer DEFAULT 1 | 2" in lines
    assert 'from here on this traffic fails, so its waits are unknown: reads of orders: no column "a"' in lines
    assert "SELECT 1" not in " ".join(lines)
    assert lines[-1] == "1 of 3 statements over budget."


def test_markdown_is_a_table_that_survives_a_pipe_in_the_sql(report):
    rows = [line for line in markdown(report).splitlines() if line.startswith("|")]
    assert rows[0] == "| | statement | lock | 50,000 rows | 250,000 rows | 5,000,000 rows |"
    assert rows[2] == "| **over** | `CREATE INDEX i ON orders (a)` | SHARE on orders | 60 ms | 300 ms | 6.0 s |"
    assert "DEFAULT 1 \\| 2` | ACCESS EXCLUSIVE on orders, SHARE ROW EXCLUSIVE on items | 2 ms | 3 ms |" in rows[3]
    assert len(rows) == 4


def test_json_has_the_unrounded_verdict(report):
    data = json.loads(as_json(report))
    assert data["over_budget"] is True
    assert [statement["over_budget"] for statement in data["statements"]] == [True, False, False]
    assert data["statements"][0]["measured_ms"] == [60.2, 300]
    assert data["statements"][0]["safer"]["manual"].startswith(MANUAL)
    assert data["statements"][1]["safer"] is None
    assert data["rows"]["measured"][1] == {"orders": 250_000, "items": 1000}


@pytest.mark.parametrize(("ms", "shown"), [(0, "0 ms"), (999.4, "999 ms"), (1250, "1.2 s"), (600_000, "10 min")])
def test_durations_are_short(ms, shown):
    assert duration(ms) == shown


def test_the_least_disturbed_run_counts_but_a_run_that_saw_nothing_does_not():
    [result] = extend(Scale(0.05), outcomes(12, 90, 0), outcomes(60, 0, 52))
    assert (result.small_ms, result.large_ms) == (12, 52)


def test_batches_are_not_extended_because_they_do_not_grow_with_the_table():
    [loop] = extend(Scale(0.05), outcomes(30, commits=26), outcomes(70, commits=126))
    assert loop.predicted_ms == 70
    [two_big_updates] = extend(Scale(0.05), outcomes(30, commits=3), outcomes(70, commits=3))
    assert two_big_updates.predicted_ms == pytest.approx(1020)


def outcomes(*waits, commits=1):
    return tuple([Outcome(None, 0, {}, 0.01, commits, wait)] for wait in waits)
