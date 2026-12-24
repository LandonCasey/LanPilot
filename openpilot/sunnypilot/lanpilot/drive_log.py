"""
Recorded drives on disk: one JSON-lines file per drive, a row per few meters driven.

A drive is written as <id>.part and renamed to <id>.jsonl when it ends. Cutting the power leaves
the .part behind, which finish_drives() completes the next time the car is off. Once the map app has
a drive, an empty <id>.sent sits beside it.
"""
import json
import math
import os
import secrets
import time
from collections.abc import Iterator
from itertools import pairwise
from pathlib import Path

from openpilot.common.hardware import PC
from openpilot.common.hardware.hw import Paths
from openpilot.common.swaglog import cloudlog

# Units: seconds since the drive's first row, degrees, m/s. sig is "l", "r", "lr" (hazards) or "".
# set is the cruise set speed while cruise is on; car and map are the limit each source reports. 0 is none.
COLUMNS = ("t", "lat", "lon", "v", "hdg", "sig", "brake", "set", "car", "map", "road")

EARTH_RADIUS = 6371008.8
MIN_DRIVE_DISTANCE = 300.0  # m; anything shorter is parking lot shuffling
MIN_MISSED_DISTANCE = 1000.0  # m; a normal start drives a little way before the first position
MAX_DRIVES = 300
MAX_BYTES = 200 * 1024 * 1024
FSYNC_PERIOD = 10.0  # s of driving that a power cut can lose


def lanpilot_root() -> Path:
  return Path(Paths.comma_home()) / "lanpilot" if PC else Path("/data/lanpilot")


def routes_dir() -> Path:
  return lanpilot_root() / "routes"


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
  """Flat-earth meters, for points up to a few km apart."""
  north = math.radians(lat2 - lat1) * EARTH_RADIUS
  east = math.radians(lon2 - lon1) * EARTH_RADIUS * math.cos(math.radians((lat1 + lat2) / 2))
  return math.hypot(north, east)


def note_missing_gps(root: Path, driven: float, missed: float) -> None:
  """Leave a note for route_sync if most of the drive that just ended had no GPS, or clear an older one."""
  note = root / "no_gps.json"
  try:
    if missed > MIN_MISSED_DISTANCE and missed > driven / 2:
      root.mkdir(parents=True, exist_ok=True, mode=0o700)
      note.write_text(json.dumps({"driven_m": round(driven), "missed_m": round(missed)}))
    else:
      note.unlink(missing_ok=True)
  except OSError:
    cloudlog.exception("route_recorder: could not note the missing GPS")


def take_missing_gps(root: Path) -> dict | None:
  """The note from the last drive, once."""
  note = root / "no_gps.json"
  try:
    values = json.loads(note.read_text())
    note.unlink()
    return {k: float(values[k]) for k in ("driven_m", "missed_m")}
  except FileNotFoundError:
    return None
  except (ValueError, KeyError, TypeError, OSError):
    note.unlink(missing_ok=True)
    return None


class DriveWriter:
  """Creates its file with the first row, so a trip without a GPS fix leaves nothing."""

  def __init__(self, directory: Path):
    self.directory = directory
    self.file = None
    self.part: Path | None = None
    self.synced_at = 0.0

  def write(self, row: dict) -> None:
    if self.file is None:
      self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
      drive_id = f"{int(time.time())}-{secrets.token_hex(4)}"  # noqa: TID251 - names the file, never measured against
      self.part = self.directory / f"{drive_id}.part"
      self.file = open(self.part, "w")
    self.file.write(json.dumps([row[c] for c in COLUMNS], separators=(",", ":")) + "\n")
    self.file.flush()
    now = time.monotonic()
    if now - self.synced_at > FSYNC_PERIOD:
      os.fsync(self.file.fileno())
      self.synced_at = now

  def close(self) -> None:
    if self.file is not None and self.part is not None:
      self.file.close()
      finish_drive(self.part)
      self.file = self.part = None


def read_drive(path: Path) -> list[dict]:
  rows = []
  with open(path, errors="replace") as f:
    for line in f:
      try:
        values = json.loads(line)
      except json.JSONDecodeError:  # the line a power cut left half written
        continue
      if isinstance(values, list) and len(values) == len(COLUMNS):
        rows.append(dict(zip(COLUMNS, values, strict=True)))
  return rows


def drive_length(rows: list[dict]) -> float:
  return sum(distance_m(a["lat"], a["lon"], b["lat"], b["lon"]) for a, b in pairwise(rows))


def finish_drive(part: Path) -> Path | None:
  """Turn a .part into a .jsonl, or delete it if the car barely moved."""
  if drive_length(read_drive(part)) < MIN_DRIVE_DISTANCE:
    part.unlink()
    return None
  return part.rename(part.with_suffix(".jsonl"))


def finish_drives(directory: Path) -> None:
  for part in directory.glob("*.part"):
    finish_drive(part)


def drives(directory: Path) -> Iterator[Path]:
  """Finished drives, oldest first."""
  yield from sorted(directory.glob("*.jsonl"), key=lambda p: p.stat().st_mtime)


def sent_marker(drive: Path) -> Path:
  return drive.with_suffix(".sent")


def prune_drives(directory: Path, max_drives: int = MAX_DRIVES, max_bytes: int = MAX_BYTES) -> None:
  """Delete the oldest drives over the limits, so recording can never fill the device."""
  kept = list(drives(directory))
  total = sum(p.stat().st_size for p in kept)
  while kept and (len(kept) > max_drives or total > max_bytes):
    oldest = kept.pop(0)
    total -= oldest.stat().st_size
    sent_marker(oldest).unlink(missing_ok=True)
    oldest.unlink()
