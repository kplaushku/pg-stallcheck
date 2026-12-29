import json

import pytest

from pg_stallcheck.check import Report, Result, extend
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
        Result(index, share, "writes to orders", 60.2, 300, 6000, False, [], 61, ""),
        Result(column, exclusive, "reads of orders", 2, 3, 26.75, False, ['reads: no "a"'], 5003, "lock timeout"),
        Result(select, {}, "", 0, 0, 0, False, [], 0, ""),
    ]
    return Report("18.7", 500, Scale(0.05), {"orders": 5_000_000, "items": 9_000}, results)


def test_text_lines_up_what_was_measured_predicted_and_queued(report):
    lines = text(report).splitlines()
    assert lines[0].startswith("PostgreSQL 18.7, budget 500 ms.")
    assert lines[2:7] == [
        "      50,000 rows  250,000 rows  5,000,000 rows  behind a reader  lock",
        "OVER        60 ms        300 ms           6.0 s            61 ms  SHARE on orders",
        "      CREATE INDEX i ON orders (a)",
        "OVER         2 ms          3 ms        < 119 ms            5.0 s  "
        "SHARE ROW EXCLUSIVE on items; ACCESS EXCLUSIVE on orders",
        "      ALTER TABLE orders ADD x integer DEFAULT 1 | 2",
    ]
    assert lines[-1] == "Over budget."
    assert "SELECT 1" not in text(report)


def test_tables_under_the_same_lock_are_listed_together():
    locks = {"orders": "ShareRowExclusiveLock", "items": "AccessShareLock", "customers": "ShareRowExclusiveLock"}
    assert lock_names(locks) == "SHARE ROW EXCLUSIVE on customers, orders; ACCESS SHARE on items"


@pytest.mark.parametrize("form", [text, markdown])
def test_notes_say_what_to_do_where(report, form):
    notes = " ".join(form(report).split())
    assert "m.sql:1 blocks writes to orders. CREATE INDEX CONCURRENTLY, outside a transaction." in notes
    assert CREATE_INDEX in notes
    assert "m.sql:2 gave up behind the reader: lock timeout." in notes
    assert 'm.sql:2: from here on this traffic fails, its waits are unknown: reads: no "a"' in notes
    assert "Behind a reader: SET lock_timeout below the budget" in notes
    assert LOCK_TIMEOUT in notes


def test_markdown_is_a_table_that_survives_a_pipe_in_the_sql(report):
    rows = [line for line in markdown(report).splitlines() if line.startswith("|")]
    assert rows[2] == "| OVER | 60 ms | 300 ms | 6.0 s | 61 ms | SHARE on orders | `CREATE INDEX i ON orders (a)` |"
    assert rows[3].endswith("| `ALTER TABLE orders ADD x integer DEFAULT 1 \\| 2` |")
    assert len(rows) == 4


def test_json_has_the_unrounded_verdict(report):
    data = json.loads(as_json(report))
    assert data["over_budget"] is True
    index, column, _ = data["statements"]
    assert (index["over_budget"], index["behind_reader_over_budget"]) == (True, False)
    assert (column["over_budget"], column["behind_reader_over_budget"]) == (False, True)
    assert (index["measured_ms"], index["manual"], column["safer"]) == ([60.2, 300], CREATE_INDEX, None)
    assert data["rows"][1] == {"orders": 250_000, "items": 1000}


@pytest.mark.parametrize(("ms", "shown"), [(0, "0 ms"), (999.4, "999 ms"), (1250, "1.2 s"), (600_000, "10 min")])
def test_durations_are_short(ms, shown):
    assert duration(ms) == shown


def test_the_least_disturbed_run_counts_but_a_run_that_saw_nothing_does_not():
    result = extended([12, 90, 0], [0, 60, 52])
    assert (result.small_ms, result.large_ms, result.waiting) == (12, 52, "waited 52")


def test_batches_are_not_extended_because_they_do_not_grow_with_the_table():
    assert extended([30], [70], commits=(26, 126)).predicted_ms == 70
    assert extended([30], [70], commits=(3, 3)).predicted_ms == pytest.approx(1020)


def extended(small, large, commits=(1, 1)):
    passes = [
        [
            [Outcome(None, 0, {}, 0.01, n, wait, wait and f"waited {wait}")]
            for n, wait in zip(commits, waits, strict=True)
        ]
        for waits in zip(small, large, strict=True)
    ]
    [result] = extend(Scale(0.05), passes, [Outcome(None, 0, {}, 0)])
    return result
