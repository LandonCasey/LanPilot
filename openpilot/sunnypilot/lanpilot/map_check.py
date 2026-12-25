"""
Finds out why no speed limit comes from the map: is it missing from the downloaded files, or lost after them. Run it on the comma with the car off:

  PYTHONPATH=/data/openpilot python map_check.py [logs folder]

It only reads: the settings, the downloaded map files and the small logs of the last real drives. It prints no
positions, road names, place names or dates, so the output is safe to paste in a chat.
"""
import glob
import math
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from functools import cache

import capnp
import zstandard

from openpilot.cereal import log
from openpilot.common.hardware.hw import Paths
from openpilot.common.params import Params, UnknownKeyName
from openpilot.sunnypilot.mapd import MAPD_PATH

LOGS = "/data/media/0/realdata"
DRIVES = 6
FAST = 50 / 2.23694
NEAR = 0.0005  # degrees, about 50 m
SAMPLE = 8  # every so many map files are counted for the state as a whole
MIN_MOVING = 120  # s above MOVING_SPEED; less is the car parked with the ignition on, or being moved
MOVING_SPEED = 10 / 2.23694
MAX_FIX_AGE = 10.  # s, as in speed_limit_resolver.py
GPS_SERVICES = ("gpsLocation", "gpsLocationExternal")
MODES = {0: "Off", 1: "Information", 2: "Warning", 3: "Assist"}


# the map files' layout, from mapd's offline.capnp
SCHEMA = """@0xda3a0d9284ca402f;
struct Way {
  name @0 :Text;
  ref @1 :Text;
  maxSpeed @2 :Float64;
  minLat @3 :Float64;
  minLon @4 :Float64;
  maxLat @5 :Float64;
  maxLon @6 :Float64;
  nodes @7 :List(Coordinates);
  lanes @8 :UInt8;
  advisorySpeed @9 :Float64;
  hazard @10 :Text;
  oneWay @11 :Bool;
  maxSpeedForward @12 :Float64;
  maxSpeedBackward @13 :Float64;
}
struct Coordinates {
  latitude @0 :Float64;
  longitude @1 :Float64;
}
struct Offline {
  minLat @0 :Float64;
  minLon @1 :Float64;
  maxLat @2 :Float64;
  maxLon @3 :Float64;
  ways @4 :List(Way);
  overlap @5 :Float64;
}
"""


@cache
def load_schema():
  with tempfile.NamedTemporaryFile("w", suffix=".capnp") as f:
    f.write(SCHEMA)
    f.flush()
    return capnp.load(f.name)


def has_limit(way):
  return max(way.maxSpeed, way.maxSpeedForward, way.maxSpeedBackward) > 0


class MapFiles:
  def __init__(self, folder):
    self.offline = load_schema().Offline
    self.paths = sorted(os.path.join(base, name) for base, _, names in os.walk(folder) for name in names)
    self.size = sum(os.path.getsize(p) for p in self.paths) / 1e6
    self.newest = max(map(os.path.getmtime, self.paths), default=0.)
    self.areas = []
    for path in self.paths:  # a file's name holds its corners
      corners = [float(x) for x in re.findall(r"-?\d+\.\d+", os.path.basename(path))]
      if len(corners) == 4:
        self.areas.append((corners, path))
    self.roads = {}  # path -> {road name: [(box, has a limit)]}

  def ways(self, path):
    with open(path, "rb") as f:
      return self.offline.from_bytes_packed(f.read(), traversal_limit_in_words=2 ** 62).ways

  def file_at(self, lat, lon):
    return next((path for (a, b, c, d), path in self.areas if a <= lat <= c and b <= lon <= d), None)

  def limit_at(self, lat, lon, road):
    """Whether the road of this name here has a limit in the file, or None if the road isn't found."""
    path = self.file_at(lat, lon)
    if path is None:
      return None
    if path not in self.roads:
      self.roads[path] = defaultdict(list)
      for w in self.ways(path):
        self.roads[path][w.name or w.ref].append(((w.minLat - NEAR, w.minLon - NEAR, w.maxLat + NEAR, w.maxLon + NEAR), has_limit(w)))
    here = [limit for (a, b, c, d), limit in self.roads[path][road] if a <= lat <= c and b <= lon <= d]
    return any(here) if here else None

  def state(self):
    """Share of road pieces with a limit, by kind of road."""
    total, limit = Counter(), Counter()
    for path in self.paths[::SAMPLE]:
      for w in self.ways(path):
        kind = {"I ": "interstates", "US": "US highways", "AL": "state highways"}.get(w.ref[:2], "other roads")
        total[kind] += 1
        limit[kind] += has_limit(w)
    return {kind: f"{100 * limit[kind] / n:.0f}% of {n}" for kind, n in total.most_common()}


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
    self.position = None
    self.samples = Counter()  # (position, road name) -> seconds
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
    elif self.v <= MOVING_SPEED:
      return
    elif which == "gpsLocationSP":
      m = event.gpsLocationSP
      self.counts["joined"] += 1
      if event.valid and m.hasFix:
        self.counts["joined position"] += 1
        self.position = (round(m.latitude, 4), round(m.longitude, 4))
    elif which == "liveMapDataSP":
      m = event.liveMapDataSP
      self.counts["map"] += 1
      self.counts["map road"] += bool(m.roadName)
      self.counts["map limit"] += m.speedLimitValid
      if self.v > FAST:
        self.counts["fast"] += 1
        self.counts["fast road"] += bool(m.roadName)
        self.counts["fast limit"] += m.speedLimitValid
      if self.position and m.roadName:
        self.samples[self.position, m.roadName] += 1
      for service, fix_t in self.fix_t.items():
        self.counts[service] += abs(t - fix_t) < MAX_FIX_AGE
    elif which == "longitudinalPlanSP":
      self.counts["plan"] += 1
      self.counts["plan limit"] += event.longitudinalPlanSP.speedLimit.resolver.speedLimitValid

  def share(self, what, of="map"):
    return 100 * self.counts[what] / self.counts[of] if self.counts[of] else 0.


