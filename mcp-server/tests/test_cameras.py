"""AC-14: the camera group table of stage 27, section 3.3, against CAMERA_NAMES."""

import ast
from pathlib import Path

import pytest

from solindex_mcp.cameras import CAMERA_GROUPS, expand_cameras

pytestmark = pytest.mark.unit

ROVERS = ["curiosity", "perseverance", "opportunity", "spirit", "ingenuity"]
SOURCE = Path(__file__).resolve().parents[2] / "app" / "core" / "cameras.py"


def camera_names():
    """CAMERA_NAMES codes, read from the source file without importing the app."""
    for node in ast.parse(SOURCE.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.AnnAssign) and node.target.id == "CAMERA_NAMES":
            return set(ast.literal_eval(node.value))
    raise AssertionError("CAMERA_NAMES not found")


def mer(code):
    return {"spirit": {code}, "opportunity": {code}}


TABLE = {
    "navcam": {
        "curiosity": {"NAV_LEFT_A", "NAV_LEFT_B", "NAV_RIGHT_A", "NAV_RIGHT_B"},
        "perseverance": {"NAVCAM_LEFT", "NAVCAM_RIGHT"},
        **mer("NAVCAM"),
    },
    "mastcam": {
        "curiosity": {"MAST_LEFT", "MAST_RIGHT"},
        "perseverance": {"MCZ_LEFT", "MCZ_RIGHT"},
    },
    "front_hazcam": {
        "curiosity": {"FHAZ_LEFT_A", "FHAZ_LEFT_B", "FHAZ_RIGHT_A", "FHAZ_RIGHT_B"},
        "perseverance": {"FRONT_HAZCAM_LEFT_A", "FRONT_HAZCAM_RIGHT_A"},
        **mer("FHAZ"),
    },
    "rear_hazcam": {
        "curiosity": {"RHAZ_LEFT_A", "RHAZ_LEFT_B", "RHAZ_RIGHT_A", "RHAZ_RIGHT_B"},
        "perseverance": {"REAR_HAZCAM_LEFT", "REAR_HAZCAM_RIGHT"},
        **mer("RHAZ"),
    },
    "pancam": mer("PANCAM"),
    "microscope": mer("MI"),
    "mahli": {"curiosity": {"MAHLI"}},
    "mardi": {"curiosity": {"MARDI"}},
    "chemcam": {"curiosity": {"CHEMCAM_RMI"}},
    "supercam": {"perseverance": {"SUPERCAM_RMI"}},
    "watson": {"perseverance": {"SHERLOC_WATSON"}},
    "skycam": {"perseverance": {"SKYCAM"}},
    "landing": {
        "perseverance": {
            "EDL_RUCAM",
            "EDL_RDCAM",
            "EDL_DDCAM",
            "EDL_PUCAM1",
            "EDL_PUCAM2",
            "LCAM",
        }
    },
    "heli_nav": {"ingenuity": {"HELI_NAV"}},
    "heli_color": {"ingenuity": {"HELI_RTE"}},
}
PAIRS = [(group, rover) for group, by_rover in TABLE.items() for rover in by_rover]


def test_ac14_group_names_match_the_table():
    assert set(CAMERA_GROUPS) == set(TABLE)


@pytest.mark.parametrize(("group", "rover"), PAIRS, ids=[f"{g}-{r}" for g, r in PAIRS])
def test_ac14_group_of_a_rover_expands_to_known_codes(group, rover):
    codes = expand_cameras([group], [rover])

    assert sorted(codes) == sorted(TABLE[group][rover])
    assert set(codes) <= camera_names()


@pytest.mark.parametrize("group", sorted(TABLE))
def test_ac14_one_group_over_all_rovers_gives_at_most_ten_codes(group):
    codes = expand_cameras([group], ROVERS)

    assert 0 < len(codes) <= 10
    assert sorted(codes) == sorted(set().union(*TABLE[group].values()))
