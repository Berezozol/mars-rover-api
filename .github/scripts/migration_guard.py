"""Decides whether a pull request may merge without the owner. A WHITELIST: fails closed.

A PR needs the owner unless every changed file is provably harmless. Reasons (any one is enough):
  * a protected path changed (CI, deploy, image, dependency pins, the code env.py imports, API
    contracts, root-level Python files: see is_protected()). The code env.py imports is matched
    by PREFIX (app/__init*, app/core/__init*, app/core/config*, everything under app/db/): a
    package directory or a compiled module shadows the .py file of the same name;
  * a compiled or auto-loaded file anywhere: .so .pyd .pyc .pth .dll .dylib;
  * an applied migration is modified, deleted or type-changed;
  * an ADDED migration is not "provably additive" (below), is larger than MAX_BYTES, has a
    non-UTF-8 coding cookie, repeats a revision, or does not extend the single head of the base;
  * anything under migrations/ that is not versions/*.py;
  * anything unexpected (unknown git status, git failure): exit code 2, the job must fail.

Provably additive migration (parsed with ast, never imported or executed; everything else needs
the owner, false positives are accepted on purpose):
  * module level: docstring, `from alembic import op`, `import sqlalchemy as sa`,
    `from collections.abc import Sequence`, `from sqlalchemy.dialects import postgresql`,
    revision / down_revision / branch_labels / depends_on (string or None), other NAME = <string,
    int, bool or None literal> constants, and plain `def upgrade()` and `def downgrade()`.
    No helpers, classes, decorators, try, with, match, global, loops;
  * upgrade(): docstring, pass, and expression statements `op.<name>(...)` with name in OP_ALLOWED
    (create_table, add_column, create_index, create_check_constraint, create_unique_constraint,
    execute), optionally inside the exact block `with op.get_context().autocommit_block():`
    (needed for CREATE INDEX CONCURRENTLY). Arguments are literals, module constants and calls of
    allow-listed sa.* / postgresql.* constructors, op.f() and sa.func.now(), recursively;
  * every string literal in upgrade() is free of SQL words that change or destroy things (see
    FRAGMENT_WORDS), `;`, `--`, `/*`, dollar quotes; and every string that can reach the database
    as SQL (execute, sa.text, CheckConstraint, server_default, index expressions, where clauses)
    has no backslash, no E'' string, no `||`, no unbalanced quote, none of SQL_EXTRA_WORDS
    (INHERITS, PARTITION, ROW LEVEL, REPLICA, DETACH, ATTACH, INHERIT, CURRENT_USER,
    SESSION_USER, AS, `(LIKE`, ...) and no call of a function outside CALL_OK (now, lower, upper,
    coalesce, length, char_length, octet_length, date_trunc, md5, abs, greatest, least, btrim,
    ltrim, rtrim and the types numeric(), varchar(), char(), timestamp(), time(), decimal(),
    bit()). A name in front of "(" counts as a call;
  * keyword arguments: no postgresql_inherits / postgresql_partition_by / postgresql_not_valid /
    prefixes / listeners / info, no other postgresql_* than postgresql_concurrently / where /
    include / using / ops; server_default and check conditions only constants, sa.text of a
    constant or sa.func.now(); default= and onupdate= only literal constants; sa.Computed is
    not allowed; depends_on must be None;
  * op.execute / sa.text passed to execute takes ONE string literal (or a module constant) with
    ONE statement of exactly these shapes: CREATE [UNIQUE] INDEX [CONCURRENTLY] [IF NOT EXISTS]
    <name> ON <table> [USING <method>] (...), ALTER TABLE <name> ADD COLUMN ... (no top-level
    comma: a single action) or COMMENT ON TABLE/COLUMN/INDEX ... IS '...'. INSERT, CREATE TABLE
    and CREATE SEQUENCE through raw SQL need the owner (op.create_table is the way); the statement
    must not contain STATEMENT_WORDS (OR REPLACE, PROGRAM, RULE, POLICY, GRANT, REVOKE, ROLE,
    EXTENSION, FUNCTION, TRIGGER, CALL, SET, COPY, DO, EXECUTE, LOCK, OWNER, DROP, DELETE, UPDATE,
    TRUNCATE, RENAME, CASCADE, SELECT, pg_*, lo_*, ...);
  * input that makes the parser fail (nesting too deep, too large) is a reason, not a crash;
  * downgrade() is not judged for what it does, but only holds op.<name>(...) expression
    statements, pass, the autocommit block, and no lambdas, comprehensions or dunder
    names; the names
    upgrade and downgrade are not referenced anywhere.

Standard library only, no network. Exit code: 0 nothing found, 1 reasons found (printed one per
line as "- <reason>", and as Markdown in --markdown FILE), 2 usage, input or internal error.

Usage (CI):   python3 -I migration_guard.py --base <sha> --head <sha> [--markdown out.md]
Usage (test): python3 -I migration_guard.py --status-file changes.txt --root DIR
  changes.txt: one change per line, "<A|M|D|T> <path>", paths relative to DIR. Migrations in
  DIR/migrations/versions that are not listed as A are treated as the base chain.

Public functions for tests: scan_migration(data), migration_ids(data), chain_reasons(base, added),
is_protected(path), is_binary(path), sql_reasons(sql), sql_string_reasons(sql),
analyze(changes, read, base_versions), main(argv).
"""

