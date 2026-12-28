import importlib.util
import json
import math
import os
import pty
import re
import secrets
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import openpilot.cereal.messaging as messaging
from openpilot.common.basedir import BASEDIR
from openpilot.sunnypilot.lanpilot import usb_gps
from openpilot.sunnypilot.lanpilot.jetlink_gps import JetlinkGps
from openpilot.sunnypilot.lanpilot.usb_gps import DelayMeter, JetsonGps

PROGRAM = Path(BASEDIR) / "tools/lanpilot/jetson_gps/lanpilot_gps.py"
KEY = "abcdefghijklmnopqrstuvwxyz"

spec = importlib.util.spec_from_file_location("lanpilot_gps", PROGRAM)
assert spec is not None and spec.loader is not None
jetson_side: Any = importlib.util.module_from_spec(spec)
spec.loader.exec_module(jetson_side)


def nav_pvt(lat=39.0, lon=-98.0, second=0, has_fix=True, satellites=17, speed=20.0, bearing=90.0) -> bytes:
  payload = struct.pack("<IHBBBBBBIiBBBBiiiiIIiiiiiIIHB5xihH", 0, 2026, 12, 24, 9, second // 60, second % 60, 7, 0, 0, 3 if has_fix else 0,
                        int(has_fix), 0, satellites, round(lon * 1e7), round(lat * 1e7), 400_000, 400_000, 1500, 2000, 0, round(speed * 1e3), 0,
                        round(speed * 1e3), round(bearing * 1e5), 300, 50_000, 120, 0, 0, 0, 0)
  return jetson_side.ubx(jetson_side.NAV_PVT, payload)


def fix_packet(seq=1, session=5, read_at=100.0, key=KEY, frame=None, **kwargs) -> bytes:
  data = jetson_side.FIX.pack(jetson_side.FIX_MAGIC, session, seq, read_at) + (frame or nav_pvt(**kwargs))
  return jetson_side.sign(key.encode(), data)


class TestReader:
  def test_finds_messages_in_noise_and_pieces(self):
    good = nav_pvt()
    damaged = bytearray(nav_pvt(second=1))
    damaged[30] ^= 1
    stream = b"$GNRMC,,V*00\r\n\xb5" + good + bytes(damaged) + b"\xb5\x62\x01\x07\xff\xff" + nav_pvt(second=2)
    reader, found = jetson_side.UbxReader(), []
    for i in range(0, len(stream), 7):
      found += reader.add(stream[i:i + 7])
    assert found == [good, nav_pvt(second=2)]

  def test_settings_message(self):
    message = jetson_side.settings_message()
    assert message[:4] == b"\xb5\x62\x06\x8a"
    assert message[6:10] == b"\x00\x01\x00\x00"  # RAM only
    assert b"\x01\x00\x21\x30\x64\x00" in message  # CFG-RATE-MEAS 100 ms


class TestJetsonGps:
  def test_a_fix_is_published_as_a_ublox_would(self):
    reply, msg = JetsonGps(KEY.encode()).handle(fix_packet(), 50.0)
    gps = msg.gpsLocationExternal
    assert msg.valid and gps.hasFix and gps.satelliteCount == 17
    assert (gps.latitude, gps.longitude) == pytest.approx((39.0, -98.0))
    assert (gps.speed, gps.bearingDeg, gps.horizontalAccuracy) == pytest.approx((20.0, 90.0, 1.5))
    assert msg.logMonoTime == int(50e9)
    assert jetson_side.verify(KEY.encode(), reply) == jetson_side.HELLO.pack(jetson_side.HELLO_MAGIC, 5, 1)

  @pytest.mark.parametrize("packet", [b"", b"x" * 16, b"x" * 200, fix_packet(key="another"), fix_packet()[:-1], fix_packet(frame=b"\0" * 100),
                                      fix_packet(read_at=math.nan)])
  def test_anything_else_is_ignored(self, packet):
    assert JetsonGps(KEY.encode()).handle(packet, 50.0) == (None, None)

  def test_old_and_repeated_messages_are_dropped(self):
    jetson = JetsonGps(KEY.encode())
    assert jetson.handle(fix_packet(seq=2, second=2), 50.0)[1] is not None
    assert jetson.handle(fix_packet(seq=2, second=2), 50.1)[1] is None
    assert jetson.handle(fix_packet(seq=1, second=1), 50.2)[1] is None
    assert jetson.handle(fix_packet(session=4, seq=9, second=1), 50.3)[1] is None  # an earlier session, recorded
    assert jetson.handle(fix_packet(session=6, seq=1, second=3), 50.4)[1] is not None  # the Jetson restarted

  def test_late_messages_carry_the_time_they_were_measured(self):
    jetson = JetsonGps(KEY.encode())
    for i in range(20):
      jetson.handle(fix_packet(seq=i, read_at=100 + i / 10, second=i), 50 + i / 10)
    _, late = jetson.handle(fix_packet(seq=20, read_at=102.0, second=20), 52.4)
    assert late.logMonoTime * 1e-9 == pytest.approx(52.0, abs=1e-3)
    assert jetson.handle(fix_packet(seq=21, read_at=102.1, second=21), 53.5)[1] is None

  def test_delay_recovers_when_a_clock_moves(self):
    meter = DelayMeter()
    assert meter.update(100.0, 50.0) == 0.0
    assert meter.update(90.0, 51.0) == pytest.approx(11.0)
    for i in range(700):
      delay = meter.update(90.1 + i / 10, 51.1 + i / 10)
    assert delay == pytest.approx(0.0)


