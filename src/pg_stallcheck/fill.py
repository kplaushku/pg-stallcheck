import re

import psycopg
from psycopg import errors, sql

from .errors import StallcheckError
from .schema import Column, ForeignKey, Table, quoted

# Hashed, not sequential: indexing sorted values is much cheaper than indexing real ones.
VALUES = {
    "bigint": "{}",
    "boolean": "{} % 2 = 0",
    "bytea": "decode(md5({}::text), 'hex')",
    "character": "md5({}::text)",
    "character varying": "md5({}::text)",
    "citext": "md5({}::text)",
    "date": "date '2020-01-01' + {}::integer",
    "double precision": "{}",
    "inet": "inet '10.0.0.0' + {}",
    "integer": "{}",
    "interval": "{} * interval '1 second'",
    "json": "json_build_object('n', {})",
    "jsonb": "jsonb_build_object('n', {})",
    "numeric": "{}",
    "real": "{}",
    "smallint": "1 + {} % 32767",
    "text": "md5({}::text)",
    "time without time zone": "time '00:00' + {} * interval '1 second'",
    "timestamp with time zone": "timestamptz '2020-01-01 00:00Z' + {} * interval '1 second'",
    "timestamp without time zone": "timestamp '2020-01-01' + {} * interval '1 second'",
    "tsvector": "to_tsvector('simple', md5({}::text))",
    "uuid": "md5({}::text)::uuid",
}


PADDING = {
    "bytea": "{} || convert_to(repeat('.', {}), 'UTF8')",
    "character varying": "{} || repeat('.', {})",
    "jsonb": "{} || jsonb_build_object('padding', repeat('.', {}))",
    "text": "{} || repeat('.', {})",
}


class CannotGenerate(Exception):
    pass


def fill(connection: psycopg.Connection, tables: list[Table], rows: dict[str, int], widths: dict[str, int]) -> None:
    connection.execute("SET work_mem = '256MB'")
    for table in tables:
        if count(connection, table.name):
            continue
        parents = {key.parent: count(connection, key.parent) for key in table.foreign_keys}
        try:
            padding = widen(connection, table, rows[table.name], parents, widths.get(table.name, 0))
            connection.execute(insert(table, rows[table.name], parents, padding))
        except (errors.IntegrityError, errors.DataError, CannotGenerate) as error:
            reason = error.diag.message_primary if isinstance(error, psycopg.Error) else error
            raise StallcheckError(
                f"cannot generate {rows[table.name]:,} rows for {table.name}: {reason}. "
                "Insert them in a file of your own and pass it with --seed."
            ) from error


def widen(
    connection: psycopg.Connection, table: Table, rows: int, parents: dict[str, int], width: int
) -> dict[str, int]:
    taken = {name for key in table.unique_keys for name in key} | {n for key in table.foreign_keys for n in key.columns}
    free = [column.name for column in table.columns if column.type in PADDING and column.name not in taken]
    if not width or not free:
        return {}
    with connection.transaction(force_rollback=True):
        connection.execute(insert(table, min(rows, 100), parents, {}))
        narrow = connection.execute(f"SELECT avg(pg_column_size(t))::integer FROM {table.name} t").fetchone()[0]
    # Without this the padding is compressed away.
    connection.execute(f"ALTER TABLE {table.name} ALTER {quoted(free[-1:])} SET STORAGE EXTERNAL")
    return {free[-1]: max(0, width - narrow)}


def count(connection: psycopg.Connection, table: str) -> int:
    return connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def insert(table: Table, rows: int, parents: dict[str, int], padding: dict[str, int]) -> str:
    numbers = unique_numbers(table, parents)
    values: dict[str, str] = {}
    joins = []
    for position, key in enumerate(table.foreign_keys):
        if values.keys() & set(key.columns):
            continue
        size = parents[key.parent]
        if not size:
            values |= dict.fromkeys(key.columns, "NULL")
            continue
        number = numbers.get(key.columns[0]) or hashed(position, size)
        parent = f"SELECT {quoted(key.parent_columns)}, row_number() OVER () - 1 AS n FROM {key.parent}"
        joins.append(f"JOIN ({parent}) AS p{position} ON p{position}.n = {number} % {size}")
        values |= {
            name: f"p{position}.{quoted([parent_name])}"
            for name, parent_name in zip(key.columns, key.parent_columns, strict=True)
        }
    for position, column in enumerate(table.columns):
        if not column.supplied and column.name not in values:
            number = numbers.get(column.name) or repeatable_number(column, position + 100, rows)
            values[column.name] = value(column.type, column.labels, number)
            if column.name in padding:
                values[column.name] = PADDING[column.type].format(values[column.name], padding[column.name])
    for column in table.columns:
        if column.not_null and values.get(column.name) == "NULL":
            raise CannotGenerate(f"{column.name} is {column.type} NOT NULL, with no value to give it")
    target = f"{table.name} ({quoted(values)})" if values else table.name
    source = f"generate_series(1::bigint, {rows}) AS i {' '.join(joins)}"
    return f"INSERT INTO {target} SELECT {', '.join(values.values())} FROM {source}"


def unique_numbers(table: Table, parents: dict[str, int]) -> dict[str, str]:
    numbers: dict[str, str] = {}
    members: dict[str, Column | ForeignKey] = {column.name: column for column in table.columns}
    members |= {name: key for key in table.foreign_keys for name in key.columns}
    for unique in table.unique_keys:
        if unlimited := [name for name in unique if capacity(members[name], parents) is None]:
            numbers.setdefault(unlimited[0], "i")
            continue
        stride = 1
        for name in unique:
            if name not in numbers:
                member = members[name]
                group = member.columns if isinstance(member, ForeignKey) else [name]
                numbers |= dict.fromkeys(group, f"((i - 1) / {stride})")
                stride *= capacity(member, parents) or 1
    return numbers


def capacity(member: Column | ForeignKey, parents: dict[str, int]) -> int | None:
    if isinstance(member, ForeignKey):
        return parents[member.parent]
    if member.labels:
        return len(member.labels)
    if (length := text_length(member.type)) < 16:
        return 16**length
    return None if member.supplied else {"boolean": 2, "smallint": 32767}.get(member.type)


def hashed(salt: int, bound: int) -> str:
    return f"abs(hashint8extended(i, {salt}) % {bound})"


def repeatable_number(column: Column, salt: int, rows: int) -> str:
    if column.type == "bigint":
        return f"(1 + {hashed(salt, rows)})"
    if column.labels or re.match(r"boolean|smallint|integer|numeric|real|double", column.type):
        return f"(1 + {hashed(salt, 100)})"
    return "i"


def text_length(type_: str) -> int:
    match = re.match(r"character(?: varying)?\((\d+)\)", type_)
    return int(match[1]) if match else 32


def value(type_: str, labels: list[str], number: str) -> str:
    if type_.endswith("[]"):
        return f"ARRAY[{value(type_[:-2], labels, number)}]"
    if labels:
        listed = ", ".join(sql.Literal(label).as_string() for label in labels)
        return f"(ARRAY[{listed}]::{type_}[])[1 + {number} % {len(labels)}]"
    if (length := text_length(type_)) < 16:
        return f"lpad(to_hex({number} % {16**length}), {length}, '0')"
    template = VALUES.get(re.sub(r"\(.*?\)", "", type_), "NULL")
    return f"left({template}, {length})".format(number) if length < 32 else template.format(number)
