import json

import pytest

from pg_stallcheck import cli

SCHEMA = """
CREATE TABLE customers (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY);
CREATE TABLE orders (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, customer_id bigint NOT NULL,
    amount integer NOT NULL, number text NOT NULL, note text,
    street text, city text, region text, country text, phone text, email text);
"""
TIMEOUT = "SET lock_timeout = '150ms';"
BATCHES = (
    """RESET lock_timeout;
DO $$ DECLARE top bigint := (SELECT coalesce(max(id), 0) FROM orders); BEGIN
    FOR batch IN 0 .. top / 2000 LOOP
        UPDATE orders SET {} WHERE id > batch * 2000 AND id <= batch * 2000 + 2000; COMMIT;
    END LOOP; END $$;"""
    + TIMEOUT
)
FORMS = {
    "index": (
        "CREATE INDEX ON orders (customer_id);",
        "CREATE INDEX CONCURRENTLY ON orders (customer_id);",
    ),
    "unique": (
        "ALTER TABLE orders ADD CONSTRAINT orders_number UNIQUE (number);",
        """CREATE UNIQUE INDEX CONCURRENTLY orders_number ON orders (number);
        ALTER TABLE orders ADD CONSTRAINT orders_number UNIQUE USING INDEX orders_number;""",
    ),
    "foreign key": (
        "ALTER TABLE orders ADD CONSTRAINT customer FOREIGN KEY (customer_id) REFERENCES customers;",
        """ALTER TABLE orders ADD CONSTRAINT customer FOREIGN KEY (customer_id) REFERENCES customers NOT VALID;
        ALTER TABLE orders VALIDATE CONSTRAINT customer;""",
    ),
    "check": (
        "ALTER TABLE orders ADD CONSTRAINT positive CHECK (amount > 0);",
        """ALTER TABLE orders ADD CONSTRAINT positive CHECK (amount > 0) NOT VALID;
        ALTER TABLE orders VALIDATE CONSTRAINT positive;""",
    ),
    "not null": (
        "ALTER TABLE orders ALTER note SET NOT NULL;",
        """ALTER TABLE orders ADD CONSTRAINT note_there CHECK (note IS NOT NULL) NOT VALID;
        ALTER TABLE orders VALIDATE CONSTRAINT note_there;
        ALTER TABLE orders ALTER note SET NOT NULL;
        ALTER TABLE orders DROP CONSTRAINT note_there;""",
    ),
    "new type": (
        "ALTER TABLE orders ALTER amount TYPE bigint;",
        "ALTER TABLE orders ADD amount_big bigint;" + BATCHES.format("amount_big = amount"),
    ),
    "backfill": ("UPDATE orders SET note = 'none';", BATCHES.format("note = 'none'")),
}


@pytest.fixture
def predict(dsn, tmp_path, capsys):
    def predict(migration, orders):
        tables = f"orders = {orders}\ncustomers = {orders // 10}"
        for name, text in {"schema.sql": SCHEMA, "tables.toml": tables, "m.sql": migration}.items():
            (tmp_path / name).write_text(text)
        paths = [f"--schema={tmp_path / 'schema.sql'}", f"--tables={tmp_path / 'tables.toml'}", str(tmp_path / "m.sql")]
        code = cli.command([*paths, "--dsn", dsn, "--rows", "250000", "--format", "json"])
        out, err = capsys.readouterr()
        assert code != 2, err
        return code, json.loads(out)["statements"]

    return predict


def test_every_plain_statement_exceeds_the_budget_and_gets_a_suggestion(predict):
    code, statements = predict(TIMEOUT + "".join(plain for plain, _ in FORMS.values()), orders=20_000_000)
    assert code == 1
    assert [statement["sql"] for statement in statements[1:] if not statement["over_budget"]] == []
    assert [statement["sql"] for statement in statements[1:] if not statement["safer"]] == []


def test_every_safer_form_fits_it(predict):
    code, statements = predict(TIMEOUT + "".join(better for _, better in FORMS.values()), orders=5_000_000)
    over = [
        (statement["sql"], statement["predicted_ms"], statement["behind_reader_ms"])
        for statement in statements
        if statement["over_budget"] or statement["behind_reader_over_budget"]
    ]
    assert over == []
    assert code == 0
