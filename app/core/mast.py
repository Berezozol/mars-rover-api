"""Camera pointing of a photo: a value shared by ``sources/`` and the API schemas."""

from dataclasses import dataclass


@dataclass(frozen=True)
class MastAngles:
    """Camera pointing, degrees: azimuth in [0, 360), elevation in [-90, 90]; 0.01-rounded."""

    azimuth: float
    elevation: float