class TestPairing:
  def test_pair(self, tmp_path, monkeypatch):
    from openpilot.common.params import Params
    monkeypatch.setattr(usb_gps, "lanpilot_root", lambda: tmp_path / "lanpilot")
    assert usb_gps.load_key() is None
    assert usb_gps.pair("too short") == 1 and usb_gps.load_key() is None
    assert usb_gps.pair(KEY.upper()) == 0
    assert usb_gps.load_key() == KEY.encode()
    assert usb_gps.key_path().stat().st_mode & 0o777 == 0o600
    assert Params().get_bool("UsbGps")
    Params().remove("UsbGps")

  def test_a_failure_never_keeps_openpilot_off(self):
    source = (Path(BASEDIR) / "openpilot/selfdrive/selfdrived/selfdrived.py").read_text()
    assert re.search(r"ignored_processes = \{[^}]*'usb_gps'", source)

  def test_process_needs_the_switch_the_car_on_and_no_ublox(self, monkeypatch):
    from openpilot.common.params import Params
    from openpilot.system.manager import process_config
    params, process = Params(), process_config.managed_processes["usb_gps"]
    assert not process.should_run(True, params, None)
    params.put_bool("UsbGps", True, block=True)
    assert process.should_run(True, params, None) and not process.should_run(False, params, None)
    monkeypatch.setattr(process_config, "ublox_available", lambda: True)
    assert not process.should_run(True, params, None)
    params.remove("UsbGps")


class FakeReceiver:
  """A u-blox on a pseudo terminal: silent until it gets its settings, then a position report 10 times a second."""
  def __init__(self):
    self.fd, self._device = pty.openpty()
    self.port = os.ttyname(self._device)
    self.settings: list[bytes] = []
    self.has_fix, self.stopped = True, False
    self._thread = threading.Thread(target=self._run, daemon=True)
    self._thread.start()

  def _run(self):
    import select
    second = 0
    while not self.stopped:
      if select.select([self.fd], [], [], 0.1)[0]:
        self.settings.append(os.read(self.fd, 1024))
        os.write(self.fd, jetson_side.ubx(jetson_side.ACK, b"\x06\x8a"))
      if self.settings:
        second += 1
        os.write(self.fd, nav_pvt(second=second, has_fix=self.has_fix))

  def close(self):
    self.stopped = True
    self._thread.join()
    os.close(self.fd)
    os.close(self._device)


@pytest.fixture
def receiver():
  fake = FakeReceiver()
  yield fake
  fake.close()


def wait_for(condition, seconds=15):
  end = time.monotonic() + seconds
  while time.monotonic() < end:
    if condition():
      return True
    time.sleep(0.02)
  return False


class TestBothEnds:
  """The Jetson's real program and the comma's real process, over the loopback network."""

  def test_positions_arrive_stop_and_come_back(self, tmp_path, monkeypatch, receiver):
    monkeypatch.setattr(usb_gps, "lanpilot_root", lambda: tmp_path / ".comma/lanpilot")
    key_file = tmp_path / "key"
    key_file.write_text(KEY + "\n")
    monkeypatch.setenv("HOME", str(tmp_path))
    prefix = os.environ.get("OPENPILOT_PREFIX", "")
    usb_gps.key_path().parent.mkdir(parents=True)
    usb_gps.key_path().write_text(KEY)
    if prefix:  # Paths.comma_home() carries it
      other = tmp_path / f".comma{prefix}/lanpilot"
      other.mkdir(parents=True)
      (other / "usb_gps_key").write_text(KEY)

    sock = messaging.sub_sock("gpsLocationExternal", conflate=False)
    comma = subprocess.Popen([sys.executable, "-m", "openpilot.sunnypilot.lanpilot.usb_gps"])
    command = [sys.executable, str(PROGRAM), "--key-file", str(key_file), "--port", receiver.port, "--comma", "127.0.0.1"]
    jetson = subprocess.Popen(command)
    received = []

    def arrives():
      received.extend(messaging.drain_sock(sock))
      return bool(received)

    try:
      assert wait_for(arrives)
      received.clear()
      time.sleep(2.0)
      arrives()
      assert 12 <= len(received) <= 25
      assert all(m.gpsLocationExternal.hasFix and time.monotonic() - m.logMonoTime * 1e-9 < 5 for m in received)
      assert receiver.settings[0] == jetson_side.settings_message()

      jetson.send_signal(signal.SIGKILL)
      jetson.wait(10)
      time.sleep(0.3)
      messaging.drain_sock(sock)
      received.clear()
      time.sleep(1.0)
      assert not arrives()

      jetson = subprocess.Popen(command)
      assert wait_for(arrives)
    finally:
      for process in (jetson, comma):
        process.kill()
        process.wait(10)


