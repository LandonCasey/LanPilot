import base64
import gzip
import json
import os
from types import SimpleNamespace

import pytest

from openpilot.common.realtime import DT_CTRL
from openpilot.sunnypilot.lanpilot import drive_log, route_recorder, route_sync
from openpilot.sunnypilot.lanpilot.drive_log import COLUMNS, DriveWriter, drives, finish_drives, prune_drives, read_drive, sent_marker
from openpilot.sunnypilot.lanpilot.route_recorder import RouteRecorder, worth_keeping
from openpilot.sunnypilot.lanpilot.route_sync import MapApp, SyncError, check_config, make_upload, sync
from openpilot.sunnypilot.lanpilot.tests.simulated_drive import MPH, simulate
from openpilot.sunnypilot.lanpilot.turns import find_turns

CONFIG = {"url": "https://map.example.workers.dev", "client_id": "id", "client_secret": "secret"}


def thin(rows):
  kept = []
  for row in rows:
    if worth_keeping(row, kept[-1] if kept else None):
      kept.append(row)
  return kept


@pytest.fixture
def drive(tmp_path):
  writer = DriveWriter(tmp_path)
  for row in thin(simulate()):
    writer.write(row)
  writer.close()
  return next(drives(tmp_path))


class FakeSM:
  """A SubMaster holding one simulated row."""
  def __init__(self, row, has_fix=True):
    self.data = {
      "gpsLocationSP": SimpleNamespace(latitude=row["lat"], longitude=row["lon"], bearingDeg=row["hdg"], hasFix=has_fix),
      "carState": SimpleNamespace(vEgo=row["v"], leftBlinker="l" in row["sig"], rightBlinker="r" in row["sig"], brakePressed=bool(row["brake"]),
                                  cruiseState=SimpleNamespace(speedCluster=20., enabled=False)),
      "carStateSP": SimpleNamespace(speedLimit=row["car"]),
      "liveMapDataSP": SimpleNamespace(speedLimit=row["map"], speedLimitValid=row["map"] > 0, roadName=row["road"]),
    }
    self.updated = self.valid = dict.fromkeys(self.data, True)
    self.logMonoTime = dict.fromkeys(self.data, int((1000 + row["t"]) * 1e9))

  def __getitem__(self, service):
    return self.data[service]


class TestRecorder:
  def test_a_drive_is_recorded_and_thinned(self, tmp_path):
    rows = simulate()
    recorder = RouteRecorder(DriveWriter(tmp_path))
    for row in rows:
      recorder.update(FakeSM(row))
    recorder.writer.close()
    recorded = read_drive(next(drives(tmp_path)))
    assert len(rows) / 10 < len(recorded) < len(rows) / 2
    assert recorded[0]["t"] == 0
    assert {r["road"] for r in recorded} == {"Prairie Road", "Mill Street", "Orchid Lane"}
    assert {r["set"] for r in recorded} == {0.}  # cruise is off
    assert max(r["car"] for r in recorded) == pytest.approx(45 * MPH, abs=0.01)

  def test_no_fix_leaves_no_file(self, tmp_path):
    recorder = RouteRecorder(DriveWriter(tmp_path / "routes"))
    for row in simulate():
      recorder.update(FakeSM(row, has_fix=False))
    recorder.writer.close()
    assert not (tmp_path / "routes").exists()

  def test_it_only_listens(self):
    source = open(route_recorder.__file__).read()
    assert "PubMaster" not in source and "Params" not in source and "sendcan" not in source


class TestDriveLog:
  def test_a_power_cut_keeps_the_drive(self, tmp_path):
    writer = DriveWriter(tmp_path)
    for row in thin(simulate()):
      writer.write(row)
    with open(writer.part, "a") as f:
      f.write('[12.5,39.0')
    finish_drives(tmp_path)
    [path] = drives(tmp_path)
    assert len(read_drive(path)) == len(thin(simulate()))

  def test_a_short_shuffle_is_dropped(self, tmp_path):
    writer = DriveWriter(tmp_path)
    for row in simulate()[:20]:
      writer.write(row)
    writer.close()
    assert list(tmp_path.iterdir()) == []

  def test_old_drives_make_room(self, tmp_path):
    for i in range(5):
      path = tmp_path / f"{i}-00000000.jsonl"
      path.write_text("x" * 100)
      sent_marker(path).touch()
      os.utime(path, (i, i))
    prune_drives(tmp_path, max_drives=4, max_bytes=250)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["3-00000000.jsonl", "3-00000000.sent", "4-00000000.jsonl", "4-00000000.sent"]


class TestTurns:
  @pytest.mark.parametrize("rows", [simulate(), thin(simulate())], ids=["every row", "as recorded"])
  def test_finds_both_turns_and_not_the_bend(self, rows):
    right, left = find_turns(rows)
    assert (right["dir"], left["dir"]) == ("right", "left")
    assert right["angle"] == pytest.approx(90, abs=12) and left["angle"] == pytest.approx(90, abs=12)
    assert right["v_min"] == pytest.approx(10 * MPH, abs=0.5)
    assert right["signal_m"] == pytest.approx(200, abs=25)
    assert left["signal_m"] is None

  def test_a_parking_lot_has_no_turns(self):
    rows = [{**r, "v": min(r["v"], 5.)} for r in simulate()]
    assert find_turns(rows) == []

  def test_heading_wraps_through_north(self):
    rows = [{**r, "hdg": (r["hdg"] + 300) % 360} for r in simulate()]
    assert [t["dir"] for t in find_turns(rows)] == ["right", "left"]


