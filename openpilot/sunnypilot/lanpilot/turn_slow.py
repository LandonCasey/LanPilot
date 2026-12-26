"""
Slows for a turn saved in the map app the way the owner drove it, while the turn signal points that way.

With the car off, learn_turns() looks through the recorded drives for the times the owner took each saved turn on
their own pedals, and keeps the usual speed at each distance from the corner. Driving, TurnSlow follows it: it only
ever lowers the speed openpilot plans, and only with openpilot's own gas and brakes. It never plans a stop, so a stop
sign at the turn stays the driver's. A saved turn nobody has driven on a recording changes nothing.

A turn tuned in the map app has early_ft: its speed_mph is then the speed to turn at, reached that many feet before the
turn. The app draws the same speeds (tools/lanpilot_map/public/tuning.js); test/turn_profile.json there holds both to it.
"""
import json
import math
import time
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

import numpy as np

from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.realtime import DT_MDL
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.car.cruise import V_CRUISE_UNSET
from openpilot.sunnypilot import PARAMS_UPDATE_PERIOD
from openpilot.sunnypilot.lanpilot.drive_log import EARTH_RADIUS, distance_m, drives, lanpilot_root, read_drive
from openpilot.sunnypilot.lanpilot.marks import MAX_MARKS, marks_path
from openpilot.sunnypilot.lanpilot.turns import heading_change

PARAM = "SlowForMyTurns"
M_PER_DEG = math.radians(1) * EARTH_RADIUS

# learning
MAX_DRIVES = 100  # the newest ones
MAX_PASSES = 7  # of one turn, the newest ones
AT_CORNER = 30.0  # m from the saved spot that a pass has to come
ROAD_ANGLE = 45.0  # deg between the car and the saved road it arrives on
MIN_TURN = 30.0  # deg off that road after the corner, or the car went straight on
TURN_WITHIN = 45.0  # m past the corner
OWN_PEDALS_FROM = 60.0  # m before the corner: from there the owner drove, not cruise
OWN_PEDALS = 0.8  # of those rows
MIN_APPROACH = 60.0  # m
BEFORE, AFTER, STEP = 450.0, 25.0, 5.0  # m
GRID = np.arange(-AFTER, BEFORE + STEP / 2, STEP)  # meters left to the corner

MIN_CORNER_SPEED = 2.5  # m/s; it slows for a turn and never stops for one
MAX_EARLY = 300.0  # ft
SLOWEST_BRAKING = 1.0  # m/s^2; braking later than this is moved earlier. The planner has 1.2.

# driving
MAX_FIX_AGE = 1.0  # s
LOST_FIX = 8.0  # s without a fix to go on by the car's own speed, which is off by a few meters by then
NEAR, STAY_NEAR = 20.0, 30.0  # m from the way the owner drove
STAY_ALONG = 60.0  # m the position may jump along it
MIN_HEADING_SPEED = 3.0  # m/s; slower, the GPS can't tell the direction
MAX_ANGLE = 50.0  # deg between the car and that way
MISSES = 2  # fixes in a row off the way that end it
COMMITTED = 40.0  # m before the corner, from where the signal may go off
LOOKAHEAD = 1.0  # s; the planner reaches a speed about this long after it is asked to


def turns_path() -> Path:
  return lanpilot_root() / "turn_speeds.json"


# ---------- learning, with the car off ----------

def _way_at(rows: list[dict], along: np.ndarray, meters: float) -> dict:
  return rows[int(np.argmin(np.abs(along - meters)))]