from __future__ import annotations

import argparse
import ast
import io
import re
import subprocess
import sys
import tokenize
from collections.abc import Callable, Mapping
from pathlib import Path

MAX_BYTES = 200_000
CONTRACT_FILES = {"docs/api.md", "docs/legacy-api.md"}
# KEEP IN SYNC with .github/CODEOWNERS (the same paths, the same prefixes): a path the guard
# protects but CODEOWNERS does not (or the other way round) is a hole in one of the two lines.
PROTECTED_PREFIXES = (".github/", "deploy/", "app/db/")
PROTECTED_NAMES = {
    ".dockerignore",
    "alembic.ini",
    "pyproject.toml",
    "uv.lock",
}
# migrations/env.py imports app.core.config, app.db.models and app.db.base and runs as the database
# superuser, so Python runs these on the way. They are matched by PREFIX, not by exact name: Python
# prefers a package directory (app/core/config/__init__.py) and a compiled extension module
# (app/core/config.abi3.so, app/__init__.abi3.so, app/core/__init__.cpython-313-x86_64-linux-gnu.so)
# over the .py file of the same name.
PROTECTED_STEMS = ("app/__init__", "app/core/__init__", "app/core/config")
# Compiled or auto-loaded files are never "harmless": flagged anywhere in the repository.
BINARY_SUFFIXES = (".so", ".pyd", ".pyc", ".pth", ".dll", ".dylib")
VERSIONS_RE = re.compile(r"^migrations/versions/[^/]+\.py$")

ALLOWED_IMPORTS = {
    "from alembic import op",
    "import sqlalchemy as sa",
    "from collections.abc import Sequence",
    "from sqlalchemy.dialects import postgresql",
}
META_NAMES = {"revision", "down_revision", "branch_labels", "depends_on"}
RESERVED_NAMES = {"op", "sa", "postgresql", "Sequence", "upgrade", "downgrade"}
OP_ALLOWED = {
    "create_table",
    "add_column",
    "create_index",
    "create_check_constraint",
    "create_unique_constraint",
    "execute",
}
SA_TYPES = {
    "Integer",
    "BigInteger",
    "SmallInteger",
    "Float",
    "REAL",
    "Numeric",
    "Text",
    "String",
    "Boolean",
    "Date",
    "DateTime",
    "Time",
    "Interval",
    "LargeBinary",
    "CHAR",
    "VARCHAR",
    "JSON",
    "Uuid",
}
SA_CALLS = SA_TYPES | {
    "Column",
    "ForeignKey",
    "ForeignKeyConstraint",
    "PrimaryKeyConstraint",
    "UniqueConstraint",
    "CheckConstraint",
    "Index",
    "Identity",
    "text",
    "true",
    "false",
    "null",
}
PG_TYPES = {"ARRAY", "JSONB", "JSON", "UUID", "TIMESTAMP"}

