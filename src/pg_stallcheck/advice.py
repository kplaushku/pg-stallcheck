from pglast import ast
from pglast.enums import AlterTableType as Alter
from pglast.enums import ConstrType, ObjectType

from .sql import Statement

MANUAL = "https://www.postgresql.org/docs/current/"

CONCURRENTLY = (
    "CREATE INDEX CONCURRENTLY, outside a transaction. It takes longer and lets writes through.",
    "sql-createindex.html#SQL-CREATEINDEX-CONCURRENTLY",
)
DROP_CONCURRENTLY = ("DROP INDEX CONCURRENTLY, outside a transaction.", "sql-dropindex.html")
REINDEX_CONCURRENTLY = ("REINDEX ... CONCURRENTLY, outside a transaction.", "sql-reindex.html#SQL-REINDEX-CONCURRENTLY")
NOT_VALID = (
    "ADD CONSTRAINT ... NOT VALID, commit, then VALIDATE CONSTRAINT, which reads the table without blocking writes.",
    "sql-altertable.html#SQL-ALTERTABLE-DESC-VALIDATE-CONSTRAINT",
)
USING_INDEX = (
    "CREATE UNIQUE INDEX CONCURRENTLY, then ADD CONSTRAINT ... USING INDEX, which only has to adopt it.",
    "sql-altertable.html#SQL-ALTERTABLE-DESC-ADD-TABLE-CONSTRAINT-USING-INDEX",
)
CHECK_FIRST = (
    "ADD CONSTRAINT ... CHECK (column IS NOT NULL) NOT VALID, commit, VALIDATE CONSTRAINT, then SET NOT NULL, which "
    "skips the scan because of the valid check. Drop the check afterwards.",
    "sql-altertable.html#SQL-ALTERTABLE-DESC-SET-DROP-NOT-NULL",
)
NEW_COLUMN = (
    "Add a nullable column without a default, which rewrites nothing. Fill it in batches while a trigger keeps new "
    "rows in step, then switch to it.",
    "sql-altertable.html#SQL-ALTERTABLE-NOTES",
)
BATCHES = (
    "Change a few thousand rows per transaction, so that no row stays locked for long.",
    "explicit-locking.html#LOCKING-ROWS",
)
OWN_TRANSACTION = (
    "The lock outlives the statement because its transaction goes on. Commit right after it, or take the lock last.",
    "explicit-locking.html#LOCKING-TABLES",
)
TIMEOUT = (
    "SET lock_timeout below the budget before the statement, and run the migration again when it gives up.",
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


def safer(statement: Statement, outlived: bool) -> tuple[str, str] | None:
    return OWN_TRANSACTION if outlived else rule(statement.node)


def rule(node: ast.Node) -> tuple[str, str] | None:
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
