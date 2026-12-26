#!/usr/bin/env python3
"""
A game controller on a cable in the comma's USB-C port, sent as testJoystick for hand_steer.py. The Jetson uses the
same port, so Jetlink has to be off.

The A button starts and ends a recording for the parking guide (parking/record.py).

Over SSH, to see what a controller sends (nothing reaches the car):
  python -m openpilot.sunnypilot.lanpilot.gamepad check
"""
import fcntl
import os
import struct
import sys
import time
from pathlib import Path

import openpilot.cereal.messaging as messaging
from openpilot.common.realtime import Ratekeeper
from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.lanpilot.parking.board import ask

INPUTS = Path("/dev/input")
LOOK_PERIOD = 1.0  # s between looks for a controller

# linux/input.h and input-event-codes.h
EVENT = struct.Struct("llHHi")
ABS_INFO = struct.Struct("6i")  # value, minimum, maximum, fuzz, flat, resolution
EV_SYN, EV_KEY, EV_ABS = 0, 1, 3
SYN_DROPPED = 3
ABS_X = 0  # the left stick, on every controller
BTN_SOUTH = 0x130  # only a gamepad has it, not a PlayStation controller's touchpad or motion sensors
ABS_RY = 4  # the right stick, up and down
ABS_Z, ABS_RZ = 2, 5  # the left and right trigger, where the controller has its own driver
BTN_TL2 = 0x138  # the left one, on controllers whose triggers are only buttons
BTN_C = 0x132  # a real one has no such button. A generic driver just counts up, and then the left trigger is this one:
GENERIC_LEFT_TRIGGER = 0x136
GENERIC_RIGHT_Y = ABS_RZ
KEY_BYTES = 96

DEADZONE = 0.05
PULLED, RELEASED = 0.6, 0.4  # of a trigger's travel
EXPO = 0.4  # less near the center, for small corrections


def _read_ioctl(number: int, size: int) -> int:
  return (2 << 30) | (size << 16) | (ord("E") << 8) | number


def shape(value: int, low: int, high: int) -> float:
  """A stick as 1 for full left or up to -1 for full right or down, like actuators.torque."""
  if high <= low:
    return 0.
  x = min(max(1 - 2 * (value - low) / (high - low), -1.), 1.)
  if abs(x) < DEADZONE:
    return 0.
  return EXPO * x ** 3 + (1 - EXPO) * x


class Stick:
  """In the middle until it reports."""

  def __init__(self, code: int, low: int = 0, high: int = 0):
    self.event = (EV_ABS, code)
    self.low, self.high = low, high
    self.reported = False
    self.position = 0.

  def report(self, value: int) -> None:
    self.reported = True
    self.position = shape(value, self.low, self.high)


class Trigger:
  """Released until it reports: at the start the kernel's own value may only be a guess."""

  def __init__(self, kind: int, code: int, low: int = 0, high: int = 1):
    self.event = (kind, code)
    self.low, self.high = low, high
    self.reported = self.pulled = False

  def report(self, value: int) -> None:
    self.reported = True
    travel = (value - self.low) / (self.high - self.low) if self.high > self.low else 0.
    self.pulled = travel >= (RELEASED if self.pulled else PULLED)


class Button:
  """Notes each press. One already down when the controller shows up isn't one: it hasn't reported."""

  def __init__(self, code: int):
    self.event = (EV_KEY, code)
    self.reported = self._down = self._pressed = False

  def report(self, value: int) -> None:
    self.reported = True
    self._pressed |= bool(value) and not self._down
    self._down = bool(value)

  def take(self) -> bool:
    pressed, self._pressed = self._pressed, False
    return pressed


