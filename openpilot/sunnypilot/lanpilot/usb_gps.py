#!/usr/bin/env python3
"""
A USB GPS receiver on the Jetson, for a device whose own GPS is drowned out.

The Jetson runs tools/lanpilot/jetson_gps/lanpilot_gps.py. It finds this device over the Wi-Fi network they share, and
where Jetlink's server supports it, the same messages also come down Jetlink's USB cable (jetlink_gps.py). Whichever
gets here first counts. Each fix is the receiver's own NAV-PVT message and is published as gpsLocationExternal, which
gps_fuser prefers over gpsLocation while it has a fix.

Over SSH, with the car off:
  python -m openpilot.sunnypilot.lanpilot.usb_gps pair KEY   the key install.sh printed on the Jetson; turns it on
  python -m openpilot.sunnypilot.lanpilot.usb_gps check      waits for the Jetson and shows what it sends
"""
import hashlib
import hmac
import math
import os
import re
import socket
import struct
import sys
import time
from typing import Any

import openpilot.cereal.messaging as messaging
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.lanpilot.drive_log import lanpilot_root
from openpilot.sunnypilot.lanpilot.jetlink_gps import PORT
from openpilot.system.ubloxd.ubloxd import UbloxMsgParser

# The wire format, as in lanpilot_gps.py. Every message ends with a MAC made with the shared key.
BEACON = struct.Struct("<4sII?")  # BEACON_MAGIC, session, seq, whether a receiver is plugged in
HELLO = struct.Struct("<4sII")  # HELLO_MAGIC, then the session and seq it answers
FIX = struct.Struct("<4sIId")  # FIX_MAGIC, session, seq, Jetson clock when the receiver's message was read; then that message
BEACON_MAGIC, HELLO_MAGIC, FIX_MAGIC = b"LPGB", b"LPGH", b"LPGF"
MAC_SIZE = 16
NAV_PVT_HEADER = b"\xb5\x62\x01\x07\x5c\x00"
NAV_PVT_SIZE = 100

HELLO_PERIOD = 1.0  # s
MAX_DELAY = 1.0  # s; an older fix is dropped
CABLE_DELAY = 0.15  # s; Jetlink hands out the sample before its newest, so a message takes 0.1 to 0.2 s down its cable
DELAY_WINDOW = 30.0  # s

KEY_PATTERN = re.compile(r"[a-z2-7]{26}")  # 128 bits in base32


def key_path():
  return lanpilot_root() / "usb_gps_key"


def load_key() -> bytes | None:
  try:
    key = key_path().read_text().strip()
  except OSError:
    return None
  return key.encode() if KEY_PATTERN.fullmatch(key) else None


def sign(key: bytes, data: bytes) -> bytes:
  return data + hmac.digest(key, data, hashlib.sha256)[:MAC_SIZE]


def verify(key: bytes, packet: bytes) -> bytes | None:
  data = packet[:-MAC_SIZE]
  return data if len(packet) > MAC_SIZE and hmac.compare_digest(sign(key, data), packet) else None


class DelayMeter:
  """How much later than usual a message got here. The two clocks share no zero, so the quickest message of the
  last DELAY_WINDOW to twice that sets it."""

  def __init__(self):
    self.reset()

  def reset(self) -> None:
    self._started = -math.inf
    self._quickest = self._previous = math.inf

  def update(self, sent: float, now: float) -> float:
    if now - self._started > DELAY_WINDOW:
      self._previous = self._quickest if now - self._started < 2 * DELAY_WINDOW else math.inf
      self._quickest, self._started = math.inf, now
    self._quickest = min(self._quickest, now - sent)
    return now - sent - min(self._quickest, self._previous)


