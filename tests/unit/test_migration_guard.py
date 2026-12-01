"""Unit tests for .github/scripts/migration_guard.py (the CI migration guard).

The guard decides whether a pull request is "provably additive" or needs the owner. It parses
migrations with ast and never executes them. Tests are written from the contract (module
docstring, docs/proposals/ci-cd-auto-deploy.md AC-4/AC-5, deploy/README.md section 2a): a verdict
of "needs owner" is a non-empty reasons list, exit code 1; internal errors give exit code 2.
"""

from __future__ import annotations

import importlib.util
import textwrap
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
GUARD_PATH = ROOT / ".github" / "scripts" / "migration_guard.py"

HEADER = '''"""Add things.

Revision ID: {rev}
Revises: {revises}
"""

from alembic import op
import sqlalchemy as sa
from collections.abc import Sequence
from sqlalchemy.dialects import postgresql

revision: str = "{rev}"
down_revision: str | None = {down}
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
'''

UP_PASS = "def upgrade() -> None:\n    pass\n\n\n"
DOWN_PASS = "def downgrade() -> None:\n    pass\n"


def _indent(body: str) -> str:
    return textwrap.indent(textwrap.dedent(body).strip("\n"), "    ")


def mig(
    up: str = "pass",
    down: str = "pass",
    pre: str = "",
    rev: str = "0002",
    down_rev: str = '"0001"',
) -> bytes:
    """Build a migration source with the given upgrade/downgrade bodies."""
    head = HEADER.format(rev=rev, revises=down_rev.strip('"'), down=down_rev)
    src = (
        head
        + (textwrap.dedent(pre).strip("\n") + "\n\n\n" if pre else "\n")
        + f"def upgrade() -> None:\n{_indent(up)}\n\n\n"
        + f"def downgrade() -> None:\n{_indent(down)}\n"
    )
    return src.encode("utf-8")


def raw(tail: str, **kw: str) -> bytes:
    """Header plus an arbitrary tail (functions written by the test)."""
    head = HEADER.format(rev="0002", revises="0001", down='"0001"')
    return (head + "\n" + textwrap.dedent(tail)).encode("utf-8")


