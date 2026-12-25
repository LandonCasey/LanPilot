"""
School zones the owner saved in the map app, with the hours posted on each one's signs.

All this does is drop a zone's own school speed from the speed limit sources outside those hours. It
never adds a limit or changes one, and with anything in doubt (no position, no valid clock, a zone that
was not saved) the limit is left as it was read, which is the slower answer.

Alabama has no statewide school zone hours: each county or city sets its own and posts them on the signs.

A zone is a mark of kind "school" in the app's answer:
  {"kind": "school", "name": str, "enabled": bool, "speed_mph": 25, "path": [[lat, lon], ...],
   "hours": [["07:15", "08:15"], ...], "days": [1, 2, 3, 4, 5]}
Hours are local 24-hour times, the end not included; day 1 is Monday.
"""
import json
import math
import re
import time
from dataclasses import dataclass
from datetime import datetime
from itertools import pairwise
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from openpilot.common.constants import CV
from openpilot.common.swaglog import cloudlog
from openpilot.common.time_helpers import system_time_valid
from openpilot.sunnypilot.lanpilot.drive_log import EARTH_RADIUS
from openpilot.sunnypilot.lanpilot.marks import marks_path

TIMEZONE = "America/Chicago"  # all of Alabama
MAX_ZONES = 100
MAX_POINTS = 2000
MAX_WINDOWS = 6

NEAR = 40.0  # m from the zone's road that count as on it, with the GPS a little off
ROAD_ANGLE = 45.0  # deg between the car and the road, either way along it: a crossing street is another road
MIN_HEADING_SPEED = 3.0  # m/s; slower, the GPS can't tell the direction
SIGN_REACH = 150.0  # m before it, straight on along its road, that the camera can already read its sign
CARRY = 800.0  # m a sign reading dropped in the zone stays dropped while it does not change
CHECK_PERIOD = 1.0  # s
MAX_FIX_AGE = 5.0  # s


@dataclass(frozen=True)
class SchoolZone:
  speed_mph: int
  path: tuple[tuple[float, float], ...]
  windows: tuple[tuple[int, int], ...]  # minutes since midnight
  days: frozenset[int]  # 1 is Monday, 7 is Sunday

  def in_hours(self, now: datetime) -> bool:
    minute = now.hour * 60 + now.minute
    return now.isoweekday() in self.days and any(start <= minute < end for start, end in self.windows)

  def on_road(self, lat: float, lon: float, heading: float, reach: float) -> bool:
    """Whether the car drives on the zone's road, or on its straight continuation within reach meters."""
    east = math.radians(1) * EARTH_RADIUS * math.cos(math.radians(lat))
    north = math.radians(1) * EARTH_RADIUS
    points = [((p_lon - lon) * east, (p_lat - lat) * north) for p_lat, p_lon in self.path]
    points = [_beyond(points[1], points[0], reach), *points, _beyond(points[-2], points[-1], reach)]
    return any(_from_origin(a, b) <= NEAR and _along(a, b, heading) for a, b in pairwise(points))


def _beyond(a: tuple[float, float], b: tuple[float, float], meters: float) -> tuple[float, float]:
  """The point that far past b, coming from a."""
  dx, dy = b[0] - a[0], b[1] - a[1]
  length = math.hypot(dx, dy)
  return (b[0] + dx / length * meters, b[1] + dy / length * meters) if length else b


def _along(a: tuple[float, float], b: tuple[float, float], heading: float) -> bool:
  if a == b:
    return False
  road = math.degrees(math.atan2(b[0] - a[0], b[1] - a[1]))
  return abs(math.sin(math.radians(road - heading))) <= math.sin(math.radians(ROAD_ANGLE))


def _from_origin(a: tuple[float, float], b: tuple[float, float]) -> float:
  dx, dy = b[0] - a[0], b[1] - a[1]
  length = dx * dx + dy * dy
  along = min(max(-(a[0] * dx + a[1] * dy) / length, 0.0), 1.0) if length else 0.0
  return math.hypot(a[0] + along * dx, a[1] + along * dy)


def _minutes(clock: str) -> int:
  match = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", clock)
  if match is None:
    raise ValueError("not a time")
  return int(match[1]) * 60 + int(match[2])


