"""
The saved parking spot: where each marker is, seen from the parked car. It is private to its owner.

It lives in one file on the comma, and nothing uploads it or writes it to the logs.
"""
import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from openpilot.sunnypilot.lanpilot.drive_log import distance_m, lanpilot_root
from openpilot.sunnypilot.lanpilot.parking.tags import CODES

HOME_RADIUS = 200.0  # m
MAX_REACH = 100.0  # m; no marker can be read from farther


@dataclass(frozen=True)
class Spot:
  markers: dict[int, np.ndarray] = field(default_factory=dict)  # corners (4, 3), as in pose.py
  home: tuple[float, float] | None = None  # latitude and longitude, if GPS had them when it was saved

  def away(self, lat: float, lon: float) -> bool:
    return self.home is not None and distance_m(*self.home, lat, lon) > HOME_RADIUS


def spot_path() -> Path:
  return lanpilot_root() / "parking_spot.json"


def load_spot() -> Spot | None:
  try:
    data = json.loads(spot_path().read_text())
    markers = {int(code): np.array(corners, dtype=float) for code, corners in data["markers"].items()}
    home = data["home"]
    if home is not None:
      home = float(home[0]), float(home[1])
    if not markers or any(code not in range(len(CODES)) or c.shape != (4, 3) or not (np.abs(c) < MAX_REACH).all()
                          for code, c in markers.items()):
      return None
    return Spot(markers, home)
  except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError):
    return None


def save_spot(spot: Spot) -> None:
  path = spot_path()
  path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
  partial = path.with_suffix(".partial")
  partial.touch(mode=0o600)
  partial.write_text(json.dumps({"markers": {str(code): np.round(c, 4).tolist() for code, c in spot.markers.items()}, "home": spot.home}))
  partial.replace(path)
