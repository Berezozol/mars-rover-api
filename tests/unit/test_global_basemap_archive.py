"""Global basemap archive: build script <-> deploy/vps/publish-tiles.sh (stage 24).

Spec: docs/proposals/global-basemap-a.md (AC-8, AC-11, AC-14) and
docs/proposals/stage-25-whole-mars.md (AC-20). Fake tiles and work markers on tmp_path, commands
called through main(); no GDAL, no Docker, no network.
"""

import hashlib
import json
import os
import re
import sys
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import global_basemap_build as build  # noqa: E402

pytestmark = pytest.mark.unit

# Same pattern as deploy/vps/publish-tiles.sh ~line 444 (grep -E on every SHA256SUMS line).
SUMS_LINE = re.compile(r"[0-9a-f]{64} [ *][a-z]+/[0-9]+/[0-9]+/[0-9]+\.webp")
# publish-tiles.sh ~line 378/399: tiles-<ver>-<layer>-NN.tar, numbered 01..K.
PART_NAME = re.compile(r"tiles-v(\d+)-mars-(\d{2})\.tar")

VERSION = 7
TILE_BYTES = 400_000  # 3 tiles per 1 MB part (limit is checked before adding a file)

# (z, y) -> columns; all inside the grid (n_cols z0: 4,7,5,2; z2 y1: 10, y2: 15).
LAYOUT = {
    (0, 1): [0, 1, 2],
    (2, 1): [0, 1, 2, 5],
    (2, 2): [3, 4],
}


