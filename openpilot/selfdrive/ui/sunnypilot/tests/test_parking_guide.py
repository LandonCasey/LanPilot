import os
from types import SimpleNamespace

import pytest

os.environ["BIG"] = "1"

from openpilot.selfdrive.ui.sunnypilot.onroad import parking_guide
from openpilot.sunnypilot.lanpilot.parking.board import Sighting, Status
from openpilot.sunnypilot.lanpilot.parking.guide import Place

pytestmark = pytest.mark.usefixtures("gui")
FORK = Place(-9.0, 0.0, 0.0)


@pytest.fixture
def drive(params, monkeypatch):
  """Shows the guide the car at each distance from the fork in turn, 0.2 s apart, and counts the chimes."""
  now, status, chimes = [1000.0], [None], []
  cs = SimpleNamespace(vEgo=0.0, gearShifter=parking_guide.car.CarState.GearShifter.drive, steeringAngleDeg=0.0, leftBlinker=False, rightBlinker=False)
  ui_state = SimpleNamespace(params=params, sm={"carState": cs}, CP=SimpleNamespace(steerRatio=12.9, wheelbase=2.72))
  monkeypatch.setattr(parking_guide, "ui_state", ui_state)
  monkeypatch.setattr(parking_guide, "time", SimpleNamespace(monotonic=lambda: now[0]))
  monkeypatch.setattr(parking_guide, "read_status", lambda: status[0])
  monkeypatch.setattr(parking_guide, "ring", lambda: chimes.append(now[0]))
  params.put_bool("ParkingGuide", True, block=True)
  guide = parking_guide.ParkingGuide()

  def _drive(distances):
    chimes.clear()
    for to_go in distances:
      now[0] += 0.2
      status[0] = Status(now[0], {"carport": Sighting(Place(FORK.x - to_go, 0.0, 0.0))}, {"carport": 3, "house": 3}, {"carport": FORK})
      guide._update_state()
    return len(chimes)
  yield _drive
  params.remove("ParkingGuide")


def test_standing_right_on_the_stop_line_chimes_once(drive):
  assert drive([4.0, 3.0, 2.0, 1.0]) == 1  # the guide comes up
  assert drive([0.305, 0.295] * 50) == 1
  assert drive([2.0] * 20) == 0
  assert drive([0.2]) == 1  # a new stop
