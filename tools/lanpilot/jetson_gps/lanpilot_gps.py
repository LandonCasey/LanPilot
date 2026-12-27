#!/usr/bin/env python3
"""
Reads a u-blox USB GPS receiver on the Jetson and sends its positions to the comma, over Wi-Fi and Jetlink's cable.

Runs as the lanpilot-gps service, which install.sh sets up. For the cable it leaves its newest message in a file that
Jetlink's server adds to its telemetry, if it's a version that does; it never touches Jetlink or the cable itself.
Over Wi-Fi the Jetson only announces itself until the comma answers, and positions go to the comma's address alone.
The comma's side is openpilot/sunnypilot/lanpilot/usb_gps.py.

Python's standard library only, so there is nothing to install beside it.
"""
import argparse
import fcntl
import glob
import hashlib
import hmac
import json
import logging
import os
import secrets
import select
import socket
import struct
import termios
import time
import tty
from pathlib import Path

# The wire format, as in usb_gps.py. Every message ends with a MAC made with the shared key.
PORT = 5610  # the comma's
BEACON = struct.Struct("<4sII?")  # BEACON_MAGIC, session, seq, whether a receiver is plugged in
HELLO = struct.Struct("<4sII")  # HELLO_MAGIC, then the session and seq it answers
FIX = struct.Struct("<4sIId")  # FIX_MAGIC, session, seq, clock when the receiver's message was read; then that message
BEACON_MAGIC, HELLO_MAGIC, FIX_MAGIC = b"LPGB", b"LPGH", b"LPGF"
MAC_SIZE = 16

BEACON_PERIOD = 1.0  # s
HELLO_LATE = 2.5  # s without an answer before announcing again; the comma answers once a second
HELLO_TIMEOUT = 5.0  # s without an answer before the comma counts as gone
HELLO_MAX_LAG = 100  # messages; an answer to an older one could be a recording
RECEIVER_TIMEOUT = 3.0  # s without a position report before the receiver is set up again
REOPEN_PERIOD = 1.0  # s

UBLOX_VENDOR = "1546"
BAUD = termios.B38400  # the receiver's default, which a USB connection ignores
NAV_PVT, ACK, NAK = b"\x01\x07", b"\x05\x01", b"\x05\x00"
NAV_PVT_SIZE = 100
MAX_PAYLOAD = 1024  # longer than anything asked for, so a length above it is noise

# u-blox M9 settings: (key, struct format, value). Written to its RAM only, so unplugging it undoes them.
SETTINGS = (
  (0x10780001, "B", 1),   # UBX messages on USB
  (0x10780002, "B", 0),   # no NMEA text on USB
  (0x20910009, "B", 1),   # NAV-PVT (position, speed, accuracy) on USB with every solution
  (0x30210001, "H", 100),  # ms between solutions
  (0x30210002, "H", 1),   # solutions per report
  (0x20110021, "B", 4),   # expect a car's motion
)

# Network interfaces that don't lead to the comma: containers, and the Jetson's own USB device port
SKIP_INTERFACES = ("lo", "docker", "br-", "veth", "virbr", "l4tbr", "usb", "rndis", "can")
SIOCGIFFLAGS, SIOCGIFBRDADDR = 0x8913, 0x8919
IFF_UP, IFF_BROADCAST = 0x1, 0x2

log = logging.getLogger("lanpilot-gps")


def clock() -> float:
  return time.clock_gettime(time.CLOCK_BOOTTIME)  # keeps counting while the Jetson sleeps


def sign(key: bytes, data: bytes) -> bytes:
  return data + hmac.digest(key, data, hashlib.sha256)[:MAC_SIZE]


def verify(key: bytes, packet: bytes):
  data = packet[:-MAC_SIZE]
  return data if len(packet) > MAC_SIZE and hmac.compare_digest(sign(key, data), packet) else None


def ubx(kind: bytes, payload: bytes) -> bytes:
  body = kind + struct.pack("<H", len(payload)) + payload
  a = b = 0
  for byte in body:
    a = (a + byte) & 0xFF
    b = (b + a) & 0xFF
  return b"\xb5\x62" + body + bytes((a, b))


def settings_message() -> bytes:
  """UBX-CFG-VALSET, to the RAM layer."""
  values = b"".join(struct.pack("<I" + fmt, key, value) for key, fmt, value in SETTINGS)
  return ubx(b"\x06\x8a", b"\x00\x01\x00\x00" + values)


