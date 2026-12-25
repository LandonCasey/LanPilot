from types import SimpleNamespace

import pytest

from openpilot.cereal import log
from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.sunnypilot.lanpilot import family_mode
from openpilot.sunnypilot.lanpilot.family_mode import HELD_OFF, KEY, REPLACED_KEY, SAVED_KEY, CarOffWatch, FamilyState

PandaType = log.PandaState.PandaType
ALPHA = "AlphaLongitudinalEnabled"


@pytest.fixture
def params():
  with OpenpilotPrefix():
    yield Params()
    family_mode._held = ()


def switch(params, on):
  params.put_bool(KEY, on, block=True)
  family_mode.hold_settings(params)


def values(params):
  return {key: params.get_bool(key) for key in HELD_OFF}


def fill(params, on):
  for key in HELD_OFF:
    params.put_bool(key, on, block=True)


class TestSettings:
  def test_lanpilot_goes_off_and_comes_back(self, params):
    fill(params, True)
    switch(params, True)
    assert not any(values(params).values())
    assert all(family_mode.holds(key) for key in HELD_OFF)
    switch(params, False)
    assert all(values(params).values())
    assert params.get(SAVED_KEY) is None
    assert not any(family_mode.holds(key) for key in HELD_OFF)

  def test_what_was_off_stays_off(self, params):
    fill(params, False)
    switch(params, True)
    switch(params, False)
    assert not any(values(params).values())

  def test_the_rest_is_not_touched(self, params):
    own = {"AutoLaneChangeTimer": 1, "SpeedLimitMode": 3, "SmartCruiseControlVision": True, "SmartCruiseControlMap": True,
           "LaneTurnDesire": True, "RouteRecorder": True, "RouteLive": True}
    for key, value in own.items():
      params.put(key, value, block=True)
    switch(params, True)
    assert {key: params.get(key) for key in own} == own

  def test_curves_by_map_wait_while_the_jetson_gives_the_position(self, params):
    params.put_bool("SmartCruiseControlMap", True, block=True)
    params.put_bool("UsbGps", True, block=True)
    switch(params, True)
    assert not params.get_bool("SmartCruiseControlMap") and params.get_bool("UsbGps")
    params.put_bool("UsbGps", False, block=True)
    family_mode.hold_settings(params)
    assert params.get_bool("SmartCruiseControlMap")

  def test_what_the_first_version_held_goes_back(self, params):
    params.put(SAVED_KEY, {"AutoLaneChangeTimer": 3, "SpeedLimitMode": 3, "PassPrompt": True}, block=True)
    switch(params, True)
    assert params.get("AutoLaneChangeTimer") == 3 and params.get("SpeedLimitMode") == 3
    assert params.get(SAVED_KEY) == {"PassPrompt": True} and not params.get_bool("PassPrompt")

  def test_a_setting_only_a_newer_version_has_is_left_alone(self, params):
    params.put(SAVED_KEY, {"PassPrompt": True, "NotInThisVersion": True}, block=True)
    switch(params, True)
    switch(params, False)
    assert params.get_bool("PassPrompt")

  def test_something_turned_on_elsewhere_waits(self, params):
    switch(params, True)
    params.put_bool("PassPrompt", True, block=True)
    family_mode.hold_settings(params)
    assert not params.get_bool("PassPrompt")
    switch(params, False)
    assert params.get_bool("PassPrompt")

  @pytest.mark.parametrize("on", [True, False])
  def test_cut_off_at_any_write_loses_nothing(self, params, on):
    class PowerLoss(Exception):
      pass

    class Dying:
      def __init__(self, writes):
        self.writes = writes

      def __getattr__(self, name):
        if name in ("put", "put_bool", "remove"):
          if self.writes == 0:
            raise PowerLoss
          self.writes -= 1
        return getattr(params, name)

    for writes in range(len(HELD_OFF) + 1):
      fill(params, True)
      switch(params, not on)
      params.put_bool(KEY, on, block=True)
      with pytest.raises(PowerLoss):
        family_mode.hold_settings(Dying(writes))
      family_mode.hold_settings(params)  # the next start
      assert set(values(params).values()) == {not on}
      switch(params, False)
      assert all(values(params).values())


class TestAlphaLong:
  def session(self, params):
    """A car start: what card decides, and what it puts on file."""
    long = family_mode.alpha_long_allowed(params)
    family_mode.note_session(params, SimpleNamespace(openpilotLongitudinalControl=long, alphaLongitudinalAvailable=True, passive=False))
    return long

  def test_from_a_running_car_and_back(self, params):
    params.put_bool(ALPHA, True, block=True)
    assert self.session(params)
    switch(params, True)
    assert family_mode.read_state(params, True, False) == FamilyState.RESTART
    # the comma's side restarts with the car on: the radar is still silenced
    assert self.session(params)
    assert family_mode.read_state(params, True, False) == FamilyState.RESTART
    assert family_mode.alpha_long_in_use(params, True)

    params.put_bool(REPLACED_KEY, False, block=True)  # the car was off
    assert family_mode.read_state(params, False, False) == FamilyState.READY
    assert not self.session(params)
    assert family_mode.read_state(params, True, False) == FamilyState.ON
    assert family_mode.read_state(params, True, True) == FamilyState.CAR_FAULT

    switch(params, False)
    assert params.get_bool(ALPHA)
    assert not family_mode.alpha_long_in_use(params, True)  # this drive began without it
    assert family_mode.alpha_long_in_use(params, False)
    assert self.session(params)
    assert family_mode.alpha_long_in_use(params, True)

  def test_alpha_turned_off_by_hand_still_needs_the_restart(self, params):
    params.put_bool(ALPHA, True, block=True)
    self.session(params)
    params.put_bool(ALPHA, False, block=True)
    switch(params, True)
    assert not self.session(params)
    assert family_mode.read_state(params, True, False) == FamilyState.RESTART

  def test_factory_cruise_needs_no_restart(self, params):
    assert not self.session(params)
    switch(params, True)
    assert family_mode.read_state(params, True, False) == FamilyState.ON

  def test_a_car_without_the_choice_is_not_asked_to_restart(self, params):
    family_mode.note_session(params, SimpleNamespace(openpilotLongitudinalControl=True, alphaLongitudinalAvailable=False, passive=False))
    assert not params.get_bool(REPLACED_KEY)

  def test_only_the_car_being_off_clears_it(self, params):
    now = 0.
    watch = CarOffWatch(params, now=lambda: now)
    known, unknown = [SimpleNamespace(pandaType=PandaType.dos)], [SimpleNamespace(pandaType=PandaType.unknown)]
    params.put_bool(REPLACED_KEY, True, block=True)
    for ignition, pandas, wait in ((True, known, 5), (False, unknown, 5), (False, [], 5), (False, known, 0.5), (True, known, 5), (False, known, 0.5)):
      watch.update(ignition, pandas)
      now += wait
      if ignition or pandas is not known:
        watch.update(ignition, pandas)
      assert params.get_bool(REPLACED_KEY)
    now += 1
    watch.update(False, known)
    assert not params.get_bool(REPLACED_KEY)
