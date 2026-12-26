"""
The turns and stop signs the owner saved in the map app: a copy on the comma, and which one the car is coming up to.

These are only shown on the screen. Nothing here can reach steering, gas, brakes or the cruise set speed.
The same file holds the marked speeds and school zones, which do reach speed assist, and turn_slow.py slows for the
turns: marked_speeds.py, school_zones.py and turn_slow.py read it on their own.
"""
import json
import math
from dataclasses import dataclass
from pathlib import Path

from openpilot.sunnypilot.lanpilot.drive_log import distance_m, lanpilot_root
from openpilot.sunnypilot.lanpilot.turns import heading_change

MAX_MARKS = 2000
MAX_NAME = 80
MAX_BYTES = 1024 * 1024

NOTICE_TIME = 15.0  # s before it
NOTICE_MIN, NOTICE_MAX = 150.0, 500.0  # m
PASSED = 15.0  # m; at the corner itself the bearing to it means nothing
ROAD_ANGLE = 40.0  # deg the car may be off the line of the road the turn is taken from
FACING_ANGLE = 60.0  # deg the car may point away from the corner


@dataclass(frozen=True)
class Mark:
  kind: str  # "turn" or "stop"
  name: str
  lat: float
  lon: float
  hdg: float  # of the road the car arrives on
  left: bool = False  # for a turn
  chime: bool = True


def marks_path() -> Path:
  return lanpilot_root() / "marks.json"


def clean_marks(answer) -> list[Mark]:
  """The turns and stop signs in the app's answer, or ValueError if it is not a list of marks."""
  if not isinstance(answer, list) or len(answer) > MAX_MARKS:
    raise ValueError("not a list of marks")
  marks = []
  for m in answer:
    try:
      if m["kind"] not in ("turn", "stop") or not m["enabled"]:
        continue
      lat, lon = (float(x) for x in m["at"])
      hdg, name, left = float(m["hdg"]), m["name"], False
      if m["kind"] == "turn":
        if m["dir"] not in ("left", "right"):
          raise ValueError("a turn goes left or right")
        left = m["dir"] == "left"
      if not (abs(lat) <= 90 and abs(lon) <= 180 and 0 <= hdg <= 360 and isinstance(name, str)):
        raise ValueError("a value is out of range")
    except (KeyError, TypeError) as e:
      raise ValueError("not a mark") from e
    printable = "".join(c for c in name if c.isprintable())
    marks.append(Mark(m["kind"], printable[:MAX_NAME].strip(), lat, lon, hdg, left, m.get("chime") is not False))
  return marks


def save_marks(answer) -> None:
  clean_marks(answer)
  path = marks_path()
  body = json.dumps(answer)
  if path.exists() and path.read_text() == body:
    return
  path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
  partial = path.with_suffix(".partial")
  partial.write_text(body)
  partial.replace(path)


def load_marks() -> list[Mark]:
  try:
    return clean_marks(json.loads(marks_path().read_text()))
  except (OSError, ValueError):
    return []


def bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
  east = (lon2 - lon1) * math.cos(math.radians((lat1 + lat2) / 2))
  return math.degrees(math.atan2(east, lat2 - lat1)) % 360.0


def next_mark(marks: list[Mark], kind: str, lat: float, lon: float, heading: float, speed: float) -> tuple[Mark, float] | None:
  """The nearest mark of a kind that the car is driving toward on that mark's own road, and the meters to it."""
  reach = min(max(speed * NOTICE_TIME, NOTICE_MIN), NOTICE_MAX)
  best = None
  for mark in marks:
    if mark.kind != kind or abs(mark.lat - lat) > 0.01:  # over a kilometer: skip the arithmetic
      continue
    away = distance_m(lat, lon, mark.lat, mark.lon)
    if not PASSED < away < (best[1] if best else reach):
      continue
    toward = bearing(lat, lon, mark.lat, mark.lon)
    if abs(heading_change(toward, mark.hdg)) < ROAD_ANGLE and abs(heading_change(toward, heading)) < FACING_ANGLE:
      best = mark, away
  return best