class Gamepad:
  """One open controller. Any OSError from it means that it is gone."""

  def __init__(self, path: Path):
    self.fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    try:
      keys, axes = self._ioctl(0x20 + EV_KEY, KEY_BYTES), self._ioctl(0x20 + EV_ABS, 8)
      if not self._bit(keys, BTN_SOUTH) or not self._bit(axes, ABS_X):
        raise OSError(f"{path} is not a gamepad")
      self.trigger = self._find_trigger(keys, axes)
      self.steering = self._stick(axes, ABS_X)
      self.record = Button(BTN_SOUTH)
      self.speed = self._stick(axes, GENERIC_RIGHT_Y if self._bit(keys, BTN_C) else ABS_RY)
      self.name = self._ioctl(0x06, 256).split(b"\0")[0].decode(errors="replace")
    except OSError:
      self.close()
      raise

  def _ioctl(self, number: int, size: int) -> bytes:
    buf = bytearray(size)
    fcntl.ioctl(self.fd, _read_ioctl(number, size), buf)
    return bytes(buf)

  @staticmethod
  def _bit(bits: bytes, n: int) -> bool:
    return bool(bits[n // 8] >> (n % 8) & 1)

  def _find_trigger(self, keys: bytes, axes: bytes) -> Trigger:
    """The left one."""
    if self._bit(keys, BTN_C):
      return Trigger(EV_KEY, GENERIC_LEFT_TRIGGER)
    if self._bit(axes, ABS_Z) and self._bit(axes, ABS_RZ):
      return Trigger(EV_ABS, ABS_Z, *self._axis(ABS_Z)[1:3])
    return Trigger(EV_KEY, BTN_TL2)

  def _stick(self, axes: bytes, code: int) -> Stick:
    return Stick(code, *self._axis(code)[1:3]) if self._bit(axes, code) else Stick(code)

  def _axis(self, code: int) -> tuple[int, ...]:
    return ABS_INFO.unpack(self._ioctl(0x40 + code, ABS_INFO.size))

  def _sync(self) -> None:
    """Where everything is now, after events were lost."""
    keys = self._ioctl(0x18, KEY_BYTES)
    for control in self.controls:
      if control.reported:
        kind, code = control.event
        control.report(self._axis(code)[0] if kind == EV_ABS else self._bit(keys, code))

  @property
  def controls(self) -> tuple[Stick | Trigger | Button, ...]:
    return (self.steering, self.speed, self.trigger, self.record)

  def handle(self, data: bytes) -> bool:
    """False if the kernel dropped events."""
    for _, _, kind, code, value in EVENT.iter_unpack(data):
      if (kind, code) == (EV_SYN, SYN_DROPPED):
        return False
      for control in self.controls:
        if control.event == (kind, code):
          control.report(value)
    return True

  @property
  def held(self) -> bool:
    return self.trigger.pulled

  def update(self) -> None:
    while True:
      try:
        data = os.read(self.fd, EVENT.size * 64)
      except BlockingIOError:
        return
      if not data:
        raise OSError("the controller is gone")
      if not self.handle(data):
        self._sync()

  def close(self) -> None:
    os.close(self.fd)


def find_gamepad() -> Gamepad | None:
  for path in sorted(INPUTS.glob("event*")):
    try:
      return Gamepad(path)
    except OSError:
      continue
  return None


class Reader:
  def __init__(self, find=find_gamepad, now=time.monotonic):
    self._find = find
    self._now = now
    self._look_at = 0.
    self.pad: Gamepad | None = None

  def update(self) -> Gamepad | None:
    if self.pad is None and self._now() >= self._look_at:
      self._look_at = self._now() + LOOK_PERIOD
      self.pad = self._find()
      if self.pad is not None:
        cloudlog.warning(f"game controller: {self.pad.name}")
    if self.pad is not None:
      try:
        self.pad.update()
      except OSError:
        cloudlog.warning("game controller unplugged")
        self.pad.close()
        self.pad = None
    return self.pad


def make_message(pad: Gamepad | None):
  msg = messaging.new_message("testJoystick")
  msg.valid = pad is not None
  msg.testJoystick.axes = [pad.speed.position, pad.steering.position] if pad is not None else [0., 0.]
  msg.testJoystick.buttons = [pad is not None and pad.held]
  return msg


def check() -> None:
  reader = Reader()
  while True:
    pad = reader.update()
    if pad is None:
      print("no controller found")
    else:
      record = ", A" if pad.record.take() else ""
      print(f"{pad.name}: steer {pad.steering.position:+.2f}, speed {pad.speed.position:+.2f}, left trigger {'pulled' if pad.held else 'released'}{record}")
    time.sleep(0.25)


def main() -> None:
  pm = messaging.PubMaster(["testJoystick"])
  reader = Reader()
  rk = Ratekeeper(100, print_delay_threshold=None)
  while True:
    pad = reader.update()
    pm.send("testJoystick", make_message(pad))
    if pad is not None and pad.record.take():
      ask("record", time.monotonic())
    rk.keep_time()


if __name__ == "__main__":
  check() if sys.argv[1:] == ["check"] else main()
