from datetime import datetime
from types import SimpleNamespace

import pytest

from openpilot.cereal import custom
from openpilot.common.constants import CV
from openpilot.sunnypilot.lanpilot import school_zones
from openpilot.sunnypilot.lanpilot.marks import clean_marks
from openpilot.sunnypilot.lanpilot.school_zones import CARRY, SchoolHours, clean_zones
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_resolver import SpeedLimitResolver

Source = custom.LongitudinalPlanSP.SpeedLimit.Source

# made up: a road running 500 m north
SOUTH, NORTH = (33.0, -87.0), (33.0045, -87.0)
MARK = {"kind": "school", "name": "School", "enabled": True, "speed_mph": 25, "path": [SOUTH, NORTH],
        "hours": [["07:15", "08:15"], ["14:45", "15:45"]], "days": [1, 2, 3, 4, 5]}
INSIDE = (33.002, -87.0, 0.0)  # driving north, along it
FAR = (33.05, -87.0, 0.0)
M_NORTH, M_EAST = 1 / 111195, 1 / 93255  # degrees per meter there

SCHOOL_RUN = datetime(2027, 1, 13, 7, 30)  # a Wednesday
NOON = datetime(2027, 1, 13, 12, 0)
SATURDAY = datetime(2027, 1, 16, 7, 30)

MPH_25, MPH_35 = 25 * CV.MPH_TO_MS, 35 * CV.MPH_TO_MS


@pytest.fixture
def clock(monkeypatch):
  c = SimpleNamespace(t=1000.0)
  monkeypatch.setattr(school_zones.time, "monotonic", lambda: c.t)
  return c


def hours(now):
  return SchoolHours(clean_zones([MARK]), lambda: now)


@pytest.mark.parametrize("now, position, limit, kept", [
  (SCHOOL_RUN, INSIDE, MPH_25, True),
  (datetime(2027, 1, 13, 8, 15), INSIDE, MPH_25, False),  # the posted end
  (NOON, INSIDE, MPH_25, False),
  (SATURDAY, INSIDE, MPH_25, False),
  (NOON, INSIDE, MPH_35, True),  # the road's own limit
  (NOON, FAR, MPH_25, True),  # another road
  (NOON, None, MPH_25, True),  # no position
  (None, INSIDE, MPH_25, True),  # no clock
])
def test_only_the_school_limit_out_of_hours_is_dropped(clock, now, position, limit, kept):
  assert hours(now).filter(limit, position, 15.0) == (limit if kept else 0.0)


def test_limit_ahead_on_the_map(clock):
  before = (32.997, -87.0, 0.0)  # 330 m south of the zone
  assert hours(NOON).filter(MPH_25, before, 15.0, ahead=340.0) == 0.0
  assert hours(NOON).filter(MPH_25, before, 15.0) == MPH_25


def test_dropped_sign_stays_dropped_past_the_zone_until_it_changes(clock):
  h = hours(NOON)
  assert h.filter(MPH_25, INSIDE, 15.0) == 0.0
  clock.t += 1.0
  assert h.filter(MPH_25, FAR, 15.0) == 0.0
  assert h.filter(MPH_35, FAR, 15.0) == MPH_35
  assert h.filter(MPH_25, FAR, 15.0) == MPH_25


@pytest.mark.parametrize("position, kept", [
  ((33.002, -87.0, 180.0), False),  # the other way
  ((33.0 - 140 * M_NORTH, -87.0, 0.0), False),  # its sign is already in view
  ((33.0 - 200 * M_NORTH, -87.0, 0.0), True),
  ((33.002, -87.0 + 20 * M_EAST, 10.0), False),  # GPS a little off
  ((33.002, -87.0 + 80 * M_EAST, 0.0), True),  # the next street over
  ((33.002, -87.0, 90.0), True),  # a street that crosses it
])
def test_another_road_near_the_zone_keeps_its_own_limit(clock, position, kept):
  assert hours(NOON).filter(MPH_25, position, 15.0) == (MPH_25 if kept else 0.0)


def test_turning_off_the_zones_road_brings_the_limit_back(clock):
  h = hours(NOON)
  assert h.filter(MPH_25, INSIDE, 10.0) == 0.0
  clock.t += 1.0
  assert h.filter(MPH_25, (33.002, -87.0 + 60 * M_EAST, 90.0), 10.0) == MPH_25


def test_hours_beginning_without_a_position_bring_the_limit_back(clock):
  """Waiting in line at the school, or out of GPS, when its hours start."""
  now = [datetime(2027, 1, 13, 7, 14)]
  h = SchoolHours(clean_zones([MARK]), lambda: now[0])
  assert h.filter(MPH_25, INSIDE, 15.0) == 0.0
  clock.t += 1.0
  assert h.filter(MPH_25, None, 0.0) == 0.0
  now[0] = datetime(2027, 1, 13, 7, 15)
  clock.t += 1.0
  assert h.filter(MPH_25, None, 0.0) == MPH_25


def test_dropped_sign_does_not_carry_forever(clock):
  h = hours(NOON)
  h.filter(MPH_25, INSIDE, 20.0)
  for _ in range(int(CARRY / 20.0) + 2):
    clock.t += 1.0
    limit = h.filter(MPH_25, FAR, 20.0)
  assert limit == MPH_25


@pytest.mark.parametrize("change", [
  {"hours": []}, {"hours": [["8:00", "09:00"]]}, {"hours": [["09:00", "08:00"]]}, {"hours": None}, {"days": []}, {"days": [8]},
  {"path": [SOUTH]}, {"path": 3}, {"path": [[float("nan"), 0], NORTH]}, {"speed_mph": 0}, {"speed_mph": None}, {"enabled": False},
])
def test_bad_or_disabled_zone_is_left_out(change):
  assert clean_zones([{**MARK, **change}, MARK]) == clean_zones([MARK])


def test_other_marks_and_junk():
  assert clean_zones({"error": 1}) == clean_zones([3, {}, {"kind": "stop"}]) == []
  assert clean_marks([MARK]) == []


def test_local_time_is_central(monkeypatch):
  monkeypatch.setattr(school_zones, "system_time_valid", lambda: True)
  now = school_zones.local_time()
  assert now is not None and now.utcoffset().total_seconds() in (-5 * 3600, -6 * 3600)
  monkeypatch.setattr(school_zones, "system_time_valid", lambda: False)
  assert school_zones.local_time() is None


@pytest.mark.parametrize("now, expected", [(NOON, (MPH_35, Source.map)), (SCHOOL_RUN, (MPH_25, Source.car))])
def test_resolver_uses_the_other_source_out_of_hours(monkeypatch, now, expected):
  resolver = SpeedLimitResolver()
  resolver.policy = 2
  resolver._school_hours = {s: hours(now) for s in (Source.car, Source.map)}
  service = resolver._gps_location_service

  class SM(dict):
    logMonoTime = {service: int(school_zones.time.monotonic() * 1e9)}

  sm = SM({
    "carStateSP": SimpleNamespace(speedLimit=MPH_25),
    "liveMapDataSP": SimpleNamespace(speedLimit=MPH_35, speedLimitValid=True, speedLimitAhead=0.0, speedLimitAheadValid=False, speedLimitAheadDistance=0.0),
    service: SimpleNamespace(unixTimestampMillis=school_zones.time.monotonic() * 1e3, latitude=INSIDE[0], longitude=INSIDE[1],
                             bearingDeg=INSIDE[2], hasFix=True),
  })
  resolver.update(15.0, sm)
  assert (resolver.speed_limit, resolver.source) == pytest.approx(expected)
