#!/usr/bin/env python3
"""
Sends finished drives to the owner's own map app. Runs only with the car off.

The one thing it takes back is the list of turns the owner saved, which the screen shows on the way to them.
"""
import base64
import gzip
import json
import os
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

import requests

import openpilot.cereal.messaging as messaging
from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.lanpilot.drive_log import COLUMNS, drive_length, drives, finish_drives, lanpilot_root, prune_drives, \
  read_drive, routes_dir, sent_marker, take_missing_gps
from openpilot.sunnypilot.lanpilot.link_status import Link, activity, note_marks
from openpilot.sunnypilot.lanpilot.marks import MAX_BYTES, save_marks
from openpilot.sunnypilot.lanpilot.turn_slow import Learner
from openpilot.sunnypilot.lanpilot.turns import find_turns

PERIOD = 60  # s
BACKOFF_MAX = 3600  # s
STOP_GRACE = 10  # s; manager starts this while the recorder may still be closing its drive
MAX_TRACK_CHARS = 1_800_000  # a D1 value holds 2 MB
DRIVE_ID = re.compile(r"[0-9]{1,12}-[0-9a-f]{8}")


class SyncError(Exception):
  pass


def config_path() -> Path:
  return lanpilot_root() / "map_app.json"


def check_config(config: dict) -> dict:
  """The three settings, or ValueError. Only https: the drives and the token are private."""
  url, client_id, client_secret = (str(config.get(k) or "").strip() for k in ("url", "client_id", "client_secret"))
  parts = urlsplit(url)
  if parts.scheme != "https" or not parts.hostname or parts.username or parts.query or parts.fragment or parts.path not in ("", "/"):
    raise ValueError("the app address must look like https://lanpilot-map.example.workers.dev")
  if not client_id or not client_secret:
    raise ValueError("the service token's Client ID and Client Secret are both needed")
  return {"url": url.rstrip("/"), "client_id": client_id, "client_secret": client_secret}


def load_config() -> dict | None:
  try:
    return check_config(json.loads(config_path().read_text()))
  except FileNotFoundError:
    return None
  except (ValueError, AttributeError, OSError):
    cloudlog.exception("route_sync: map_app.json is not usable")
    return None


def encode_track(rows: list[dict]) -> str:
  """Gzipped columns-and-rows JSON in base64, thinned if a very long drive would not fit."""
  while True:
    body = json.dumps({"columns": COLUMNS, "rows": [[r[c] for c in COLUMNS] for r in rows]}, separators=(",", ":"))
    track = base64.b64encode(gzip.compress(body.encode())).decode()
    if len(track) <= MAX_TRACK_CHARS:
      return track
    rows = rows[::2]


def make_upload(drive: Path) -> dict | None:
  rows = read_drive(drive)
  if len(rows) < 2:
    return None
  duration = rows[-1]["t"]
  moving = [r for r in rows if r["v"] > 1.0]
  return {
    "id": drive.stem,
    # the clock can be wrong until GPS sets it, so count back from the last write rather than trust the first
    "start_ms": round((drive.stat().st_mtime - duration) * 1000),
    "duration_s": duration,
    "distance_m": round(drive_length(rows)),
    "car_limit_share": round(sum(r["car"] > 0 for r in moving) / max(len(moving), 1), 3),
    "map_limit_share": round(sum(r["map"] > 0 for r in moving) / max(len(moving), 1), 3),
    "turns": find_turns(rows),
    "track": encode_track(rows),
  }


class MapApp:
  def __init__(self, config: dict, session=None):
    self.url = config["url"]
    self.session = session or requests.Session()
    self.headers = {"CF-Access-Client-Id": config["client_id"], "CF-Access-Client-Secret": config["client_secret"]}

  def request(self, method: str, path: str, body: dict | None = None) -> requests.Response:
    try:
      # a refused token is answered with a redirect to a login page, so a redirect is a failure
      return self.session.request(method, self.url + path, json=body, headers=self.headers, timeout=30, allow_redirects=False)
    except requests.RequestException as e:
      raise SyncError(f"could not reach the app: {type(e).__name__}") from e

  def check(self) -> None:
    status = self.request("GET", "/api/device").status_code
    if status != 200:
      raise SyncError(f"the app refused the device: HTTP {status}")

  def fetch_marks(self) -> None:
    """Refresh the comma's copy of the saved turns. It keeps the old one if this fails."""
    try:
      with activity("DOWNLOADING"):
        response = self.request("GET", "/api/marks")
        if response.status_code != 200 or len(response.content) > MAX_BYTES:
          raise SyncError(f"no marks from the app: HTTP {response.status_code}")
        answer = response.json()
        save_marks(answer)
      note_marks(len(answer))
    except (SyncError, ValueError, OSError) as e:
      cloudlog.warning(f"map app: {e}")

  def send(self, upload: dict) -> bool:
    """True once stored, False if the app will never take this drive; raises if it is worth trying again."""
    with activity("SENDING"):
      status = self.request("PUT", f"/api/drives/{upload['id']}", upload).status_code
    if status in (200, 201):
      return True
    if status in (400, 413):
      return False
    raise SyncError(f"the app answered HTTP {status}")


def connected(sm, allow_metered: bool) -> bool:
  if not sm.seen["deviceState"] or sm["deviceState"].networkType == log.DeviceState.NetworkType.none:
    return False
  return allow_metered or not sm["deviceState"].networkMetered


def sync(app: MapApp, directory: Path) -> int:
  sent = 0
  for drive in list(drives(directory)):
    marker = sent_marker(drive)
    if marker.exists():
      continue
    upload = make_upload(drive) if DRIVE_ID.fullmatch(drive.stem) else None
    if upload is None or not app.send(upload):
      cloudlog.error(f"route_sync: the app can't take drive {drive.stem}, it stays on the device")
    else:
      sent += 1
    marker.touch()
  return sent


def warn_missing_gps(root: Path) -> None:
  """Say on the home screen that the last drive was not recorded, instead of leaving an empty map."""
  # imported here so route_live, which shares this file, does not carry the alert code while driving
  from openpilot.selfdrive.selfdrived.alertmanager import set_offroad_alert

  note = take_missing_gps(root)
  if note is not None:
    missed, driven = (note[k] * CV.MS_TO_MPH / 3600 for k in ("missed_m", "driven_m"))
    set_offroad_alert("Offroad_RouteNoGps", True, extra_text=f"{missed:.1f} of {driven:.1f} miles")


def main():
  os.nice(10)
  directory = routes_dir()
  params = Params()
  sm = messaging.SubMaster(["deviceState"])
  time.sleep(STOP_GRACE)
  warn_missing_gps(lanpilot_root())
  if directory.exists():
    finish_drives(directory)
    prune_drives(directory)

  link = Link()
  learner = Learner(directory)
  wait = PERIOD
  while True:
    learner.update()
    sm.update(2000)
    # whoever sends during drives has accepted mobile data, and the drive's last minute still has to go out
    config = load_config() if connected(sm, allow_metered=params.get_bool("RouteLive")) else None
    if config is not None:
      try:
        app = MapApp(config)
        sent = link.run(app, lambda app=app: sync(app, directory))
        if sent:
          cloudlog.info(f"route_sync: sent {sent} drives")
        wait = PERIOD
      except SyncError as e:
        cloudlog.warning(f"route_sync: {e}")
        wait = min(2 * wait, BACKOFF_MAX)
    time.sleep(wait)


if __name__ == "__main__":
  main()
