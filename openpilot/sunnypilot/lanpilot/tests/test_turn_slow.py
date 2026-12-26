"""Slow for My Turns: what it learns from recorded drives, and the car's speed on the way to a turn with it."""
import json
import math
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest

from opendbc.car import structs
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.car.cruise import V_CRUISE_UNSET
from openpilot.sunnypilot.lanpilot import drive_log, marks, turn_slow
from openpilot.sunnypilot.lanpilot.drive_log import COLUMNS, EARTH_RADIUS

MPH = CV.MPH_TO_MS
LAT, LON = 33.0, -150.0
CORNER = 600.0  # m along the road
RADIUS = 12.0
PROFILE = Path(__file__).parents[4] / "tools/lanpilot_map/test/turn_profile.json"  # the app's tests read it too


def place(s, straight=False):
  """Latitude, longitude and heading s meters along a road that bends left for 100 m, then has a right turn at CORNER."""
  if not hasattr(place, "table"):
    x = np.arange(0, 1200, 0.5)
    bend = np.interp(x, [CORNER - 160, CORNER - 60], [30.0, 0.0])
    turn = np.interp(x, [CORNER - RADIUS, CORNER + RADIUS * 0.6], [0.0, 90.0])
    place.table = [(x, h, np.cumsum(np.cos(np.radians(h))) * 0.5, np.cumsum(np.sin(np.radians(h))) * 0.5) for h in (bend + turn, bend)]
  x, h, north, east = place.table[straight]
  lat = LAT + math.degrees(np.interp(s, x, north) / EARTH_RADIUS)
  return lat, LON + math.degrees(np.interp(s, x, east) / EARTH_RADIUS / math.cos(math.radians(LAT))), float(np.interp(s, x, h)) % 360


def driven(s, corner_speed=8 * MPH, stop=False):
  """How the owner drives it: 45 mph, off the gas early, slow at the corner, maybe after a full stop at the sign."""
  left = CORNER - s
  v = min(45 * MPH, math.sqrt(corner_speed ** 2 + 2 * 1.4 * max(left, 0))) if left > 0 else min(corner_speed - left * 0.15, 30 * MPH)
  return max(0.3, min(v, abs(left - 18) * 0.5)) if stop and 5 < left < 30 else v


def record(name, cruise=False, straight=False, **how):
  rows = []
  for s in np.arange(0, 800, 5.0):
    lat, lon, hdg = place(s, straight)
    v = 40 * MPH if cruise or straight else driven(s, **how)
    rows.append((s / 10, lat, lon, v, hdg, "r", 0, 45 * MPH if cruise else 0, 0, 0, "County Road 5"))
  assert len(rows[0]) == len(COLUMNS)
  directory = drive_log.routes_dir()
  directory.mkdir(parents=True, exist_ok=True)
  (directory / f"{name}.jsonl").write_text("\n".join(json.dumps(r) for r in rows))


def save_turn(**change):
  lat, lon, _ = place(CORNER)
  mark = {"kind": "turn", "name": "Shop turn", "enabled": True, "at": [lat, lon], "hdg": 0, "dir": "right", "speed_mph": 15} | change
  marks.marks_path().parent.mkdir(parents=True, exist_ok=True)
  marks.marks_path().write_text(json.dumps([mark]))


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
  for module in (drive_log, marks, turn_slow):
    monkeypatch.setattr(module, "lanpilot_root", lambda: tmp_path)
  save_turn()


def learn():
  turn_slow.learn_turns(drive_log.routes_dir())
  return turn_slow.load_turns()


