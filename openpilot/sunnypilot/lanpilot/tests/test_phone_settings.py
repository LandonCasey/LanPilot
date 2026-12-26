"""LanPilot's settings on sunnylink's page, for changing them from a phone."""
import base64

import pytest

from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.sunnypilot.lanpilot.family_mode import HELD_OFF, KEY
from openpilot.sunnypilot.lanpilot.hand_steer import SPEED_PARAM, TOP_SPEEDS
from openpilot.sunnypilot.sunnylink.athena import sunnylinkd
from openpilot.sunnypilot.sunnylink.tools.generate_settings_schema import _walk_all_items, generate_schema

GAPS = {f"{spot}{side}": 96 for spot in ("ParkingGap", "ParkingHouseGap") for side in ("Left", "Right", "Front")}
SETTINGS = {**dict.fromkeys(HELD_OFF, True), "ParkingHouseOnRight": True, "ParkingBigMarkers": True, "RouteRecorder": True,
            "RouteLive": True, "SpeedLimitAutoRaise": True, "UsbGps": True, "UsbGpsDistance": 15, SPEED_PARAM: len(TOP_SPEEDS) - 1, **GAPS}


@pytest.fixture
def items():
  found = {}
  _walk_all_items(generate_schema(), lambda item: found.update({item["key"]: item}))
  return found


@pytest.mark.parametrize("key", SETTINGS)
def test_can_be_set_from_the_phone(items, key):
  assert not items[key].get("blocked")
  params = Params()
  params.remove(key)
  value = SETTINGS[key]
  sunnylinkd.saveParams({key: base64.b64encode(str(int(value)).encode()).decode()})
  assert params.get(key) == value


def test_family_mode_is_only_switched_in_the_car(items):
  assert items[KEY]["blocked"] and KEY in sunnylinkd.BLOCKED_PARAMS
  for key in HELD_OFF:
    assert {"type": "param", "key": KEY, "equals": False} in items[key]["enablement"], key


def test_controller_speeds_are_the_real_ones(items):
  assert [(o["value"], o["label"]) for o in items[SPEED_PARAM]["options"]] == \
    [(i, f"{v * CV.MS_TO_MPH:.3g} mph") for i, v in enumerate(TOP_SPEEDS)]
