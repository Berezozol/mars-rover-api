"""`publish-tiles.sh --check-space <GB>`: 3 x the upload + reserve - what is already in incoming/.

The real script runs under bash; `df` is a stub that reports the free bytes of the test.
"""

from pathlib import Path

import pytest

from tests._deploy import DEPLOY_VPS, requires_bash, run_script, write_script

pytestmark = [pytest.mark.unit, requires_bash]

GIB = 1024**3
MIB = 1024**2
RESERVE_MB = 100


def check_space(
    tmp_path: Path, *, gigabytes: int, avail: int, incoming: dict[str, int] | None = None
) -> int:
    stubs = tmp_path / "stubs"
    write_script(
        stubs / "df",
        """
case "$*" in
  *iavail*) printf 'IFree\\n100000000\\n' ;;
  *) printf 'Avail\\n%s\\n' "$FAKE_AVAIL" ;;
esac
""",
    )
    mars = tmp_path / "mars"
    (mars / "incoming").mkdir(parents=True)
    (mars / ".env").write_text("", encoding="utf-8")
    for name, size in (incoming or {}).items():
        with (mars / "incoming" / name).open("wb") as handle:
            handle.truncate(size)
    result = run_script(
        DEPLOY_VPS / "publish-tiles.sh",
        ["--check-space", str(gigabytes)],
        stubs=stubs,
        env={
            "MARS_DIR": mars.as_posix(),
            "TILES_DIR": (mars / "tiles").as_posix(),
            "TILES_INCOMING": (mars / "incoming").as_posix(),
            "TILES_RESERVE_MB": str(RESERVE_MB),
            "FAKE_AVAIL": str(avail),
        },
    )
    assert result.returncode in (0, 1), result.stderr
    return result.returncode


@pytest.mark.parametrize(
    ("spare", "expected"), [(0, 1), (1, 0)], ids=["exactly-need-refused", "one-byte-more-ok"]
)
def test_check_space_empty_incoming_requires_three_uploads_plus_reserve(
    tmp_path: Path, spare: int, expected: int
) -> None:
    need = 3 * 2 * GIB + RESERVE_MB * MIB

    assert check_space(tmp_path, gigabytes=2, avail=need + spare) == expected


def test_check_space_two_uploads_plus_reserve_is_no_longer_enough(tmp_path: Path) -> None:
    avail = 2 * 2 * GIB + RESERVE_MB * MIB + 1

    assert check_space(tmp_path, gigabytes=2, avail=avail) == 1


@pytest.mark.parametrize(
    ("spare", "expected"), [(0, 1), (1, 0)], ids=["exactly-need-refused", "one-byte-more-ok"]
)
def test_check_space_parts_in_incoming_are_subtracted_once(
    tmp_path: Path, spare: int, expected: int
) -> None:
    incoming = {"tiles-v2-mars-01.tar": 5 * MIB, "tiles-v2-mars-02.tar": 3 * MIB}
    need = 3 * 1 * GIB + RESERVE_MB * MIB - 8 * MIB

    result = check_space(tmp_path, gigabytes=1, avail=need + spare, incoming=incoming)

    assert result == expected
    for name, size in incoming.items():
        assert (tmp_path / "mars" / "incoming" / name).stat().st_size == size
