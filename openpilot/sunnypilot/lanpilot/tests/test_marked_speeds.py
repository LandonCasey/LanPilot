import math
from datetime import datetime
from types import SimpleNamespace

import pytest

from openpilot.cereal import custom
from openpilot.common.constants import CV
from openpilot.sunnypilot.lanpilot import marked_speeds, school_zones
from openpilot.sunnypilot.lanpilot.marked_speeds import MarkedLimit, clean_speeds
from openpilot.sunnypilot.lanpilot.marks import clean_marks
from openpilot.sunnypilot.lanpilot.school_zones import SchoolHours, clean_zones
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit import speed_limit_resolver
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_resolver import SpeedLimitResolver

Source = custom.LongitudinalPlanSP.SpeedLimit.Source
M_NORTH = 1 / 111195
M_EAST = M_NORTH / math.cos(math.radians(33))
MPH = CV.MPH_TO_MS

# a made-up road, 1.1 km north along the 87th meridian
ROAD = [[33.0 + 0.001 * i, -87.0] for i in range(11)]
MARK = {"kind": "speed", "name": "Road", "enabled": True, "speed_mph": 45, "path": ROAD, "both_ways": False}
ON_ROAD = (33.005, -87.0, 0.0)
SCHOOL_RUN = datetime(2027, 1, 13, 7, 30)  # a Wednesday


@pytest.fixture
def clock(monkeypatch):
  t = SimpleNamespace(t=100.0)
  monkeypatch.setattr(marked_speeds, "time", SimpleNamespace(monotonic=lambda: t.t))
  return t


def drive(limit, clock, position, seconds=3, v=20.0):
  """mph after driving there that long."""
  for _ in range(seconds):
    clock.t += 1.0
    out = limit.update(position, v)
  return round(out / MPH)


@pytest.mark.parametrize("position, mph", [
  (ON_ROAD, 45),
  ((33.0053, -87.0 + 20 * M_EAST, 15.0), 45),  # GPS a little off
  ((33.005, -87.0, 180.0), 0),  # the other way
  ((33.005, -87.0, 90.0), 0),  # a crossing street
  ((33.005, -87.0 + 60 * M_EAST, 0.0), 0),  # the next street over
  ((33.0 - 60 * M_NORTH, -87.0, 0.0), 0),  # before it starts
  ((33.01 + 60 * M_NORTH, -87.0, 0.0), 0),  # past its end
])
def test_counts_only_on_its_road_and_in_its_direction(clock, position, mph):
  assert drive(MarkedLimit(clean_speeds([MARK])), clock, position) == mph


def test_both_ways(clock):
  marked = MarkedLimit(clean_speeds([{**MARK, "both_ways": True}]))
  assert drive(marked, clock, (33.005, -87.0, 180.0)) == 45
  assert drive(marked, clock, (33.005, -87.0, 90.0)) == 0


def test_one_reading_changes_nothing(clock):
  marked = MarkedLimit(clean_speeds([MARK]))
  assert drive(marked, clock, ON_ROAD, 1) == 0
  assert drive(marked, clock, ON_ROAD, 1) == 45
  assert drive(marked, clock, (33.005, -87.0 + 200 * M_EAST, 0.0), 1) == 45
  assert drive(marked, clock, ON_ROAD, 2) == 45


def test_stopping_or_a_lost_fix_keeps_the_answer(clock):
  marked = MarkedLimit(clean_speeds([MARK]))
  drive(marked, clock, ON_ROAD)
  assert drive(marked, clock, None) == 45
  assert drive(marked, clock, (33.005, -87.0, 90.0), v=1.0) == 45


def test_slower_stretch_inside_a_longer_mark_and_a_frontage_road(clock):
  inside = {**MARK, "speed_mph": 35, "path": ROAD[4:7]}
  frontage = {**MARK, "speed_mph": 25, "path": [[lat, lon + 25 * M_EAST] for lat, lon in ROAD]}
  marked = MarkedLimit(clean_speeds([MARK, inside, frontage]))
  assert drive(marked, clock, (33.002, -87.0, 0.0)) == 45
  assert drive(marked, clock, ON_ROAD) == 35
  assert drive(marked, clock, (33.009, -87.0, 0.0)) == 45


