from types import SimpleNamespace

import pytest

from opendbc.car.hyundai.values import HyundaiFlags
from opendbc.car.structs import car
from openpilot.selfdrive.ui.sunnypilot.onroad import pass_prompt


@pytest.mark.parametrize("flags, enabled", [(HyundaiFlags.HAS_BSM.value, True), (0, False)])
def test_needs_blind_spot_monitoring(monkeypatch, flags, enabled):
  """With the real CarParams: a field it no longer has takes the whole driving screen down."""
  CP = car.CarParams.new_message(brand="hyundai", flags=flags).as_reader()
  state = SimpleNamespace(params=SimpleNamespace(get_bool=lambda key: key == "PassPrompt"), CP=CP, CP_SP=None,
                          sm={"selfdriveState": SimpleNamespace(alertSize=0)})
  monkeypatch.setattr(pass_prompt, "ui_state", state)
  monkeypatch.setattr(pass_prompt, "read_traffic", lambda sm: None)
  prompt = pass_prompt.PassPrompt()
  monkeypatch.setattr(prompt._advisor, "update", lambda *_, **__: False)
  prompt._update_state()
  assert prompt._enabled == enabled
