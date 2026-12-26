import base64
import gzip
import json
import os
from types import SimpleNamespace

import pytest

from openpilot.common.realtime import DT_CTRL
from openpilot.sunnypilot.lanpilot import drive_log, link_status, marks, route_live, route_recorder, route_sync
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

  @pytest.mark.parametrize("without_gps, noted", [(1.0, True), (0.7, True), (0.1, False), (0.0, False)])
  def test_missing_gps_is_noted_once(self, tmp_path, without_gps, noted):
    rows = simulate()
    recorder = RouteRecorder(DriveWriter(tmp_path / "routes"))
    for i, row in enumerate(rows):
      recorder.update(FakeSM(row, has_fix=i >= without_gps * len(rows)))
    assert recorder.driven == pytest.approx(drive_log.drive_length(rows), rel=0.05)
    (tmp_path / "no_gps.json").write_text("{}")  # left by an earlier drive
    drive_log.note_missing_gps(tmp_path, recorder.driven, recorder.missed)
    note = drive_log.take_missing_gps(tmp_path)
    assert (note is not None) == noted
    assert drive_log.take_missing_gps(tmp_path) is None

  def test_missing_gps_shows_on_the_home_screen(self, tmp_path):
    from openpilot.common.params import Params
    params = Params()
    params.remove("Offroad_RouteNoGps")
    route_sync.warn_missing_gps(tmp_path)
    assert params.get("Offroad_RouteNoGps") is None
    drive_log.note_missing_gps(tmp_path, 32186.9, 16093.5 + 1000)
    route_sync.warn_missing_gps(tmp_path)
    assert params.get("Offroad_RouteNoGps")["extra"] == "10.6 of 20.0 miles"
    params.remove("Offroad_RouteNoGps")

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
    return SimpleNamespace(status_code=self.statuses.pop(0), content=b"[]", json=list)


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


