from collections.abc import Iterable
from dataclasses import dataclass, replace

import psycopg
from psycopg import sql

from .errors import StallcheckError

COLUMNS = """
SELECT a.attname, format_type(b.oid, CASE WHEN t.typtype = 'd' THEN t.typtypmod ELSE a.atttypmod END),
       a.attnotnull OR t.typnotnull, a.attidentity = 'a' OR a.attgenerated <> '',
       a.attidentity <> '' OR a.attgenerated <> ''
           OR coalesce(pg_get_expr(d.adbin, d.adrelid) LIKE 'nextval(%%', false),
       ARRAY(SELECT enumlabel::text FROM pg_enum WHERE enumtypid IN (b.oid, b.typelem) ORDER BY enumsortorder)
FROM pg_attribute a
JOIN pg_type t ON t.oid = a.atttypid
JOIN pg_type b ON b.oid = CASE WHEN t.typtype = 'd' THEN t.typbasetype ELSE t.oid END
LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
WHERE a.attrelid = to_regclass(%s) AND a.attnum > 0 AND NOT a.attisdropped
ORDER BY a.attnum"""

UNIQUE_KEYS = """
SELECT ARRAY(SELECT a.attname::text FROM unnest(i.indkey::int2[]) WITH ORDINALITY k(number, position)
             JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.number
             WHERE k.position <= i.indnkeyatts ORDER BY k.position)
FROM pg_index i WHERE i.indrelid = to_regclass(%s) AND i.indisunique
ORDER BY i.indisprimary DESC, i.indexrelid"""

FOREIGN_KEYS = """
SELECT c.confrelid::regclass::text,
       ARRAY(SELECT a.attname::text FROM unnest(c.conkey) WITH ORDINALITY k(number, position)
             JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.number ORDER BY k.position),
       ARRAY(SELECT a.attname::text FROM unnest(c.confkey) WITH ORDINALITY k(number, position)
             JOIN pg_attribute a ON a.attrelid = c.confrelid AND a.attnum = k.number ORDER BY k.position)
FROM pg_constraint c WHERE c.conrelid = to_regclass(%s) AND c.contype = 'f'
ORDER BY c.oid"""

RELATIONS = """
SELECT c.oid, c.relname, coalesce(pg_partition_root(t.oid), t.oid)::regclass::text
FROM pg_class c
LEFT JOIN pg_index i ON i.indexrelid = c.oid
JOIN pg_class t ON t.oid = coalesce(i.indrelid, c.oid)
WHERE t.relkind IN ('r', 'p') AND t.relpersistence <> 't'
  AND t.relnamespace NOT IN ('pg_catalog'::regnamespace, 'information_schema'::regnamespace)"""


@dataclass(frozen=True)
class Relation:
    oid: int
    name: str
    table: str


@dataclass(frozen=True)
class Column:
    name: str
    type: str
    not_null: bool
    read_only: bool
    supplied: bool
    labels: list[str]


@dataclass(frozen=True)
class ForeignKey:
    parent: str
    columns: list[str]
    parent_columns: list[str]


@dataclass(frozen=True)
class Table:
    name: str
    columns: list[Column]
    unique_keys: list[list[str]]
    foreign_keys: list[ForeignKey]

    def obeying(self, later: "Table") -> "Table":
        own = {column.name for column in self.columns}
        unique = [key for key in later.unique_keys if key not in self.unique_keys and own.issuperset(key)]
        foreign = [key for key in later.foreign_keys if key not in self.foreign_keys and own.issuperset(key.columns)]
        return replace(self, unique_keys=self.unique_keys + unique, foreign_keys=self.foreign_keys + foreign)


def quoted(names: Iterable[str]) -> str:
    return ", ".join(sql.Identifier(name).as_string() for name in names)


def relations(connection: psycopg.Connection) -> dict[int, Relation]:
    return {row[0]: Relation(*row) for row in connection.execute(RELATIONS)}


def table_name(connection: psycopg.Connection, name: str) -> str:
    row = connection.execute("SELECT to_regclass(%s)::text", [name]).fetchone()
    if row is None or row[0] is None:
        raise StallcheckError(f"the schema has no table named {name}.")
    return row[0]


def read_table(connection: psycopg.Connection, name: str) -> Table:
    return Table(
        name,
        [Column(*row) for row in connection.execute(COLUMNS, [name])],
        [key for (key,) in connection.execute(UNIQUE_KEYS, [name]) if key],
        [ForeignKey(*row) for row in connection.execute(FOREIGN_KEYS, [name])],
    )


def with_parents(connection: psycopg.Connection, names: set[str], later: dict[str, Table]) -> list[Table]:
    ordered: dict[str, Table] = {}
    visiting: set[str] = set()

    def visit(name: str) -> None:
        if name in visiting:
            return
        visiting.add(name)
        table = read_table(connection, name)
        if name in later:
            table = table.obeying(later[name])
        for key in table.foreign_keys:
            visit(key.parent)
        ordered[name] = table

    for name in sorted(names):
        visit(name)
    return list(ordered.values())