class TestSender:
  @pytest.fixture
  def sender(self, receiver):
    sender = jetson_side.Sender(KEY.encode(), receiver.port, "127.0.0.1")
    yield sender
    sender.close()

  def test_no_position_leaves_the_jetson_before_the_comma_answers(self, sender, monkeypatch):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as comma:
      comma.bind(("127.0.0.1", 0))
      comma.settimeout(0.05)
      monkeypatch.setattr(jetson_side, "PORT", comma.getsockname()[1])

      def listen(seconds):
        packets, end = [], time.monotonic() + seconds
        while time.monotonic() < end:
          sender.step(0.05)
          try:
            packets.append(comma.recvfrom(2048))
          except TimeoutError:
            pass
        return packets

      packets = listen(2.0)
      assert packets and {p[:4] for p, _ in packets} == {jetson_side.BEACON_MAGIC}

      # answers that must not count: another key, another session
      _, session, seq, _ = jetson_side.BEACON.unpack(jetson_side.verify(KEY.encode(), packets[-1][0]))
      address = packets[-1][1]
      hello = jetson_side.HELLO.pack(jetson_side.HELLO_MAGIC, session, seq)
      comma.sendto(jetson_side.sign(b"another", hello), address)
      comma.sendto(jetson_side.sign(KEY.encode(), jetson_side.HELLO.pack(jetson_side.HELLO_MAGIC, session ^ 1, seq)), address)
      assert {p[:4] for p, _ in listen(0.5)} <= {jetson_side.BEACON_MAGIC}

      comma.sendto(jetson_side.sign(KEY.encode(), hello), address)
      assert jetson_side.FIX_MAGIC in {p[:4] for p, _ in listen(0.5)}

  def test_an_unplugged_receiver_is_opened_again(self, sender, monkeypatch):
    for _ in range(5):
      sender.step(0.05)
    first = sender.receiver
    assert first is not None
    sender._close("test")
    monkeypatch.setattr(jetson_side, "REOPEN_PERIOD", 0.0)
    sender.step(0.05)
    assert sender.receiver is not None

  def test_finds_the_receiver_among_serial_ports(self, tmp_path, monkeypatch):
    ports = []
    for i, vendor in enumerate(("1209", "1546")):
      interface = tmp_path / f"usb/1-{i}/1-{i}:1.0"
      (interface / f"tty/ttyACM{i}").mkdir(parents=True)
      (interface / f"tty/ttyACM{i}/device").symlink_to(interface)
      (interface.parent / "idVendor").write_text(vendor + "\n")
      link = tmp_path / f"ttyACM{i}"
      link.symlink_to(interface / f"tty/ttyACM{i}")
      ports.append(str(link))
    monkeypatch.setattr(jetson_side.glob, "glob", lambda _: ports)
    assert jetson_side.find_receiver() == "/dev/ttyACM1"
    monkeypatch.setattr(jetson_side.glob, "glob", lambda _: ports[:1])
    assert jetson_side.find_receiver() is None


