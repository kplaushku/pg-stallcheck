from pglast import ast
from pglast.enums import AlterTableType as Alter
from pglast.enums import ConstrType, ObjectType

from .sql import Statement

MANUAL = "https://www.postgresql.org/docs/current/"

CONCURRENTLY = (
    "Use CREATE INDEX CONCURRENTLY, outside a transaction.",
    "sql-createindex.html#SQL-CREATEINDEX-CONCURRENTLY",
)
DROP_CONCURRENTLY = ("Use DROP INDEX CONCURRENTLY, outside a transaction.", "sql-dropindex.html")
REINDEX_CONCURRENTLY = (
    "Use REINDEX ... CONCURRENTLY, outside a transaction.",
    "sql-reindex.html#SQL-REINDEX-CONCURRENTLY",
)
NOT_VALID = (
    "Use ADD CONSTRAINT ... NOT VALID, then VALIDATE CONSTRAINT in a separate transaction.",
    "sql-altertable.html#SQL-ALTERTABLE-DESC-VALIDATE-CONSTRAINT",
)
USING_INDEX = (
    "Use CREATE UNIQUE INDEX CONCURRENTLY, then ADD CONSTRAINT ... USING INDEX.",
    "sql-altertable.html#SQL-ALTERTABLE-DESC-ADD-TABLE-CONSTRAINT-USING-INDEX",
)
CHECK_FIRST = (
    "Add CHECK (column IS NOT NULL) NOT VALID, validate it in a separate transaction, then SET NOT NULL and drop it.",
    "sql-altertable.html#SQL-ALTERTABLE-DESC-SET-DROP-NOT-NULL",
)
NEW_COLUMN = (
    "Add a nullable column without a default, keep it in sync with a trigger, fill it in batches, then switch to it.",
    "sql-altertable.html#SQL-ALTERTABLE-NOTES",
)
BATCHES = ("Change a few thousand rows per transaction.", "explicit-locking.html#LOCKING-ROWS")
OWN_TRANSACTION = (
    "The lock is held until the transaction ends. Commit right after this statement or move it to the end.",
    "explicit-locking.html#LOCKING-TABLES",
)
TIMEOUT = (
    "Set lock_timeout below the budget and run the migration again when it is cancelled.",
    "runtime-config-client.html#GUC-LOCK-TIMEOUT",
)

BY_COMMAND = {
    Alter.AT_AlterColumnType: NEW_COLUMN,
    Alter.AT_AddColumn: NEW_COLUMN,
    Alter.AT_SetNotNull: CHECK_FIRST,
}
BY_CONSTRAINT = {
    ConstrType.CONSTR_FOREIGN: NOT_VALID,
    ConstrType.CONSTR_CHECK: NOT_VALID,
    ConstrType.CONSTR_NOTNULL: NOT_VALID,
    ConstrType.CONSTR_UNIQUE: USING_INDEX,
    ConstrType.CONSTR_PRIMARY: USING_INDEX,
}


def safer_form(statement: Statement, held_by_transaction: bool) -> tuple[str, str] | None:
    return OWN_TRANSACTION if held_by_transaction else form_for(statement.node)


def form_for(node: ast.Node) -> tuple[str, str] | None:
    match node:
        case ast.IndexStmt(concurrent=False):
            return CONCURRENTLY
        case ast.DropStmt(removeType=ObjectType.OBJECT_INDEX, concurrent=False):
            return DROP_CONCURRENTLY
        case ast.ReindexStmt(params=None):
            return REINDEX_CONCURRENTLY
        case ast.UpdateStmt() | ast.DeleteStmt():
            return BATCHES
        case ast.AlterTableStmt(cmds=commands):
            for command in commands:
                match command.def_:
                    case ast.Constraint(skip_validation=False, indexname=None, contype=kind) if kind in BY_CONSTRAINT:
                        return BY_CONSTRAINT[kind]
                if command.subtype in BY_COMMAND:
                    return BY_COMMAND[command.subtype]
    return None
