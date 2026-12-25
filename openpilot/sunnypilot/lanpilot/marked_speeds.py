"""
Speed limits the owner marked in the map app. On a marked road the mark counts as the posted limit, in place of
what OpenStreetMap says there, and goes through the same Speed Limit modes. Nothing here changes a speed itself.

A mark only counts on its own road and in its own direction, by the device's own GPS. When that can't be told
(slow or no fresh fix), the last answer stands until the map's limits are dropped too, so the limit does not jump.

A mark in the app's answer:
  {"kind": "speed", "name": str, "enabled": bool, "speed_mph": 45, "path": [[lat, lon], ...], "both_ways": bool}
The path runs the way it is driven.
"""
import json
import math
import time
from dataclasses import dataclass

import numpy as np

from openpilot.common.constants import CV
from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.lanpilot.drive_log import EARTH_RADIUS, distance_m
from openpilot.sunnypilot.lanpilot.marks import MAX_MARKS, marks_path

M_PER_DEG = math.radians(1) * EARTH_RADIUS
MAX_POINTS = 2000
MIN_STEP = 10.0  # m; a car waiting at a light leaves points on top of each other, which head anywhere

NEAR = 30.0  # m from a marked road that count as on it
STAY_NEAR = 40.0  # m that still do for the mark in use
SAME_ROAD = 15.0  # m; marks this much farther than the nearest are taken for the same road, and the lowest counts
ROAD_ANGLE = 40.0  # deg between the car and the road: a crossing street is another road
MIN_HEADING_SPEED = 3.0  # m/s; slower, the GPS can't tell the direction
CHECK_PERIOD = 1.0  # s
AGREE = 2  # checks in a row that must say the same before the mark in use changes


@dataclass(frozen=True, eq=False)
class MarkedSpeed:
  speed_mph: int
  path: np.ndarray  # latitude and longitude of each point
  both_ways: bool
  box: tuple[float, float, float, float]  # its lowest latitude and longitude, then its highest

  def distance(self, lat: float, lon: float, heading: float) -> float:
    """Meters to the nearest part of the road that runs the car's way, inf if none does."""
    reach = STAY_NEAR / M_PER_DEG
    east = max(math.cos(math.radians(lat)), 0.01)
    low_lat, low_lon, high_lat, high_lon = self.box
    if not (low_lat - reach <= lat <= high_lat + reach and low_lon - reach / east <= lon <= high_lon + reach / east):
      return math.inf
    points = (self.path - (lat, lon)) * (M_PER_DEG, M_PER_DEG * east)  # north, east of the car
    a, d = points[:-1], np.diff(points, axis=0)
    length = np.hypot(d[:, 0], d[:, 1])
    ahead = (d @ (math.cos(math.radians(heading)), math.sin(math.radians(heading)))) / length
    along = np.clip(-np.sum(a * d, axis=1) / length ** 2, 0.0, 1.0)
    nearest = a + along[:, None] * d
    away = np.hypot(nearest[:, 0], nearest[:, 1])
    same_way = (np.abs(ahead) if self.both_ways else ahead) >= math.cos(math.radians(ROAD_ANGLE))
    return float(np.min(away[same_way], initial=math.inf))


def _clean(m: dict) -> MarkedSpeed:
  if len(m["path"]) > MAX_POINTS or not isinstance(m["both_ways"], bool):
    raise ValueError("a value is out of range")
  path: list[tuple[float, float]] = []
  for p in m["path"]:
    lat, lon = (float(x) for x in p)
    if not (abs(lat) <= 90 and abs(lon) <= 180):
      raise ValueError("a point is out of range")
    if not path or distance_m(*path[-1], lat, lon) >= MIN_STEP:
      path.append((lat, lon))
  if len(path) < 2 or not 5 <= int(m["speed_mph"]) <= 85:
    raise ValueError("a value is out of range")
  points = np.array(path)
  return MarkedSpeed(int(m["speed_mph"]), points, m["both_ways"], (*points.min(axis=0).tolist(), *points.max(axis=0).tolist()))


def clean_speeds(answer) -> list[MarkedSpeed]:
  """The marked speeds in the app's answer. A bad one is left out."""
  speeds = []
  for m in answer[:MAX_MARKS] if isinstance(answer, list) else []:
    try:
      if m["kind"] == "speed" and m["enabled"]:
        speeds.append(_clean(m))
    except (KeyError, TypeError, ValueError, OverflowError) as e:
      cloudlog.warning(f"marked speed left out: {e}")
  return speeds


def load_speeds() -> list[MarkedSpeed]:
  try:
    return clean_speeds(json.loads(marks_path().read_text()))
  except (OSError, ValueError):
    return []


class MarkedLimit:
  """The marked speed of the road the car is on."""

  def __init__(self, speeds: list[MarkedSpeed]):
    self.speeds = speeds
    self._mark: MarkedSpeed | None = None
    self._found: MarkedSpeed | None = None  # by the last check
    self._agreed = 0
    self._next_check = 0.0

  def reset(self) -> None:
    self._mark = self._found = None
    self._agreed = 0

  def _find(self, lat: float, lon: float, heading: float) -> MarkedSpeed | None:
    here = [(away, m) for m in self.speeds if (away := m.distance(lat, lon, heading)) <= (STAY_NEAR if m is self._mark else NEAR)]
    if not here:
      return None
    nearest = min(away for away, _ in here)
    return min((m for away, m in here if away <= nearest + SAME_ROAD), key=lambda m: m.speed_mph)

  def update(self, position: tuple[float, float, float] | None, v_ego: float) -> float:
    """m/s, 0 for none. position is latitude, longitude and heading in degrees, None without a fresh fix."""
    t = time.monotonic()
    if self.speeds and position is not None and v_ego > MIN_HEADING_SPEED and t >= self._next_check:
      self._next_check = t + CHECK_PERIOD
      found = self._find(*position)
      self._agreed = self._agreed + 1 if found is self._found else 1
      self._found = found
      if self._agreed >= AGREE:
        self._mark = found
    return self._mark.speed_mph * CV.MPH_TO_MS if self._mark else 0.0
