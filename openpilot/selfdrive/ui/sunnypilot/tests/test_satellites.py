import os
import time

import pytest

os.environ["BIG"] = "1"

import openpilot.cereal.messaging as messaging

pytestmark = pytest.mark.usefixtures("gui")


class FakeSM:
  def __init__(self, **services):
    self.data = {s: messaging.new_message(s) for s in ("gpsLocation", "gpsLocationExternal")}
    self.seen = dict.fromkeys(self.data, False)
    self.recv_time = dict.fromkeys(self.data, 0.)
    for service, (age, fields) in services.items():
      self.seen[service] = True
      self.recv_time[service] = 100. - age
      for k, v in fields.items():
        setattr(getattr(self.data[service], service), k, v)

  def __getitem__(self, service):
    return getattr(self.data[service], service)


def report(source, states):
  msg = messaging.new_message("qcomGnss", valid=True)
  measurement = msg.qcomGnss.init("measurementReport")
  measurement.source = source
  for sv, state in zip(measurement.init("sv", len(states)), states, strict=True):
    sv.observationState = state
  return msg


def test_counts_tracked_satellites_of_every_constellation():
  from openpilot.selfdrive.ui.sunnypilot.onroad.satellites import SatelliteCounter
  counter, sm = SatelliteCounter(), FakeSM()
  pm = messaging.PubMaster(["qcomGnss"])
  time.sleep(0.1)
  assert counter.update(sm, 100.) is None
  # both arrive between two frames, as they do from the modem
  pm.send("qcomGnss", report("gps", ["track"] * 6 + ["search"] * 3))
  pm.send("qcomGnss", report("glonass", ["track", "idle", "track"]))
  dre = messaging.new_message("qcomGnss", valid=True)
  dre.qcomGnss.init("drMeasurementReport")
  pm.send("qcomGnss", dre)
  time.sleep(0.1)
  assert counter.update(sm, 100.) == 8
  assert counter.update(sm, 102.) == 8
  assert counter.update(sm, 104.) is None
  pm.send("qcomGnss", report("gps", ["search"] * 9))
  time.sleep(0.1)
  assert counter.update(sm, 105.) == 0


def test_a_ublox_receiver_gives_its_own_count():
  from openpilot.selfdrive.ui.sunnypilot.onroad.satellites import SatelliteCounter
  assert SatelliteCounter().update(FakeSM(gpsLocationExternal=(1., {"satelliteCount": 11})), 100.) == 11


@pytest.mark.parametrize("services, locked", [
  ({}, False),
  ({"gpsLocation": (0.5, {"hasFix": True})}, True),
  ({"gpsLocationExternal": (0.5, {"hasFix": True})}, True),
  ({"gpsLocation": (0.5, {"hasFix": False})}, False),
  ({"gpsLocation": (5., {"hasFix": True})}, False),
])
def test_lock_needs_a_recent_position(services, locked):
  from openpilot.selfdrive.ui.sunnypilot.onroad.satellites import has_lock
  assert has_lock(FakeSM(**services), 100.) == locked