class UbxReader:
  """Splits the receiver's stream into checked UBX messages, skipping anything else."""

  def __init__(self):
    self._buf = bytearray()

  def add(self, data: bytes) -> list:
    self._buf += data
    messages = []
    while True:
      start = self._buf.find(b"\xb5\x62")
      if start < 0:
        del self._buf[:-1]  # its last byte may be the first of a message
        return messages
      del self._buf[:start]
      if len(self._buf) < 6:
        return messages
      length = int.from_bytes(self._buf[4:6], "little")
      if length > MAX_PAYLOAD:
        del self._buf[:2]
        continue
      if len(self._buf) < length + 8:
        return messages
      message = bytes(self._buf[:length + 8])
      if message == ubx(message[2:4], message[6:-2]):
        messages.append(message)
        del self._buf[:length + 8]
      else:
        del self._buf[:2]


def find_receiver():
  """The serial port of the first u-blox receiver plugged in, or None."""
  for port in sorted(glob.glob("/sys/class/tty/ttyACM*")):
    try:
      if (Path(port).resolve() / "device/../idVendor").resolve().read_text().strip() == UBLOX_VENDOR:
        return "/dev/" + os.path.basename(port)
    except OSError:  # unplugged meanwhile
      continue
  return None


def open_receiver(port: str) -> int:
  fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
  try:
    fcntl.ioctl(fd, termios.TIOCEXCL)
    tty.setraw(fd)
    attributes = termios.tcgetattr(fd)
    attributes[4] = attributes[5] = BAUD
    termios.tcsetattr(fd, termios.TCSANOW, attributes)
    termios.tcflush(fd, termios.TCIOFLUSH)
  except Exception:
    os.close(fd)
    raise
  return fd


def broadcast_addresses(sock: socket.socket) -> list:
  addresses = []
  for _, name in socket.if_nameindex():
    if name.startswith(SKIP_INTERFACES):
      continue
    request = struct.pack("256s", name.encode()[:15])
    try:
      flags = struct.unpack_from("<H", fcntl.ioctl(sock, SIOCGIFFLAGS, request), 16)[0]
      if flags & IFF_UP and flags & IFF_BROADCAST:
        addresses.append(socket.inet_ntoa(fcntl.ioctl(sock, SIOCGIFBRDADDR, request)[20:24]))
    except OSError:  # no address on it
      continue
  return addresses