class JetsonGps:
  def __init__(self, key: bytes):
    self.key = key
    self.receiver_found: bool | None = None  # None until the Jetson is heard
    self._parser = UbloxMsgParser()
    self._delay = DelayMeter()
    self._session: int | None = None
    self._seq = -1
    self._hello_t = -math.inf
    self._last_fix_ms = 0

  def handle(self, packet: bytes, now: float, over_cable: bool = False) -> tuple[bytes | None, Any]:
    """The reply to send back and the gpsLocationExternal message to publish, each None if there is none."""
    data = verify(self.key, packet)
    if data is None:
      return None, None
    if data[:4] == BEACON_MAGIC and len(data) == BEACON.size:
      _, session, seq, self.receiver_found = BEACON.unpack(data)
      return self._hello(session, seq, now), None
    if data[:4] == FIX_MAGIC and len(data) == FIX.size + NAV_PVT_SIZE:
      _, session, seq, read_at = FIX.unpack_from(data)
      msg = self._fix(session, seq, read_at, data[FIX.size:], now - CABLE_DELAY if over_cable else now)
      if over_cable:  # nobody there to hear a reply
        return None, msg
      return self._hello(session, seq, now) if msg is not None else None, msg
    return None, None

  def _hello(self, session: int, seq: int, now: float) -> bytes | None:
    if now - self._hello_t < HELLO_PERIOD:
      return None
    self._hello_t = now
    return sign(self.key, HELLO.pack(HELLO_MAGIC, session, seq))

  def _fix(self, session: int, seq: int, read_at: float, frame: bytes, now: float):
    if session == self._session and seq <= self._seq:  # overtaken on the way
      return None
    if not frame.startswith(NAV_PVT_HEADER) or not math.isfinite(read_at):
      return None
    _, msg = self._parser.parse_frame(frame) or (None, None)
    if msg is None:
      return None
    gps = msg.gpsLocationExternal
    if gps.hasFix:
      # an old session played back
      if session != self._session and gps.unixTimestampMillis <= self._last_fix_ms:
        return None
      self._last_fix_ms = gps.unixTimestampMillis
    if session != self._session:
      self._delay.reset()
    self._session, self._seq, self.receiver_found = session, seq, True

    delay = self._delay.update(read_at, now)
    if delay > MAX_DELAY:
      return None
    msg.logMonoTime = int((now - delay) * 1e9)
    return msg


def open_socket() -> socket.socket:
  sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
  sock.bind(("", PORT))
  sock.settimeout(1.0)
  return sock


def receive(sock: socket.socket, jetson: JetsonGps):
  """The next gpsLocationExternal message, or None."""
  try:
    packet, address = sock.recvfrom(2048)
  except OSError:  # nothing came, or the network went away
    return None
  reply, msg = jetson.handle(packet, time.monotonic(), over_cable=address[0] == "127.0.0.1")
  if reply is not None:
    try:
      sock.sendto(reply, address)
    except OSError:
      pass
  return msg


def main() -> None:
  key = load_key()
  if key is None:
    cloudlog.error("usb_gps: not paired with a Jetson")
    while True:  # manager would only start it again
      time.sleep(60)

  jetson = JetsonGps(key)
  pm = messaging.PubMaster(["gpsLocationExternal"])
  with open_socket() as sock:
    while True:
      msg = receive(sock, jetson)
      if msg is not None:
        pm.send("gpsLocationExternal", msg)


def pair(key: str) -> int:
  key = key.strip().lower()
  if not KEY_PATTERN.fullmatch(key):
    print("Not saved: that isn't the key the Jetson printed (26 letters and digits).")
    return 1
  path = key_path()
  path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
  partial = path.with_suffix(".tmp")
  partial.unlink(missing_ok=True)
  with os.fdopen(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
    f.write(key)
  partial.replace(path)
  Params().put_bool("UsbGps", True, block=True)
  print("Paired, and turned on in Settings > OSM.")
  return 0


def check(seconds: float = 20.0) -> int:
  key = load_key()
  if key is None:
    print("Not paired yet. Run it again with: pair KEY")
    return 1
  try:
    sock = open_socket()
  except OSError:
    print("Turn the car off first. While it's on, the satellite icon on the driving screen shows this.")
    return 1
  jetson, gps, count, shown = JetsonGps(key), None, 0, -math.inf
  with sock:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
      msg = receive(sock, jetson)
      if msg is None:
        continue
      gps, count = msg.gpsLocationExternal, count + 1
      if time.monotonic() - shown > 1.0:
        shown = time.monotonic()
        print(f"{gps.satelliteCount} satellites, " + (f"accurate to about {gps.horizontalAccuracy / 0.3048:.0f} ft" if gps.hasFix else "no position yet"))
  if gps is not None:
    if gps.hasFix:
      print(f"Working: {count / seconds:.0f} updates a second.")
      return 0
    print("The receiver is connected but has no position yet. Give it a clear view of the sky.")
    return 1
  if jetson.receiver_found is None:
    print("No answer from the Jetson. Check that both are on the same Wi-Fi network and that the key matches.")
  elif not jetson.receiver_found:
    print("Found the Jetson, but it sees no GPS receiver. Check the USB plug.")
  else:
    print("Found the Jetson and its receiver, but no positions came. On the Jetson, run: journalctl -u lanpilot-gps -n 20")
  return 1


if __name__ == "__main__":
  match sys.argv[1:]:
    case []:
      main()
    case ["pair", key]:
      sys.exit(pair(key))
    case ["check"]:
      sys.exit(check())
    case _:
      sys.exit(__doc__)
