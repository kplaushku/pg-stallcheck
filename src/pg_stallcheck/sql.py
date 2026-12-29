import re
from dataclasses import dataclass, field
from pathlib import Path

import pglast
from pglast import ast, visitors
from pglast.enums import TransactionStmtKind as Kind

from .errors import StallcheckError

SERVER_WIDE = (
    ast.AlterDatabaseSetStmt,
    ast.AlterDatabaseStmt,
    ast.AlterRoleSetStmt,
    ast.AlterRoleStmt,
    ast.AlterSystemStmt,
    ast.CreatedbStmt,
    ast.CreateRoleStmt,
    ast.CreateTableSpaceStmt,
    ast.DropdbStmt,
    ast.DropRoleStmt,
    ast.DropTableSpaceStmt,
)


@dataclass(frozen=True)
class Statement:
    file: str
    line: int
    sql: str
    node: ast.Node = field(compare=False, repr=False)

    @property
    def place(self) -> str:
        return f"{self.file}:{self.line}"

    def is_transaction(self, *kinds: Kind) -> bool:
        return isinstance(self.node, ast.TransactionStmt) and self.node.kind in kinds

    def named_relations(self) -> list[tuple[str, ...]]:
        found = []

        class Names(visitors.Visitor):
            def visit_RangeVar(self, _ancestors, node):
                found.append(tuple(filter(None, (node.schemaname, node.relname))))

        Names()(self.node)
        if isinstance(self.node, ast.DropStmt):
            found += [tuple(part.sval for part in name) for name in self.node.objects if isinstance(name, tuple)]
        return found


def read_statements(path: Path) -> list[Statement]:
    try:
        text = path.read_text()
    except (OSError, UnicodeDecodeError) as error:
        raise StallcheckError(f"cannot read {path}: {error}") from error
    text = re.sub(r"^\\(un)?restrict .*", "", text, flags=re.MULTILINE)
    try:
        parsed = pglast.parse_sql(text)
    except pglast.parser.ParseError as error:
        line = text.count("\n", 0, error.args[1] or 0) + 1
        hint = (
            " (psql commands such as \\i or \\set are not SQL and are not supported)" if "\\" in error.args[0] else ""
        )
        raise StallcheckError(f"{path}:{line}: {error.args[0]}{hint}") from error
    statements = []
    for raw in parsed:
        end = raw.stmt_location + raw.stmt_len if raw.stmt_len else len(text)
        statement = Statement(
            str(path), text.count("\n", 0, raw.stmt_location) + 1, text[raw.stmt_location : end].strip(), raw.stmt
        )
        if isinstance(raw.stmt, SERVER_WIDE):
            raise StallcheckError(
                f"{statement.place}: this statement changes the whole server, not one database. "
                "Run it by hand first and leave it out of the check."
            )
        statements.append(statement)
    return statements


def transactions(statements: list[Statement]) -> list[list[Statement]]:
    groups: list[list[Statement]] = []
    opened: Statement | None = None
    for statement in statements:
        if opened:
            groups[-1].append(statement)
        else:
            groups.append([statement])
        if statement.is_transaction(Kind.TRANS_STMT_BEGIN, Kind.TRANS_STMT_START):
            opened = opened or statement
        elif statement.is_transaction(Kind.TRANS_STMT_COMMIT, Kind.TRANS_STMT_ROLLBACK, Kind.TRANS_STMT_PREPARE):
            opened = None
    if opened:
        raise StallcheckError(f"{opened.place}: this transaction is never committed, so the server would undo it.")
    return groups
