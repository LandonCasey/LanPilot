import pytest
import zstandard

import openpilot.cereal.messaging as messaging
from openpilot.cereal import custom
from openpilot.common.params import Params
from openpilot.sunnypilot.lanpilot import drive_report
from openpilot.sunnypilot.lanpilot.drive_report import HALF_WIDTH, MPH

SECONDS = 10  # per file
VIN = "SECRETVIN12345678"


@pytest.fixture(autouse=True)
def parked():
  Params().put_bool("IsOffroad", True, block=True)
  yield
  Params().remove("IsOffroad")


def write_drive(root, segments=6, fill=0, name="00000004--abcdef0123"):
  """45 mph with a sign for 45, 35, then 45; a close right edge in the middle; rising loss counters."""
  frame = 0
  for seg in range(segments):
    raw = b""
    if seg == 0:
      m = messaging.new_message("carParams")
      m.carParams.carFingerprint, m.carParams.carVin = "HYUNDAI_ELANTRA_HEV_2021", VIN
      raw += m.to_bytes()
      m = messaging.new_message("carParamsSP")
      m.carParamsSP.flags = 2 ** 10
      raw += m.to_bytes()
    for i in range(SECONDS * 100):
      now = int((frame + 1) * 1e7)
      limit = 35 if seg == 3 else 45

      def new(which, *size, now=now):
        m = messaging.new_message(which, *size)
        m.logMonoTime = now
        return m

      m = new("carState")
      m.carState.vEgo, m.carState.canValid = 45 / MPH, True
      m.carState.cruiseState.enabled, m.carState.cruiseState.speedCluster = True, 50 / MPH
      raw += m.to_bytes()
      m = new("carControl")
      m.carControl.latActive = True
      raw += m.to_bytes()
      m = new("controlsState")
      s = m.controlsState.lateralControlState.init("torqueState")
      s.desiredLateralAccel, s.actualLateralAccel, s.output = 1., .8, 1.
      raw += m.to_bytes()
      m = new("carStateSP")
      m.carStateSP.speedLimit = limit / MPH
      raw += m.to_bytes()
      if i % 10 == 0:
        m = new("can", 3 + fill)
        m.can[0].src, m.can[0].address, m.can[0].dat = 2, 0x53E, bytes([i % 256, i % 16, limit, 0, 0, 0, 0, 0])
        m.can[1].src, m.can[1].address, m.can[1].dat = 0, 0x123, bytes([i % 256, 7])
        m.can[2].src, m.can[2].address, m.can[2].dat = 130, 0x777, bytes([limit])
        for n in range(fill):
          m.can[3 + n].src, m.can[3 + n].address, m.can[3 + n].dat = n % 3, 0x200 + n, bytes([frame // 10 % 256, n % 256, 0, 0, 0, 0, 0, frame % 251])
        raw += m.to_bytes()
        m = new("pandaStates", 1)
        m.pandaStates[0].rxBufferOverflow = 500 + seg
        raw += m.to_bytes()
      if i % 5 == 0:
        m = new("modelV2")
        m.modelV2.laneLineProbs = [0., 1., 1., 0.]
        lanes = m.modelV2.init("laneLines", 4)
        for lane, y in zip(lanes, (-5., -1.7, 1.9, 5.), strict=True):
          lane.y = [y]
        edges = m.modelV2.init("roadEdges", 2)
        edges[0].y, edges[1].y = [-4.], [HALF_WIDTH + (.1 if seg == 2 else 1.)]
        m.modelV2.roadEdgeStds = [.1, .1]
        raw += m.to_bytes()
        m = new("longitudinalPlanSP")
        r = m.longitudinalPlanSP.speedLimit.resolver
        r.speedLimit, r.speedLimitValid, r.source = limit / MPH, True, custom.LongitudinalPlanSP.SpeedLimit.Source.car
        raw += m.to_bytes()
      if i == 0:
        m = new("liveMapDataSP")
        m.liveMapDataSP.roadName = "Secret Road"
        raw += m.to_bytes()
      frame += 1
    if seg == segments - 1:
      raw = raw[:-20]  # cut short, as when the car turns off
    d = root / f"{name}--{seg}"
    d.mkdir()
    (d / "rlog.zst").write_bytes(zstandard.compress(raw))


def test_report_reads_a_drive(tmp_path, capsys):
  write_drive(tmp_path)
  before = sorted(tmp_path.rglob("*"))
  drive_report.main(str(tmp_path))
  out = capsys.readouterr().out
  assert "limit from car: 0.0m 45 @45, 0.5m 35 @45, 0.7m 45 @45\n" in out
  assert "limit from map: 0.0m 0 @45\n" in out
  assert "set speed: 0.0m 50 @45\n" in out
  assert "camera sign message 0x53E: bus 2, 600 sent" in out
  assert "nav limit message 0x544: not on any bus" in out
  assert "maybe a limit: bus 2 0x53e byte 2 mph" in out and out.count("maybe a limit") == 1
  assert "turns 0.80 of what's asked, at the torque limit 100.0%" in out
  assert "comma, straight: -4 right of lane center" in out
  assert "to an edge: 1 times\n  0.3m right edge 4 in at 45 mph, straight, comma steering\n" in out
  assert "'panda 0 rxBufferOverflow': 5}" in out
  assert "ends early" in out
  assert VIN not in out and "Secret" not in out and "abcdef0123" not in out
  assert sorted(tmp_path.rglob("*")) == before


def test_short_drives_are_skipped(tmp_path, capsys):
  write_drive(tmp_path, segments=1)
  drive_report.main(str(tmp_path))
  assert "No drive" in capsys.readouterr().out


def test_refuses_while_the_car_is_on(tmp_path, capsys):
  write_drive(tmp_path)
  Params().put_bool("IsOffroad", False, block=True)
  drive_report.main(str(tmp_path))
  assert capsys.readouterr().out.startswith("The car is on")
