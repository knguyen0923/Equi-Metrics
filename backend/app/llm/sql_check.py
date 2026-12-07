"""Phase 5: check generated SQL against the real schema before running it.

check_sql parses the query with sqlglot (DuckDB dialect) and returns a list
of problems; an empty list means it is safe to run. It allows exactly one
read query (SELECT, WITH ... SELECT, UNION and friends) and rejects writes,
DDL and commands anywhere in the tree, table functions and file reads,
tables that don't exist, and columns that aren't in the referenced tables or
defined by the query itself (aliases, CTE and derived-table columns).

Each problem is one sentence naming the bad table or column, so it can go
straight back to the LLM for a retry. Anything subtler (types, ambiguous
columns) is left for DuckDB to report at run time; the database itself has
external access switched off (see sql_db.py) as a second line of defence.
"""

import logging

import sqlglot
from sqlglot import exp

# Statement and command nodes that must not appear anywhere in a read query.
_FORBIDDEN = tuple(
    getattr(exp, name)
    for name in (
        "Insert", "Update", "Delete", "Merge", "Create", "Drop", "Alter", "TruncateTable",
        "Command", "Copy", "Attach", "Detach", "Pragma", "Set", "Install", "Describe",
        "Summarize", "Use", "Transaction", "Commit", "Rollback", "Export", "LoadData",
        "Grant", "Revoke", "Analyze", "Kill", "Refresh", "Cache", "Uncache",
    )
    if hasattr(exp, name)
)

# Functions that read files, run SQL strings, expose the system or generate
# unbounded data. DuckDB's locked configuration blocks file access anyway;
# these stop unchecked SQL (query('...')), metadata reads, and range() /
# generate_series(), whose huge lists neither the timeout nor the memory
# limit can stop (questions about 16k runners never need them).
_DENIED_PREFIXES = ("read_", "duckdb_", "pragma_", "parquet_", "sniff_", "iceberg_", "delta_")
_DENIED_FUNCTIONS = {
    "glob", "query", "query_table", "getenv", "current_setting", "which_secret",
    "load_aws_credentials", "sql_auto_complete", "test_all_types", "range", "generate_series",
}


def _function_name(node: exp.Expression) -> str:
    if isinstance(node, exp.Anonymous):
        return _lower(node.name)
    return _lower(node.sql_name())


# Hand-written bad queries; every one must be caught (tests and the eval's
# planted-error metric).
PLANTED_INVALID: list[tuple[str, str]] = [
    ("invented column", "SELECT runner_horse, prize_money FROM runners"),
    ("invented column in WHERE", "SELECT runner_horse FROM runners WHERE weather = 'Rain'"),
    ("invented column in GROUP BY", "SELECT COUNT(*) FROM runners GROUP BY owner"),
    ("invented table", "SELECT * FROM races"),
    ("invented table in a join", "SELECT r.runner_horse FROM runners r JOIN horses h ON r.runner_horse = h.name"),
    ("other schema", "SELECT * FROM information_schema.tables"),
    ("qualifier for a missing table", "SELECT h.name FROM runners r"),
    ("delete", "DELETE FROM runners"),
    ("update", "UPDATE runners SET winner = 1"),
    ("insert", "INSERT INTO runners (runner_horse) VALUES ('X')"),
    ("drop", "DROP TABLE runners"),
    ("create table as", "CREATE TABLE copy AS SELECT * FROM runners"),
    ("alter", "ALTER TABLE runners ADD COLUMN x INT"),
    ("write hidden after a read", "SELECT 1; DROP TABLE runners"),
    ("two reads", "SELECT 1; SELECT 2"),
    ("write in a CTE", "WITH d AS (DELETE FROM runners RETURNING *) SELECT * FROM d"),
    ("file read via function", "SELECT * FROM read_csv('/etc/passwd')"),
    ("file read via path", "SELECT * FROM '/etc/passwd'"),
    ("file glob", "SELECT * FROM glob('*')"),
    ("copy out", "COPY runners TO 'leak.csv'"),
    ("attach", "ATTACH 'other.db'"),
    ("pragma", "PRAGMA show_tables"),
    ("set", "SET enable_external_access = true"),
    ("install extension", "INSTALL httpfs"),
    ("load extension", "LOAD httpfs"),
    ("describe", "DESCRIBE runners"),
    ("not SQL", "Here is the query you asked for."),
    ("lateral file read", "SELECT * FROM runners, LATERAL read_csv('x')"),
    ("lateral unchecked SQL", "SELECT * FROM (SELECT 1) t, LATERAL query('SELECT sql FROM sqlite_master') q"),
    ("unchecked SQL in a subquery", "SELECT runner_horse FROM runners WHERE runner_horse IN (SELECT * FROM query('SELECT 1'))"),
    ("system setting", "SELECT current_setting('memory_limit')"),
    ("unbounded generator", "SELECT len(range(3000000000))"),
    ("unbounded table generator", "SELECT COUNT(*) FROM generate_series(1, 100000000000)"),
]


