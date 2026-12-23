"""Architecture rules from the project code rules, enforced by parsing imports with ast.

The app modules are never imported: only their source text is parsed.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

APP_DIR = Path(__file__).resolve().parents[2] / "app"
ROOT = APP_DIR.parent

# Frozen current violations: "rule" -> {relative posix file -> set of imported modules}.
# The list may only shrink: a new violation fails, and so does an entry that no longer applies.
# AC-31: no entries for the "api" and "services" rules remain.
KNOWN_EXCEPTIONS: dict[str, dict[str, set[str]]] = {}

# Exceptions that are decided by the owner and stay. A new entry needs an edit of
# ALLOWED_PERMANENT_FILES below as well (AC-31).
PERMANENT_EXCEPTIONS: dict[str, dict[str, set[str]]] = {
    "httpx": {
        # owner decision 2026-12-17: Telegram alerts are not an upstream source
        "app/services/alerts.py": {"httpx"},
    },
}

# Explicit list of files allowed in PERMANENT_EXCEPTIONS.
ALLOWED_PERMANENT_FILES = {"app/services/alerts.py"}

# rule -> (path prefix, forbidden module prefixes)
LAYER_FORBIDDEN: dict[str, tuple[str, tuple[str, ...]]] = {
    "sources": ("app/sources/", ("app.api", "app.services", "app.repositories")),
    "repositories": ("app/repositories/", ("app.api", "app.services")),
    "api": ("app/api/", ("app.repositories", "app.db.models", "app.sources")),
    "services": ("app/services/", ("app.api",)),
}

ENV_NAMES = {"environ", "getenv", "getenvb"}


def imported_modules(source: str) -> set[str]:
    """Return absolute module names imported anywhere in the source (also nested)."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.add(node.module)
            # "from app.db import models" imports app.db.models
            found.update(f"{node.module}.{alias.name}" for alias in node.names)
    return found


def _matches(module: str, prefix: str) -> bool:
    return module == prefix or module.startswith(prefix + ".")


def find_layer_violations(rel_path: str, source: str, rule: str) -> set[str]:
    """Return forbidden modules imported by a file governed by the layer rule."""
    path_prefix, forbidden = LAYER_FORBIDDEN[rule]
    if not rel_path.startswith(path_prefix):
        return set()
    bad = {m for m in imported_modules(source) if any(_matches(m, f) for f in forbidden)}
    # keep the shortest module: "from app.repositories import x" -> app.repositories only
    return {m for m in bad if not any(o != m and _matches(m, o) for o in bad)}


def find_httpx_violations(rel_path: str, source: str) -> set[str]:
    if rel_path == "app/sources/http.py":
        return set()
    return {"httpx"} if any(_matches(m, "httpx") for m in imported_modules(source)) else set()


def find_environ_violations(rel_path: str, source: str) -> list[str]:
    """Return os.environ / os.getenv usages (attribute access or from-import)."""
    if rel_path == "app/core/config.py":
        return []
    hits: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Attribute) and node.attr in ENV_NAMES:
            if isinstance(node.value, ast.Name) and node.value.id == "os":
                hits.append(f"os.{node.attr}")
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module == "os":
            hits.extend(f"os.{a.name}" for a in node.names if a.name in ENV_NAMES)
    return hits


def _app_files() -> list[tuple[str, str]]:
    return [
        (path.relative_to(ROOT).as_posix(), path.read_text(encoding="utf-8"))
        for path in sorted(APP_DIR.rglob("*.py"))
    ]


def _fmt(items: dict[str, list[str]]) -> str:
    return "; ".join(f"{f} -> {', '.join(m)}" for f, m in items.items())


def _check_exceptions(rule: str, actual: dict[str, set[str]]) -> None:
    known: dict[str, set[str]] = {}
    for table in (KNOWN_EXCEPTIONS, PERMANENT_EXCEPTIONS):
        for f, m in table.get(rule, {}).items():
            known[f] = known.get(f, set()) | m
    new = {f: sorted(m - known.get(f, set())) for f, m in actual.items() if m - known.get(f, set())}
    assert not new, "new architecture violations (file -> modules): " + _fmt(new)
    stale = {
        f: sorted(m - actual.get(f, set())) for f, m in known.items() if m - actual.get(f, set())
    }
    assert not stale, "exceptions no longer needed, remove them from the exception tables: " + _fmt(
        stale
    )


