"""
LanLink: whether the comma reaches the owner's map app. The senders note each contact in memory, and the
sidebar reads it.
"""
import json
import os
import time
from collections.abc import Callable
from pathlib import Path

from openpilot.common.hardware.hw import Paths
from openpilot.sunnypilot.lanpilot.drive_log import lanpilot_root

CHECK_PERIOD = 300.  # s between checks with nothing to send
ONLINE_FOR = CHECK_PERIOD + 90.  # s a good contact counts for; a sender looks about once a minute


def status_path() -> Path:
  return Path(Paths.shm_path()) / "lanlink_status.json"


def write_status(ok: bool) -> None:
  path = status_path()
  partial = path.with_suffix(f".{os.getpid()}")
  try:
    partial.write_text(json.dumps({"ok": ok, "t": time.monotonic()}))
    partial.replace(path)
  except OSError:  # the box in the sidebar is not worth stopping a sender for
    pass


def read_status(recording: bool, live: bool, driving: bool, network: bool) -> str:
  """One of OFF, NO KEY, PAUSED, OFFLINE, ERROR, ONLINE."""
  if not recording:
    return "OFF"
  if not (lanpilot_root() / "map_app.json").exists():
    return "NO KEY"
  if driving and not live:
    return "PAUSED"
  if not network:
    return "OFFLINE"
  try:
    last = json.loads(status_path().read_text())
    ok, age = bool(last["ok"]), time.monotonic() - float(last["t"])
  except (OSError, ValueError, KeyError, TypeError):
    return "OFFLINE"
  if not ok:
    return "ERROR"
  return "ONLINE" if age < ONLINE_FOR else "OFFLINE"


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