class TestCable:
  """Positions that come down Jetlink's cable, in the telemetry its server sends with the driving model's output."""

  @staticmethod
  def model(packet: bytes | None) -> Any:
    state = {"temp_c": 50.0} | ({} if packet is None else {"extra": {"gps": packet.hex()}})
    return SimpleNamespace(client=SimpleNamespace(last_state=state))

  @pytest.fixture
  def listening(self, monkeypatch):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
      sock.bind(("127.0.0.1", 0))
      sock.settimeout(0.1)
      monkeypatch.setattr("openpilot.sunnypilot.lanpilot.jetlink_gps.PORT", sock.getsockname()[1])
      yield sock

  def test_the_jetson_leaves_whole_messages_and_cleans_up(self, receiver, tmp_path):
    path = tmp_path / "state.json"
    sender = jetson_side.Sender(KEY.encode(), receiver.port, "127.0.0.1", path)
    found = set()
    end = time.monotonic() + 2.0
    while time.monotonic() < end:
      sender.step(0.05)
      if path.exists():
        text = path.read_text()
        assert len(text) < 1024  # all Jetlink takes
        found.add(json.loads(text)["gps"])
    assert sender.comma is None and len(found) > 5
    assert JetsonGps(KEY.encode()).handle(bytes.fromhex(found.pop()), 50.0, over_cable=True)[1] is not None
    sender._close("test")
    assert not path.exists()
    sender.close()

  def test_a_new_message_is_passed_on_once(self, listening):
    cable = JetlinkGps(True)
    old, new = fix_packet(seq=1), fix_packet(seq=2, second=1)
    for packet in (old, old, None, new, new):  # the first could be from any time
      cable.relay(self.model(packet))
    assert listening.recv(2048) == new
    with pytest.raises(TimeoutError):
      listening.recv(2048)

  @pytest.mark.parametrize("state", [None, {}, {"extra": None}, {"extra": []}, {"extra": {"gps": 5}}, {"extra": {"gps": "zz"}}])
  def test_modeld_is_never_disturbed(self, listening, state):
    cable = JetlinkGps(True)
    for model in (SimpleNamespace(), SimpleNamespace(client=None), SimpleNamespace(client=SimpleNamespace(last_state=state))):
      cable.relay(self.model(fix_packet()))
      cable.relay(model)
      cable.relay(model)
    with pytest.raises(TimeoutError):
      listening.recv(2048)

  def test_telemetry_is_asked_for_on_every_second_frame_of_the_jetson(self):
    cable = JetlinkGps(True)
    assert [cable.ask(self.model(None)) is not None for _ in range(4)] == [False, True, False, True]
    assert all(cable.ask(SimpleNamespace(client=None)) is None for _ in range(4))
    off = JetlinkGps(False)
    assert all(off.ask(self.model(None)) is None for _ in range(4))

  def test_the_cable_and_wifi_are_one_stream(self):
    jetson = JetsonGps(KEY.encode())
    for i in range(20):  # the same messages both ways, the cable's later
      packet, sent = fix_packet(seq=i, read_at=100 + i / 10, second=i), 50 + i / 10
      assert jetson.handle(packet, sent)[1] is not None
      assert jetson.handle(packet, sent + usb_gps.CABLE_DELAY, over_cable=True) == (None, None)
    # Wi-Fi drops out: the time measured stays right
    reply, msg = jetson.handle(fix_packet(seq=20, read_at=102.0, second=20), 52.0 + usb_gps.CABLE_DELAY, over_cable=True)
    assert reply is None and msg.logMonoTime * 1e-9 == pytest.approx(52.0, abs=1e-3)


def test_key_from_the_installer_is_accepted():
  import base64
  key = base64.b32encode(secrets.token_bytes(16)).decode().rstrip("=").lower()
  assert usb_gps.KEY_PATTERN.fullmatch(key)


class TestSpeedControlIsLeftAlone:
  """Map limits can change the set speed. They need the comma's own fix, with the USB receiver on or off."""

  @pytest.mark.parametrize("switched_on, own_fix, limit", [(False, False, 0.0), (True, False, 0.0), (True, True, 20.0)])
  def test_map_limits_need_the_commas_own_fix(self, switched_on, own_fix, limit):
    from openpilot.common.params import Params
    from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.common import Policy
    from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_resolver import SpeedLimitResolver

    class SM(dict):
      logMonoTime = {"gpsLocation": time.monotonic_ns()}

    params = Params()
    params.put_bool("UsbGps", switched_on, block=True)
    resolver: Any = SpeedLimitResolver()
    params.remove("UsbGps")
    resolver.policy = Policy.map_data_only
    resolver.update_params = lambda: None
    sm = SM(carStateSP=SimpleNamespace(speedLimit=0.0), gpsLocation=SimpleNamespace(hasFix=own_fix, unixTimestampMillis=1_798_000_000_000),
            liveMapDataSP=SimpleNamespace(speedLimitValid=True, speedLimit=20.0, speedLimitAheadValid=False, speedLimitAhead=0.0,
                                          speedLimitAheadDistance=0.0))
    resolver.update(25.0, sm)
    assert resolver.speed_limit == limit
    if own_fix:  # held briefly once it is gone
      sm["gpsLocation"].hasFix = False
      resolver.update(25.0, sm)
      assert resolver.speed_limit == limit
      resolver._own_fix_t -= 60
      resolver.update(25.0, sm)
      assert resolver.speed_limit == 0.0