def test_points_left_while_waiting_do_not_match_a_crossing_road(clock):
  waiting = [[33.005 + 1e-6 * i, -87.0 + 2 * M_EAST * (i % 2)] for i in range(20)]
  marked = MarkedLimit(clean_speeds([{**MARK, "path": ROAD[:6] + waiting + ROAD[6:]}]))
  assert drive(marked, clock, (33.005, -87.0, 90.0)) == 0


@pytest.mark.parametrize("change", [
  {"speed_mph": 200}, {"speed_mph": None}, {"path": [ROAD[0]]}, {"path": [ROAD[0], ROAD[0]]}, {"path": 3}, {"path": [[float("nan"), 0], ROAD[0]]},
  {"path": [[1, 2, 3], ROAD[0]]}, {"both_ways": None}, {"enabled": False}, {"kind": "turn"},
])
def test_bad_or_disabled_mark_is_left_out(change):
  assert [m.speed_mph for m in clean_speeds([{**MARK, **change}, MARK])] == [45]


def test_other_readers_leave_it_alone():
  assert clean_marks([MARK]) == [] and clean_zones([MARK]) == [] and clean_speeds({"error": 1}) == []


class Drive:
  """The resolver on the marked road."""
  def __init__(self, monkeypatch, clock, zones=()):
    fake = SimpleNamespace(monotonic=lambda: clock.t)
    monkeypatch.setattr(school_zones, "time", fake)
    monkeypatch.setattr(speed_limit_resolver, "time", fake)
    self.clock = clock
    self.resolver = SpeedLimitResolver()
    self.resolver.policy = 2
    self.resolver._family_mode = False
    self.resolver._marked = MarkedLimit(clean_speeds([MARK]))
    self.resolver._school_hours = {s: SchoolHours(list(zones), lambda: SCHOOL_RUN) for s in (Source.car, Source.map)}
    self.resolver.update_params = lambda: None

  def __call__(self, position=ON_ROAD, map_mph=0, fix=True, seconds=3):
    service = self.resolver._gps_location_service
    for _ in range(seconds):
      self.clock.t += 1.0
      if fix:
        self.fix_t = self.clock.t
      sm = type("SM", (dict,), {"logMonoTime": {service: int(self.fix_t * 1e9)}})({
        "carStateSP": SimpleNamespace(speedLimit=0.0),
        "liveMapDataSP": SimpleNamespace(speedLimit=map_mph * MPH, speedLimitValid=map_mph > 0, speedLimitAhead=0.0, speedLimitAheadValid=False,
                                         speedLimitAheadDistance=0.0),
        service: SimpleNamespace(unixTimestampMillis=0, latitude=position[0], longitude=position[1], bearingDeg=position[2], hasFix=True)})
      self.resolver.update(20.0, sm)
    return round(self.resolver.speed_limit / MPH), self.resolver.source


ELSEWHERE = (33.005, -87.5, 0.0)


def test_mark_wins_over_the_map_on_its_road_only(monkeypatch, clock):
  go = Drive(monkeypatch, clock)
  assert go() == (45, Source.map)
  assert go(map_mph=55) == go(map_mph=35) == (45, Source.map)
  assert go(ELSEWHERE, map_mph=55) == (55, Source.map)
  assert go(ELSEWHERE) == (0, Source.none)


def test_mark_ends_with_the_gps(monkeypatch, clock):
  go = Drive(monkeypatch, clock)
  go()
  assert go(map_mph=55, fix=False, seconds=8) == (45, Source.map)
  assert go(map_mph=55, fix=False, seconds=4) == (0, Source.none)
  assert go(map_mph=55, seconds=1)[0] == 55  # it has to be found again


def test_family_mode_ignores_marks(monkeypatch, clock):
  go = Drive(monkeypatch, clock)
  go()
  go.resolver._family_mode = True
  assert go(seconds=1) == (0, Source.none)
  assert go(map_mph=55) == (55, Source.map)


def test_school_speed_in_its_hours_stays_below_the_mark(monkeypatch, clock):
  zones = clean_zones([{**MARK, "kind": "school", "speed_mph": 25, "hours": [["07:15", "08:15"]], "days": [3]}])
  go = Drive(monkeypatch, clock, zones)
  assert go(map_mph=25) == (25, Source.map)
  assert go(map_mph=55) == (45, Source.map)
  for h in go.resolver._school_hours.values():
    h.now = lambda: SCHOOL_RUN.replace(hour=12)
  assert go(map_mph=25) == (45, Source.map)