class TestLive:
  def test_each_send_replaces_the_last_under_one_id(self, tmp_path):
    writer = DriveWriter(tmp_path)
    rows = thin(simulate())
    session = FakeSession(201, 201, 201)
    app = MapApp(CONFIG, session)
    for row in rows[:len(rows) // 2]:
      writer.write(row)
    assert route_live.send_progress(app, tmp_path)
    for row in rows[len(rows) // 2:]:
      writer.write(row)
    assert route_live.send_progress(app, tmp_path)
    writer.close()
    assert sync(app, tmp_path) == 1  # sending during the drive never counts as sent
    assert len({url for _, url, _ in session.calls}) == 1
    first, second, final = (call[2]["json"]["distance_m"] for call in session.calls)
    assert first < second == final

  def test_a_drive_that_may_be_dropped_is_not_sent(self, tmp_path):
    writer = DriveWriter(tmp_path)
    assert not route_live.send_progress(MapApp(CONFIG, FakeSession()), tmp_path)
    for row in simulate()[:20]:
      writer.write(row)
    assert not route_live.send_progress(MapApp(CONFIG, FakeSession()), tmp_path)

  def test_leftovers_from_a_power_cut_are_not_the_current_drive(self, tmp_path):
    for name, age in (("1-00000000.part", 1), ("2-00000000.part", 2)):
      (tmp_path / name).touch()
      os.utime(tmp_path / name, (age, age))
    assert route_live.current_drive(tmp_path).name == "2-00000000.part"

  @pytest.mark.parametrize("network,metered,allow,expected",
                           [("none", False, True, False), ("wifi", False, False, True), ("wifi", True, False, False), ("cell4G", True, True, True)])
  def test_metered_networks_need_the_switch(self, network, metered, allow, expected):
    import openpilot.cereal.messaging as messaging
    device_state = messaging.new_message("deviceState").deviceState
    device_state.networkType, device_state.networkMetered = network, metered

    class SM(dict):
      seen = {"deviceState": True}
    assert route_sync.connected(SM(deviceState=device_state), allow) == expected


class TestLink:
  @pytest.fixture(autouse=True)
  def paths(self, monkeypatch, tmp_path):
    monkeypatch.setattr(link_status, "status_path", lambda: tmp_path / "status.json")
    monkeypatch.setattr(link_status, "BUSY_MIN", 0.)
    monkeypatch.setattr(link_status, "lanpilot_root", lambda: tmp_path)
    monkeypatch.setattr(marks, "lanpilot_root", lambda: tmp_path)
    (tmp_path / "map_app.json").touch()

  @staticmethod
  def status(recording=True, live=True, driving=False, network=True):
    return link_status.read_status(recording, live, driving, network)

  def test_the_reason_it_is_not_sending_comes_first(self, tmp_path):
    link_status.write_status(True)
    assert self.status() == "ONLINE"
    assert self.status(recording=False) == "OFF"
    assert self.status(live=False, driving=True) == "PAUSED"
    assert self.status(network=False) == "OFFLINE"
    (tmp_path / "map_app.json").unlink()
    assert self.status() == "NO KEY"

  def test_an_old_or_missing_contact_is_offline(self, monkeypatch):
    assert self.status() == "OFFLINE"
    link_status.write_status(True)
    now = link_status.time.monotonic()
    monkeypatch.setattr(link_status.time, "monotonic", lambda: now + link_status.ONLINE_FOR + 1)
    assert self.status() == "OFFLINE"

  def test_an_idle_sender_asks_only_now_and_then(self):
    link, session = link_status.Link(), FakeSession(200)
    app = MapApp(CONFIG, session)
    checks = []
    app.check = lambda: checks.append(1)  # so the session's one answer is for the marks
    for _ in range(5):
      link.run(app, lambda: 0)
    assert len(checks) == 1 and self.status() == "ONLINE"
    assert link.run(app, lambda: 2) == 2
    assert len(checks) == 1

  def test_a_refused_key_shows_and_clears(self):
    link = link_status.Link()
    with pytest.raises(SyncError):
      link.run(MapApp(CONFIG, FakeSession(302)), lambda: 0)
    assert self.status() == "ERROR"
    link.run(MapApp(CONFIG, FakeSession(200, 500)), lambda: 0)  # marks it can't have are no error
    assert self.status() == "ONLINE"

  def test_it_tells_when_and_what_it_downloaded(self, monkeypatch):
    now = [1000.]
    monkeypatch.setattr(link_status, "BUSY_MIN", 4.)
    monkeypatch.setattr(link_status.time, "monotonic", lambda: now[0])
    assert link_status.last_contact() is None and link_status.last_download() is None
    seen = []
    app = MapApp(CONFIG, FakeSession(200, 200, 302))
    ask = app.request
    app.request = lambda *args: (seen.append(self.status()), ask(*args))[1]
    link = link_status.Link()
    link.run(app, lambda: 0)
    assert seen == ["OFFLINE", "DOWNLOADING"] and self.status() == "DOWNLOADING"  # still there to be read
    now[0] += 130
    assert self.status() == "ONLINE"
    assert link_status.last_contact() == 130 and link_status.last_download() == (0, 130)
    now[0] += 300
    with pytest.raises(SyncError):
      link.run(app, lambda: 0)
    assert self.status() == "ERROR" and link_status.last_contact() == 430

  def test_a_stuck_request_does_not_show_forever(self, monkeypatch):
    now = [1000.]
    monkeypatch.setattr(link_status.time, "monotonic", lambda: now[0])
    link_status.write_status(True)
    activity = link_status.activity("SENDING")
    activity.__enter__()
    assert self.status() == "SENDING"
    now[0] += link_status.BUSY_MAX
    assert self.status() == "ONLINE"

  @pytest.mark.parametrize("text", ["", "[]", "{}", '{"t": "x", "busy": 5, "marks": null}'])
  def test_a_bad_file_is_no_contact(self, text):
    link_status.status_path().write_text(text)
    assert self.status() == "OFFLINE" and link_status.last_contact() is None and link_status.last_download() is None

  def test_a_file_closed_while_read_is_not_the_apps_fault(self):
    def closed():
      raise FileNotFoundError
    link_status.write_status(True)
    with pytest.raises(FileNotFoundError):
      link_status.Link().run(None, closed)
    assert self.status() == "ONLINE"


HOME = {"kind": "turn", "enabled": True, "name": "Home", "at": [39.0, -98.0], "hdg": 90, "dir": "left", "speed_mph": 12}


class TestMarks:
  @pytest.fixture(autouse=True)
  def root(self, monkeypatch, tmp_path):
    monkeypatch.setattr(marks, "lanpilot_root", lambda: tmp_path)

  @staticmethod
  def coming(west_m=200., north_m=0., heading=90., speed=20., turns=(HOME,), kind="turn"):
    lon = -98.0 - west_m / 86_400
    return marks.next_mark(marks.clean_marks(list(turns)), kind, 39.0 + north_m / 111_195, lon, heading, speed)

  def test_it_shows_on_the_way_to_the_turn_only(self):
    turn, away = self.coming()
    assert turn.name == "Home" and turn.left and away == pytest.approx(200, abs=2)
    assert self.coming(west_m=310) is None  # 15 s ahead at this speed
    assert self.coming(west_m=310, speed=30) is not None
    assert self.coming(west_m=-30) is None  # passed
    assert self.coming(west_m=5) is None  # at the corner
    assert self.coming(heading=270) is None  # driving away
    assert self.coming(west_m=0, north_m=200, heading=180) is None  # on the cross street
    assert self.coming(west_m=-200, heading=270) is None  # from the other side

  def test_the_nearest_of_two(self):
    near = {**HOME, "name": "Gas", "at": [39.0, -98.001]}
    assert self.coming(turns=(HOME, near))[0].name == "Gas"

  def test_a_stop_sign_at_the_same_corner(self):
    stop = {"kind": "stop", "enabled": True, "name": "", "at": [39.0, -98.0], "hdg": 90}
    assert self.coming(turns=(HOME, stop))[0].name == "Home"
    assert self.coming(turns=(HOME, stop), kind="stop")[0].kind == "stop"
    assert self.coming(kind="stop") is None

  def test_a_turn_chimes_unless_turned_off(self):
    turns = marks.clean_marks([HOME, {**HOME, "chime": True}, {**HOME, "chime": False}])
    assert [t.chime for t in turns] == [True, True, False]

  def test_marks_that_are_off_or_speeds_are_left_out(self):
    assert marks.clean_marks([{**HOME, "enabled": False}, {**HOME, "kind": "speed"}]) == []

  @pytest.mark.parametrize("bad", [{}, "x", [1], [{}], [{**HOME, "at": [39]}], [{**HOME, "at": [390, 0]}], [{**HOME, "dir": "up"}], [{**HOME, "name": 5}]])
  def test_a_bad_answer_keeps_the_old_marks(self, bad):
    marks.save_marks([HOME])
    with pytest.raises(ValueError):
      marks.save_marks(bad)
    assert [m.name for m in marks.load_marks()] == ["Home"]

  def test_fetching(self):
    app = MapApp(CONFIG, FakeSession(200, 403))
    app.fetch_marks()
    marks.save_marks([HOME])
    app.fetch_marks()  # refused, as by an older app
    assert len(marks.load_marks()) == 1


class TestProcesses:
  def test_live_needs_both_switches_and_the_car_on(self):
    from openpilot.common.params import Params
    from openpilot.system.manager.process_config import managed_processes
    params = Params()
    live = managed_processes["route_live"]
    for record, send in ((False, True), (True, False), (True, True)):
      params.put_bool("RouteRecorder", record, block=True)
      params.put_bool("RouteLive", send, block=True)
      assert live.should_run(True, params, None) == (record and send)
      assert not live.should_run(False, params, None)
    params.remove("RouteRecorder")
    params.remove("RouteLive")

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


class TestSpinnerInput:
  def test_lines_written_together_are_all_seen(self):
    from openpilot.common.spinner import StdinLines
    r, w = os.pipe()
    try:
      stdin = StdinLines(r)
      assert stdin.read() == []
      os.write(w, b"99\n100\n<finish>\nha")
      assert stdin.read() == ["99", "100", "<finish>"]
      os.write(w, b"lf\n")
      assert stdin.read() == ["half"]
    finally:
      os.close(r)
      os.close(w)