class Sender:
  def __init__(self, key: bytes, port=None, comma=None, cable_file=None):
    self.key = key
    self.fixed_port, self.fixed_comma = port, comma
    self.cable_file = cable_file
    self.session = secrets.randbits(32)
    self.seq = 0
    self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    self.sock.setblocking(False)

    self.receiver = None  # its file descriptor
    self.reader = UbxReader()
    self.reported_t = self.tried_t = self.beacon_t = self.hello_t = float("-inf")
    self.comma = None  # its address, once it answered
    self.had_fix = False
    self.missing_logged = False

  # The receiver

  def _open(self, now: float) -> None:
    self.tried_t = now
    port = self.fixed_port or find_receiver()
    if port is None:
      if not self.missing_logged:
        log.warning("no u-blox receiver is plugged in, waiting for one")
        self.missing_logged = True
      return
    try:
      self.receiver = open_receiver(port)
    except (OSError, termios.error) as e:
      if not self.missing_logged:
        log.warning("can't open %s: %s", port, e)
        self.missing_logged = True
      return
    log.info("receiver found on %s", port)
    self.missing_logged = self.had_fix = False
    self.reader = UbxReader()
    self._set_up(now)

  def _close(self, why) -> None:
    log.warning("lost the receiver: %s", why)
    os.close(self.receiver)
    self.receiver = None
    if self.cable_file is not None:
      try:
        self.cable_file.unlink()
      except OSError:
        pass

  def _set_up(self, now: float) -> None:
    self.reported_t = now
    try:
      os.write(self.receiver, settings_message())
    except BlockingIOError:
      pass  # tried again after RECEIVER_TIMEOUT
    except OSError as e:
      self._close(e)

  def _read(self) -> None:
    try:
      data = os.read(self.receiver, 4096)
    except BlockingIOError:
      return
    except OSError as e:
      self._close(e)
      return
    if not data:
      self._close("it was unplugged")
      return
    now = clock()
    newest = None
    for message in self.reader.add(data):
      kind = message[2:4]
      if kind == NAV_PVT and len(message) == NAV_PVT_SIZE:
        newest = message
      elif kind == NAK and message[6:8] == b"\x06\x8a":
        log.error("the receiver refused its settings")
      elif kind == ACK:
        log.info("receiver is set up")
    if newest is not None:
      self.reported_t = now
      self._note_fix(newest)
      self._send_fix(newest, now)

  def _note_fix(self, message: bytes) -> None:
    has_fix = bool(message[6 + 21] & 1)
    if has_fix != self.had_fix:
      log.info("has a position, using %d satellites" if has_fix else "lost its position, using %d satellites", message[6 + 23])
      self.had_fix = has_fix

  # The comma

  def _send(self, data: bytes, address) -> None:
    try:
      self.sock.sendto(sign(self.key, data), address)
    except OSError:  # off the network, or its buffer is full: the next one replaces this one
      pass

  def _send_fix(self, message: bytes, read_at: float) -> None:
    self.seq += 1
    data = FIX.pack(FIX_MAGIC, self.session, self.seq, read_at) + message
    if self.cable_file is not None:
      self._leave_for_jetlink(sign(self.key, data))
    if self.comma is not None:
      self._send(data, self.comma)

  def _leave_for_jetlink(self, packet: bytes) -> None:
    partial = self.cable_file.with_suffix(".tmp")
    try:
      partial.write_text(json.dumps({"gps": packet.hex()}))
      partial.replace(self.cable_file)  # so Jetlink never reads half of one
    except OSError as e:
      log.warning("no positions over Jetlink's cable: %s", e)
      self.cable_file = None

  def _announce(self, now: float) -> None:
    self.beacon_t = now
    self.seq += 1
    data = BEACON.pack(BEACON_MAGIC, self.session, self.seq, self.receiver is not None)
    for host in [self.fixed_comma] if self.fixed_comma else broadcast_addresses(self.sock):
      self._send(data, (host, PORT))

  def _hear(self) -> None:
    try:
      packet, address = self.sock.recvfrom(2048)
    except OSError:
      return
    data = verify(self.key, packet)
    if data is None or len(data) != HELLO.size:
      return
    magic, session, seq = HELLO.unpack(data)
    if magic != HELLO_MAGIC or session != self.session or not 0 <= self.seq - seq <= HELLO_MAX_LAG:
      return
    if self.comma is None:
      log.info("connected to the comma")
    self.comma, self.hello_t = address, clock()

  def step(self, timeout: float = 0.5) -> None:
    now = clock()
    if self.receiver is None:
      if now - self.tried_t >= REOPEN_PERIOD:
        self._open(now)
    elif now - self.reported_t > RECEIVER_TIMEOUT:
      self._set_up(now)
    if self.comma is not None and now - self.hello_t > HELLO_TIMEOUT:
      log.info("the comma stopped answering")
      self.comma = None
    if now - self.hello_t > HELLO_LATE and now - self.beacon_t >= BEACON_PERIOD:
      self._announce(now)

    sources = [self.sock] + ([self.receiver] if self.receiver is not None else [])
    ready, _, _ = select.select(sources, [], [], timeout)
    if self.sock in ready:
      self._hear()
    if self.receiver is not None and self.receiver in ready:
      self._read()

  def close(self) -> None:
    if self.receiver is not None:
      os.close(self.receiver)
      self.receiver = None
    self.sock.close()


def main() -> None:
  parser = argparse.ArgumentParser(description="Sends a u-blox USB GPS receiver's positions to the comma.")
  parser.add_argument("--key-file", required=True, type=Path, help="the key shared with the comma")
  parser.add_argument("--port", help="the receiver's serial port, if it isn't found by itself")
  parser.add_argument("--comma", help="the comma's IP address, if the network blocks broadcasts")
  parser.add_argument("--cable-file", type=Path, help="where Jetlink's server looks for what to send down its cable")
  args = parser.parse_args()
  logging.basicConfig(level=logging.INFO, format="%(message)s")

  sender = Sender(args.key_file.read_text().strip().encode(), args.port, args.comma, args.cable_file)
  while True:
    sender.step()


if __name__ == "__main__":
  main()
