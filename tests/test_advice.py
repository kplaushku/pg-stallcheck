import re

import pytest

from pg_stallcheck.advice import safer
from pg_stallcheck.sql import read_statements


@pytest.fixture
def advise(tmp_path):
    def advise(sql, outlived=False):
        (tmp_path / "m.sql").write_text(sql)
        [statement] = read_statements(tmp_path / "m.sql")
        return safer(statement, outlived)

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
def test_statements_with_a_known_safer_form(advise, sql, form):
    text, link = advise(sql)
    assert re.search(form, text)
    assert link.startswith("https://www.postgresql.org/docs/current/")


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
def test_no_advice_is_better_than_repeating_the_statement(advise, sql):
    assert advise(sql) is None


def test_a_lock_kept_by_the_rest_of_the_transaction_is_about_the_transaction(advise):
    text, link = advise("ALTER TABLE t ADD a integer", outlived=True)
    assert text.startswith("The lock outlives the statement")
    assert link.endswith("#LOCKING-TABLES")
