"""Camera groups: names for the model, exact API camera codes for the requests.

``CAMERA_GROUPS`` maps group name -> rover id -> camera codes (table 3.3 of
docs/proposals/stage-27-ask-search.md).
"""

from collections.abc import Sequence

ROVER_IDS: tuple[str, ...] = (
    "curiosity",
    "perseverance",
    "opportunity",
    "spirit",
    "ingenuity",
)
MAX_CAMERA_CODES = 10


def _mer(code: str) -> dict[str, tuple[str, ...]]:
    return {"spirit": (code,), "opportunity": (code,)}


CAMERA_GROUPS: dict[str, dict[str, tuple[str, ...]]] = {
    "navcam": {
        "curiosity": ("NAV_LEFT_A", "NAV_LEFT_B", "NAV_RIGHT_A", "NAV_RIGHT_B"),
        "perseverance": ("NAVCAM_LEFT", "NAVCAM_RIGHT"),
        **_mer("NAVCAM"),
    },
    "mastcam": {
        "curiosity": ("MAST_LEFT", "MAST_RIGHT"),
        "perseverance": ("MCZ_LEFT", "MCZ_RIGHT"),
    },
    "front_hazcam": {
        "curiosity": ("FHAZ_LEFT_A", "FHAZ_LEFT_B", "FHAZ_RIGHT_A", "FHAZ_RIGHT_B"),
        "perseverance": ("FRONT_HAZCAM_LEFT_A", "FRONT_HAZCAM_RIGHT_A"),
        **_mer("FHAZ"),
    },
    "rear_hazcam": {
        "curiosity": ("RHAZ_LEFT_A", "RHAZ_LEFT_B", "RHAZ_RIGHT_A", "RHAZ_RIGHT_B"),
        "perseverance": ("REAR_HAZCAM_LEFT", "REAR_HAZCAM_RIGHT"),
        **_mer("RHAZ"),
    },
    "pancam": _mer("PANCAM"),
    "microscope": _mer("MI"),
    "mahli": {"curiosity": ("MAHLI",)},
    "mardi": {"curiosity": ("MARDI",)},
    "chemcam": {"curiosity": ("CHEMCAM_RMI",)},
    "supercam": {"perseverance": ("SUPERCAM_RMI",)},
    "watson": {"perseverance": ("SHERLOC_WATSON",)},
    "skycam": {"perseverance": ("SKYCAM",)},
    "landing": {
        "perseverance": (
            "EDL_RUCAM",
            "EDL_RDCAM",
            "EDL_DDCAM",
            "EDL_PUCAM1",
            "EDL_PUCAM2",
            "LCAM",
        ),
    },
    "heli_nav": {"ingenuity": ("HELI_NAV",)},
    "heli_color": {"ingenuity": ("HELI_RTE",)},
}

# Codes that belong to no group but can be requested exactly.
UNGROUPED_CODES: dict[str, tuple[str, ...]] = {
    "perseverance": ("CACHECAM", "PIXL_MCC", "SHERLOC_ACI"),
    "spirit": ("ENTRY", "MINITES"),
    "opportunity": ("ENTRY", "MINITES"),
}


def rover_groups(rover: str) -> dict[str, list[str]]:
    """Camera groups that one rover has, with its codes."""
    return {
        name: list(by_rover[rover]) for name, by_rover in CAMERA_GROUPS.items() if rover in by_rover
    }


def _codes_of(item: str, rovers: Sequence[str]) -> list[str]:
    """Codes of one group name or exact code on the given rovers (empty when none)."""
    by_rover = CAMERA_GROUPS.get(item.lower())
    if by_rover is not None:
        return [code for rover in rovers for code in by_rover.get(rover, ())]
    code = item.upper()
    for rover in rovers:
        grouped = (c for codes in rover_groups(rover).values() for c in codes)
        if code in grouped or code in UNGROUPED_CODES.get(rover, ()):
            return [code]
    return []


def _allowed(rovers: Sequence[str]) -> str:
    groups = [name for name, by_rover in CAMERA_GROUPS.items() if set(by_rover) & set(rovers)]
    codes = sorted({code for rover in rovers for code in UNGROUPED_CODES.get(rover, ())})
    extra = f"; exact codes: {', '.join(codes)}" if codes else ""
    return f"groups: {', '.join(groups)}{extra}"


def expand_cameras(cameras: Sequence[str], rovers: Sequence[str] | None = None) -> list[str]:
    """Turn group names and exact codes into at most ten camera codes.

    ``rovers`` limits the codes to those rovers (all rovers when empty). Raises
    ``ValueError`` for a name none of them has, or when more than ten codes result.
    """
    selected = list(rovers or ROVER_IDS)
    result: dict[str, None] = {}
    for item in cameras:
        codes = _codes_of(item.strip(), selected)
        if not codes:
            raise ValueError(
                f"Unknown camera '{item[:40]}' for {', '.join(selected)}. "
                f"Allowed {_allowed(selected)}."
            )
        result.update(dict.fromkeys(codes))
    if len(result) > MAX_CAMERA_CODES:
        raise ValueError(
            f"These cameras expand to {len(result)} camera codes, the limit is "
            f"{MAX_CAMERA_CODES}. Set fewer rovers or fewer cameras."
        )
    return list(result)


def rovers_with(cameras: Sequence[str], rovers: Sequence[str] | None = None) -> list[str]:
    """The rovers (all when ``rovers`` is empty) that have at least one of the cameras."""
    return [
        rover
        for rover in dict.fromkeys(rovers or ROVER_IDS)
        if any(_codes_of(item.strip(), [rover]) for item in cameras)
    ]
