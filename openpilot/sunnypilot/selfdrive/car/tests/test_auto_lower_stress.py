"""
Slow and Speed Up Without Asking (SpeedLimitAutoLower, SpeedLimitAutoRaise) under random signs and presses, with the real resolver, set speed and
prompt text. The seeds are fixed, so a failure repeats.
"""
import random
from types import SimpleNamespace

import pytest

from openpilot.cereal import custom
from opendbc.car.structs import car
from openpilot.common.constants import CV
from openpilot.selfdrive.car.cruise import V_CRUISE_UNSET, VCruiseHelper
from openpilot.sunnypilot.selfdrive.car.cruise_arbiter import LOWER_READ_FRAMES, RAISE_READ_FRAMES
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit import speed_limit_resolver
from openpilot.sunnypilot.selfdrive.selfdrived import events_zp

ButtonType = car.CarState.ButtonEvent.Type
CruiseIntent = custom.CarStateZP.CruiseSession.CruiseIntent
PLUS, MINUS = ButtonType.accelCruise, ButtonType.decelCruise
CP = car.CarParams(pcmCruise=False, brand="hyundai", openpilotLongitudinalControl=True)
FRAMES = 3000  # 30 s


class Drive:
  def __init__(self, seed, auto_raise=False):
    self.rng = random.Random(seed)
    self.helper = VCruiseHelper(CP, custom.CarParamsSP(pcmCruiseSpeed=True))
    self.arbiter = self.helper.cruise_arbiter
    self.arbiter.enabled = self.arbiter.auto_lower = True  # not the params: they would leak into other tests
    self.arbiter.auto_raise = auto_raise
    self.resolver = speed_limit_resolver.SpeedLimitResolver(CP)
    self.sign = 0  # mph the car reads now
    self.read_frames: dict[int, int] = {}  # frames each sign was read for, over its blanks
    self.plan = self.make_plan()
    self.held = None  # the button that is down, and the frame it comes up

  def make_plan(self):
    no_gps = SimpleNamespace(hasFix=False)
    sm = {"carStateSP": SimpleNamespace(speedLimit=self.sign * CV.MPH_TO_MS), "gpsLocation": no_gps, "gpsLocationExternal": no_gps,
          "liveMapDataSP": None}
    self.resolver.update(20.0, sm)
    plan = custom.LongitudinalPlanSP.new_message()
    out = plan.speedLimit.resolver
    out.speedLimit, out.speedLimitFinalLast = self.resolver.speed_limit, self.resolver.speed_limit_final_last
    out.speedLimitValid, out.speedLimitLastValid = self.resolver.speed_limit_valid, self.resolver.speed_limit_last_valid
    out.source = self.resolver.source
    return plan

  @property
  def set_mph(self):
    return round(self.helper.v_cruise_kph * CV.KPH_TO_MPH)

  def prompt(self):
    CS = SimpleNamespace(vCruiseCluster=float(self.helper.v_cruise_cluster_kph))
    return events_zp.speed_limit_pre_active_alert(CP, CS, {"longitudinalPlanSP": self.plan}, False, 0, 0).alert_text_1

  def buttons(self, frame):
    if self.held is not None and frame >= self.held[1]:
      button, self.held = self.held[0], None
      return [car.CarState.ButtonEvent(type=button, pressed=False)]
    if self.held is None and self.rng.random() < (0.006 if self.arbiter.prompting else 0.001):
      self.held = self.rng.choice((PLUS, MINUS)), frame + self.rng.choice((5, 15, 30, 60, 120))
      return [car.CarState.ButtonEvent(type=self.held[0], pressed=True)]
    return []

  def run(self):
    next_sign = 0
    for frame in range(FRAMES):
      if frame >= next_sign:
        self.sign = self.rng.choice((0, 0, 0, 5, 25, 35, 45, 50, 55, 65, 70, 85))
        next_sign = frame + self.rng.choice((5, 10, 50, 90, 150, 250, 800))
        if self.sign:
          self.read_frames = {self.sign: self.read_frames.get(self.sign, 0)}
      if self.sign:
        self.read_frames[self.sign] += 1
      if frame % 5 == 0:
        self.plan = self.make_plan()
      held = self.held and self.held[0]  # before this frame's release
      CS = car.CarState(cruiseState={"available": True}, vEgo=20.0, buttonEvents=self.buttons(frame))
      if frame == 0:
        self.helper.initialize_v_cruise(CS, 70 * CV.MPH_TO_KPH)
      before, taken, shown = self.set_mph, self.arbiter._target_conv(), self.prompt()
      self.helper.update_speed_limit_assist(False, self.plan, self.sign * CV.MPH_TO_MS)
      self.helper.update_v_cruise(CS, True, False)
      yield before, taken, shown, held


@pytest.mark.parametrize("seeds", [range(i, i + 10) for i in range(0, 40, 10)], ids=lambda s: f"seeds{s.start}")
def test_random_drives(monkeypatch, seeds):
  monkeypatch.setattr(events_zp, "IS_MICI", False)
  monkeypatch.setattr(events_zp.SelfdrivedZP, "asks_to_speed_up", True)
  asked = lowered = 0
  for seed in seeds:
    drive = Drive(seed)
    for before, taken, shown, held in drive.run():
      after = drive.set_mph
      assert drive.helper.v_cruise_kph != V_CRUISE_UNSET
      if after > before:
        assert held == PLUS, f"seed {seed}: {before} -> {after} mph without a press"
        if drive.arbiter.last_intent == CruiseIntent.confirm:
          assert f"to {after} mph" in shown, f"seed {seed}: accepted {after} with {shown!r} on the screen"
          asked += 1
      elif after < before and held is None and taken != after:
        read = drive.read_frames.get(after, 0)
        assert read >= LOWER_READ_FRAMES - 5, f"seed {seed}: {before} -> {after} mph for a sign read for {read / 100} s"
        lowered += 1
  assert asked > 3 and lowered > 10, "the drives no longer reach what this is about"


@pytest.mark.parametrize("seeds", [range(i, i + 10) for i in range(0, 40, 10)], ids=lambda s: f"seeds{s.start}")
def test_random_drives_without_asking(seeds):
  raised = 0
  for seed in seeds:
    drive = Drive(seed, auto_raise=True)
    for before, _, _, held in drive.run():
      assert not drive.arbiter.prompting, f"seed {seed}: asked"
      after = drive.set_mph
      if after > before and held is None:
        read = drive.read_frames.get(after, 0)
        assert read >= RAISE_READ_FRAMES - 5, f"seed {seed}: {before} -> {after} mph for a sign read for {read / 100} s"
        raised += 1
  assert raised > 5, "the drives no longer reach what this is about"