def check_files(drive, files):
  """Share of the time on a known road, that the downloaded file has a limit for it."""
  found = limit = 0
  for ((lat, lon), road), seconds in drive.samples.items():
    here = files.limit_at(lat, lon, road)
    if here is not None:
      found += seconds
      limit += seconds * here
  return found, 100 * limit / found if found else 0.


def main(root):
  params = Params()
  if not params.get_bool("IsOffroad"):
    return print("The car is on. Turn it off, wait a minute, and run this again.")
  os.nice(19)

  def setting(key):
    try:
      return params.get(key, return_default=True)
    except UnknownKeyName:
      return "not in this version"

  print("LANPILOT MAP CHECK 2")
  version = subprocess.run(["git", "-C", os.path.dirname(MAPD_PATH), "log", "-1", "--format=%h"], capture_output=True, text=True).stdout.strip()
  mode = setting("SpeedLimitMode")
  own = "gpsLocationExternal" if params.get_bool("UbloxAvailable") else "gpsLocation"
  print("LanPilot version:", version or "unknown", "| Speed Limit:", MODES.get(mode, mode), "| policy:", setting("SpeedLimitPolicy"))
  files = MapFiles(os.path.join(Paths.mapd_root(), "offline"))
  print(f"map files: {len(files.paths)}, {files.size:.0f} MB")
  print("road pieces with a limit in them:", files.state())

  number = known = file_limit = map_limit = 0
  for paths in small_logs(root):
    print("looking for your drives   ", end="\r", file=sys.stderr, flush=True)
    drive = Drive(paths)
    if drive.moving < MIN_MOVING:
      continue
    number += 1
    found, share = check_files(drive, files)
    known += found
    file_limit += found * share / 100
    map_limit += drive.counts["map limit"]
    before = files.newest < os.path.getmtime(paths[0])
    print(f"drive {number}: {drive.moving / 60:.0f} min moving | map downloaded before it: {before} | own GPS fix {drive.share(own):.0f}%",
          f"| position {drive.share('joined position', 'joined'):.0f}% | knew the road {drive.share('map road'):.0f}%",
          f"| had a limit {drive.share('map limit'):.0f}%, used {drive.share('plan limit', 'plan'):.0f}%",
          f"| over 50 mph: {drive.counts['fast'] / 60:.0f} min, knew the road {drive.share('fast road', 'fast'):.0f}%,",
          f"limit {drive.share('fast limit', 'fast'):.0f}%",
          f"| same roads in the files: {found / 60:.0f} min found, {share:.0f}% with a limit")
    if number == DRIVES:
      break

  if not known:
    cause = "The roads you drove were not found in the map files, so this can't tell."
  elif file_limit < 0.05 * known:
    cause = "The downloaded map has almost no limits for the roads you drove."
  elif map_limit < 0.5 * file_limit:
    cause = "The downloaded map has limits for roads you drove, but they got lost on the comma."
  else:
    cause = "The map gave limits where it has them."
  print("\nLIKELY CAUSE:", cause)


if __name__ == "__main__":
  main(sys.argv[1] if len(sys.argv) > 1 else LOGS)