_WORDS = (
    r"PROGRAM|RULE|POLICY|GRANT|REVOKE|ROLE|EXTENSION|FUNCTION|TRIGGER|CALL|SET|COPY|DO|EXECUTE"
    r"|LOCK|OWNER|DROP|DELETE|UPDATE|TRUNCATE|RENAME|CASCADE"
)
_COMMON = (
    r"\bOR\s+REPLACE\b|\b(?:pg_|lo_)\w*|\bset_config\b|\bcurrent_setting\b|\bdblink\w*"
    r"|\$\w*\$|--|/\*"
)
# Strings inside constructor calls (names, defaults, index expressions, check conditions).
FRAGMENT_WORDS = re.compile(rf"\b(?:{_WORDS}|ALTER|SELECT)\b|{_COMMON}|;", re.IGNORECASE)
# Statements given to op.execute (ALTER is the leading keyword).
STATEMENT_WORDS = re.compile(rf"\b(?:{_WORDS}|SELECT)\b|{_COMMON}", re.IGNORECASE)
# Words that have no place in an additive statement or in a default / check expression: table
# inheritance and partitioning, row level security, replica identity, identity-revealing
# keywords, and AS (CREATE TABLE AS, generated columns). Applied to every SQL-carrying string
# except a `comment=` text.
SQL_EXTRA_WORDS = re.compile(
    r"\b(?:INHERITS|INHERIT|PARTITION|REPLICA|DETACH|ATTACH|CURRENT_USER|SESSION_USER"
    r"|CURRENT_ROLE|CURRENT_CATALOG|CURRENT_SCHEMA|AS)\b|\bROW\s+LEVEL\b|\(\s*LIKE\b",
    re.IGNORECASE,
)
# Functions and type-ish forms that may be called in SQL text (lower case). The spec list plus
# what the existing migrations need: octet_length (ck_api_keys_key_hash_length). Anything else
# followed by "(" (setval, query_to_xml, repeat, version, a table name ...) is a call that the
# owner must review. Bare keywords (current_timestamp, current_date) have no "(" and need no entry.
CALL_FUNCTIONS = {
    "now",
    "current_timestamp",
    "lower",
    "upper",
    "coalesce",
    "length",
    "char_length",
    "octet_length",
    "date_trunc",
    "md5",
    "abs",
    "greatest",
    "least",
    "btrim",
    "ltrim",
    "rtrim",
}
CALL_TYPES = {
    "numeric",
    "varchar",
    "char",
    "timestamp",
    "time",
    "decimal",
    "bit",
    "varying",
    "timestamptz",
    "interval",
}
# Keywords that are legitimately followed by a grouping parenthesis.
CALL_KEYWORDS = {
    "in",
    "and",
    "or",
    "not",
    "where",
    "using",
    "include",
    "with",
    "check",
    "default",
    "then",
    "else",
    "when",
    "any",
    "all",
}
CALL_OK = CALL_FUNCTIONS | CALL_TYPES | CALL_KEYWORDS
_CALL_RE = re.compile(r'((?:[A-Za-z_][\w$]*|"")(?:\s*\.\s*(?:[A-Za-z_][\w$]*|""))*)\s*\(')
_ESTRING_RE = re.compile(r"(?<![\w$])[eE]\s*'")
_IDENT = r'(?:[A-Za-z_][\w$]*|"[^"]+")'
_QIDENT = rf"{_IDENT}(?:\.{_IDENT})?"
# The only statement shapes accepted in op.execute (create_table goes through op.create_table).
INDEX_HEAD = re.compile(
    rf"CREATE (?:UNIQUE )?INDEX (?:CONCURRENTLY )?(?:IF NOT EXISTS )?{_IDENT} ON (?:ONLY )?"
    rf"{_QIDENT}(?: USING {_IDENT})? ?(?=\()",
    re.IGNORECASE,
)
ADD_COLUMN_HEAD = re.compile(
    rf"ALTER TABLE (?:IF EXISTS )?(?:ONLY )?{_QIDENT} ADD COLUMN (?:IF NOT EXISTS )?{_IDENT} ",
    re.IGNORECASE,
)
COMMENT_STMT = re.compile(
    rf"COMMENT ON (?:TABLE|COLUMN|INDEX) {_IDENT}(?:\.{_IDENT}){{0,2}} IS (?:'(?:[^']|'')*'|NULL)",
    re.IGNORECASE,
)
# Keyword arguments that change what a statement does beyond "add something".
DENIED_KWARGS = {
    "postgresql_inherits",
    "postgresql_partition_by",
    "postgresql_not_valid",
    "prefixes",
    "listeners",
    "info",
}
ALLOWED_PG_KWARGS = {
    "postgresql_concurrently",
    "postgresql_where",
    "postgresql_include",
    "postgresql_using",
    "postgresql_ops",
}
AUTOCOMMIT_DUMP = ast.dump(
    ast.parse("op.get_context().autocommit_block()", mode="eval").body, annotate_fields=True
)
HOSTILE_IN_DOWNGRADE = (
    ast.Lambda,
    ast.ListComp,
    ast.SetComp,
    ast.DictComp,
    ast.GeneratorExp,
    ast.Await,
    ast.Yield,
    ast.YieldFrom,
    ast.NamedExpr,
)


def _is_str(node: ast.AST | None) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _is_op_call(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "op"
    )


def _blank_literals(sql: str) -> str | None:
    """sql with the CONTENT of '...' and "..." removed (the quotes stay); None if unbalanced.

    Backslashes are rejected before this is used, so a quote is closed by the next quote of its
    kind and a doubled quote (the only escape left) just closes and reopens the literal."""
    out: list[str] = []
    quote = ""
    for ch in sql:
        if quote:
            if ch == quote:
                out.append(ch)
                quote = ""
        else:
            if ch in "'\"":
                quote = ch
            out.append(ch)
    return None if quote else "".join(out)


def _top_level_comma(sql: str) -> bool | None:
    """True if there is a comma outside quotes and parentheses; None if quotes or parentheses
    are unbalanced (the caller rejects both). A doubled quote closes and reopens the literal."""
    quote = ""
    depth = 0
    for ch in sql:
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                return None
        elif ch == "," and depth == 0:
            return True
    return None if quote or depth != 0 else False


