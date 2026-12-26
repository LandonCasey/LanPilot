"""
A drive into a parking spot, recorded: the way it went, and how far and how fast the wheel followed the torque asked
of it. The A button of the game controller starts and ends it. It only writes down, and nothing here reaches the car.

Recordings stay on the comma like the spots. They have no GPS: only meters from where they started.

Over SSH, the last one in short:
  python -m openpilot.sunnypilot.lanpilot.parking.record
"""
import json
import threading
from pathlib import Path

from openpilot.common.constants import CV
from openpilot.sunnypilot.lanpilot.drive_log import lanpilot_root

LONGEST = 180.0  # s
MAX_SPEED = 10 * CV.MPH_TO_MS
KEEP = 10
COLUMNS = ("t", "track", "x", "y", "yaw", "speed", "wheel", "wheel_rate", "asked", "sent", "eps", "hand", "steers", "drives", "accel", "gas", "brake")
SPOTTED = ("t", "spot", "x", "y", "yaw")
READ = ("t", "camera", "marker", "width")  # in pixels
FULL = 0.95  # of the torque
ROW_PERIOD = 0.5  # s


def folder() -> Path:
  return lanpilot_root() / "parking_ways"


class Recorder:
  """add runs in the thread that follows the car's motion, 20 times a second, the rest in parkingd's own."""

  def __init__(self):
    self._lock = threading.Lock()
    self._rows: list[tuple] = []
    self._spotted: list[tuple] = []
    self._read: list[tuple] = []
    self._ended = False
    self.on = False
    self.said, self.said_at = "", 0.0  # for the screen: "on", "saved" or "failed"

  def _say(self, what: str, now: float) -> None:
    self.said, self.said_at = what, now

  def toggle(self, now: float) -> None:
    if self.on:
      self._ended = True
      return
    with self._lock:
      self._rows, self._spotted, self._read = [], [], []
      self._ended, self.on = False, True
    self._say("on", now)

  def add(self, row: tuple, parked: bool) -> None:
    """row as in COLUMNS. It ends by itself in Park, above 10 mph and after three minutes."""
    with self._lock:
      if not self.on or self._ended:
        return
      self._rows.append(row)
      moved = any(r[5] for r in (self._rows[0], row)) or row[2:4] != self._rows[0][2:4]
      self._ended = (parked and moved) or abs(row[5]) > MAX_SPEED or row[0] - self._rows[0][0] > LONGEST

  def spot(self, t: float, name: str, x: float, y: float, yaw: float) -> None:
    """Where markers put the car, measured from a saved spot."""
    if self.on:
      self._spotted.append((t, name, x, y, yaw))

  def read(self, t: float, camera: str, marker: int, width: float) -> None:
    """A marker in a picture, whether or not it helped to place the car."""
    if self.on:
      self._read.append((t, camera, marker, round(width)))

  def save_ended(self, now: float) -> None:
    if not self.on or not self._ended:
      return
    with self._lock:
      self.on = False
      rows, spotted, read = self._rows, self._spotted, self._read
    try:
      if not rows:
        raise ValueError("no news from the car")
      _write(rows, spotted, read)
      self._say("saved", now)
    except (OSError, ValueError):
      self._say("failed", now)


def _write(rows: list[tuple], spotted: list[tuple], read: list[tuple]) -> None:
  start = rows[0][0]
  data = {"columns": COLUMNS, "rows": [[round(v, 4) for v in (r[0] - start, *r[1:])] for r in rows],
          "spotted_columns": SPOTTED, "spotted": [[round(s[0] - start, 4), s[1], *(round(v, 4) for v in s[2:])] for s in spotted],
          "read_columns": READ, "read": [[round(r[0] - start, 4), *r[1:]] for r in read]}
  folder().mkdir(parents=True, exist_ok=True, mode=0o700)
  before = sorted(folder().glob("*.json"))
  number = int(before[-1].stem) + 1 if before else 1
  path = folder() / f"{number:06}.json"
  partial = path.with_suffix(".partial")
  partial.touch(mode=0o600)
  partial.write_text(json.dumps(data))
  partial.replace(path)
  for old in [*before, path][:-KEEP]:
    old.unlink(missing_ok=True)


def summary(data: dict) -> list[str]:
  """Short enough to paste."""
  rows = [dict(zip(data["columns"], r, strict=True)) for r in data["rows"]]
  fastest = max(abs(r["speed"]) for r in rows) * CV.MS_TO_MPH
  lines = [f"{rows[-1]['t']:.0f} s, {len(rows)} rows, {len(data['spotted'])} looks at markers, up to {fastest:.1f} mph"]
  for side, sign in (("left", 1), ("right", -1)):
    full = [r for r in rows if r["steers"] and r["asked"] * sign >= FULL and r["speed"]]
    if full:
      lines.append(f"full stick {side}: {len(full) / 20:.1f} s, wheel to {max(r['wheel'] * sign for r in full):.0f} deg {side}, " +
                   f"up to {max(r['wheel_rate'] * sign for r in full):.0f} deg/s")
    else:
      lines.append(f"full stick {side}: never while rolling")
  lines.append("t x y yaw mph wheel asked sent eps hand steers drives | spot x y yaw | camera marker:px")
  spotted = [dict(zip(data["spotted_columns"], s, strict=True)) for s in data["spotted"]]
  due = 0.0
  for row in rows:
    if row["t"] < due:
      continue
    line = (f"{row['t']:.1f} {row['x']:.2f} {row['y']:.2f} {row['yaw']:.3f} {row['speed'] * CV.MS_TO_MPH:.1f} {row['wheel']:.0f} " +
            f"{row['asked']:.2f} {row['sent']:.2f} {row['eps']:.0f} {row['hand']:.0f} {row['steers']:.0f} {row['drives']:.0f}")
    near = [s for s in spotted if due <= s["t"] < due + ROW_PERIOD]
    lines.append(line + "".join(f" | {s['spot'][0]} {s['x']:.2f} {s['y']:.2f} {s['yaw']:.3f}" for s in near[:1]))
    widths = {(r[1][0], r[2]): r[3] for r in data.get("read", []) if due <= r[0] < due + ROW_PERIOD}
    lines[-1] += " | " * bool(widths) + " ".join(f"{camera}{marker}:{width}" for (camera, marker), width in sorted(widths.items()))
    due = row["t"] + ROW_PERIOD - 0.01
  return lines


def main() -> None:
  ways = sorted(folder().glob("*.json"))
  if not ways:
    print("nothing recorded yet")
    return
  print(ways[-1].name)
  print("\n".join(summary(json.loads(ways[-1].read_text()))))


if __name__ == "__main__":
  main()