def _clean_zone(m: dict) -> SchoolZone:
  path = tuple((float(lat), float(lon)) for lat, lon in m["path"])
  windows = tuple((_minutes(start), _minutes(end)) for start, end in m["hours"])
  zone = SchoolZone(int(m["speed_mph"]), path, windows, frozenset(int(d) for d in m["days"]))
  if not (5 <= zone.speed_mph <= 85 and 2 <= len(path) <= MAX_POINTS and all(abs(lat) <= 90 and abs(lon) <= 180 for lat, lon in path)):
    raise ValueError("a value is out of range")
  # a zone without hours would never apply; that is a mistake, not a wish
  if not (1 <= len(windows) <= MAX_WINDOWS and all(start < end for start, end in windows) and zone.days and zone.days <= set(range(1, 8))):
    raise ValueError("no usable hours")
  return zone


def clean_zones(answer) -> list[SchoolZone]:
  """The school zones among the app's marks. A bad one is left out, so its limit applies at any hour."""
  zones = []
  for m in answer if isinstance(answer, list) else []:
    try:
      if m["kind"] == "school" and m["enabled"]:
        zones.append(_clean_zone(m))
    except (KeyError, TypeError, ValueError, OverflowError) as e:
      cloudlog.warning(f"school zone left out: {e}")
  return zones[:MAX_ZONES]


def load_zones() -> list[SchoolZone]:
  try:
    return clean_zones(json.loads(marks_path().read_text()))
  except (OSError, ValueError):
    return []


def local_time() -> datetime | None:
  if not system_time_valid():
    return None
  try:
    return datetime.now(ZoneInfo(TIMEZONE))
  except ZoneInfoNotFoundError:
    return None


class SchoolHours:
  """Drops one source's limit where it is the speed of a school zone that is not in its hours."""

  def __init__(self, zones: list[SchoolZone], now=local_time):
    self.zones = zones
    self.now = now
    self._limit = 0
    self._dropped = False
    self.in_force = False  # the limit is the speed of a zone the car is in, during its hours
    self._carried = 0.0
    self._heading = 0.0  # when the reading was last dropped in the zone
    self._dropped_for: list[SchoolZone] = []
    self._next_check = 0.0
    self._last = 0.0

  def _here(self, limit_mph: int, lat: float, lon: float, heading: float, reach: float) -> list[SchoolZone]:
    return [z for z in self.zones if z.speed_mph == limit_mph and z.on_road(lat, lon, heading, reach)]

  def _off_hours(self, zones: list[SchoolZone]) -> bool:
    now = self.now()
    return now is not None and not any(z.in_hours(now) for z in zones)

  def filter(self, limit: float, position: tuple[float, float, float] | None, v_ego: float, ahead: float = 0.0) -> float:
    """limit in m/s, 0 for none. position is latitude, longitude and heading in degrees, None
    without a fresh fix; ahead is how far on the limit starts."""
    if not self.zones:
      return limit
    t = time.monotonic()
    self._carried += v_ego * min(t - self._last, 1.0)
    self._last = t

    limit_mph = round(limit * CV.MS_TO_MPH)
    if limit_mph != self._limit:
      self._limit, self._dropped, self.in_force, self._next_check = limit_mph, False, False, 0.0
    if limit_mph <= 0:
      return limit

    if t >= self._next_check:
      self._next_check = t + CHECK_PERIOD
      here = self._here(limit_mph, *position, max(ahead, SIGN_REACH)) if position is not None else []
      if here and position is not None:
        self._dropped, self._carried, self._heading, self._dropped_for = self._off_hours(here), 0.0, position[2], here
        self.in_force = not self._dropped
      elif position is not None and self.in_force:
        self.in_force = False  # out of the zone
      elif self._dropped and not self._off_hours(self._dropped_for):
        self._dropped = False  # its hours began while stopped or without GPS
      elif position is not None and math.cos(math.radians(position[2] - self._heading)) < math.cos(math.radians(ROAD_ANGLE)):
        self._dropped = False  # turned off onto another road, which can have this limit for real
    if self._carried > CARRY:
      self._dropped = False
    return 0.0 if self._dropped else limit