def sql_string_reasons(sql: str, call_text: str | None = None, words: bool = True) -> list[str]:
    """Why a string that reaches the database as SQL is not plainly harmless (empty: it is).

    Rejects backslashes, E'' strings, `||`, unbalanced quotes, the SQL_EXTRA_WORDS and every
    call of a function that is not in CALL_OK. call_text: the part of sql to scan for calls (a
    statement head such as `ON photos (` looks like a call and is parsed separately)."""
    out: list[str] = []
    if "\\" in sql:
        out.append("backslash in SQL text")
    if "||" in sql:
        out.append("'||' in SQL text")
    blanked = _blank_literals(sql)
    if blanked is None:
        return [*out, "unbalanced quotes in SQL text"]
    if _ESTRING_RE.search(blanked):
        out.append("E'...' escape string in SQL text")
    if words:
        hit = SQL_EXTRA_WORDS.search(" ".join(sql.split()))
        if hit:
            out.append(f"SQL text contains {hit.group(0).upper()!r}")
    scan = blanked if call_text is None else _blank_literals(call_text)
    if scan is None:
        return [*out, "unbalanced quotes in SQL text"]
    for name in sorted({m.group(1) for m in _CALL_RE.finditer(scan)}):
        if re.sub(r"\s+", "", name).lower() not in CALL_OK:
            out.append(f"SQL text calls {name}(...) or puts a name before '('")
    return out


def sql_reasons(sql: str) -> list[str]:
    """Why a string given to op.execute is not a plain additive statement (empty: it is).

    ONE statement: CREATE [UNIQUE] INDEX [CONCURRENTLY] [IF NOT EXISTS] ..., ALTER TABLE <name>
    ADD COLUMN ... (a single action) or COMMENT ON TABLE/COLUMN/INDEX ... IS '...'."""
    out: list[str] = []
    stmt = " ".join(sql.split())
    if stmt.endswith(";"):
        stmt = stmt[:-1].rstrip()
    if not stmt:
        return ["empty SQL"]
    if ";" in stmt:
        return ["more than one SQL statement (or ';' inside the text)"]
    if COMMENT_STMT.fullmatch(stmt):
        return sql_string_reasons(stmt, words=False)
    rest: str | None = None
    if m := INDEX_HEAD.match(stmt):
        rest = stmt[m.end() :]
        if re.search(r"\bLIKE\b", stmt, re.IGNORECASE):
            out.append("LIKE in a CREATE statement")
    elif m := ADD_COLUMN_HEAD.match(stmt):
        rest = stmt[m.end() :]
    if rest is None:
        return [
            "SQL is not CREATE INDEX, ALTER TABLE ... ADD COLUMN or COMMENT ON "
            "(tables are created with op.create_table, data is the owner's)"
        ]
    words = sorted({w.group(0).upper().split()[0] for w in STATEMENT_WORDS.finditer(rest)})
    if words:
        out.append(f"SQL contains {'/'.join(words)}")
    out.extend(sql_string_reasons(stmt, call_text=rest))
    if stmt[:5].upper() == "ALTER":
        comma = _top_level_comma(rest)
        if comma is None:
            out.append("ALTER TABLE with unbalanced quotes or parentheses")
        elif comma:
            out.append("ALTER TABLE with more than one action (top-level comma)")
        if re.search(r"\bALTER\b", rest, re.IGNORECASE):
            out.append("second ALTER in one statement")
    return out


