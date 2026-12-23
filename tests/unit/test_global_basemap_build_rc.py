"""Exit codes of scripts/global_basemap_build.py (stage 25, AC-18, AC-19). No Docker."""

import argparse
import importlib.util
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "global_basemap_build.py"


@pytest.fixture(scope="module")
def gb():
    spec = importlib.util.spec_from_file_location("global_basemap_build_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(SCRIPT.parent))
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("codes", "stopped", "expected"),
    [
        pytest.param([0, 0], False, 0, id="all-ok"),
        pytest.param([0, 3], False, 3, id="incomplete-worker"),
        pytest.param([0, 3], True, 3, id="incomplete-worker-stopped"),
        pytest.param([0, 0], True, 3, id="stopped-only"),
        pytest.param([1, 3], True, 1, id="real-error-beats-incomplete"),
        pytest.param([1, 3], False, 1, id="real-error-beats-incomplete-no-stop"),
        pytest.param([3, 125], False, 125, id="largest-real-error"),
        pytest.param([], False, 0, id="no-workers"),
    ],
)
def test_combine_rc_codes_and_stop_returns_expected(gb, codes, stopped, expected):
    """AC-18: any code outside {0, 3} beats 'incomplete'; among them the largest."""
    assert gb.combine_rc(codes, stopped) == expected


class FakeProc:
    def __init__(self, code: int) -> None:
        self.code = code

    def wait(self) -> int:
        return self.code


def run_tile(gb, monkeypatch, tmp_path, codes, *, stop: bool):
    it = iter(codes)
    monkeypatch.setattr(gb.subprocess, "Popen", lambda *a, **k: FakeProc(next(it)))
    monkeypatch.setattr(gb, "bands_for", lambda z, bbox: [0, 1])
    if stop:
        (tmp_path / gb.STOP_NAME).write_text("", encoding="utf-8")
    ns = argparse.Namespace(
        z=3, bbox=None, themis=False, workers=len(codes), quads=None, root=tmp_path, out_dir="out"
    )
    return gb.cmd_tile(ns)


@pytest.mark.parametrize(
    ("codes", "stop", "expected_rc", "incomplete"),
    [
        pytest.param([1, 3], True, 1, True, id="worker-error-and-stop"),
        pytest.param([0, 0], True, 3, True, id="stop-appeared"),
        pytest.param([0, 0], False, 0, False, id="clean"),
    ],
)
def test_cmd_tile_worker_codes_and_stop_returns_rc_and_message(
    gb, monkeypatch, tmp_path, capsys, codes, stop, expected_rc, incomplete
):
    """AC-19: a real worker error is not hidden by 'incomplete'; INCOMPLETE is printed on STOP."""
    rc = run_tile(gb, monkeypatch, tmp_path, codes, stop=stop)

    assert rc == expected_rc
    assert ("INCOMPLETE" in capsys.readouterr().out) is incomplete
