#!/usr/bin/env python3
"""
Sends the drive in progress to the owner's own map app about once a minute. Off by default.

It reads the recorder's file and sends the whole drive so far under the drive's own id, so each send
replaces the one before and route_sync's finished drive replaces the last. A lost connection costs
nothing: the next send, or the finished drive, catches up.
"""
import os
import time
from pathlib import Path

import openpilot.cereal.messaging as messaging
from openpilot.common.realtime import set_core_affinity
from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.lanpilot.drive_log import MIN_DRIVE_DISTANCE, routes_dir
from openpilot.sunnypilot.lanpilot.link_status import Link
from openpilot.sunnypilot.lanpilot.route_sync import MapApp, SyncError, connected, load_config, make_upload

PERIOD = 60  # s
BACKOFF_MAX = 600  # s


def current_drive(directory: Path) -> Path | None:
  """The recorder's open file. A power cut can leave older ones, so take the last written."""
  return max(directory.glob("*.part"), key=lambda p: p.stat().st_mtime, default=None)


def send_progress(app: MapApp, directory: Path) -> bool:
  part = current_drive(directory)
  upload = make_upload(part) if part is not None else None
  # anything shorter may be deleted when the drive ends, and must not be left behind in the app
  if upload is None or upload["distance_m"] <= MIN_DRIVE_DISTANCE:
    return False
  return app.send(upload)


def main():
  os.nice(19)
  set_core_affinity([0, 1, 2, 3])
  sm = messaging.SubMaster(["deviceState"])
  link = Link()
  wait = PERIOD
  while True:
    time.sleep(wait)
    sm.update(2000)
    config = load_config() if connected(sm, allow_metered=True) else None
    if config is None:
      wait = PERIOD
      continue
    try:
      app = MapApp(config)
      link.run(app, lambda app=app: send_progress(app, routes_dir()))
      wait = PERIOD
    except (SyncError, OSError) as e:  # OSError: the recorder closed the drive while it was being read
      cloudlog.warning(f"route_live: {e}")
      wait = min(2 * wait, BACKOFF_MAX)


if __name__ == "__main__":
  main()