class FakeSession:
  def __init__(self, *statuses):
    self.statuses = list(statuses)
    self.calls = []

  def request(self, method, url, **kwargs):
    self.calls.append((method, url, kwargs))
    return SimpleNamespace(status_code=self.statuses.pop(0))


class TestSync:
  def test_upload_holds_the_whole_drive(self, drive):
    upload = make_upload(drive)
    track = json.loads(gzip.decompress(base64.b64decode(upload["track"])))
    assert track["columns"] == list(COLUMNS)
    assert len(track["rows"]) == len(read_drive(drive))
    assert len(upload["turns"]) == 2
    assert upload["distance_m"] == pytest.approx(3010, rel=0.02)
    assert 0 < upload["car_limit_share"] < 1
    assert upload["start_ms"] / 1000 + upload["duration_s"] == pytest.approx(drive.stat().st_mtime, abs=1)

  def test_a_very_long_drive_is_thinned_to_fit(self, monkeypatch):
    rows = thin(simulate())
    monkeypatch.setattr(route_sync, "MAX_TRACK_CHARS", 3000)
    track = route_sync.encode_track(rows)
    assert len(track) <= 3000
    assert len(json.loads(gzip.decompress(base64.b64decode(track)))["rows"]) < len(rows)

  def test_sent_once(self, drive, tmp_path):
    session = FakeSession(201)
    app = MapApp(CONFIG, session)
    assert sync(app, tmp_path) == 1
    assert sync(app, tmp_path) == 0
    [(method, url, kwargs)] = session.calls
    assert (method, url) == ("PUT", f"https://map.example.workers.dev/api/drives/{drive.stem}")
    assert kwargs["headers"] == {"CF-Access-Client-Id": "id", "CF-Access-Client-Secret": "secret"}
    assert kwargs["allow_redirects"] is False

  @pytest.mark.parametrize("status", [302, 401, 403, 500])
  def test_a_failure_is_tried_again(self, drive, tmp_path, status):
    with pytest.raises(SyncError):
      sync(MapApp(CONFIG, FakeSession(status)), tmp_path)
    assert not sent_marker(drive).exists()
    assert sync(MapApp(CONFIG, FakeSession(201)), tmp_path) == 1

  def test_a_refused_drive_does_not_block_the_rest(self, drive, tmp_path):
    assert sync(MapApp(CONFIG, FakeSession(400)), tmp_path) == 0
    assert sent_marker(drive).exists() and drive.exists()

  @pytest.mark.parametrize("url", ["http://map.example.dev", "map.example.dev", "https://", "https://a:b@map.example.dev", "https://map.example.dev/x"])
  def test_only_a_plain_https_address(self, url):
    with pytest.raises(ValueError):
      check_config({**CONFIG, "url": url})

  def test_a_broken_config_is_ignored(self, tmp_path, monkeypatch):
    monkeypatch.setattr(route_sync, "config_path", lambda: tmp_path / "map_app.json")
    assert route_sync.load_config() is None
    for text in ("{", "[]", "{}"):
      (tmp_path / "map_app.json").write_text(text)
      assert route_sync.load_config() is None
    (tmp_path / "map_app.json").write_text(json.dumps(CONFIG))
    assert route_sync.load_config() == CONFIG


class TestProcesses:
  def test_recorder_needs_the_switch_and_the_car_on(self):
    from openpilot.common.params import Params
    from openpilot.system.manager.process_config import managed_processes
    params = Params()
    recorder, sender = managed_processes["route_recorder"], managed_processes["route_sync"]
    params.put_bool("RouteRecorder", False, block=True)
    assert not recorder.should_run(True, params, None)
    params.put_bool("RouteRecorder", True, block=True)
    assert recorder.should_run(True, params, None)
    assert not recorder.should_run(False, params, None)
    assert sender.should_run(False, params, None) and not sender.should_run(True, params, None)
    params.remove("RouteRecorder")

  def test_recorder_is_slower_than_control(self):
    assert 1 / route_recorder.RATE > 10 * DT_CTRL

  def test_storage_is_outside_the_code(self):
    assert "openpilot/sunnypilot" not in str(drive_log.routes_dir())


class TestRealProcess:
  def test_records_from_live_messages_and_stops_cleanly(self, tmp_path):
    import signal
    import subprocess
    import sys
    import time

    import openpilot.cereal.messaging as messaging
    env = {**os.environ, "HOME": str(tmp_path)}
    pm = messaging.PubMaster(route_recorder.SERVICES)
    proc = subprocess.Popen([sys.executable, "-m", "openpilot.sunnypilot.lanpilot.route_recorder"], env=env)
    try:
      assert pm.wait_for_readers_to_update("gpsLocationSP", 20)
      for i in range(60):
        for service in route_recorder.SERVICES:
          msg = messaging.new_message(service, valid=True)
          if service == "gpsLocationSP":
            msg.gpsLocationSP.hasFix = True
            msg.gpsLocationSP.latitude, msg.gpsLocationSP.longitude = 39. + i * 1e-4, -98.
          elif service == "carState":
            msg.carState.vEgo = 20.
          pm.send(service, msg)
        time.sleep(0.05)
    finally:
      proc.send_signal(signal.SIGINT)
      proc.wait(10)
    [path] = list(tmp_path.rglob("*.jsonl"))
    assert not list(tmp_path.rglob("*.part"))
    assert len(read_drive(path)) > 5
