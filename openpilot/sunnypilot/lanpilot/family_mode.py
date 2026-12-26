"""
Family mode: one switch that turns off alpha longitudinal and what LanPilot added that is not tested enough yet, and
puts them back as they were.

Most of them stop at once. Gas and brakes under alpha longitudinal can't be handed back while the car is on: the
radar was silenced, and when it wakes up mid-drive the car shows a cruise error until it is restarted. So with
the car on, alpha longitudinal stays as it is, and the next car start leaves the radar alone. Until then family
mode is not fully on, and read_state says so.
"""
import time
from enum import Enum

from openpilot.cereal import log
from openpilot.common.params import Params, UnknownKeyName
from openpilot.common.swaglog import cloudlog

KEY = "FamilyMode"
SAVED_KEY = "FamilyModeSaved"
REPLACED_KEY = "FactoryCruiseReplaced"

CAR_OFF_TIME = 1.0  # s without ignition that counts as turning the car off

# Held off with family mode on: what LanPilot added and nobody has tested enough. sunnypilot's own features stay as
# the owner set them.
HELD_OFF = (
  "GameController",
  "ParkingGuide",
  "PassPrompt",
  "SlowForMyTurns",
  "SpeedLimitAutoLower",
)
# sunnypilot's own, but with the Jetson's receiver on (usb_gps.py) it would slow the car by that untested position.
# The receiver itself stays on, for the recorded drives.
NEEDS_OWN_GPS = "SmartCruiseControlMap"

_held: tuple[str, ...] = ()  # in this process, for the settings screens


class FamilyState(Enum):
  OFF = 0
  READY = 1  # set, and the car is off or still starting
  ON = 2
  RESTART = 3  # the factory radar is still silenced
  CAR_FAULT = 4  # the car itself reports that its cruise is not working


def to_hold(params: Params) -> tuple[str, ...]:
  if not params.get_bool(KEY):
    return ()
  return (*HELD_OFF, NEEDS_OWN_GPS) if params.get_bool("UsbGps") else HELD_OFF


def _known(params: Params, key: str) -> bool:
  try:
    return params.check_key(key) is not None
  except UnknownKeyName:
    return False


def hold_settings(params: Params) -> None:
  """Bring the settings in line with the switch. Safe to repeat, and to be cut off anywhere: the old values are on
  file before the first one changes, and stay there until the last one is back."""
  global _held
  # going back to an older version, this may name a setting that version doesn't have
  saved = {key: value for key, value in (params.get(SAVED_KEY) or {}).items() if _known(params, key)}
  held = to_hold(params)
  # what is no longer held goes back: all of it with family mode off
  back = {key: value for key, value in saved.items() if key not in held}
  for key, value in back.items():
    params.put(key, value, block=True)
  # one that was turned on meanwhile, by remote or over ssh, waits for family mode to end too
  over = {key: True for key in held if params.get_bool(key)}
  keep = {key: value for key, value in saved.items() if key not in back} | over
  if keep and keep != saved:
    params.put(SAVED_KEY, keep, block=True)
  elif saved and not keep:
    params.remove(SAVED_KEY)
  for key in over:
    params.put_bool(key, False, block=True)
  _held = held


def holds(key: str | None) -> bool:
  return key in _held


def alpha_long_allowed(params: Params) -> bool:
  """Whether a car start may use alpha longitudinal. Its own setting is never touched. A restart of the comma's side
  alone, with the radar silenced, keeps it: giving it up then is what brings the cruise error."""
  return params.get_bool("AlphaLongitudinalEnabled") and (not params.get_bool(KEY) or params.get_bool(REPLACED_KEY))


def alpha_long_in_use(params: Params, driving: bool) -> bool:
  """The same for the screen, which must not show it on a drive that began without it."""
  if driving and not params.get_bool(REPLACED_KEY) and not params.get_bool("OnroadCycleRequested"):
    return False
  return alpha_long_allowed(params)


def note_session(params: Params, CP) -> None:
  if CP.openpilotLongitudinalControl and CP.alphaLongitudinalAvailable and not CP.passive:
    params.put_bool(REPLACED_KEY, True, block=True)


def read_state(params: Params, car_heard: bool, car_fault: bool) -> FamilyState:
  """car_heard: this drive's car messages arrive as they should. Without alpha longitudinal they include the
  factory radar's own."""
  if not params.get_bool(KEY):
    return FamilyState.OFF
  if params.get_bool(REPLACED_KEY):
    return FamilyState.RESTART
  if not car_heard:
    return FamilyState.READY
  return FamilyState.CAR_FAULT if car_fault else FamilyState.ON


class CarOffWatch:
  """In hardwared: the car was off, so its radar starts afresh. No word from the panda is not the car being off."""

  def __init__(self, params: Params, now=time.monotonic):
    self._params = params
    self._now = now
    self._off_since: float | None = None

  def update(self, ignition: bool, panda_states) -> None:
    if ignition or all(ps.pandaType == log.PandaState.PandaType.unknown for ps in panda_states):
      self._off_since = None
      return
    if self._off_since is None:
      self._off_since = self._now()
    if self._now() - self._off_since >= CAR_OFF_TIME and self._params.get_bool(REPLACED_KEY):
      cloudlog.warning("the car was turned off, its radar is its own again")
      self._params.put_bool(REPLACED_KEY, False, block=True)