def find_passes(rows: list[dict], mark: dict) -> list[dict]:
  """The times this drive took the turn: speed and place at each GRID distance, and whether it was on their own pedals."""
  lat, lon = mark["at"]
  side = -1 if mark["dir"] == "left" else 1
  along = np.concatenate(([0.0], np.cumsum([distance_m(a["lat"], a["lon"], b["lat"], b["lon"]) for a, b in pairwise(rows)])))
  away = np.array([distance_m(r["lat"], r["lon"], lat, lon) if abs(r["lat"] - lat) < 0.01 else math.inf for r in rows])
  passes = []
  near = np.flatnonzero(away < AT_CORNER)
  for visit in np.split(near, np.flatnonzero(np.diff(near) > 1) + 1) if len(near) else ():
    corner = visit[np.argmin(away[visit])]
    left = along[corner] - along  # meters to the corner, negative past it
    if left[0] < MIN_APPROACH or left[-1] > -TURN_WITHIN / 2:
      continue
    came = [r for r, m in zip(rows, left, strict=True) if 5.0 <= m <= 50.0]
    if not any(abs(heading_change(mark["hdg"], r["hdg"])) < ROAD_ANGLE for r in came):
      continue
    if side * heading_change(mark["hdg"], _way_at(rows, left, -TURN_WITHIN)["hdg"]) < MIN_TURN:
      continue
    own = [r["set"] == 0 for r, m in zip(rows, left, strict=True) if 0.0 <= m <= OWN_PEDALS_FROM]
    # left falls along the drive, np.interp wants it rising
    order = left[::-1]
    v, lats, lons = (np.interp(GRID, order, [r[key] for r in reversed(rows)], left=np.nan, right=np.nan) for key in ("v", "lat", "lon"))
    passes.append({"v": v, "lat": lats, "lon": lons, "own": bool(np.mean(own) >= OWN_PEDALS)})
  return passes


def slowdown(passes: list[dict], saved: float, early: float | None = None) -> np.ndarray:
  """The speed to have at each GRID distance: the usual one of these passes, without its stops, and never one that
  needs hard braking to get down from. The speed saved with the turn can lower it. A tuned turn has early, in meters:
  the saved speed is then the one to turn at, reached that far before the turn, and it needs no pass."""
  if not passes:
    passes = [{"v": np.full_like(GRID, V_CRUISE_UNSET)}]
  # far out some passes may not have begun, and there no speed is asked for
  usual = np.nanmedian([np.where(np.isnan(p["v"]), V_CRUISE_UNSET, p["v"]) for p in passes], axis=0)
  in_turn = (GRID >= -20.0) & (GRID <= 0.0)
  corner = max(min(float(usual[in_turn].min()), saved) if early is None else saved, MIN_CORNER_SPEED)
  speeds = np.empty_like(GRID)
  before = GRID >= 0
  # waiting at the corner, or behind a car, is no reason to speed up again on the way there
  speeds[before] = np.maximum.accumulate(np.maximum(usual[before], corner))
  speeds[~before] = np.maximum.accumulate(np.maximum(usual[~before][::-1], corner))[::-1]
  speeds[(GRID >= -10.0) & (GRID <= 0.0)] = corner
  turn = int(np.flatnonzero(before)[0])
  for step, last in ((1, len(GRID) - 1), (-1, 0)):  # from the turn outward, both ways
    for i in range(turn, last, step):
      speeds[i + step] = min(speeds[i + step], math.sqrt(speeds[i] ** 2 + 2 * SLOWEST_BRAKING * STEP))
  return np.where(before, np.interp(GRID - (early or 0.0), GRID[before], speeds[before]), speeds)


def saved_turns() -> list[dict]:
  try:
    answer = json.loads(marks_path().read_text())
  except (OSError, ValueError):
    return []
  turns = []
  for m in answer[:MAX_MARKS] if isinstance(answer, list) else []:
    try:
      if m["kind"] == "turn" and m["enabled"] and m["dir"] in ("left", "right"):
        turns.append({"at": [float(x) for x in m["at"]], "hdg": float(m["hdg"]), "dir": m["dir"], "speed": float(m["speed_mph"]) * CV.MPH_TO_MS,
                      "early": None if m.get("early_ft") is None else min(max(float(m["early_ft"]), 0.0), MAX_EARLY) / CV.METER_TO_FOOT})
    except (KeyError, TypeError, ValueError):
      continue
  return turns