class TestLearning:
  def test_the_owners_speeds(self):
    record("1")
    [turn] = learn()
    assert not turn.left
    for meters in (10, 40, 80, 150):
      assert np.interp(meters, turn.meters, turn.speeds) <= driven(CORNER - meters) + 0.5
    assert np.interp(0, turn.meters, turn.speeds) == pytest.approx(8 * MPH, abs=0.5)
    assert turn_slow.learned_count() == (1, 1)

  def test_the_usual_of_several(self):
    for i, mph in enumerate((6, 8, 20)):
      record(str(i), corner_speed=mph * MPH)
    [turn] = learn()
    assert np.interp(0, turn.meters, turn.speeds) == pytest.approx(8 * MPH, abs=0.5)

  def test_a_stop_at_the_sign_becomes_a_slow_turn(self):
    record("1", stop=True)
    [turn] = learn()
    assert turn.speeds.min() >= turn_slow.MIN_CORNER_SPEED
    before = turn.speeds[turn.meters >= 0]
    assert (np.diff(before) >= 0).all(), "it never speeds up on the way to the corner"

  def test_the_saved_speed_can_lower_it(self):
    record("1", corner_speed=14 * MPH)
    save_turn(speed_mph=9)
    [turn] = learn()
    assert turn.speeds.min() == pytest.approx(9 * MPH, abs=0.01)

  @pytest.mark.parametrize("stop", [False, True])
  def test_late_hard_braking_is_moved_earlier(self, stop):
    record("1", stop=stop)
    [turn] = learn()
    before = turn.meters >= 0
    needed = np.diff(turn.speeds[before] ** 2) / 2 / np.diff(turn.meters[before])
    assert needed.max() <= turn_slow.SLOWEST_BRAKING + 0.05

  def test_tuned(self):
    record("1")
    save_turn(speed_mph=12, early_ft=100)
    [turn] = learn()
    for feet in (0, 50, 100):
      assert np.interp(feet / CV.METER_TO_FOOT, turn.meters, turn.speeds) == pytest.approx(12 * MPH, abs=0.05)
    assert np.interp(80 + 100 / CV.METER_TO_FOOT, turn.meters, turn.speeds) == pytest.approx(math.sqrt((12 * MPH) ** 2 + 160), abs=0.5)

  def test_tuned_from_a_drive_on_cruise(self):
    record("1", cruise=True)
    save_turn(speed_mph=12, early_ft=0)
    [turn] = learn()
    assert np.interp(0, turn.meters, turn.speeds) == pytest.approx(12 * MPH, abs=0.01)
    assert np.interp(100, turn.meters, turn.speeds) == pytest.approx(math.sqrt((12 * MPH) ** 2 + 200), abs=0.1)

  @pytest.mark.parametrize("early, feet", [(-50, 0), (5000, turn_slow.MAX_EARLY)])
  def test_tuning_stays_in_bounds(self, early, feet):
    save_turn(early_ft=early)
    assert turn_slow.saved_turns()[0]["early"] == pytest.approx(feet / CV.METER_TO_FOOT)

  def test_the_same_speeds_as_the_app_draws(self):
    known = json.loads(PROFILE.read_text())
    lat, lon = known["mark"]["at"]
    drives = [[dict(zip(known["columns"], row, strict=True)) for row in rows] for rows in known["drives"]]
    for case in known["cases"]:
      save_turn(at=[lat, lon], **case["mark"])
      [mark] = turn_slow.saved_turns()
      passes = [p for rows in drives for p in turn_slow.find_passes(rows, mark)]
      assert [p["own"] for p in passes] == known["own"]
      speeds = turn_slow.slowdown([p for p in passes if p["own"]][:case["passes"]], mark["speed"], mark["early"])
      np.testing.assert_allclose(speeds, case["speeds"], atol=0.02)

  @pytest.mark.parametrize("how", [{"cruise": True}, {"straight": True}])
  def test_drives_that_teach_nothing(self, how):
    record("1", **how)
    assert learn() == []

  @pytest.mark.parametrize("change", [{"dir": "left"}, {"enabled": False}, {"hdg": 180}, {"kind": "stop"}])
  def test_other_marks(self, change):
    record("1")
    save_turn(**change)
    assert learn() == []

  def test_a_bad_file_is_no_turns(self):
    for text in ("x", "[]", '{"turns": [{"dir": "left", "way": [[1, 2]]}]}', '{"turns": [{"dir": "left", "way": 5}]}'):
      turn_slow.turns_path().write_text(text)
      assert turn_slow.load_turns() == [] and turn_slow.learned_count()[0] in (0, 1)

  def test_learns_again_only_after_a_change(self, monkeypatch):
    learner = turn_slow.Learner(drive_log.routes_dir())
    calls = []
    monkeypatch.setattr(turn_slow, "learn_turns", lambda directory: calls.append(directory) or 0)
    learner.update()
    learner.update()
    assert len(calls) == 1
    record("1")
    learner.update()
    assert len(calls) == 2