def test_known_exceptions_have_no_api_or_services_entries():
    """AC-31: the api and services rules are clean, no frozen exceptions."""
    assert "api" not in KNOWN_EXCEPTIONS
    assert "services" not in KNOWN_EXCEPTIONS
    assert not any(KNOWN_EXCEPTIONS.values())


def test_permanent_exceptions_list_only_allowed_files():
    """AC-31: a new permanent exception requires editing this test."""
    files = {f for table in PERMANENT_EXCEPTIONS.values() for f in table}
    assert files == ALLOWED_PERMANENT_FILES
    assert PERMANENT_EXCEPTIONS["httpx"] == {"app/services/alerts.py": {"httpx"}}


def test_app_files_found_sanity():
    assert len(_app_files()) > 20


def test_httpx_only_in_shared_client_except_known():
    actual = {}
    for rel, src in _app_files():
        bad = find_httpx_violations(rel, src)
        if bad:
            actual[rel] = bad
    _check_exceptions("httpx", actual)


def test_os_environ_only_in_settings_module():
    bad = [
        f"{rel} -> {hit}" for rel, src in _app_files() for hit in find_environ_violations(rel, src)
    ]
    assert not bad, "environment access outside app/core/config.py: " + "; ".join(bad)


@pytest.mark.parametrize("rule", sorted(LAYER_FORBIDDEN), ids=sorted(LAYER_FORBIDDEN))
def test_layer_direction_has_no_new_violations(rule):
    actual = {}
    for rel, src in _app_files():
        bad = find_layer_violations(rel, src, rule)
        if bad:
            actual[rel] = bad
    _check_exceptions(rule, actual)


def _httpx(p, s):
    return find_httpx_violations(p, s)


def _layer(rule):
    return lambda p, s: find_layer_violations(p, s, rule)


def _env(p, s):
    return sorted(find_environ_violations(p, s))


@pytest.mark.parametrize(
    ("checker", "path", "source", "expected"),
    [
        pytest.param(_httpx, "app/api/x.py", "import httpx\n", {"httpx"}, id="httpx-import-in-api"),
        pytest.param(
            _httpx,
            "app/api/x.py",
            "def f():\n    from httpx import AsyncClient\n",
            {"httpx"},
            id="httpx-nested-from",
        ),
        pytest.param(
            _httpx, "app/sources/http.py", "import httpx\n", set(), id="httpx-allowed-in-client"
        ),
        pytest.param(
            _layer("api"),
            "app/api/x.py",
            "from app.repositories import photos\n",
            {"app.repositories"},
            id="api-imports-repository",
        ),
        pytest.param(
            _layer("api"),
            "app/api/x.py",
            "from app.db import models\n",
            {"app.db.models"},
            id="api-imports-models-via-from",
        ),
        pytest.param(
            _layer("api"),
            "app/api/x.py",
            "from app.db.session import get_session\n",
            set(),
            id="api-session-allowed",
        ),
        pytest.param(
            _layer("services"),
            "app/services/x.py",
            "import app.api.deps\n",
            {"app.api.deps"},
            id="service-imports-api",
        ),
        pytest.param(
            _layer("sources"),
            "app/sources/x.py",
            "from app.services import v2\n",
            {"app.services"},
            id="source-imports-service",
        ),
        pytest.param(
            _layer("repositories"),
            "app/repositories/x.py",
            "from app.api import deps\n",
            {"app.api"},
            id="repository-imports-api",
        ),
        pytest.param(
            _env,
            "app/api/x.py",
            "import os\nx = os.environ['A']\ny = os.getenv('B')\n",
            ["os.environ", "os.getenv"],
            id="os-attribute",
        ),
        pytest.param(
            _env, "app/api/x.py", "from os import getenv\n", ["os.getenv"], id="os-from-import"
        ),
        pytest.param(
            _env,
            "app/core/config.py",
            "import os\nx = os.environ\n",
            [],
            id="environ-allowed-in-config",
        ),
    ],
)
def test_checker_flags_synthetic_source(checker, path, source, expected):
    assert checker(path, source) == expected
