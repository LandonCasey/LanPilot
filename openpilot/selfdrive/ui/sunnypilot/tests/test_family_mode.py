import os

import pytest

os.environ["BIG"] = "1"

from openpilot.sunnypilot.lanpilot import family_mode
from openpilot.sunnypilot.lanpilot.family_mode import FamilyState

pytestmark = pytest.mark.usefixtures("gui")


@pytest.fixture
def switch(params):
  from openpilot.selfdrive.ui.ui_state import ui_state

  def _switch(on):
    params.put_bool(family_mode.KEY, on, block=True)
    ui_state.update_params()
  yield _switch
  for key in ("AutoLaneChangeTimer", *family_mode.HELD_OFF, "AlphaLongitudinalEnabled", family_mode.REPLACED_KEY):
    params.remove(key)
  _switch(False)


def test_settings_lock_and_follow(params, switch):
  from openpilot.selfdrive.ui.sunnypilot.layouts.settings.steering_sub_layouts.lane_change_settings import LaneChangeSettingsLayout
  params.put_bool("PassPrompt", True, block=True)
  params.put("AutoLaneChangeTimer", 3, block=True)
  layout = LaneChangeSettingsLayout(lambda: None)
  toggle, timer = layout._pass_prompt.action_item, layout._lane_change_timer.action_item
  assert toggle.enabled and toggle.get_state() and timer.get_value() == 3
  for on in (True, False):
    switch(on)
    toggle._update_state()
    timer._update_state()
    assert toggle.enabled == (not on) and timer.enabled
    assert toggle.get_state() == (not on)
    assert timer.get_value() == 3


def test_the_switch_on_the_toggles_panel(params, switch, monkeypatch):
  from openpilot.selfdrive.ui.layouts.settings.toggles import TogglesLayout
  from openpilot.selfdrive.ui.ui_state import UIState, ui_state
  item = TogglesLayout()._family_mode.item
  item.action_item.toggle._callback(True)
  ui_state.update_params()
  assert ui_state.family_state == FamilyState.READY and "next drive" in item.right_value
  params.put_bool(family_mode.REPLACED_KEY, True, block=True)
  ui_state.update_params()
  assert "restart" in item.right_value and "turn the car off" in item.description
  assert item.action_item.enabled
  monkeypatch.setattr(UIState, "engaged", property(lambda _: True))
  assert not item.action_item.enabled


def test_alpha_long_shows_what_the_car_does(params, switch, monkeypatch):
  from opendbc.car.structs import car
  from openpilot.selfdrive.ui.sunnypilot.layouts.settings.alpha_longitudinal_toggles import AlphaLongitudinalToggles
  from openpilot.selfdrive.ui.ui_state import ui_state
  CP = car.CarParams.new_message(brand="hyundai", alphaLongitudinalAvailable=True)
  params.put("CarParamsPersistent", CP.to_bytes(), block=True)
  params.put_bool("AlphaLongitudinalEnabled", True, block=True)
  ui_state.update_params()
  toggles = AlphaLongitudinalToggles()
  item = toggles._alpha_long_toggle.action_item
  toggles.refresh()
  toggles.update_state()
  assert item.enabled and item.get_state()
  switch(True)
  toggles.update_state()
  assert not item.enabled and not item.get_state()
  assert params.get_bool("AlphaLongitudinalEnabled")
  switch(False)
  toggles.update_state()
  assert item.enabled and item.get_state()


def test_only_turns_with_their_chime_on_ring(monkeypatch):
  from openpilot.selfdrive.ui.sunnypilot.onroad import mark_prompt
  rung = []
  monkeypatch.setattr(mark_prompt, "ring", lambda: rung.append(1))
  for chime in (False, True):
    prompt = mark_prompt.MarkPrompt()
    prompt.turn = (mark_prompt.Mark("turn", "Home", 39., -98., 0., chime=chime), 100.)
    prompt._ring(100.)
    assert prompt.showing and len(rung) == chime


def test_saved_turns_are_quiet(params, switch):
  from openpilot.selfdrive.ui.sunnypilot.onroad.mark_prompt import MarkPrompt
  prompt = MarkPrompt()
  prompt.turn = prompt.stop = ("a mark", 10.)
  switch(True)
  prompt._update_state()
  assert not prompt.showing