class Drive:
  """The real planner overlay, with a car that follows its cruise candidate a little late."""
  SET = 45 * MPH

  def __init__(self, monkeypatch, on=True, op_long=True):
    from openpilot.sunnypilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlannerSP
    self.now = 100.0
    monkeypatch.setattr(turn_slow.time, "monotonic", lambda: self.now)
    CP = structs.CarParams(brand="hyundai", openpilotLongitudinalControl=op_long, longitudinalActuatorDelay=0.5)
    self.planner = LongitudinalPlannerSP(CP, structs.CarParamsSP(), MagicMock())
    self.planner.scc.update = MagicMock()
    self.planner.resolver.update = MagicMock()
    self.planner.resolver.distance = 0.0
    self.planner.sla.update = MagicMock()
    self.planner.turn_slow._params = SimpleNamespace(get_bool=lambda key: on)

  def run(self, start=150.0, end=720.0, signal=lambda s: "r", straight=False, gps=lambda s: True, gps_error=0.0, enabled=lambda s: True, v=SET):
    s, a, out = start, 0.0, []
    planner, rng = self.planner, np.random.default_rng(1)
    fix, fix_time = None, 0.0
    frame = 0
    while s < end and frame < 4000:
      if frame % 20 == 0 and gps(s):  # once a second, a little old by the time it is here
        lat, lon, hdg = place(s - 0.2 * v, straight)
        noise = rng.normal(0, gps_error, 2) / turn_slow.M_PER_DEG
        fix, fix_time = SimpleNamespace(latitude=lat + noise[0], longitude=lon + noise[1], bearingDeg=hdg, hasFix=True), self.now - 0.2
      side = signal(s)
      sm = MagicMock()
      sm.logMonoTime = {planner.turn_slow._gps: int(fix_time * 1e9)}
      messages = {
        "carState": SimpleNamespace(vCruiseCluster=self.SET * CV.MS_TO_KPH, vEgo=v, leftBlinker=side == "l", rightBlinker=side == "r"),
        "carControl": SimpleNamespace(enabled=enabled(s), cruiseControl=SimpleNamespace(override=False)),
        "carStateSP": MagicMock(),
        planner.turn_slow._gps: fix or SimpleNamespace(hasFix=False)}
      sm.__getitem__.side_effect = messages.__getitem__
      v_target, _ = planner.update_targets(sm, v, a, self.SET)
      planner.a_cruise = float(planner.update_cruise_accel(float(np.clip(v_target - v, -0.5, 1.5))))
      a += (planner.a_cruise - a) * DT_MDL / 0.4
      v = max(v + a * DT_MDL, 0.0)
      s += v * DT_MDL
      out.append((s, v, a, v_target))
      self.now += DT_MDL
      frame += 1
    return np.array(out)

  @staticmethod
  def at(out, s):
    return out[np.argmin(np.abs(out[:, 0] - s))]


class TestDriving:
  @pytest.fixture(autouse=True)
  def recorded(self):
    record("1")
    learn()

  @pytest.mark.parametrize("gps_error", [0.0, 3.0])
  def test_it_slows_like_the_owner(self, monkeypatch, gps_error):
    drive = Drive(monkeypatch)
    out = drive.run(gps_error=gps_error)
    _, v, _, _ = drive.at(out, CORNER)
    assert 6 * MPH < v < 11 * MPH
    assert drive.at(out, CORNER - 250)[1] > 40 * MPH, "not from far away"
    assert out[:, 2].min() > -1.4
    assert out[:, 1].min() > 5 * MPH, "it never stops"
    assert drive.at(out, 715)[1] > 12 * MPH, "it speeds up again after the turn"

  def test_a_tuned_turn(self, monkeypatch):
    save_turn(speed_mph=12, early_ft=100)
    learn()
    drive = Drive(monkeypatch)
    out = drive.run()
    for feet in (0, 80):
      assert drive.at(out, CORNER - feet / CV.METER_TO_FOOT)[1] == pytest.approx(12 * MPH, abs=1.2)
    assert out[:, 2].min() > -1.4

  @pytest.mark.parametrize("signal", [lambda s: "", lambda s: "l", lambda s: "lr"])
  def test_nothing_without_the_right_signal(self, monkeypatch, signal):
    out = Drive(monkeypatch).run(signal=signal)
    assert out[:, 1].min() > 44 * MPH

  @pytest.mark.parametrize("how", [{"on": False}, {"op_long": False}])
  def test_nothing_when_off(self, monkeypatch, how):
    assert Drive(monkeypatch, **how).run()[:, 3].min() == pytest.approx(Drive.SET)

  def test_signal_off_early_means_going_on(self, monkeypatch):
    out = Drive(monkeypatch).run(signal=lambda s: "r" if s < CORNER - 90 else "", straight=True)
    assert Drive.at(out, 715)[1] > Drive.at(out, CORNER - 85)[1]

  def test_the_signal_may_go_off_in_the_turn(self, monkeypatch):
    out = Drive(monkeypatch).run(signal=lambda s: "r" if s < CORNER - 20 else "")
    assert Drive.at(out, CORNER)[1] < 11 * MPH

  def test_a_short_gps_gap_is_bridged(self, monkeypatch):
    out = Drive(monkeypatch).run(gps=lambda s: not CORNER - 90 < s < CORNER - 40)
    assert Drive.at(out, CORNER)[1] < 11 * MPH

  def test_going_straight_on_ends_it(self, monkeypatch):
    drive = Drive(monkeypatch)
    drive.run(straight=True, end=760)
    assert not drive.planner.turn_slow.active

  def test_the_other_way_is_another_turn(self, monkeypatch):
    drive = Drive(monkeypatch)
    turn = drive.planner.turn_slow._turns[0]
    lat, lon, hdg = place(CORNER - 100)
    assert turn.find(lat, lon, hdg)[0] < 5
    assert turn.find(lat, lon, hdg + 180)[0] == math.inf

  def test_engaging_near_the_corner_starts_slow(self, monkeypatch):
    drive = Drive(monkeypatch)
    out = drive.run(start=CORNER - 150, v=15 * MPH, enabled=lambda s: s > CORNER - 30)
    engaged = out[(out[:, 0] > CORNER - 28) & (out[:, 0] < CORNER)]
    assert engaged[:, 3].max() < 18 * MPH < V_CRUISE_UNSET
