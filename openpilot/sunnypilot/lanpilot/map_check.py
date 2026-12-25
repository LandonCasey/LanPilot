"""
Finds out why no speed limit comes from the map. Run it on the comma with the car off:

  PYTHONPATH=/data/openpilot python map_check.py [logs folder]

It only reads: the settings, the downloaded map files and the small logs of the last real drive. It prints no
positions, road names, place names or dates, so the output is safe to paste in a chat.
"""
import glob
import math
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict

import zstandard

from openpilot.cereal import log
from openpilot.common.hardware.hw import Paths
from openpilot.common.params import Params, UnknownKeyName
from openpilot.sunnypilot.mapd import MAPD_PATH

LOGS = "/data/media/0/realdata"
MIN_MOVING = 120  # s above MOVING_SPEED; less is the car parked with the ignition on, or being moved
MOVING_SPEED = 10 / 2.23694
MAX_FIX_AGE = 10.  # s, as in speed_limit_resolver.py
GPS_SERVICES = ("gpsLocation", "gpsLocationExternal")
PROCESSES = ("mapd", "mapd_manager", "gps_fuser", "qcomgpsd")
MODES = {0: "Off", 1: "Information", 2: "Warning", 3: "Assist"}


def read_events(path):
  """Every event up to the first damaged one: a drive's last file is often cut short."""
  try:
    with open(path, "rb") as f:
      raw = f.read()
    if path.endswith(".zst"):
      raw = zstandard.ZstdDecompressor().decompressobj().decompress(raw)
    yield from log.Event.read_multiple_bytes(raw)
  except Exception:
    return


def small_logs(root):
  """Each drive's small logs in order, newest drive first."""
  found = defaultdict(list)
  for d in glob.glob(os.path.join(root, "*--*--*")):
    name, _, seg = d.rpartition("--")
    if seg.isdigit():
      found[name].append((int(seg), d))
  for drive in sorted(found.values(), key=lambda r: max(os.path.getmtime(d) for _, d in r), reverse=True):
    paths = [os.path.join(d, name) for _, d in sorted(drive) for name in ("qlog.zst", "qlog")]
    yield [p for p in paths if os.path.exists(p)]


class Drive:
  def __init__(self, paths):
    self.moving = 0.  # s
    self.last_t = None
    self.v = 0.
    self.fix_t = dict.fromkeys(GPS_SERVICES, -math.inf)
    self.counts = Counter()  # one per map message, about one a second, on the move only
    self.processes = defaultdict(Counter)
    self.spots = set()
    for path in paths:
      for event in read_events(path):
        self.add(event)

  def add(self, event):
    which, t = event.which(), event.logMonoTime * 1e-9
    if which == "carState":
      if self.last_t is not None and self.v > MOVING_SPEED:
        self.moving += min(max(t - self.last_t, 0.), 1.)
      self.last_t, self.v = t, event.carState.vEgo
    elif which in GPS_SERVICES:
      if getattr(event, which).hasFix:
        self.fix_t[which] = t
    elif which == "managerState":
      for p in event.managerState.processes:
        if p.name in PROCESSES:
          self.processes[p.name]["on" if p.running else f"off, exit code {p.exitCode}"] += 1
    elif self.v <= MOVING_SPEED:
      return
    elif which == "gpsLocationSP":
      m = event.gpsLocationSP
      self.counts["joined"] += 1
      if event.valid and m.hasFix:
        self.counts["joined position"] += 1
        self.spots.add((round(m.latitude, 3), round(m.longitude, 3)))
    elif which == "liveMapDataSP":
      m = event.liveMapDataSP
      self.counts["map"] += 1
      self.counts["map road"] += bool(m.roadName)
      self.counts["map limit"] += m.speedLimitValid
      for service, fix_t in self.fix_t.items():
        self.counts[service] += abs(t - fix_t) < MAX_FIX_AGE
    elif which == "longitudinalPlanSP":
      self.counts["plan"] += 1
      self.counts["plan limit"] += event.longitudinalPlanSP.speedLimit.resolver.speedLimitValid

  def share(self, what, of="map"):
    return 100 * self.counts[what] / self.counts[of] if self.counts[of] else 0.


def map_files(folder):
  """How many, their size in MB, and the area each covers (its name holds the corners)."""
  number, size, areas = 0, 0, []
  for base, _, names in os.walk(folder):
    for name in names:
      number += 1
      size += os.path.getsize(os.path.join(base, name))
      corners = [float(x) for x in re.findall(r"-?\d+\.\d+", name)]
      if len(corners) == 4:
        areas.append(corners)
  return number, size / 1e6, areas