def learn_turns(directory: Path) -> int:
  """Writes how the owner took each saved turn, and says how many were found in the recordings."""
  marks = saved_turns()
  found: list[list[dict]] = [[] for _ in marks]
  for path in list(drives(directory))[:-MAX_DRIVES - 1:-1] if marks else ():
    try:
      rows = read_drive(path)
    except OSError:
      continue
    if len(rows) > 2:
      for mark, passes in zip(marks, found, strict=True):
        if sum(p["own"] for p in passes) < MAX_PASSES:
          passes.extend(find_passes(rows, mark))
  learned = []
  for mark, passes in zip(marks, found, strict=True):
    own = [p for p in passes if p["own"]][:MAX_PASSES]
    # a tuned turn knows its speed, and only needs the way there, which a drive on cruise shows too
    if not own and (mark["early"] is None or not passes):
      continue
    speeds = slowdown(own, mark["speed"], mark["early"])
    newest = (own or passes)[0]
    learned.append({"dir": mark["dir"], "passes": len(own),
                    "way": [[round(float(m), 1), round(float(lat), 6), round(float(lon), 6), round(float(min(v, V_CRUISE_UNSET)), 2)]
                            for m, lat, lon, v in zip(GRID, newest["lat"], newest["lon"], speeds, strict=True) if not math.isnan(lat)]})
  path = turns_path()
  path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
  partial = path.with_suffix(".partial")
  partial.write_text(json.dumps({"saved": len(marks), "turns": learned}))
  partial.replace(path)
  return len(learned)


class Learner:
  """In route_sync: learns again when the saved turns or the recordings changed."""

  def __init__(self, directory: Path):
    self._directory = directory
    self._seen: tuple | None = None

  def update(self) -> None:
    try:
      changed = marks_path().stat().st_mtime if marks_path().exists() else 0.0
      seen = (changed, tuple(sorted(p.name for p in self._directory.glob("*.jsonl"))))
      if seen != self._seen:
        self._seen = seen
        cloudlog.info(f"turn_slow: learned {learn_turns(self._directory)} turns")
    except Exception:  # sending drives goes on without it
      cloudlog.exception("turn_slow: could not learn")


def learned_count() -> tuple[int, int]:
  """Turns learned, and turns saved, for the settings screen."""
  try:
    answer = json.loads(turns_path().read_text())
    return len(answer["turns"]), int(answer["saved"])
  except (OSError, ValueError, KeyError, TypeError):
    return 0, 0


# ---------- driving ----------

@dataclass(frozen=True, eq=False)
class LearnedTurn:
  left: bool
  meters: np.ndarray  # to the corner, rising; the car drives from the last point to the first
  points: np.ndarray  # latitude and longitude there
  speeds: np.ndarray

  def find(self, lat: float, lon: float, heading: float | None, around: float | None = None) -> tuple[float, float]:
    """Meters off the owner's way, and meters left to the corner; inf if it doesn't run the car's way there."""
    if abs(self.points[0][0] - lat) > 0.01:
      return math.inf, math.inf
    p = (self.points - (lat, lon)) * (M_PER_DEG, M_PER_DEG * math.cos(math.radians(lat)))  # north, east of the car
    a, d = p[1:], p[:-1] - p[1:]  # the way it is driven
    length = np.maximum(np.hypot(d[:, 0], d[:, 1]), 0.1)
    share = np.clip(-np.sum(a * d, axis=1) / length ** 2, 0.0, 1.0)
    off = np.hypot(*(a + share[:, None] * d).T)
    left = self.meters[1:] - share * (self.meters[1:] - self.meters[:-1])
    if heading is not None:
      same_way = (d @ (math.cos(math.radians(heading)), math.sin(math.radians(heading)))) / length > math.cos(math.radians(MAX_ANGLE))
      off = np.where(same_way, off, math.inf)
    if around is not None:
      off = np.where(np.abs(left - around) < STAY_ALONG, off, math.inf)
    best = int(np.argmin(off))
    return float(off[best]), float(left[best])


