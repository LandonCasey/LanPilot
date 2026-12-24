"""Finds the turns in a recorded drive: where, which way, how slow, and how early the driver signaled."""
from itertools import pairwise

from openpilot.sunnypilot.lanpilot.drive_log import distance_m

TURN_ANGLE = 60.0  # deg of heading change that makes a turn
TURN_LENGTH = 80.0  # m it has to happen within; a wider bend is a curve in the road
SETTLED_RATE = 0.4  # deg/m; below this the heading has stopped changing
MAX_TURN_SPEED = 11.2  # m/s (25 mph); faster is a ramp or a bend
MIN_ROAD_SPEED = 8.0  # m/s (18 mph) reached within APPROACH before or after, or it is a parking lot
APPROACH = 200.0  # m
SIGNAL_SEARCH = 600.0  # m


def heading_change(a: float, b: float) -> float:
  """Degrees from heading a to b, right positive."""
  return (b - a + 180.0) % 360.0 - 180.0


def find_turns(rows: list[dict]) -> list[dict]:
  if len(rows) < 3:
    return []
  dist, turned = [0.0], [0.0]  # meters and degrees since the start
  for a, b in pairwise(rows):
    dist.append(dist[-1] + distance_m(a["lat"], a["lon"], b["lat"], b["lon"]))
    turned.append(turned[-1] + heading_change(a["hdg"], b["hdg"]))

  def rate(i: int) -> float:
    return (turned[i + 1] - turned[i]) / max(dist[i + 1] - dist[i], 1.0)

  turns = []
  start = 0
  i = 1
  while i < len(rows):
    while dist[i] - dist[start] > TURN_LENGTH:
      start += 1
    first = max(range(start, i + 1), key=lambda k: abs(turned[i] - turned[k]))
    angle = turned[i] - turned[first]
    if abs(angle) < TURN_ANGLE:
      i += 1
      continue

    sign = 1 if angle > 0 else -1
    end = i
    while end + 1 < len(rows) and sign * rate(end) > SETTLED_RATE:
      end += 1
    while first + 1 < i and sign * rate(first) <= SETTLED_RATE:
      first += 1
    turn = _describe(rows, dist, turned, first, end, sign)
    if turn is not None:
      turns.append(turn)
    start = end
    i = end + 1
  return turns


def _describe(rows, dist, turned, first: int, end: int, sign: int) -> dict | None:
  slowest = min(r["v"] for r in rows[first:end + 1])
  nearby = [r["v"] for r, d in zip(rows, dist, strict=True) if dist[first] - APPROACH <= d <= dist[end] + APPROACH]
  if slowest > MAX_TURN_SPEED or max(nearby) < MIN_ROAD_SPEED:
    return None

  middle = (turned[first] + turned[end]) / 2
  apex = min(range(first, end + 1), key=lambda k: abs(turned[k] - middle))
  side = "r" if sign > 0 else "l"

  # walk back from the turn, or from the signal's last row if it went off as the wheel turned
  k = first
  if rows[k]["sig"] != side and first > 0 and rows[first - 1]["sig"] == side:
    k = first - 1
  signal = None
  while k >= 0 and rows[k]["sig"] == side and dist[first] - dist[k] <= SIGNAL_SEARCH:
    signal = dist[first] - dist[k]
    k -= 1

  approach = [r["v"] for r, d in zip(rows, dist, strict=True) if dist[first] - APPROACH <= d <= dist[first]]
  return {
    "t": rows[apex]["t"],
    "lat": rows[apex]["lat"],
    "lon": rows[apex]["lon"],
    "dir": "right" if sign > 0 else "left",
    "angle": round(abs(turned[end] - turned[first])),
    "hdg": rows[first]["hdg"],  # the road it is taken from
    "v_min": round(slowest, 2),
    "v_approach": round(max(approach), 2),
    "signal_m": None if signal is None else round(signal),
  }