def covered(spots, areas):
  """Share of the drive inside a downloaded map file, or None when that can't be told."""
  if not spots or not areas:
    return None
  return 100 * sum(any(a <= lat <= c and b <= lon <= d for a, b, c, d in areas) for lat, lon in spots) / len(spots)


def verdict(files, coverage, drive, own):
  if not files:
    return "No map is downloaded. Pick your country and state in Settings > OSM."
  if drive is None:
    return "A map is downloaded, but there is no real drive in the logs to check."
  if not drive.counts["map"]:
    return "The map reader's messages are missing from the drive."
  if drive.share("map limit") >= 5:
    if drive.share("plan limit", "plan") >= 5:
      return "Limits came from the map and were used, so the screen is what to check."
    if drive.share(own) < 50:
      return "The map had limits, but they were held back: the comma's own GPS had no recent fix."
    return "The map had limits, but the planner dropped them. That is a bug in LanPilot."
  if drive.share("joined position", "joined") < 50:
    return "The map reader got no position for most of the drive."
  if not drive.processes["mapd"]["on"]:
    return "The map program was not running."
  if coverage is not None and coverage < 50:
    return "The downloaded map doesn't cover where you drove. Check the state in Settings > OSM."
  if drive.share("map road") < 5:
    return "Map, position and program were there, but it found no road. The map files or the program are at fault."
  return "The map knew the road, but has almost no speed limits for it."


def main(root):
  params = Params()
  if not params.get_bool("IsOffroad"):
    return print("The car is on. Turn it off, wait a minute, and run this again.")

  def setting(key):
    try:
      return params.get(key, return_default=True)
    except UnknownKeyName:
      return "not in this version"

  print("LANPILOT MAP CHECK 1")
  version = subprocess.run(["git", "-C", os.path.dirname(MAPD_PATH), "log", "-1", "--format=%h"], capture_output=True, text=True).stdout.strip()
  mode = setting("SpeedLimitMode")
  own = "gpsLocationExternal" if params.get_bool("UbloxAvailable") else "gpsLocation"
  print("LanPilot version:", version or "unknown", "| Speed Limit:", MODES.get(mode, mode), "| policy:", setting("SpeedLimitPolicy"),
        "| family mode:", setting("FamilyMode"), "| Jetson GPS:", setting("UsbGps"), "| own GPS:", own)

  state = params.get("OsmStateName")
  print("country picked:", bool(params.get("OsmLocationName")), "| state picked:", "all" if state == "All" else bool(state),
        "| download ever asked for:", float(params.get("OsmDownloadedDate") or 0) > 0)
  files, size, areas = map_files(os.path.join(Paths.mapd_root(), "offline"))
  print(f"map files: {files}, {size:.0f} MB")
  running = subprocess.run(["pgrep", "-f", MAPD_PATH], capture_output=True).returncode == 0
  print("map program: file", "there" if os.path.isfile(MAPD_PATH) else "MISSING", "| may run:", os.access(MAPD_PATH, os.X_OK), "| running now:", running)

  drive = None
  for paths in small_logs(root):
    print("looking for your last drive   ", end="\r", file=sys.stderr, flush=True)
    drive = Drive(paths)
    if drive.moving >= MIN_MOVING:
      break
    drive = None

  coverage = None
  if drive is not None:
    coverage = covered(drive.spots, areas)
    print(f"\nLAST DRIVE: {drive.moving / 60:.0f} minutes moving, share of that time:")
    for service in GPS_SERVICES:
      print(f"  fix in the last 10 s from {service}: {drive.share(service):.0f}%")
    print(f"  position for the map: {drive.share('joined position', 'joined'):.0f}%")
    print("  inside a downloaded map:", "can't tell" if coverage is None else f"{coverage:.0f}%")
    print(f"  map knew the road: {drive.share('map road'):.0f}%")
    print(f"  map had a limit: {drive.share('map limit'):.0f}%")
    print(f"  limit used: {drive.share('plan limit', 'plan'):.0f}%")
    print("  programs:", {name: dict(drive.processes[name]) for name in PROCESSES})

  print("\nLIKELY CAUSE:", verdict(files, coverage, drive, own))


if __name__ == "__main__":
  main(sys.argv[1] if len(sys.argv) > 1 else LOGS)