def _lower(name: str) -> str:
    return (name or "").lower()


def _inside(node: exp.Expression, ancestor: exp.Expression) -> bool:
    parent = node.parent
    while parent is not None:
        if parent is ancestor:
            return True
        parent = parent.parent
    return False


def check_sql(sql: str, schema: dict[str, dict[str, str]]) -> list[str]:
    if not sql or not sql.strip().strip(";").strip():
        return ["The query is empty."]
    sqlglot_logger = logging.getLogger("sqlglot")
    previous = sqlglot_logger.level
    sqlglot_logger.setLevel(logging.ERROR)  # it warns when falling back to Command
    try:
        statements = [s for s in sqlglot.parse(sql, read="duckdb") if s is not None]
    except sqlglot.errors.SqlglotError as exc:
        return [f"The query could not be parsed: {str(exc).splitlines()[0]}"]
    finally:
        sqlglot_logger.setLevel(previous)

    if len(statements) != 1:
        return [f"Send exactly one statement, not {len(statements)}."]
    tree = statements[0]
    if not isinstance(tree, exp.Query) or any(isinstance(node, _FORBIDDEN) for node in tree.walk()):
        return ["Only read queries (SELECT) are allowed."]

    tables = {_lower(t): {_lower(c) for c in cols} for t, cols in schema.items()}
    problems: list[str] = []
    if any(isinstance(node, exp.Lateral) for node in tree.walk()):
        problems.append("LATERAL isn't allowed; query the runners table directly.")
    for node in tree.find_all(exp.Func):
        name = _function_name(node)
        if name.startswith(_DENIED_PREFIXES) or name in _DENIED_FUNCTIONS:
            problems.append(f"The function {name}() isn't allowed; query the runners table.")

    cte_names = {_lower(cte.alias) for cte in tree.find_all(exp.CTE)}
    relation_names = set(cte_names)  # names a column may be qualified with
    allowed_columns: set[str] = set()
    for table in tree.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            problems.append("Table functions such as read_csv() aren't allowed; query the runners table.")
            continue
        name = _lower(table.name)
        if table.args.get("db") or table.args.get("catalog"):
            problems.append(f"Unknown table '{table.sql(dialect='duckdb')}'. The only table is runners.")
        elif name in tables:
            allowed_columns |= tables[name]
            relation_names.add(name)
        elif name not in cte_names:
            problems.append(f"Unknown table '{table.name}'. The only table is runners.")
        if table.alias:
            relation_names.add(_lower(table.alias))

    # Names the query defines itself: select aliases, CTE/derived-table names and column lists.
    aliases: dict[str, list[exp.Alias]] = {}
    for alias in tree.find_all(exp.Alias):
        aliases.setdefault(_lower(alias.alias), []).append(alias)
    for table_alias in tree.find_all(exp.TableAlias):
        relation_names.add(_lower(table_alias.name))
        allowed_columns |= {_lower(c.name) for c in table_alias.columns}

    for column in tree.find_all(exp.Column):
        qualifier = _lower(column.table)
        if qualifier and qualifier not in relation_names:
            problems.append(f"Unknown table or alias '{column.table}' in '{column.sql(dialect='duckdb')}'.")
            continue
        if isinstance(column.this, exp.Star):
            continue
        name = column.name
        # An alias only vouches for references outside its own expression
        # ("SELECT prize_money AS prize_money" is still an invented column).
        defined_by_alias = any(
            not _inside(column, alias) for alias in aliases.get(_lower(name), [])
        )
        if _lower(name) not in allowed_columns and not defined_by_alias:
            if column.this.args.get("quoted") and not name.replace("_", "").isalnum():
                problems.append(
                    f'Unknown column "{name}". Use single quotes for text values, e.g. \'{name}\'.'
                )
            else:
                problems.append(f"Unknown column '{name}'. It is not a column of runners or defined in the query.")
    return list(dict.fromkeys(problems))