class _Checker:
    def __init__(self, tree: ast.Module) -> None:
        self.tree = tree
        self.reasons: list[str] = []
        self.consts: dict[str, object] = {}
        self.revision: object = None
        self.down_revision: object = None

    def add(self, node: ast.AST | None, text: str) -> None:
        line = getattr(node, "lineno", "?")
        if len(self.reasons) < 40:
            self.reasons.append(f"{text} at line {line}")

    # ------------------------------------------------------------------ module level
    def run(self) -> list[str]:
        upgrade = downgrade = None
        for i, node in enumerate(self.tree.body):
            if i == 0 and isinstance(node, ast.Expr) and _is_str(node.value):
                continue
            if isinstance(node, ast.Import | ast.ImportFrom):
                if ast.unparse(node) not in ALLOWED_IMPORTS or getattr(node, "level", 0):
                    self.add(node, "import outside the allowed four")
            elif isinstance(node, ast.AnnAssign):
                self._meta_or_const(node, node.target, node.value, node.annotation)
            elif isinstance(node, ast.Assign):
                if len(node.targets) == 1:
                    self._meta_or_const(node, node.targets[0], node.value, None)
                else:
                    self.add(node, "chained assignment")
            elif isinstance(node, ast.FunctionDef) and node.name in ("upgrade", "downgrade"):
                if node.name == "upgrade":
                    if upgrade is not None:
                        self.add(node, "upgrade() defined twice")
                    upgrade = node
                else:
                    if downgrade is not None:
                        self.add(node, "downgrade() defined twice")
                    downgrade = node
            else:
                self.add(node, f"module-level {type(node).__name__} is not allowed")
        if upgrade is None or downgrade is None:
            self.reasons.append("upgrade() and downgrade() must both be defined as plain def")
        if not isinstance(self.revision, str):
            self.reasons.append("revision is not a string literal")
        if not (self.down_revision is None or isinstance(self.down_revision, str)):
            self.reasons.append("down_revision is not a string literal or None (merge migration)")
        if upgrade is not None:
            self._function(upgrade, is_upgrade=True)
        if downgrade is not None:
            self._function(downgrade, is_upgrade=False)
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Name) and node.id in ("upgrade", "downgrade"):
                self.add(node, f"{node.id} referenced")
            if isinstance(node, ast.Name) and node.id.startswith("__"):
                self.add(node, "dunder name")
            if isinstance(node, ast.Attribute) and node.attr.startswith("__"):
                self.add(node, "dunder attribute")
        return self.reasons

    def _ann_ok(self, node: ast.AST) -> bool:
        if isinstance(node, ast.Name):
            return node.id in ("str", "Sequence")
        if isinstance(node, ast.Constant):
            return node.value is None
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            return self._ann_ok(node.left) and self._ann_ok(node.right)
        if isinstance(node, ast.Subscript):
            return self._ann_ok(node.value) and self._ann_ok(node.slice)
        return False

    def _meta_or_const(
        self, node: ast.AST, target: ast.expr, value: ast.expr | None, ann: ast.expr | None
    ) -> None:
        if not isinstance(target, ast.Name) or value is None:
            self.add(node, "unsupported assignment")
            return
        name = target.id
        if ann is not None and not self._ann_ok(ann):
            self.add(node, "unsupported annotation")
        if name in RESERVED_NAMES or name.startswith("__") or name in self.consts:
            self.add(node, f"assignment to reserved or repeated name {name!r}")
            return
        if isinstance(value, ast.Constant) and (
            value.value is None or isinstance(value.value, str | int | bool)
        ):
            self.consts[name] = value.value
            if name == "depends_on" and value.value is not None:
                self.add(node, "depends_on must be None (a dependency needs the owner)")
            if name == "revision":
                self.revision = value.value
            elif name == "down_revision":
                self.down_revision = value.value
        elif (
            name in META_NAMES
            and isinstance(value, ast.Tuple)
            and all(_is_str(e) for e in value.elts)
        ):
            self.consts[name] = tuple(e.value for e in value.elts)  # type: ignore[attr-defined]
            if name == "depends_on":
                self.add(node, "depends_on must be None (a dependency needs the owner)")
            if name == "down_revision":
                self.down_revision = self.consts[name]
        else:
            self.add(node, f"value of {name!r} is not a literal")

    # ------------------------------------------------------------------ functions
    def _function(self, fn: ast.FunctionDef, is_upgrade: bool) -> None:
        a = fn.args
        if (
            fn.decorator_list
            or a.posonlyargs
            or a.args
            or a.kwonlyargs
            or a.vararg
            or a.kwarg
            or a.defaults
            or a.kw_defaults
            or getattr(fn, "type_params", None)
            or not (
                fn.returns is None
                or (isinstance(fn.returns, ast.Constant) and fn.returns.value is None)
            )
        ):
            self.add(fn, f"{fn.name}() must be a plain def without decorators or parameters")
            return
        self._body(fn.body, is_upgrade, allow_with=True, first=True)

    def _body(self, body: list[ast.stmt], is_upgrade: bool, allow_with: bool, first: bool) -> None:
        for i, st in enumerate(body):
            if first and i == 0 and isinstance(st, ast.Expr) and _is_str(st.value):
                continue
            if isinstance(st, ast.Pass):
                continue
            if isinstance(st, ast.Expr) and _is_op_call(st.value):
                self._op_call(st.value, is_upgrade)  # type: ignore[arg-type]
            elif (
                isinstance(st, ast.With)
                and allow_with
                and len(st.items) == 1
                and st.items[0].optional_vars is None
                and ast.dump(st.items[0].context_expr) == AUTOCOMMIT_DUMP
            ):
                self._body(st.body, is_upgrade, allow_with=False, first=False)
            else:
                self.add(st, f"statement {type(st).__name__} is not allowed here")

    def _op_call(self, call: ast.Call, is_upgrade: bool) -> None:
        name = call.func.attr  # type: ignore[attr-defined]
        if not is_upgrade:
            for node in ast.walk(call):
                if isinstance(node, HOSTILE_IN_DOWNGRADE):
                    self.add(node, "lambda, comprehension or similar in downgrade()")
            return
        if name not in OP_ALLOWED:
            self.add(call, f"op.{name}() is not in the allow-list")
            return
        if name == "execute":
            self._execute(call)
            return
        if not call.args:
            self.add(call, f"op.{name}() without arguments")
        if name == "create_check_constraint":
            cond = call.args[2] if len(call.args) >= 3 else None
            if cond is None or not self._const_sql_or_literal(cond):
                self.add(call, "check constraint condition must be a string constant")
        self._args(call)

    def _execute(self, call: ast.Call) -> None:
        if len(call.args) != 1 or call.keywords:
            self.add(call, "op.execute() must take exactly one positional argument")
            return
        arg = call.args[0]
        if (
            isinstance(arg, ast.Call)
            and isinstance(arg.func, ast.Attribute)
            and isinstance(arg.func.value, ast.Name)
            and arg.func.value.id == "sa"
            and arg.func.attr == "text"
            and len(arg.args) == 1
            and not arg.keywords
        ):
            arg = arg.args[0]
        if isinstance(arg, ast.Name) and isinstance(self.consts.get(arg.id), str):
            sql = self.consts[arg.id]
        elif _is_str(arg):
            sql = arg.value  # type: ignore[attr-defined]
        else:
            self.add(call, "op.execute() argument is not a single string literal")
            return
        for r in sql_reasons(str(sql)):
            self.add(call, r)

    # ------------------------------------------------------------------ expressions
    def _args(self, call: ast.Call) -> None:
        for a in call.args:
            self._expr(a)
        for kw in call.keywords:
            if kw.arg is None:
                self.add(call, "**kwargs")
            elif kw.arg in DENIED_KWARGS or (
                kw.arg.startswith(("postgresql_", "dialect_")) and kw.arg not in ALLOWED_PG_KWARGS
            ):
                self.add(kw.value, f"keyword argument {kw.arg!r} is not allowed")
            elif kw.arg in ("default", "onupdate"):
                if not isinstance(kw.value, ast.Constant) or not (
                    kw.value.value is None or isinstance(kw.value.value, str | int | float | bool)
                ):
                    self.add(kw.value, f"{kw.arg}= must be a literal constant, not a callable")
                else:
                    self._expr(kw.value)
            elif kw.arg == "server_default":
                if not self._const_sql_or_literal(kw.value):
                    self.add(
                        kw.value,
                        "server_default must be a literal, sa.text('<constant>') or sa.func.now()",
                    )
                self._expr(kw.value)
            elif kw.arg == "comment":
                if _is_str(kw.value):
                    self._string(kw.value, kw.value.value, sql=False)  # type: ignore[attr-defined]
                else:
                    self.add(kw.value, "comment= must be a string literal")
            else:
                self._expr(kw.value)

    def _const_sql_or_literal(self, node: ast.expr) -> bool:
        """A literal, a module constant, sa.text(<string constant>), sa.func.now(), sa.true() ..."""
        if isinstance(node, ast.Constant):
            return node.value is None or isinstance(node.value, str | int | float | bool)
        if isinstance(node, ast.Name):
            return node.id in self.consts
        if (
            isinstance(node, ast.UnaryOp)
            and isinstance(node.op, ast.USub)
            and isinstance(node.operand, ast.Constant)
            and isinstance(node.operand.value, int | float)
        ):
            return True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            f = node.func
            if isinstance(f.value, ast.Name) and f.value.id == "sa":
                if f.attr == "text":
                    return self._text_arg_ok(node)
                return f.attr in ("true", "false", "null") and not node.args and not node.keywords
            return (
                f.attr == "now"
                and isinstance(f.value, ast.Attribute)
                and f.value.attr == "func"
                and isinstance(f.value.value, ast.Name)
                and f.value.value.id == "sa"
                and not node.args
                and not node.keywords
            )
        return False

    def _text_arg_ok(self, call: ast.Call) -> bool:
        """sa.text() takes exactly one string constant (or a string module constant)."""
        if len(call.args) != 1 or call.keywords:
            return False
        arg = call.args[0]
        return _is_str(arg) or (
            isinstance(arg, ast.Name) and isinstance(self.consts.get(arg.id), str)
        )

    def _string(self, node: ast.AST, text: str, sql: bool = True) -> None:
        """A string literal in a call: no destructive words; if it can reach the database as SQL,
        also the strict SQL rules (a `comment=` text is quoted by SQLAlchemy and exempt)."""
        hit = FRAGMENT_WORDS.search(" ".join(text.split()))
        if hit:
            self.add(node, f"string contains {hit.group(0).upper()!r}")
        if sql:
            for r in sql_string_reasons(text):
                self.add(node, r)

    def _expr(self, node: ast.expr) -> None:
        if isinstance(node, ast.Constant):
            v = node.value
            if isinstance(v, str):
                self._string(node, v)
            elif not (v is None or isinstance(v, bool | int | float)):
                self.add(node, "unsupported literal")
        elif isinstance(node, ast.Name):
            v = self.consts.get(node.id, ...)
            if v is ...:
                self.add(node, f"name {node.id!r} is not a module constant")
            elif isinstance(v, str):
                self._string(node, v)
        elif isinstance(node, ast.Tuple | ast.List):
            for e in node.elts:
                self._expr(e)
        elif (
            isinstance(node, ast.UnaryOp)
            and isinstance(node.op, ast.USub)
            and isinstance(node.operand, ast.Constant)
            and isinstance(node.operand.value, int | float)
        ):
            return
        elif isinstance(node, ast.Attribute):
            base = node.value
            if not (
                isinstance(base, ast.Name)
                and (
                    (base.id == "sa" and node.attr in SA_TYPES)
                    or (base.id == "postgresql" and node.attr in PG_TYPES)
                )
            ):
                self.add(node, "attribute is not an allowed sa./postgresql. type")
        elif isinstance(node, ast.Call):
            f = node.func
            ok = False
            if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
                ok = (
                    (f.value.id == "sa" and f.attr in SA_CALLS)
                    or (f.value.id == "postgresql" and f.attr in PG_TYPES)
                    or (f.value.id == "op" and f.attr == "f")
                )
            elif (
                isinstance(f, ast.Attribute)
                and f.attr == "now"
                and isinstance(f.value, ast.Attribute)
                and f.value.attr == "func"
                and isinstance(f.value.value, ast.Name)
                and f.value.value.id == "sa"
            ):
                ok = not node.args and not node.keywords
            if not ok:
                self.add(node, "call is not an allow-listed sa./postgresql. constructor")
                return
            if (
                isinstance(f, ast.Attribute)
                and isinstance(f.value, ast.Name)
                and f.value.id == "sa"
            ):
                if f.attr == "text" and not self._text_arg_ok(node):
                    self.add(node, "sa.text() must take exactly one string literal")
                if f.attr == "CheckConstraint":
                    cond = node.args[0] if node.args else None
                    if cond is None or not self._const_sql_or_literal(cond):
                        self.add(node, "CheckConstraint condition must be a string constant")
            self._args(node)
        else:
            self.add(node, f"expression {type(node).__name__} is not allowed")


