"""
The saved parking spots: where each marker is, seen from the car parked there, and where to stop at the fork between
them. They are private to their owner: they live in one file on the comma, and nothing uploads it or writes it to the logs.
"""
import json
from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np

from openpilot.sunnypilot.lanpilot.drive_log import distance_m, lanpilot_root
from openpilot.sunnypilot.lanpilot.parking.guide import Place
from openpilot.sunnypilot.lanpilot.parking.tags import CODES

NAMES = ("carport", "house")  # straight on at the fork, and beside the house
HOME_RADIUS = 200.0  # m
MAX_REACH = 100.0  # m; no marker can be read from farther

Markers = dict[int, np.ndarray]  # number -> corners (4, 3) or middle line (2, 3), as in pose.py


@dataclass(frozen=True)
class Spot:
  near: Markers  # located from the spot itself
  far: Markers = field(default_factory=dict)  # added from farther back, so less exact
  fork: Place | None = None  # the comma's place at the stop point, from this spot

  @property
  def markers(self) -> Markers:
    return self.far | self.near


@dataclass(frozen=True)
class Driveway:
  spots: dict[str, Spot] = field(default_factory=dict)
  home: tuple[float, float] | None = None  # latitude and longitude, if GPS had them when it was saved

  def away(self, lat: float, lon: float) -> bool:
    return self.home is not None and distance_m(*self.home, lat, lon) > HOME_RADIUS

  def having(self, name: str, spot: Spot) -> "Driveway":
    return replace(self, spots={**self.spots, name: spot})

  def without(self, name: str) -> "Driveway":
    return replace(self, spots={n: s for n, s in self.spots.items() if n != name})

  def forks(self) -> dict[str, Place]:
    return {name: spot.fork for name, spot in self.spots.items() if spot.fork is not None}


def spot_path() -> Path:
  return lanpilot_root() / "parking_spots.json"


def _read_markers(data) -> Markers:
  markers = {int(code): np.array(corners, dtype=float) for code, corners in data.items()}
  for code, corners in markers.items():
    if code not in range(len(CODES)) or corners.shape not in ((4, 3), (2, 3), (1, 3)) or not (np.abs(corners) < MAX_REACH).all():
      raise ValueError("not a marker")
  return markers


def _read_spot(data) -> Spot:
  near = _read_markers(data["near"])
  if not near:
    raise ValueError("a spot needs a marker")
  fork = data["fork"]
  if fork is not None:
    x, y, yaw = (float(v) for v in fork)
    if not max(abs(x), abs(y), abs(yaw)) < MAX_REACH:
      raise ValueError("not a place")
    fork = Place(x, y, yaw)
  return Spot(near, _read_markers(data["far"]), fork)


def _whole_line(spot: Spot, size: float) -> Spot:
  """For a short time only the center of a marker was saved, where now its middle line is."""
  def line(m: Markers) -> Markers:
    return {code: corners + np.array([(0, 0, -size / 2), (0, 0, size / 2)]) if len(corners) == 1 else corners for code, corners in m.items()}

  return replace(spot, near=line(spot.near), far=line(spot.far))


def load_driveway(size: float = 0.0) -> Driveway:
  """What was saved, or an empty one. size is the markers' own."""
  try:
    data = json.loads(spot_path().read_text())
    home = data["home"]
    if home is not None:
      home = float(home[0]), float(home[1])
    return Driveway({name: _whole_line(_read_spot(data["spots"][name]), size) for name in NAMES if name in data["spots"]}, home)
  except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError):
    return Driveway()


def save_driveway(driveway: Driveway) -> None:
  def markers(m: Markers) -> dict:
    return {str(code): np.round(corners, 4).tolist() for code, corners in m.items()}

  spots = {name: {"near": markers(s.near), "far": markers(s.far), "fork": [s.fork.x, s.fork.y, s.fork.yaw] if s.fork else None}
           for name, s in driveway.spots.items()}
  path = spot_path()
  path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
  partial = path.with_suffix(".partial")
  partial.touch(mode=0o600)
  partial.write_text(json.dumps({"spots": spots, "home": driveway.home}))
  partial.replace(path)