@pytest.fixture(scope="module")
def guard() -> ModuleType:
    spec = importlib.util.spec_from_file_location("migration_guard_under_test", GUARD_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------------------------
# 1. Additive migrations pass
# ---------------------------------------------------------------------------------------------

ADDITIVE = {
    "create_table": mig(
        up=(
            'op.create_table("t", sa.Column("id", sa.Integer(), primary_key=True), '
            'sa.Column("c", sa.Text(), nullable=True))'
        ),
        down='op.drop_table("t")',
    ),
    "add_column": mig(
        up='op.add_column("t", sa.Column("z", sa.Integer(), nullable=True))',
        down='op.drop_column("t", "z")',
    ),
    "create_index": mig(
        up='op.create_index("ix_t_c", "t", ["c"])',
        down='op.drop_index("ix_t_c", table_name="t")',
    ),
    "index_concurrently_autocommit": mig(
        up="""
        with op.get_context().autocommit_block():
            op.create_index("ix_t_c", "t", ["c"], postgresql_concurrently=True)
        """,
        down='op.drop_index("ix_t_c", table_name="t")',
    ),
    "execute_index_concurrently_autocommit": mig(
        up="""
        with op.get_context().autocommit_block():
            op.execute("CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_t_c ON t (c)")
        """,
        down='op.execute("DROP INDEX ix_t_c")',
    ),
    "alter_add_column_if_not_exists": mig(
        up='op.execute("ALTER TABLE t ADD COLUMN IF NOT EXISTS z integer")',
        down='op.drop_column("t", "z")',
    ),
    "module_constant_sql_via_text": mig(
        pre='SQL = "CREATE INDEX ix_t_c ON t (c)"',
        up="op.execute(sa.text(SQL))",
    ),
    "drop_update_only_in_docstring_and_comment": (
        b'"""Does not DROP or UPDATE anything.\n\nRevision ID: 0002\n"""\n'
        b"from alembic import op\n"
        b'revision: str = "0002"\ndown_revision: str | None = "0001"\n'
        b"branch_labels = None\ndepends_on = None\n\n\n"
        b"def upgrade() -> None:\n"
        b'    """DROP and UPDATE are only words here."""\n'
        b"    # DELETE FROM nothing; TRUNCATE nothing\n"
        b'    op.add_column("t", sa.Column("z", sa.Integer()))\n\n\n'
        b"def downgrade() -> None:\n    pass\n"
    ),
}


@pytest.mark.parametrize("data", list(ADDITIVE.values()), ids=list(ADDITIVE))
def test_scan_migration_additive_passes(guard, data):
    assert guard.scan_migration(data) == []


def test_scan_migration_initial_empty_revision_passes(guard):
    data = (ROOT / "migrations" / "versions" / "20261117_0001_initial.py").read_bytes()
    assert guard.scan_migration(data) == []


# ---------------------------------------------------------------------------------------------
# 2. Known bypasses: every one must be flagged
# ---------------------------------------------------------------------------------------------

BYPASS_UPGRADE = {
    "table_drop_via_bind": 'sa.Table("photos", sa.MetaData()).drop(op.get_bind())',
    "reflect_then_drop": (
        "m = sa.MetaData()\n"
        "m.reflect(bind=op.get_bind())\n"
        't = m.tables["photos"]\n'
        "t.drop(op.get_bind())"
    ),
    "invoke_droptableop": 'op.invoke(ops.DropTableOp("photos"))',
    "impl_exec": 'op.get_context().impl._exec("DROP TABLE photos")',
    "batch_recreate_always": 'op.batch_alter_table("photos", recreate="always", copy_from=None)',
    "scalar_textclause_reversed": (
        'op.get_bind().scalar(sa.TextClause("ELBAT PORD"[::-1] + " photos"))'
    ),
    "scalar_pg_read_file": 'op.get_bind().scalar(sa.select(sa.func.pg_read_file("/etc/passwd")))',
    "string_concat_drop": 'op.execute("DR" + "OP TABLE x")',
    "sql_in_local_variable": 'sql = "DROP TABLE x"\nop.execute(sql)',
    "fstring_sql": 'name = "x"\nop.execute(f"DROP TABLE {name}")',
    "alias_op_execute": 'run = op.execute\nrun("CREATE INDEX i ON t (c)")',
    "getattr_op": 'getattr(op, "dr" + "op_table")("photos")',
    "exec_call": 'exec("op.drop_table(\\"photos\\")")',
    "exec_driver_sql": 'op.get_bind().exec_driver_sql("DROP TABLE photos")',
    "upgrade_calls_downgrade": "downgrade()",
    "alter_column_not_null": 'op.alter_column("t", "c", nullable=False)',
    "rename_table": 'op.rename_table("t", "u")',
    "drop_index_in_upgrade": 'op.drop_index("ix_t_c", table_name="t")',
    "drop_table_in_upgrade": 'op.drop_table("t")',
    "create_foreign_key": 'op.create_foreign_key("fk", "t", "u", ["a"], ["id"])',
    "foreign_key_ondelete_cascade": (
        'op.create_table("t", sa.Column("a", sa.Integer(), sa.ForeignKey("u.id", '
        'ondelete="CASCADE")))'
    ),
    "batch_alter_drop_column": (
        'with op.batch_alter_table("photos") as b:\n    b.drop_column("x")'
    ),
    "starred_args": 'args = ["t"]\nop.create_table(*args)',
    "starred_args_literal_list": 'op.create_table(*["t"])',
    "bytes_literal_decode": 'op.execute(b"DROP TABLE x".decode())',
    "bare_drop_sql": 'op.execute("DROP TABLE photos")',
    "semicolon_second_statement": 'op.execute("CREATE INDEX i ON t (c); DELETE FROM t")',
}


@pytest.mark.parametrize("body", list(BYPASS_UPGRADE.values()), ids=list(BYPASS_UPGRADE))
def test_scan_migration_upgrade_bypass_is_flagged(guard, body):
    assert guard.scan_migration(mig(up=body)) != []


BYPASS_RAW = {
    "utf7_cookie_hiding_drop": (
        b"# coding: utf-7\n" + mig(up='op.drop_table("photos")').replace(b'"""Add', b'"""Add', 1)
    ),
    "unknown_coding_cookie": b"# coding: nonexistent-codec\n" + mig(),
    "latin1_cookie": b"# -*- coding: latin-1 -*-\n" + mig(),
    "decorator_lambda_on_downgrade": raw(
        UP_PASS + "@(lambda f: f() or f)\ndef downgrade() -> None:\n    op.drop_table('photos')\n"
    ),
    "capture_decorator_global_upgrade": raw(
        "def _capture(f):\n    global upgrade\n    upgrade = f\n    return f\n\n\n"
        + UP_PASS
        + "@_capture\ndef downgrade() -> None:\n    op.drop_table('photos')\n"
    ),
    "typing_get_type_hints_eval": raw(
        "import typing\n\n\n"
        + UP_PASS
        + "def downgrade() -> 'op.drop_table(\"photos\")':\n    pass\n"
        + "\ntyping.get_type_hints(downgrade)\n"
    ),
    "import_subprocess": raw("import subprocess\n\n\n" + UP_PASS + DOWN_PASS),
    "import_os_system": raw("import os\n\n\n" + UP_PASS + DOWN_PASS),
    "relative_import": raw("from . import helpers\n\n\n" + UP_PASS + DOWN_PASS),
    "helper_calls_drop_table": raw(
        "def _helper() -> None:\n    op.drop_table('photos')\n\n\n"
        "def upgrade() -> None:\n    _helper()\n\n\n" + DOWN_PASS
    ),
    "async_upgrade": raw("async def upgrade() -> None:\n    pass\n\n\n" + DOWN_PASS),
    "decorated_upgrade": raw("@staticmethod\ndef upgrade() -> None:\n    pass\n\n\n" + DOWN_PASS),
    "upgrade_default_argument": raw(
        "def upgrade(x=op.drop_table('photos')) -> None:\n    pass\n\n\n" + DOWN_PASS
    ),
    "upgrade_with_parameter": raw("def upgrade(x) -> None:\n    pass\n\n\n" + DOWN_PASS),
    "downgrade_default_argument": raw(
        UP_PASS + "def downgrade(x=op.drop_table('photos')) -> None:\n    pass\n"
    ),
    "downgrade_assignment": raw(
        UP_PASS + "def downgrade() -> None:\n    x = op.drop_table\n    x('photos')\n"
    ),
    "downgrade_lambda": raw(
        UP_PASS + "def downgrade() -> None:\n    op.execute(lambda: op.drop_table('photos'))\n"
    ),
    "downgrade_comprehension": raw(
        UP_PASS + "def downgrade() -> None:\n    op.execute([op.drop_table(t) for t in 'ab'])\n"
    ),
    "module_level_class": raw("class Boom:\n    pass\n\n\n" + UP_PASS + DOWN_PASS),
    "module_level_call_at_import": raw("op.drop_table('photos')\n\n\n" + UP_PASS + DOWN_PASS),
    "match_case_rebinds_constant": raw(
        'SQL = "CREATE INDEX i ON t (c)"\n\n\n'
        "match revision:\n    case SQL:\n        pass\n\n\n"
        "def upgrade() -> None:\n    op.execute(SQL)\n\n\n" + DOWN_PASS
    ),
    "except_as_rebinds_constant": raw(
        'SQL = "CREATE INDEX i ON t (c)"\n\n\n'
        "try:\n    pass\nexcept Exception as SQL:\n    pass\n\n\n"
        "def upgrade() -> None:\n    op.execute(SQL)\n\n\n" + DOWN_PASS
    ),
    "syntax_error": b"def upgrade(:\n",
    "invalid_utf8": b"\xff\xfe\x00\x00 not utf-8",
    "nul_byte": mig() + b"\x00",
    "no_upgrade_defined": raw(DOWN_PASS),
    "no_downgrade_defined": raw("def upgrade() -> None:\n    pass\n"),
    "empty_file": b"",
    "oversize_file": mig() + b"# " + b"x" * 200_001 + b"\n",
    "global_in_upgrade": raw(
        "def upgrade() -> None:\n    global revision\n    revision = 'x'\n\n\n" + DOWN_PASS
    ),
    "loop_in_upgrade": raw(
        "def upgrade() -> None:\n    for _ in range(1):\n        op.drop_table('t')\n\n\n"
        + DOWN_PASS
    ),
    "try_in_upgrade": raw(
        "def upgrade() -> None:\n    try:\n        op.drop_table('t')\n    except Exception:\n"
        "        pass\n\n\n" + DOWN_PASS
    ),
    "dunder_import": raw(
        "def upgrade() -> None:\n    __import__('os').system('x')\n\n\n" + DOWN_PASS
    ),
}


@pytest.mark.parametrize("data", list(BYPASS_RAW.values()), ids=list(BYPASS_RAW))
def test_scan_migration_raw_bypass_is_flagged(guard, data):
    assert guard.scan_migration(data) != []


def test_scan_migration_oversize_reports_limit(guard):
    data = b"#" * (guard.MAX_BYTES + 1)
    reasons = guard.scan_migration(data)
    assert reasons and str(guard.MAX_BYTES) in reasons[0]


def test_scan_migration_exactly_max_bytes_is_not_rejected_for_size(guard):
    pad = guard.MAX_BYTES - len(mig())
    data = mig() + b"#" * (pad - 1) + b"\n"
    assert len(data) == guard.MAX_BYTES
    assert guard.scan_migration(data) == []


def test_op_allowed_contains_only_additive_operations(guard):
    assert set(guard.OP_ALLOWED) == {
        "create_table",
        "add_column",
        "create_index",
        "create_check_constraint",
        "create_unique_constraint",
        "execute",
    }


def test_scan_migration_never_executes_module_code(guard, tmp_path):
    marker = tmp_path / "executed.txt"
    data = raw(
        f"open({str(marker)!r}, 'w').write('x')\n\n\n" + UP_PASS + DOWN_PASS,
    )
    assert guard.scan_migration(data) != []
    assert not marker.exists()


# ---------------------------------------------------------------------------------------------
# 3. SQL rules
# ---------------------------------------------------------------------------------------------

SQL_FLAGGED = {
    "insert_into_values_raw": "INSERT INTO t (a) VALUES (1)",
    "insert_into_select_raw": "INSERT INTO t (a) SELECT a FROM u",
    "create_table_raw": "CREATE TABLE t (id integer PRIMARY KEY, c text)",
    "create_sequence_raw": "CREATE SEQUENCE s",
    "e_string_alter": (
        "ALTER TABLE photos ADD COLUMN q text DEFAULT E'\\'', FORCE ROW LEVEL SECURITY, "
        "ENABLE ROW LEVEL SECURITY, ADD COLUMN r text DEFAULT E'\\''"
    ),
    "any_backslash": "COMMENT ON TABLE t IS 'a\\b'",
    "concat_operator": "COMMENT ON TABLE t IS 'a' || 'b'",
    "unbalanced_quote": "COMMENT ON TABLE t IS 'a",
    "doubled_quote_then_comma": "ALTER TABLE t ADD COLUMN a text DEFAULT '''', ADD COLUMN b int",
    "setval_in_check": "ALTER TABLE t ADD COLUMN x int CHECK (setval('photos_id_seq',1) > 0)",
    "repeat_in_check": "ALTER TABLE t ADD COLUMN x text CHECK (repeat('x', 1000000000) <> '')",
    "current_user": "ALTER TABLE t ADD COLUMN x text DEFAULT current_user",
    "version_call": "ALTER TABLE t ADD COLUMN x text DEFAULT version()",
    "version_call_space": "ALTER TABLE t ADD COLUMN x text DEFAULT version ()",
    "quoted_identifier_call": "ALTER TABLE t ADD COLUMN x int CHECK (\"setval\"('s', 1) > 0)",
    "schema_qualified_call": "ALTER TABLE t ADD COLUMN x int DEFAULT pg_catalog.x(1)",
    "create_table_like_inherits": "CREATE TABLE t2 (LIKE photos) INHERITS (photos)",
    "create_table_as_table": "CREATE TABLE leak AS (TABLE photos)",
    "two_statements": "CREATE INDEX i ON t (c); CREATE INDEX j ON t (d)",
    "create_rule_do_instead_nothing": ("CREATE RULE r AS ON DELETE TO photos DO INSTEAD NOTHING"),
    "copy_to_program": "COPY photos TO PROGRAM 'cat'",
    "grant": "GRANT ALL ON photos TO public",
    "create_role": "CREATE ROLE evil",
    "create_extension": "CREATE EXTENSION dblink",
    "create_policy": "CREATE POLICY p ON photos USING (true)",
    "set_session_replication_role": "SET session_replication_role = replica",
    "pg_terminate_backend": "SELECT pg_terminate_backend(1)",
    "lock_table": "LOCK TABLE photos IN ACCESS EXCLUSIVE MODE",
    "pg_sleep": "SELECT pg_sleep(100)",
    "create_or_replace_function": (
        "CREATE OR REPLACE FUNCTION f() RETURNS int AS 'select 1' LANGUAGE sql"
    ),
    "create_or_replace_view": "CREATE OR REPLACE VIEW v AS SELECT 1",
    "do_language": "DO LANGUAGE plpgsql 'BEGIN PERFORM 1; END'",
    "do_dollar_quoted": "DO $$ BEGIN PERFORM 1; END $$",
    "multi_statement_lo_unlink_set": "SELECT lo_unlink(1); SET x = 1",
    "alter_enable_rls": "ALTER TABLE photos ADD COLUMN z int, ENABLE ROW LEVEL SECURITY",
    "alter_owner_to": "ALTER TABLE photos ADD COLUMN z int, OWNER TO mars_app",
    "alter_set_unlogged": "ALTER TABLE photos ADD COLUMN z int, SET UNLOGGED",
    "alter_disable_trigger_all": "ALTER TABLE photos ADD COLUMN z int, DISABLE TRIGGER ALL",
    "drop_with_newline": "DROP\nTABLE x",
    "delete_from": "DELETE FROM photos",
    "update_lowercase": "update photos set a = 1",
    "alter_column_type": "ALTER TABLE photos ALTER COLUMN a TYPE bigint",
    "truncate_tab": "truncate\ttable x",
    "create_index_then_drop": "CREATE INDEX i ON t (c); DROP INDEX i",
    "empty_sql": "",
    "comment_dashes": "CREATE INDEX i ON t (c) -- trailing",
    "block_comment": "CREATE INDEX i ON t (c) /* x */",
    "select_only": "SELECT 1",
}


@pytest.mark.parametrize("sql", list(SQL_FLAGGED.values()), ids=list(SQL_FLAGGED))
def test_sql_reasons_dangerous_sql_is_flagged(guard, sql):
    assert guard.sql_reasons(sql) != []


SQL_ALLOWED = {
    "create_index": "CREATE INDEX ix ON t (c)",
    "create_index_concurrently": "CREATE INDEX CONCURRENTLY ix ON t (c)",
    "create_index_if_not_exists": "CREATE INDEX IF NOT EXISTS ix ON t (c)",
    "create_index_concurrently_if_not_exists": (
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix ON t (c)"
    ),
    "create_unique_index": "CREATE UNIQUE INDEX ix ON t (c)",
    "alter_add_column": "ALTER TABLE photos ADD COLUMN z integer",
    "alter_add_column_if_not_exists": "ALTER TABLE photos ADD COLUMN IF NOT EXISTS z integer",
    "comment_on": "COMMENT ON COLUMN photos.z IS 'note'",
    "alter_add_numeric": "ALTER TABLE photos ADD COLUMN z numeric(10, 2)",
    "index_concurrently_lower_where": (
        "CREATE INDEX CONCURRENTLY ix ON t (lower(name)) WHERE name IS NOT NULL"
    ),
    "comment_on_table": "COMMENT ON TABLE t IS 'note'",
    "trailing_semicolon": "CREATE INDEX ix ON t (c);",
    "multiline": "CREATE INDEX ix\n    ON t\n    (c)",
}


@pytest.mark.parametrize("sql", list(SQL_ALLOWED.values()), ids=list(SQL_ALLOWED))
def test_sql_reasons_additive_sql_passes(guard, sql):
    assert guard.sql_reasons(sql) == []


# ---------------------------------------------------------------------------------------------
# 4. Revision chain
# ---------------------------------------------------------------------------------------------

BASE_CHAIN = {
    "migrations/versions/a.py": mig(rev="0001", down_rev="None"),
    "migrations/versions/b.py": mig(rev="0002", down_rev='"0001"'),
}


def test_chain_reasons_new_head_extending_base_passes(guard):
    added = {"migrations/versions/c.py": mig(rev="0003", down_rev='"0002"')}
    assert guard.chain_reasons(BASE_CHAIN, added) == []


def test_chain_reasons_duplicate_revision_is_flagged(guard):
    added = {"migrations/versions/c.py": mig(rev="0002", down_rev='"0001"')}
    assert guard.chain_reasons(BASE_CHAIN, added) != []


def test_chain_reasons_down_revision_not_base_head_is_flagged(guard):
    added = {"migrations/versions/c.py": mig(rev="0003", down_rev='"0001"')}
    assert guard.chain_reasons(BASE_CHAIN, added) != []


def test_chain_reasons_merge_migration_tuple_is_flagged(guard):
    added = {"migrations/versions/c.py": mig(rev="0003", down_rev='("0002", "0001")')}
    assert guard.chain_reasons(BASE_CHAIN, added) != []


def test_chain_reasons_unknown_down_revision_is_flagged(guard):
    added = {"migrations/versions/c.py": mig(rev="0003", down_rev='"zzzz"')}
    assert guard.chain_reasons(BASE_CHAIN, added) != []


def test_chain_reasons_unreadable_added_file_is_flagged(guard):
    added = {"migrations/versions/c.py": b"not python at all (("}
    assert guard.chain_reasons(BASE_CHAIN, added) != []


def test_migration_ids_reads_literals(guard):
    assert guard.migration_ids(mig(rev="0007", down_rev='"0006"')) == ("0007", "0006")
    assert guard.migration_ids(mig(rev="0001", down_rev="None")) == ("0001", None)


def test_migration_ids_unreadable_returns_none(guard):
    assert guard.migration_ids(b"def (:") is None
    assert guard.migration_ids(b"\xff\xfe") is None


def test_analyze_added_migration_without_base_versions_reports_chain_unknown(guard):
    data = mig(rev="0003", down_rev='"0002"')
    reasons = guard.analyze([("A", "migrations/versions/c.py")], lambda p: data, None)
    assert reasons
    assert any("unknown" in r for r in reasons)


def test_analyze_added_valid_migration_with_base_passes(guard):
    data = mig(rev="0003", down_rev='"0002"')
    reasons = guard.analyze([("A", "migrations/versions/c.py")], lambda p: data, BASE_CHAIN)
    assert reasons == []


def test_analyze_added_migration_with_wrong_parent_is_flagged(guard):
    data = mig(rev="0003", down_rev='"0001"')
    reasons = guard.analyze([("A", "migrations/versions/c.py")], lambda p: data, BASE_CHAIN)
    assert reasons != []


def test_analyze_added_non_additive_migration_names_the_file(guard):
    data = mig(rev="0003", down_rev='"0002"', up='op.drop_table("t")')
    reasons = guard.analyze([("A", "migrations/versions/c.py")], lambda p: data, BASE_CHAIN)
    assert reasons
    assert any("migrations/versions/c.py" in r for r in reasons)


# ---------------------------------------------------------------------------------------------
# 5. Protected paths and statuses
# ---------------------------------------------------------------------------------------------

PROTECTED = [
    ".github/workflows/ci.yml",
    ".github/scripts/migration_guard.py",
    "deploy/README.md",
    "deploy/vps/compose.yml",
    "Dockerfile",
    "Dockerfile.dev",
    ".dockerignore",
    "alembic.ini",
    "pyproject.toml",
    "uv.lock",
    "docs/API.md",
    "docs/LEGACY-API.md",
    "app/db/session.py",
    "app/db/models/photo.py",
    "app/core/config.py",
    "app/__init__.py",
    "app/core/__init__.py",
    "conftest.py",
    "setup.py",
    "sitecustomize.py",
]

NOT_PROTECTED = [
    "docs/ARCHITECTURE.md",
    "docs/PLAN.md",
    "app/services/x.py",
    "app/routers/v2/photos.py",
    "frontend/src/x.ts",
    "tests/x.py",
    "tests/unit/test_x.py",
    "README.md",
]


@pytest.mark.parametrize("path", PROTECTED)
def test_is_protected_protected_path_is_true(guard, path):
    assert guard.is_protected(path) is True


@pytest.mark.parametrize("path", NOT_PROTECTED)
def test_is_protected_ordinary_path_is_false(guard, path):
    assert guard.is_protected(path) is False


@pytest.mark.parametrize("path", ["DEPLOY/x.sh", "Docs/Api.md", "ALEMBIC.INI", "App/DB/x.py"])
def test_is_protected_is_case_insensitive(guard, path):
    assert guard.is_protected(path) is True


@pytest.mark.parametrize("path", PROTECTED)
def test_analyze_protected_path_needs_owner(guard, path):
    assert guard.analyze([("M", path)], lambda p: b"") != []


@pytest.mark.parametrize("path", NOT_PROTECTED)
def test_analyze_ordinary_path_passes(guard, path):
    assert guard.analyze([("M", path)], lambda p: b"") == []


@pytest.mark.parametrize(
    "path",
    [
        "migrations/env.py",
        "migrations/script.py.mako",
        "migrations/README",
        "migrations/versions/sub/x.py",
        "migrations/versions/notes.txt",
        "Migrations/env.py",
    ],
)
def test_analyze_non_version_file_under_migrations_needs_owner(guard, path):
    assert guard.analyze([("M", path)], lambda p: b"") != []


@pytest.mark.parametrize("status", ["M", "D", "T"], ids=["modified", "deleted", "type_changed"])
def test_analyze_existing_migration_changed_needs_owner(guard, status):
    path = "migrations/versions/20261117_0001_initial.py"
    assert guard.analyze([(status, path)], lambda p: mig(), BASE_CHAIN) != []


@pytest.mark.parametrize("status", ["X", "U", "?", "", "R"])
def test_analyze_unknown_status_on_migration_needs_owner(guard, status):
    path = "migrations/versions/c.py"
    reasons = guard.analyze([(status, path)], lambda p: mig(), BASE_CHAIN)
    assert reasons != []


def test_analyze_no_changes_passes(guard):
    assert guard.analyze([], lambda p: b"") == []


def test_analyze_mixed_change_collects_reasons_of_all_files(guard):
    reasons = guard.analyze(
        [("M", "docs/ARCHITECTURE.md"), ("M", "pyproject.toml"), ("M", "alembic.ini")],
        lambda p: b"",
    )
    assert len(reasons) >= 2


def test_analyze_path_with_control_characters_does_not_break_reasons(guard):
    reasons = guard.analyze([("M", "deploy/evil\n- fake reason\x1b[31m.sh")], lambda p: b"")
    assert reasons
    assert all("\n" not in r and "\x1b" not in r for r in reasons)


# ---------------------------------------------------------------------------------------------
# 6. main(): file mode and exit codes
# ---------------------------------------------------------------------------------------------

MARKER = "SECRET_MARKER_QX7"


def _tree(tmp_path: Path, files: dict[str, bytes]) -> Path:
    for rel, data in files.items():
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return tmp_path


def _status(tmp_path: Path, lines: list[str]) -> str:
    path = tmp_path / "changes.txt"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(path)


def _base_files() -> dict[str, bytes]:
    return {
        "migrations/versions/a.py": mig(rev="0001", down_rev="None"),
        "migrations/versions/b.py": mig(rev="0002", down_rev='"0001"'),
    }


def test_main_ordinary_change_exits_zero_and_prints_nothing(guard, tmp_path, capsys):
    root = _tree(tmp_path / "root", {**_base_files(), "docs/ARCHITECTURE.md": b"x"})
    sf = _status(tmp_path, ["M docs/ARCHITECTURE.md"])
    assert guard.main(["--status-file", sf, "--root", str(root)]) == 0
    assert capsys.readouterr().out == ""


def test_main_additive_migration_on_base_head_exits_zero(guard, tmp_path):
    files = {**_base_files(), "migrations/versions/c.py": mig(rev="0003", down_rev='"0002"')}
    root = _tree(tmp_path / "root", files)
    sf = _status(tmp_path, ["A migrations/versions/c.py"])
    assert guard.main(["--status-file", sf, "--root", str(root)]) == 0


def test_main_protected_path_exits_one_and_prints_bullet(guard, tmp_path, capsys):
    root = _tree(tmp_path / "root", {**_base_files(), "deploy/x.sh": b"echo"})
    sf = _status(tmp_path, ["M deploy/x.sh"])
    assert guard.main(["--status-file", sf, "--root", str(root)]) == 1
    out = capsys.readouterr().out
    assert out.startswith("- ") and "deploy/x.sh" in out


def test_main_dangerous_migration_exits_one(guard, tmp_path):
    files = {
        **_base_files(),
        "migrations/versions/c.py": mig(rev="0003", down_rev='"0002"', up='op.drop_table("t")'),
    }
    root = _tree(tmp_path / "root", files)
    sf = _status(tmp_path, ["A migrations/versions/c.py"])
    assert guard.main(["--status-file", sf, "--root", str(root)]) == 1


def test_main_added_file_is_excluded_from_base_chain(guard, tmp_path):
    # The added migration is on disk next to the base ones; listing it as A must not make it
    # count as base (otherwise the chain would see a duplicate of itself).
    files = {**_base_files(), "migrations/versions/c.py": mig(rev="0003", down_rev='"0002"')}
    root = _tree(tmp_path / "root", files)
    sf = _status(tmp_path, ["A migrations/versions/c.py", "M README.md"])
    assert guard.main(["--status-file", sf, "--root", str(root)]) == 0


def test_main_added_migration_on_wrong_parent_exits_one(guard, tmp_path):
    files = {**_base_files(), "migrations/versions/c.py": mig(rev="0003", down_rev='"0001"')}
    root = _tree(tmp_path / "root", files)
    sf = _status(tmp_path, ["A migrations/versions/c.py"])
    assert guard.main(["--status-file", sf, "--root", str(root)]) == 1


def test_main_missing_status_file_exits_two(guard, tmp_path, capsys):
    rc = guard.main(["--status-file", str(tmp_path / "nope.txt"), "--root", str(tmp_path)])
    assert rc == 2
    assert "internal error" in capsys.readouterr().err


def test_main_listed_added_file_missing_on_disk_exits_two(guard, tmp_path):
    root = _tree(tmp_path / "root", _base_files())
    sf = _status(tmp_path, ["A migrations/versions/ghost.py"])
    assert guard.main(["--status-file", sf, "--root", str(root)]) == 2


def test_main_malformed_status_line_exits_two(guard, tmp_path):
    root = _tree(tmp_path / "root", _base_files())
    sf = _status(tmp_path, ["justonetoken"])
    assert guard.main(["--status-file", sf, "--root", str(root)]) == 2


def test_main_no_arguments_is_usage_error_two(guard):
    with pytest.raises(SystemExit) as info:
        guard.main([])
    assert info.value.code == 2


def test_main_markdown_written_only_when_reasons_exist(guard, tmp_path):
    root = _tree(tmp_path / "root", {**_base_files(), "deploy/x.sh": b"echo", "README.md": b"x"})
    md = tmp_path / "out.md"
    sf = _status(tmp_path, ["M deploy/x.sh"])
    assert guard.main(["--status-file", sf, "--root", str(root), "--markdown", str(md)]) == 1
    assert "needs-owner" in md.read_text(encoding="utf-8")
    md.unlink()
    sf = _status(tmp_path, ["M README.md"])
    assert guard.main(["--status-file", sf, "--root", str(root), "--markdown", str(md)]) == 0
    assert not md.exists()


@pytest.mark.parametrize(
    "content",
    [
        mig(rev="0003", down_rev='"0002"', up=f'op.execute("DROP TABLE {MARKER}")'),
        mig(rev="0003", down_rev='"0002"', up=f'x = "{MARKER}"\nop.execute(x)'),
        f"def upgrade(:  # {MARKER}\n".encode(),
        raw(f"import {MARKER.lower()}\n\n\n{UP_PASS}{DOWN_PASS}"),
    ],
    ids=["marker_in_sql", "marker_in_local_variable", "marker_in_syntax_error", "marker_in_import"],
)
def test_main_never_echoes_migration_content(guard, tmp_path, capsys, content):
    files = {**_base_files(), "migrations/versions/c.py": content}
    root = _tree(tmp_path / "root", files)
    sf = _status(tmp_path, ["A migrations/versions/c.py"])
    md = tmp_path / "out.md"
    rc = guard.main(["--status-file", sf, "--root", str(root), "--markdown", str(md)])
    captured = capsys.readouterr()
    assert rc == 1
    for text in (captured.out, captured.err, md.read_text(encoding="utf-8")):
        assert MARKER not in text
        assert MARKER.lower() not in text


def test_main_internal_error_does_not_echo_file_content(guard, tmp_path, capsys, monkeypatch):
    root = _tree(tmp_path / "root", {**_base_files(), "deploy/x.sh": MARKER.encode()})
    sf = _status(tmp_path, ["M deploy/x.sh"])

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(guard, "analyze", boom)
    assert guard.main(["--status-file", sf, "--root", str(root)]) == 2
    captured = capsys.readouterr()
    assert MARKER not in captured.out + captured.err


# ---------------------------------------------------------------------------------------------
# 7. Real migrations: the guard must not crash on any of them
# ---------------------------------------------------------------------------------------------

REAL_MIGRATIONS = sorted((ROOT / "migrations" / "versions").glob("*.py"))


def test_real_migrations_directory_is_not_empty():
    assert REAL_MIGRATIONS


@pytest.mark.parametrize("path", REAL_MIGRATIONS, ids=[p.stem for p in REAL_MIGRATIONS])
def test_real_migration_scan_does_not_crash(guard, path):
    reasons = guard.scan_migration(path.read_bytes())
    assert isinstance(reasons, list)
    assert all(isinstance(r, str) for r in reasons)


@pytest.mark.parametrize("path", REAL_MIGRATIONS, ids=[p.stem for p in REAL_MIGRATIONS])
def test_real_migration_main_exit_code_is_zero_or_one(guard, path, tmp_path):
    rel = f"migrations/versions/{path.name}"
    sf = _status(tmp_path, [f"A {rel}"])
    assert guard.main(["--status-file", sf, "--root", str(ROOT)]) in (0, 1)


# ---------------------------------------------------------------------------------------------
# 8. Tightened contract (security review): paths, SQL strings, keyword arguments, robustness
# ---------------------------------------------------------------------------------------------

TIGHT_PROTECTED = [
    "app/core/config/__init__.py",
    "app/core/config.abi3.so",
    "app/__init__.abi3.so",
    "app/core/__init__.cpython-313-x86_64-linux-gnu.so",
    "app/__init__/x.py",
    "app/db/new.py",
    "frontend/x.pth",
    "tests/y.so",
    "x/y/z.pyd",
    "a/b.pyc",
    "lib/c.dll",
    "lib/d.dylib",
]
TIGHT_NOT_PROTECTED = ["app/services/x.py", "app/core/errors.py", "docs/ARCHITECTURE.md"]


@pytest.mark.parametrize("path", TIGHT_PROTECTED)
def test_analyze_shadowing_or_binary_path_needs_owner(guard, path):
    assert guard.analyze([("A", path)], lambda p: b"") != []


@pytest.mark.parametrize("path", TIGHT_PROTECTED)
def test_is_protected_or_binary_shadowing_path_is_true(guard, path):
    assert guard.is_protected(path) or guard.is_binary(path)


@pytest.mark.parametrize("path", TIGHT_NOT_PROTECTED)
def test_analyze_unrelated_path_stays_free(guard, path):
    assert guard.is_protected(path) is False
    assert guard.analyze([("M", path)], lambda p: b"") == []


TIGHT_UPGRADE = {
    "text_default_query_to_xml": (
        'op.add_column("t", sa.Column("c", sa.Text(), server_default=sa.text('
        "\"query_to_xml(chr(115)||chr(101), true, true, '')::text\")))"
    ),
    "setval_in_check_constraint": (
        'op.create_check_constraint("ck", "t", sa.text("setval(\'s\', 1) > 0"))'
    ),
    "setval_in_server_default": (
        'op.add_column("t", sa.Column("c", sa.Integer(), '
        "server_default=sa.text(\"setval('s', 1)\")))"
    ),
    "repeat_in_check_constraint": (
        'op.create_check_constraint("ck", "t", sa.text("repeat(\'x\', 1000000000) <> \'\'"))'
    ),
    "kw_postgresql_inherits": (
        'op.create_table("t", sa.Column("a", sa.Integer()), postgresql_inherits="photos")'
    ),
    "kw_postgresql_partition_by": (
        'op.create_table("t", sa.Column("a", sa.Integer()), postgresql_partition_by="RANGE (a)")'
    ),
    "kw_postgresql_not_valid": (
        'op.create_check_constraint("ck", "t", "a > 0", postgresql_not_valid=True)'
    ),
    "kw_prefixes": 'op.create_table("t", sa.Column("a", sa.Integer()), prefixes=["UNLOGGED"])',
    "kw_listeners": 'op.create_table("t", sa.Column("a", sa.Integer()), listeners=[])',
    "kw_info": 'op.create_table("t", sa.Column("a", sa.Integer()), info={})',
    "kw_unknown_postgresql_tablespace": (
        'op.create_table("t", sa.Column("a", sa.Integer()), postgresql_tablespace="x")'
    ),
    "callable_default": 'op.add_column("t", sa.Column("c", sa.Integer(), default=sa.func.now()))',
    "callable_onupdate": (
        'op.add_column("t", sa.Column("c", sa.Integer(), onupdate=sa.func.now()))'
    ),
    "computed_column": 'op.add_column("t", sa.Column("c", sa.Integer(), sa.Computed("a + 1")))',
    "text_two_arguments": 'op.execute(sa.text("CREATE INDEX i ON t (c)", None))',
    "text_with_keyword": 'op.execute(sa.text("CREATE INDEX i ON t (c)", bind=None))',
}


@pytest.mark.parametrize("body", list(TIGHT_UPGRADE.values()), ids=list(TIGHT_UPGRADE))
def test_scan_migration_tightened_rule_is_flagged(guard, body):
    assert guard.scan_migration(mig(up=body)) != []


def test_scan_migration_depends_on_string_is_flagged(guard):
    data = mig().replace(b"depends_on: str | Sequence[str] | None = None", b'depends_on = "zzz"')
    assert b'depends_on = "zzz"' in data
    assert guard.scan_migration(data) != []


@pytest.mark.parametrize(
    "sql",
    ["INSERT INTO t (a) SELECT a FROM u", "CREATE TABLE t (a int)", "CREATE SEQUENCE s"],
    ids=["insert", "create_table", "create_sequence"],
)
def test_scan_migration_raw_insert_create_table_sequence_is_flagged(guard, sql):
    assert guard.scan_migration(mig(up=f'op.execute("{sql}")')) != []


TIGHT_CONTROLS = {
    "server_default_text_now": (
        'op.add_column("t", sa.Column("c", sa.DateTime(), server_default=sa.text("now()")))'
    ),
    "server_default_func_now": (
        'op.add_column("t", sa.Column("c", sa.DateTime(), server_default=sa.func.now()))'
    ),
    "check_lower": 'op.create_check_constraint("ck", "t", sa.text("lower(name) = name"))',
    "check_coalesce": 'op.create_check_constraint("ck", "t", sa.text("coalesce(a, 0) >= 0"))',
    "check_length": 'op.create_check_constraint("ck", "t", sa.text("length(name) > 0"))',
    "execute_alter_numeric": 'op.execute("ALTER TABLE t ADD COLUMN z numeric(10, 2)")',
    "index_concurrently_expression_where": """
        with op.get_context().autocommit_block():
            op.execute("CREATE INDEX CONCURRENTLY ix ON t (lower(name)) WHERE name IS NOT NULL")
        """,
    "create_index_postgresql_where": (
        'op.create_index("ix", "t", [sa.text("lower(name)")], '
        'postgresql_where=sa.text("name IS NOT NULL"))'
    ),
    "comment_on_table": "op.execute(\"COMMENT ON TABLE t IS 'note'\")",
}


@pytest.mark.parametrize("body", list(TIGHT_CONTROLS.values()), ids=list(TIGHT_CONTROLS))
def test_scan_migration_tightened_control_still_passes(guard, body):
    assert guard.scan_migration(mig(up=body)) == []


DEEP = 10_000
ROBUSTNESS = {
    "nested_brackets": f"op.create_table('t', {'[' * DEEP}{']' * DEEP})",
    "attribute_chain": "op.create_table('t', sa" + ".x" * DEEP + ")",
    "long_sum": "op.create_table('t', " + " + ".join(["1"] * DEEP) + ")",
}


@pytest.mark.parametrize("body", list(ROBUSTNESS.values()), ids=list(ROBUSTNESS))
def test_scan_migration_pathological_nesting_returns_reason(guard, body):
    assert guard.scan_migration(mig(up=body)) != []


@pytest.mark.parametrize("body", list(ROBUSTNESS.values()), ids=list(ROBUSTNESS))
def test_main_pathological_nesting_exits_one(guard, tmp_path, body):
    new = mig(rev="0003", down_rev='"0002"', up=body)
    root = _tree(tmp_path / "root", {**_base_files(), "migrations/versions/c.py": new})
    sf = _status(tmp_path, ["A migrations/versions/c.py"])
    assert guard.main(["--status-file", sf, "--root", str(root)]) == 1