def scan_migration(data: bytes) -> list[str]:
    """Reasons a migration file (raw bytes) is not provably additive. Empty list means it passes."""
    if len(data) > MAX_BYTES:
        return [f"larger than {MAX_BYTES} bytes"]
    try:
        encoding, _ = tokenize.detect_encoding(io.BytesIO(data).readline)
    except (SyntaxError, LookupError):
        return ["unreadable coding cookie"]
    if encoding != "utf-8":
        return [f"source encoding is {encoding}, only plain utf-8 is accepted"]
    try:
        tree = ast.parse(data.decode("utf-8"))
    except (SyntaxError, ValueError, RecursionError, MemoryError, UnicodeDecodeError) as exc:
        return [f"cannot be parsed ({type(exc).__name__})"]
    try:
        return _Checker(tree).run()
    except (RecursionError, MemoryError, ValueError):
        return ["too deeply nested or too large to analyse"]


def migration_ids(data: bytes) -> tuple[str | None, object] | None:
    """(revision, down_revision) literals of a migration, or None when they cannot be read."""
    try:
        tree = ast.parse(data.decode("utf-8"))
    except (SyntaxError, ValueError, RecursionError, MemoryError, UnicodeDecodeError):
        return None
    found: dict[str, object] = {}
    for node in tree.body:
        target = value = None
        if isinstance(node, ast.AnnAssign):
            target, value = node.target, node.value
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        if isinstance(target, ast.Name) and target.id in ("revision", "down_revision"):
            if isinstance(value, ast.Constant):
                found[target.id] = value.value
            elif isinstance(value, ast.Tuple):
                found[target.id] = tuple(getattr(e, "value", None) for e in value.elts)
    if not isinstance(found.get("revision"), str) or "down_revision" not in found:
        return None
    return found["revision"], found["down_revision"]  # type: ignore[return-value]


