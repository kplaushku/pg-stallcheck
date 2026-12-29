import re

import pytest

from pg_stallcheck.advice import safer_form
from pg_stallcheck.sql import read_statements


@pytest.fixture
def advise(tmp_path):
    def advise(sql, held_by_transaction=False):
        (tmp_path / "m.sql").write_text(sql)
        [statement] = read_statements(tmp_path / "m.sql")
        return safer_form(statement, held_by_transaction)

    return advise


@pytest.mark.parametrize(
    ("sql", "form"),
    [
        ("CREATE UNIQUE INDEX ON t (a)", "CREATE INDEX CONCURRENTLY"),
        ("DROP INDEX i", "DROP INDEX CONCURRENTLY"),
        ("REINDEX TABLE t", r"REINDEX \.\.\. CONCURRENTLY"),
        ("DELETE FROM t WHERE a < 9", "a few thousand rows per transaction"),
        ("ALTER TABLE t ADD FOREIGN KEY (a) REFERENCES u", "NOT VALID"),
        ("ALTER TABLE t ALTER b DROP DEFAULT, ADD UNIQUE (a)", "USING INDEX"),
        ("ALTER TABLE t ALTER a SET NOT NULL", "IS NOT NULL"),
        ("ALTER TABLE t ADD a uuid DEFAULT gen_random_uuid()", "in batches"),
    ],
)
def test_safer_forms(advise, sql, form):
    text, page = advise(sql)
    assert re.search(form, text)
    assert ".html" in page


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE INDEX CONCURRENTLY ON t (a)",
        "REINDEX TABLE CONCURRENTLY t",
        "ALTER TABLE t ADD CHECK (a > 0) NOT VALID",
        "ALTER TABLE t ADD CONSTRAINT u UNIQUE USING INDEX i",
        "ALTER TABLE t RENAME a TO b",
        "TRUNCATE t",
    ],
)
def test_safe_statements_get_no_suggestion(advise, sql):
    assert advise(sql) is None


def test_lock_held_by_a_long_transaction(advise):
    text, page = advise("ALTER TABLE t ADD a integer", held_by_transaction=True)
    assert text.startswith("The lock is held until the transaction ends")
    assert page.endswith("#LOCKING-TABLES")