def load_turns() -> list[LearnedTurn]:
  turns = []
  try:
    for t in json.loads(turns_path().read_text())["turns"]:
      way = np.array(t["way"], dtype=float)
      speeds = way[:, 3]
      if way.ndim != 2 or len(way) < 10 or not np.isfinite(way).all() or speeds.min() < MIN_CORNER_SPEED - 0.01 or (np.diff(way[:, 0]) <= 0).any():
        raise ValueError("not a turn")
      turns.append(LearnedTurn(t["dir"] == "left", way[:, 0], way[:, 1:3], speeds))
  except FileNotFoundError:
    pass
  except (OSError, ValueError, KeyError, TypeError, IndexError) as e:
    cloudlog.warning(f"turn_slow: {e}")
  return turns


class TurnSlow:
  """In plannerd: the speed for the learned turn the car is signaling for, V_CRUISE_UNSET without one."""

  def __init__(self, CP, gps_service: str, params: Params | None = None):
    self._params = params or Params()
    self._gps = gps_service
    self._able = bool(CP.openpilotLongitudinalControl)
    self._turns = load_turns() if self._able else []
    self._on = False
    self._frame = -1
    self._fix_mono = 0
    self._now = 0.0
    self._lost = 0.0  # s since the last good fix
    self._misses = 0
    self.turn: LearnedTurn | None = None
    self.left = 0.0  # m to its corner
    self.v_target = float(V_CRUISE_UNSET)

  @property
  def active(self) -> bool:
    return self.v_target < V_CRUISE_UNSET

  def _end(self) -> None:
    self.turn = None
    self._misses = 0
    self._lost = 0.0

  def _take_fix(self, sm, v_ego: float, signaled: int) -> None:
    """signaled is -1 for left, 1 for right, 0 for neither or both."""
    gps, mono = sm[self._gps], sm.logMonoTime[self._gps]
    age = time.monotonic() - mono * 1e-9
    if mono == self._fix_mono or not gps.hasFix or age > MAX_FIX_AGE:
      return
    self._fix_mono = mono
    heading = gps.bearingDeg if v_ego > MIN_HEADING_SPEED else None
    if self.turn is not None:
      off, left = self.turn.find(gps.latitude, gps.longitude, heading, around=self.left)
      if off < STAY_NEAR:
        self.left, self._misses, self._lost = left - v_ego * age, 0, 0.0
        return
      self._misses += 1
      if self._misses >= MISSES:
        self._end()
    elif signaled and heading is not None:
      found = [(*turn.find(gps.latitude, gps.longitude, heading), turn) for turn in self._turns if turn.left == (signaled < 0)]
      found = [f for f in found if f[0] < NEAR and f[1] > 5.0]
      if found:
        _, left, self.turn = min(found, key=lambda f: f[1])
        self.left, self._misses, self._lost = left - v_ego * age, 0, 0.0

  def update(self, sm, enabled: bool, override: bool, v_ego: float) -> float:
    self._frame += 1
    if self._frame % int(PARAMS_UPDATE_PERIOD / DT_MDL) == 0:
      self._on = self._able and self._params.get_bool(PARAM)
    self.v_target = float(V_CRUISE_UNSET)
    if not (self._on and self._turns):
      self._end()
      return self.v_target

    CS = sm['carState']
    signaled = int(CS.rightBlinker) - int(CS.leftBlinker)
    if self.turn is not None:
      self.left -= v_ego * DT_MDL
      self._lost += DT_MDL
    self._take_fix(sm, v_ego, signaled)
    if self.turn is not None:
      wrong_signal = signaled != (-1 if self.turn.left else 1)
      if self.left <= self.turn.meters[0] or self._lost > LOST_FIX or (wrong_signal and self.left > COMMITTED):
        self._end()
    # followed while disengaged too, so that engaging at the corner starts from its speed
    if self.turn is not None and enabled and not override:
      # the corner's own speed is kept until the car is past it
      ahead = self.left - v_ego * LOOKAHEAD
      self.v_target = float(np.interp(ahead if self.left > 0 and ahead > 0 else min(self.left, 0.0), self.turn.meters, self.turn.speeds))
    return self.v_target
