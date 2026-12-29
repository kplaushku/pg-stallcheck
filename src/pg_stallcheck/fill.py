import re

import psycopg
from psycopg import errors, sql

from .errors import StallcheckError
from .schema import Column, ForeignKey, Table


def fill(connection: psycopg.Connection, tables: list[Table], rows: dict[str, int]) -> None:
    connection.execute("SET synchronous_commit = off; SET work_mem = '256MB'")
    for table in tables:
        if count(connection, table.name):
            continue
        statement = insert(
            table, rows[table.name], {key.parent: count(connection, key.parent) for key in table.foreign_keys}
        )
        try:
            connection.execute(statement)
        except (errors.IntegrityError, errors.DataError) as error:
            raise StallcheckError(
                f"cannot generate {rows[table.name]:,} rows for {table.name}: {error.diag.message_primary}. "
                "Insert them in a file of your own and pass it with --seed."
            ) from error


def count(connection: psycopg.Connection, table: str) -> int:
    return connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def insert(table: Table, rows: int, parents: dict[str, int]) -> sql.Composed:
    numbers = distinct_numbers(table, parents)
    targets, values, joins = [], [], []
    linked: set[str] = set()
    for position, key in enumerate(table.foreign_keys):
        columns = [column for column in table.columns if column.name in key.columns]
        if linked & set(key.columns):
            continue
        linked |= set(key.columns)
        size = parents[key.parent]
        if not size:
            if any(column.not_null for column in columns):
                raise StallcheckError(
                    f"cannot generate rows for {table.name}: {', '.join(key.columns)} must point to a row of "
                    f"{key.parent}, which is still empty. Insert both in a file of your own and pass it with --seed."
                )
            continue
        alias = f"parent_{position}"
        number = numbers.get(key.columns[0]) or random_number(position, size)
        names = sql.SQL(", ").join(map(sql.Identifier, key.parent_columns))
        joins.append(
            sql.SQL("JOIN (SELECT {}, row_number() OVER () - 1 AS n FROM {}) AS {} ON {}.n = {} % {}").format(
                names, sql.SQL(key.parent), sql.SQL(alias), sql.SQL(alias), sql.SQL(number), sql.Literal(size)
            )
        )
        targets += map(sql.Identifier, key.columns)
        values += [sql.SQL("{}.{}").format(sql.SQL(alias), sql.Identifier(name)) for name in key.parent_columns]
    for position, column in enumerate(table.columns):
        if column.supplied or column.name in linked:
            continue
        number = numbers.get(column.name) or usual_number(column, position + 100, rows)
        value = value_for(column, number)
        if value is None and column.not_null:
            raise StallcheckError(
                f"cannot generate rows for {table.name}: column {column.name} has type {column.type}. "
                "Insert them in a file of your own and pass it with --seed."
            )
        if value is not None:
            targets.append(sql.Identifier(column.name))
            values.append(value)
    return sql.SQL("INSERT INTO {} {} SELECT {} FROM generate_series(1::bigint, {}) AS i {}").format(
        sql.SQL(table.name),
        sql.SQL("({})").format(sql.SQL(", ").join(targets)) if targets else sql.SQL(""),
        sql.SQL(", ").join(values),
        sql.Literal(rows),
        sql.SQL(" ").join(joins),
    )


def distinct_numbers(table: Table, parents: dict[str, int]) -> dict[str, str]:
    numbers: dict[str, str] = {}
    by_column = {name: key for key in table.foreign_keys for name in key.columns}
    columns = {column.name: column for column in table.columns}
    for key in table.unique_keys:
        members = {name: by_column.get(name) or columns[name] for name in key}
        roomy = [name for name, member in members.items() if room(member, parents) is None]
        if roomy:
            numbers.setdefault(roomy[0], "i")
            continue
        stride = 1
        for name, member in members.items():
            group = member.columns if isinstance(member, ForeignKey) else [name]
            if group[0] in numbers:
                continue
            numbers |= dict.fromkeys(group, f"((i - 1) / {stride})")
            stride *= room(member, parents) or 1
    return numbers


def room(member: Column | ForeignKey, parents: dict[str, int]) -> int | None:
    if isinstance(member, ForeignKey):
        return parents[member.parent]
    if member.supplied:
        return None
    if member.labels:
        return len(member.labels)
    length = text_length(member.type)
    if length and length < 16:
        return 16**length
    return {"boolean": 2, "smallint": 32767}.get(member.type)


def random_number(salt: int, bound: int) -> str:
    return f"abs(hashint8extended(i, {salt}) % {bound})"


def usual_number(column: Column, salt: int, rows: int) -> str:
    if column.labels or column.type == "boolean":
        return random_number(salt, 1000)
    if column.type == "bigint":
        return f"(1 + {random_number(salt, rows)})"
    if re.match(r"smallint|integer|numeric|real|double", column.type):
        return f"(1 + {random_number(salt, 100)})"
    return "i"


def text_length(type_: str) -> int | None:
    match = re.match(r"character(?: varying)?\((\d+)\)", type_)
    return int(match[1]) if match else None


def value_for(column: Column, number: str) -> sql.Composable | None:
    if column.type.endswith("[]"):
        element = Column(column.name, column.type[:-2], True, False, False, column.labels)
        value = value_for(element, number)
        return value and sql.SQL("ARRAY[{}]").format(value)
    if column.labels:
        labels = sql.SQL(", ").join(map(sql.Literal, column.labels))
        return sql.SQL("(ARRAY[{}]::{}[])[1 + {} % {}]").format(
            labels, sql.SQL(column.type), sql.SQL(number), sql.Literal(len(column.labels))
        )
    length = text_length(column.type)
    if length and length < 16:
        return sql.SQL(f"lpad(to_hex({number} % {16**length}), {length}, '0')")
    kind = re.sub(r"\(.*?\)", "", column.type)
    templates = {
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
    if kind not in templates:
        return None
    value = templates[kind].format(number)
    return sql.SQL(f"left({value}, {length})" if length and length < 32 else value)