def chain_reasons(base: Mapping[str, bytes], added: Mapping[str, bytes]) -> list[str]:
    """The added migrations must extend the single head of the base, with unique revisions."""
    ids: dict[str, tuple[str, object]] = {}
    for path, data in [*base.items(), *added.items()]:
        got = migration_ids(data)
        if got is None:
            return [f"{_q(path)}: revision and down_revision cannot be read, chain not checked"]
        ids[path] = got  # type: ignore[assignment]
    revs = [r for r, _ in ids.values()]
    if len(set(revs)) != len(revs):
        return ["a revision id is used by two migrations"]
    if any(not (d is None or isinstance(d, str)) for _, d in ids.values()):
        return ["a merge migration (tuple down_revision) is involved"]
    downs = {d for _, d in ids.values() if d is not None}
    heads = [r for r in revs if r not in downs]
    roots = [r for r, d in ids.values() if d is None]
    out = []
    if len(heads) != 1:
        out.append(f"the chain has {len(heads)} heads: a new migration must extend the base head")
    if len(roots) != 1:
        out.append("the migration chain must have exactly one root")
    if any(d is not None and d not in revs for _, d in ids.values()):
        out.append("a migration points to a down_revision that does not exist")
    return out


def _q(path: str) -> str:
    """Path made safe for a log line and a Markdown comment."""
    return "`" + path.encode("unicode_escape").decode("ascii").replace("`", "'") + "`"


def is_binary(path: str) -> bool:
    """A compiled extension, bytecode or .pth file anywhere in the repository."""
    return path.casefold().endswith(BINARY_SUFFIXES)


def is_protected(path: str) -> bool:
    low = path.casefold()
    base = low.rsplit("/", 1)[-1]
    return (
        low.startswith(PROTECTED_PREFIXES)
        or low.startswith(PROTECTED_STEMS)
        or low in PROTECTED_NAMES
        or low in CONTRACT_FILES
        or base.startswith("dockerfile")
        or is_binary(path)
        or ("/" not in low and low.endswith(".py"))
    )