def tile_bytes(z: int, x: int, y: int) -> bytes:
    seed = hashlib.sha256(f"{z}/{x}/{y}".encode()).digest()
    return (seed * (TILE_BYTES // len(seed) + 1))[:TILE_BYTES]


def make_build(root: Path, layout: dict | None = None, out_dir: str = "out") -> set[str]:
    """Writes fake tiles and markers; returns the set of 'z/x/y.webp' paths."""
    layout = LAYOUT if layout is None else layout
    out = root / out_dir
    (out / "work").mkdir(parents=True, exist_ok=True)
    paths = set()
    for (z, y), cols in layout.items():
        (out / "work" / f"z{z}_y{y}.json").write_text(json.dumps({"cols": cols}))
        for x in cols:
            p = out / "tiles" / str(z) / str(x) / f"{y}.webp"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(tile_bytes(z, x, y))
            paths.add(f"{z}/{x}/{y}.webp")
    return paths


def run(monkeypatch: pytest.MonkeyPatch, *argv: str) -> int:
    monkeypatch.setattr(sys, "argv", ["global_basemap_build.py", *argv])
    return build.main()


def manifest_and_archive(monkeypatch: pytest.MonkeyPatch, root: Path) -> Path:
    assert run(monkeypatch, "manifest", "--root", str(root), "--version", str(VERSION)) == 0
    assert run(monkeypatch, "archive", "--root", str(root), "--part-mb", "1") == 0
    return root / "out" / "parts"


def read_parts(parts: Path) -> dict[str, dict[str, bytes]]:
    """part name -> {member name: content}."""
    res: dict[str, dict[str, bytes]] = {}
    for p in sorted(parts.glob("*.tar")):
        with tarfile.open(p) as tf:
            members = {}
            for m in tf.getmembers():
                assert m.isreg(), f"{p.name}: {m.name} is not a regular file"
                members[m.name] = tf.extractfile(m).read()
            res[p.name] = members
    return res


@pytest.fixture
def archived(tmp_path, monkeypatch):
    paths = make_build(tmp_path)
    parts = manifest_and_archive(monkeypatch, tmp_path)
    return tmp_path, parts, paths, read_parts(parts)


def test_to_ranges_consecutive_columns_merge():
    assert build.to_ranges([3, 1, 2, 7, 8, 10]) == [[1, 3], [7, 8], [10, 10]]


@pytest.mark.parametrize(
    ("cols", "want"),
    [
        ([], []),
        ([5], [[5, 5]]),
        ([2, 2, 3], [[2, 3]]),
        ([0, 2, 4], [[0, 0], [2, 2], [4, 4]]),
    ],
    ids=["empty", "single", "duplicate", "all-gaps"],
)
def test_to_ranges_edge_sets_give_expected_ranges(cols, want):
    assert build.to_ranges(cols) == want


def test_manifest_from_markers_passes_validate_and_lists_tiles(tmp_path, monkeypatch):
    make_build(tmp_path)
    assert run(monkeypatch, "manifest", "--root", str(tmp_path), "--version", str(VERSION)) == 0
    text = (tmp_path / "out" / "mars.json").read_text()
    m = json.loads(text)
    assert build.validate_manifest(m, len(text.encode()), 1000) == []
    assert m["base"] == f"v{VERSION}/mars"
    levels = {lv["z"]: lv["rows"] for lv in m["levels"]}
    assert levels[2] == {"1": [[0, 2], [5, 5]], "2": [[3, 4]]}
    assert levels[0] == {"1": [[0, 2]]}


def test_parts_are_numbered_from_01_without_gaps_and_hold_two_or_more(archived):
    _, parts, _, content = archived
    names = list(content)
    assert len(names) >= 2
    nums = []
    for n in names:
        mt = PART_NAME.fullmatch(n)
        assert mt and int(mt.group(1)) == VERSION, n
        nums.append(int(mt.group(2)))
    assert nums == list(range(1, len(names) + 1))
    assert sorted(p.name for p in parts.glob("*.tar")) == names


def test_tile_members_use_versioned_tree_paths(archived):
    _, _, paths, content = archived
    members = {n for part in content.values() for n in part}
    tiles = {n for n in members if n.endswith(".webp")}
    assert tiles == {f"tiles/v{VERSION}/mars/{p}" for p in paths}
    for part in content.values():
        for n, data in part.items():
            if n.endswith(".webp"):
                z, x, y = re.fullmatch(
                    rf"tiles/v{VERSION}/mars/(\d+)/(\d+)/(\d+)\.webp", n
                ).groups()
                assert data == tile_bytes(int(z), int(x), int(y))


def test_sums_and_description_only_in_last_part(archived):
    _, _, _, content = archived
    names = list(content)
    for n in names[:-1]:
        assert f"tiles/v{VERSION}/SHA256SUMS" not in content[n]
        assert "tiles/mars.json" not in content[n]
    assert f"tiles/v{VERSION}/SHA256SUMS" in content[names[-1]]
    assert "tiles/mars.json" in content[names[-1]]
    all_names = [n for part in content.values() for n in part]
    assert len(all_names) == len(set(all_names))  # publish-tiles.sh check_dups


def test_description_in_archive_equals_mars_json_on_disk(archived):
    root, _, _, content = archived
    last = content[list(content)[-1]]
    assert last["tiles/mars.json"] == (root / "out" / "mars.json").read_bytes()


def test_sha256sums_lines_match_publish_regex_and_sums_are_right(archived):
    _, _, paths, content = archived
    last = content[list(content)[-1]]
    raw = last[f"tiles/v{VERSION}/SHA256SUMS"]
    assert b"\r" not in raw and raw.endswith(b"\n")
    lines = raw.decode().splitlines()
    assert lines
    listed = []
    for line in lines:
        assert SUMS_LINE.fullmatch(line), line
        digest, rel = line.split("  ", 1)
        listed.append(rel)
        member = f"tiles/v{VERSION}/{rel}"
        data = next(part[member] for part in content.values() if member in part)
        assert hashlib.sha256(data).hexdigest() == digest
    assert len(listed) == len(set(listed))
    assert set(listed) == {f"mars/{p}" for p in paths}


def test_manifest_sha256_is_lf_only_and_lists_exactly_these_parts(archived):
    _, parts, _, content = archived
    raw = (parts / "MANIFEST.sha256").read_bytes()
    assert b"\r" not in raw and raw.endswith(b"\n")
    listed = {}
    for line in raw.decode().splitlines():
        digest, name = line.split("  ", 1)  # sha256sum -c format
        listed[name] = digest
    assert list(listed) == list(content)
    for name, digest in listed.items():
        assert hashlib.sha256((parts / name).read_bytes()).hexdigest() == digest


def test_archive_members_are_safe_for_the_server_listing_check(archived):
    """publish-tiles.sh inspect_tar: regular files only, no absolute or .. names, no links."""
    _, parts, _, _ = archived
    for p in parts.glob("*.tar"):
        with tarfile.open(p) as tf:
            for m in tf.getmembers():
                assert m.isreg() and not m.islnk() and not m.issym()
                assert not m.name.startswith("/") and ".." not in m.name.split("/")
                assert m.uid == 0 and m.gid == 0


def test_archive_removes_parts_of_previous_build(tmp_path, monkeypatch):
    make_build(tmp_path)
    parts = manifest_and_archive(monkeypatch, tmp_path)
    n_first = len(list(parts.glob("*.tar")))
    assert n_first >= 2
    stale = parts / f"tiles-v{VERSION - 1}-mars-09.tar"
    stale.write_bytes(b"old")
    (parts / "tiles-v7-mars-99.tar").write_bytes(b"old")
    # Smaller second build: fewer parts than the first one.
    make_build(tmp_path, {(0, 1): [0]})
    for f in (tmp_path / "out" / "tiles").rglob("*.webp"):
        if f.parent.parent.name != "0" or f.parent.name != "0":
            f.unlink()
    for w in (tmp_path / "out" / "work").glob("z2_*.json"):
        w.unlink()
    parts = manifest_and_archive(monkeypatch, tmp_path)
    names = sorted(p.name for p in parts.iterdir())
    assert names == ["MANIFEST.sha256", f"tiles-v{VERSION}-mars-01.tar"]
    lines = (parts / "MANIFEST.sha256").read_text().splitlines()
    assert [ln.split("  ")[1] for ln in lines] == [f"tiles-v{VERSION}-mars-01.tar"]


@pytest.mark.parametrize("what", ["extra-tile", "missing-tile"])
def test_archive_refuses_when_disk_differs_from_mars_json(tmp_path, monkeypatch, what):
    make_build(tmp_path)
    assert run(monkeypatch, "manifest", "--root", str(tmp_path), "--version", str(VERSION)) == 0
    tiles = tmp_path / "out" / "tiles"
    if what == "extra-tile":
        (tiles / "2" / "9").mkdir(parents=True)
        (tiles / "2" / "9" / "1.webp").write_bytes(b"x")
    else:
        (tiles / "2" / "5" / "1.webp").unlink()
    assert run(monkeypatch, "check", "--root", str(tmp_path)) != 0
    assert run(monkeypatch, "archive", "--root", str(tmp_path), "--part-mb", "1") != 0
    assert not list((tmp_path / "out" / "parts").glob("*.tar"))


def test_archive_with_out_dir_uses_its_own_directory(tmp_path, monkeypatch):
    make_build(tmp_path, out_dir="trial")
    args = ("--root", str(tmp_path), "--out-dir", "trial")
    assert run(monkeypatch, "manifest", *args, "--version", str(VERSION)) == 0
    assert run(monkeypatch, "archive", *args, "--part-mb", "1") == 0
    assert (tmp_path / "trial" / "parts" / "MANIFEST.sha256").is_file()
    assert not (tmp_path / "out").exists()


def test_archive_with_stop_file_returns_3_and_writes_nothing(tmp_path, monkeypatch, capsys):
    make_build(tmp_path)
    assert run(monkeypatch, "manifest", "--root", str(tmp_path), "--version", str(VERSION)) == 0
    (tmp_path / build.STOP_NAME).write_text("")
    assert run(monkeypatch, "archive", "--root", str(tmp_path), "--part-mb", "1") == 3
    assert "INCOMPLETE archive" in capsys.readouterr().out
    parts = tmp_path / "out" / "parts"
    assert not parts.exists() or not any(parts.iterdir())


def snapshot(d: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(d.iterdir())}


def make_old_parts(root: Path) -> Path:
    """A good set of a previous build in out/parts/."""
    parts = root / "out" / "parts"
    parts.mkdir(parents=True)
    (parts / f"tiles-v{VERSION - 1}-mars-01.tar").write_bytes(b"old good part")
    (parts / "MANIFEST.sha256").write_bytes(b"old manifest\n")
    return parts


def test_archive_with_too_many_parts_refuses_with_1_and_keeps_old_parts(
    tmp_path, monkeypatch, capsys
):
    """AC-20: refusal -> code 1, parts/ byte-identical, no parts.tmp/."""
    make_build(tmp_path)
    assert run(monkeypatch, "manifest", "--root", str(tmp_path), "--version", str(VERSION)) == 0
    parts = make_old_parts(tmp_path)
    before = snapshot(parts)
    monkeypatch.setattr(build, "MAX_PARTS", 1)  # 1 MB parts give 3+ parts for these tiles

    assert run(monkeypatch, "archive", "--root", str(tmp_path), "--part-mb", "1") == 1

    assert "archive refused" in capsys.readouterr().out
    assert snapshot(parts) == before
    assert not (tmp_path / "out" / "parts.tmp").exists()


def test_archive_success_replaces_parts_with_new_set_only(tmp_path, monkeypatch):
    """AC-20: success -> parts/ holds only the new set and MANIFEST.sha256."""
    make_build(tmp_path)
    parts = make_old_parts(tmp_path)
    (parts / "stale.txt").write_bytes(b"stale")

    parts = manifest_and_archive(monkeypatch, tmp_path)

    names = sorted(p.name for p in parts.iterdir())
    assert names[0] == "MANIFEST.sha256"
    assert all(PART_NAME.fullmatch(n).group(1) == str(VERSION) for n in names[1:])
    listed = [line.split("  ")[1] for line in (parts / "MANIFEST.sha256").read_text().splitlines()]
    assert listed == names[1:]
    assert not (tmp_path / "out" / "parts.tmp").exists()


def test_archive_first_run_without_parts_dir_creates_it(tmp_path, monkeypatch):
    """AC-20: no previous parts/ -> it is created, nothing temporary is left."""
    make_build(tmp_path)

    parts = manifest_and_archive(monkeypatch, tmp_path)

    assert (parts / "MANIFEST.sha256").is_file()
    assert not (tmp_path / "out" / "parts.tmp").exists()


def test_archive_when_swapping_in_new_set_fails_keeps_old_parts(tmp_path, monkeypatch):
    """AC-20: parts.tmp/ -> parts/ fails with OSError -> the previous set is back in parts/."""
    make_build(tmp_path)
    assert run(monkeypatch, "manifest", "--root", str(tmp_path), "--version", str(VERSION)) == 0
    parts = make_old_parts(tmp_path)
    before = snapshot(parts)
    failed = []

    def failing(real):
        def rename(src, dst, *args, **kwargs):
            if Path(src).name == "parts.tmp":
                failed.append(str(dst))
                raise OSError("simulated rename failure")
            return real(src, dst, *args, **kwargs)

        return rename

    monkeypatch.setattr(os, "rename", failing(os.rename))
    monkeypatch.setattr(os, "replace", failing(os.replace))

    try:
        rc = run(monkeypatch, "archive", "--root", str(tmp_path), "--part-mb", "1")
    except OSError:
        rc = None

    assert failed, "the swap of parts.tmp/ was not attempted"
    assert rc != 0
    assert parts.is_dir(), "parts/ is gone after the failed swap"
    assert snapshot(parts) == before


@pytest.fixture
def docker_calls(monkeypatch):
    """Records every attempt to start a process instead of starting Docker."""
    calls: list[list[str]] = []

    class Proc:
        returncode = 0

        def __init__(self, cmd, **kwargs):
            calls.append(cmd)

        def wait(self):
            return 0

    monkeypatch.setattr(build.subprocess, "Popen", Proc)
    monkeypatch.setattr(build.subprocess, "run", Proc)
    return calls


@pytest.mark.parametrize(
    "out_args", [[], ["--out-dir", "out"]], ids=["out-dir-omitted", "out-dir-is-out"]
)
def test_tile_debug_ramp_into_the_main_out_dir_refuses_before_docker(
    tmp_path, monkeypatch, capsys, docker_calls, out_args
):
    """--debug-ramp writes analysis tiles: it must never land in the real out/."""
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, "tile", "--root", str(tmp_path), "--z", "3", "--debug-ramp", *out_args)

    assert exc.value.code not in (0, None)
    message = f"{exc.value.code} {capsys.readouterr().err}"
    assert "--out-dir" in message
    assert docker_calls == []


def test_tile_debug_ramp_with_own_out_dir_starts_docker(tmp_path, monkeypatch, docker_calls):
    args = ("--root", str(tmp_path), "--z", "3", "--workers", "1", "--out-dir", "ramp")

    assert run(monkeypatch, "tile", *args, "--debug-ramp") == 0

    assert len(docker_calls) == 1
    assert "--debug-ramp" in docker_calls[0]


class FakeGdal:
    """Stands in for osgeo.gdal: Warp(...) returns a dataset whose ReadAsArray plays a script."""

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    def Warp(self, dst, src, **kw):  # noqa: N802
        outer = self

        class DS:
            def ReadAsArray(self):  # noqa: N802
                outer.calls += 1
                res = outer.outcomes.pop(0)
                if isinstance(res, Exception):
                    raise res
                return res

        return DS()


@pytest.fixture
def no_pause(monkeypatch):
    monkeypatch.setattr(build, "READ_RETRY_PAUSE_S", 0)


def test_retry_read_two_transient_errors_then_success_returns_result(no_pause):
    gdal = FakeGdal(
        [
            RuntimeError("IReadBlock failed at X offset 0"),
            RuntimeError("TIFFReadEncodedTile() failed"),
            "ARRAY",
        ]
    )
    assert build.retry_read(gdal, "src.tif", {}) == "ARRAY"
    assert gdal.calls == 3


def test_retry_read_other_runtime_error_raises_at_once(no_pause):
    gdal = FakeGdal([RuntimeError("disk on fire"), "ARRAY"])
    with pytest.raises(RuntimeError, match="disk on fire"):
        build.retry_read(gdal, "src.tif", {})
    assert gdal.calls == 1


def test_retry_read_three_transient_errors_in_a_row_raise(no_pause):
    gdal = FakeGdal([RuntimeError("IReadBlock failed")] * 3 + ["ARRAY"])
    with pytest.raises(RuntimeError, match="IReadBlock failed"):
        build.retry_read(gdal, "src.tif", {})
    assert gdal.calls == 3
