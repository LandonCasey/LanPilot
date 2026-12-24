from types import SimpleNamespace

import pytest

from openpilot.cereal import log
from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.sunnypilot.lanpilot import family_mode
from openpilot.sunnypilot.lanpilot.family_mode import KEY, LIMITS, REPLACED_KEY, SAVED_KEY, CarOffWatch, FamilyState
from openpilot.sunnypilot.selfdrive.car.intelligent_cruise_button_management.demand import CONSUMERS
from openpilot.sunnypilot.selfdrive.controls.lib.auto_lane_change import AutoLaneChangeMode
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.common import Mode

PandaType = log.PandaState.PandaType
ALPHA = "AlphaLongitudinalEnabled"
WILD = {key: 5 if key == "AutoLaneChangeTimer" else 3 if key == "SpeedLimitMode" else True for key in LIMITS}


@pytest.fixture
def params():
  with OpenpilotPrefix():
    yield Params()
    family_mode._holding = False


def switch(params, on):
  params.put_bool(KEY, on, block=True)
  family_mode.hold_settings(params)


def values(params):
  return {key: params.get(key, return_default=True) for key in LIMITS}


def fill(params, new):
  for key, value in new.items():
    params.put(key, value, block=True)


class TestSettings:
  def test_the_limits_are_what_they_say(self):
    assert LIMITS["AutoLaneChangeTimer"] == AutoLaneChangeMode.NUDGE
    assert LIMITS["SpeedLimitMode"] == Mode.information
    # nothing is left that presses the cruise buttons
    assert {c.key for c in CONSUMERS} <= set(LIMITS)

  def test_everything_goes_off_and_comes_back(self, params):
    fill(params, WILD)
    switch(params, True)
    assert values(params) == LIMITS
    assert all(family_mode.holds(key) for key in LIMITS)
    switch(params, False)
    assert values(params) == WILD
    assert params.get(SAVED_KEY) is None
    assert not any(family_mode.holds(key) for key in LIMITS)

  def test_what_was_lower_stays_lower(self, params):
    calm = dict.fromkeys(LIMITS, False) | {"AutoLaneChangeTimer": -1, "SpeedLimitMode": 0}
    fill(params, calm)
    switch(params, True)
    assert values(params) == calm
    switch(params, False)
    assert values(params) == calm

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
        if name in ("put", "remove"):
          if self.writes == 0:
            raise PowerLoss
          self.writes -= 1
        return getattr(params, name)

    for writes in range(len(LIMITS) + 1):
      fill(params, WILD)
      switch(params, not on)
      params.put_bool(KEY, on, block=True)
      with pytest.raises(PowerLoss):
        family_mode.hold_settings(Dying(writes))
      family_mode.hold_settings(params)  # the next start
      assert values(params) == (LIMITS if on else WILD)
      switch(params, False)
      assert values(params) == WILD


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
