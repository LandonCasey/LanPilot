"""
LanLink: whether the comma reaches the owner's map app. The senders note each contact in memory, and the
sidebar reads it.
"""
import json
import os
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from openpilot.common.hardware.hw import Paths
from openpilot.sunnypilot.lanpilot.drive_log import lanpilot_root

CHECK_PERIOD = 300.  # s between checks with nothing to send
ONLINE_FOR = CHECK_PERIOD + 90.  # s a good contact counts for; a sender looks about once a minute
BUSY_MIN, BUSY_MAX = 4., 35.  # s; a request gives up after 30


def status_path() -> Path:
  return Path(Paths.shm_path()) / "lanlink_status.json"


def _load() -> dict:
  try:
    status = json.loads(status_path().read_text())
    return status if isinstance(status, dict) else {}
  except (OSError, ValueError):
    return {}


def _note(**changes) -> None:
  path = status_path()
  partial = path.with_suffix(f".{os.getpid()}")
  try:
    partial.write_text(json.dumps(_load() | changes))
    partial.replace(path)
  except OSError:  # the box in the sidebar is not worth stopping a sender for
    pass


def write_status(ok: bool) -> None:
  """t stays the last good contact."""
  _note(ok=ok, **({"t": time.monotonic()} if ok else {}))


def note_marks(count: int) -> None:
  _note(marks=count, marks_t=time.monotonic())


@contextmanager
def activity(name: str) -> Iterator[None]:
  """Shows SENDING or DOWNLOADING meanwhile, and long enough to be read."""
  started = time.monotonic()
  _note(busy=name, busy_until=started + BUSY_MAX)
  try:
    yield
  finally:
    _note(busy_until=max(time.monotonic(), started + BUSY_MIN))


def _age(since: str) -> float | None:
  try:
    return max(time.monotonic() - float(_load()[since]), 0.)
  except (KeyError, TypeError, ValueError):
    return None


def last_contact() -> float | None:
  """Seconds since the app last answered, or None if it hasn't since this device started."""
  return _age("t")


def last_download() -> tuple[int, float] | None:
  """The marks in the last download, and the seconds since; None if there was none since this device started."""
  age, count = _age("marks_t"), _load().get("marks")
  return (count, age) if age is not None and isinstance(count, int) else None


def read_status(recording: bool, live: bool, driving: bool, network: bool) -> str:
  """One of OFF, NO KEY, PAUSED, OFFLINE, SENDING, DOWNLOADING, ERROR, ONLINE."""
  if not recording:
    return "OFF"
  if not (lanpilot_root() / "map_app.json").exists():
    return "NO KEY"
  if driving and not live:
    return "PAUSED"
  if not network:
    return "OFFLINE"
  last = _load()
  if last.get("busy") in ("SENDING", "DOWNLOADING") and time.monotonic() < last.get("busy_until", 0.):
    return last["busy"]
  if last.get("ok") is False:
    return "ERROR"
  age = last_contact()
  return "ONLINE" if age is not None and age < ONLINE_FOR else "OFFLINE"


class Link:
  """Runs a sender's turn and notes whether the app answered. With nothing to send, it asks now and then.
  Every few minutes it also fetches the saved turns."""

  def __init__(self):
    self.contacted = -CHECK_PERIOD
    self.fetched = -CHECK_PERIOD

  def run(self, app, send: Callable[[], int]) -> int:
    try:
      sent = send()
      if not sent:
        if time.monotonic() - self.contacted < CHECK_PERIOD:
          return sent
        app.check()
    except Exception as e:
      if not isinstance(e, OSError):  # that one is a local file, and says nothing about the app
        self.contacted = -CHECK_PERIOD
        write_status(False)
      raise
    self.contacted = time.monotonic()
    write_status(True)
    if self.contacted - self.fetched >= CHECK_PERIOD:
      self.fetched = self.contacted
      app.fetch_marks()
    return sent