def analyze(
    changes: list[tuple[str, str]],
    read: Callable[[str], bytes],
    base_versions: Mapping[str, bytes] | None = None,
) -> list[str]:
    """changes: (status, path). read(path) returns the new file bytes. base_versions: path ->
    bytes of every migration in the base (needed when a migration is added). Returns reasons."""
    reasons: list[str] = []
    added: dict[str, bytes] = {}
    for status, path in changes:
        low = path.casefold()
        if low in CONTRACT_FILES:
            reasons.append(f"{_q(path)}: API contract changed, the owner decides")
        elif is_binary(path):
            reasons.append(
                f"{_q(path)}: compiled extension, bytecode or .pth file, the owner reviews it"
            )
        elif is_protected(path):
            reasons.append(f"{_q(path)}: protected path, the owner reviews it")
        if not low.startswith("migrations/"):
            continue
        if not VERSIONS_RE.match(path):
            reasons.append(f"{_q(path)}: migration machinery or unknown file, the owner reviews it")
            continue
        if status not in ("A", "M", "D", "T"):
            reasons.append(f"{_q(path)}: unknown change status {status!r}")
            continue
        if status in ("M", "D", "T"):
            word = {"M": "modified", "D": "deleted", "T": "type-changed"}[status]
            reasons.append(
                f"{_q(path)}: existing migration {word} (applied migrations are immutable)"
            )
        if status in ("A", "M", "T"):
            data = read(path)
            reasons.extend(f"{_q(path)}: {r}" for r in scan_migration(data))
            if status == "A":
                added[path] = data
    if added:
        if base_versions is None:
            reasons.append("the base migration chain is unknown, new migration not checked")
        else:
            reasons.extend(chain_reasons(base_versions, added))
    return reasons


def _git(*args: str) -> bytes:
    proc = subprocess.run(["git", *args], capture_output=True, check=False)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError(f"git {' '.join(args)}: {err}")
    return proc.stdout


def _git_changes(base: str, head: str) -> list[tuple[str, str]]:
    """Changed files as (status, path), NUL-separated so no path is quoted or mangled."""
    out = _git("diff", "-z", "--name-status", "--no-renames", f"{base}...{head}")
    tokens = out.decode("utf-8", "surrogateescape").split("\0")
    if tokens and tokens[-1] == "":
        tokens.pop()
    changes: list[tuple[str, str]] = []
    i = 0
    while i < len(tokens):
        status = tokens[i][:1]
        count = 2 if status in ("R", "C") else 1
        paths = tokens[i + 1 : i + 1 + count]
        if not status or len(paths) != count:
            raise ValueError("unparsable git diff output")
        if status in ("R", "C"):  # not produced with --no-renames; treat as delete plus add
            changes.append(("D", paths[0]) if status == "R" else ("A", paths[0]))
            changes.append(("A", paths[1]))
        else:
            changes.append((status, paths[0]))
        i += 1 + count
    return changes


def _git_base_versions(base: str) -> dict[str, bytes]:
    out = _git("ls-tree", "-r", "-z", "--name-only", base, "--", "migrations/versions")
    names = [n for n in out.decode("utf-8", "surrogateescape").split("\0") if n.endswith(".py")]
    return {n: _git("show", f"{base}:{n}") for n in names}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--base", help="base commit (git mode): the tip of the default branch")
    parser.add_argument("--head", help="head commit (git mode)")
    parser.add_argument("--status-file", help="list of '<A|M|D|T> <path>' lines (file mode)")
    parser.add_argument("--root", default=".", help="directory with the files (file mode)")
    parser.add_argument("--markdown", help="write the PR comment text here when reasons exist")
    args = parser.parse_args(argv)

    try:
        if args.status_file:
            root = Path(args.root)
            changes: list[tuple[str, str]] = []
            for line in Path(args.status_file).read_text(encoding="utf-8").splitlines():
                if line.strip():
                    status, path = line.split(None, 1)
                    changes.append((status.upper()[0], path.strip()))

            def read(path: str) -> bytes:
                return (root / path).read_bytes()

            listed_added = {p for s, p in changes if s == "A"}
            versions = (root / "migrations" / "versions").glob("*.py")
            base_versions = {
                f"migrations/versions/{p.name}": p.read_bytes()
                for p in versions
                if f"migrations/versions/{p.name}" not in listed_added
            }
        elif args.base and args.head:
            changes = _git_changes(args.base, args.head)

            def read(path: str) -> bytes:
                return _git("show", f"{args.head}:{path}")

            base_versions = _git_base_versions(args.base)
        else:
            parser.error("give --base and --head, or --status-file")
            return 2
        reasons = analyze(changes, read, base_versions)
    except Exception as exc:  # fail closed: any surprise is a failed check, never a pass
        print(f"migration_guard: internal error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    for reason in reasons:
        print(f"- {reason}")
    if reasons and args.markdown:
        body = "\n".join(f"- {r}" for r in reasons)
        Path(args.markdown).write_text(
            "**Label `needs-owner` set: this PR will not merge automatically.**\n\n"
            f"{body}\n\nThe owner reviews the PR and approves it as a code owner, then removes "
            "the label; the `migration-guard` check re-runs by itself and turns green when the "
            "owner's approval is on the current head commit. A new push starts the check again.\n",
            encoding="utf-8",
        )
    return 1 if reasons else 0


if __name__ == "__main__":
    sys.exit(main())
