"""
Which markers the comma's own video of the last recorded way in shows, to find out why they weren't read on the way.
It reads what is already on the comma, changes nothing, and prints no picture and no place. Over SSH, with the car off:
  python -m openpilot.sunnypilot.lanpilot.parking.look_back
"""
import json
import os
import re
import subprocess
from pathlib import Path

import numpy as np

from openpilot.common.hardware.hw import Paths
from openpilot.sunnypilot.lanpilot.drive_log import lanpilot_root
from openpilot.sunnypilot.lanpilot.parking.tags import find_tags
from openpilot.tools.lib.logreader import LogReader

SEGMENT = 60.0  # s
PERIOD = 0.5  # s
FPS = 20
CAMERAS = {"narrow": "fcamera.hevc", "wide": "ecamera.hevc"}


def segments(start: float, end: float) -> list[Path]:
  """The minutes of video that overlap a time by the wall clock, oldest first."""
  videos = Path(Paths.log_root()).glob(f"*/{CAMERAS['narrow']}")
  written = sorted((v.stat().st_mtime, v.parent) for v in videos)
  return [folder for t, folder in written if t > start and t - SEGMENT < end]


def looks(video: Path) -> list[dict[int, int]]:
  """Every PERIOD, the markers with their width in pixels."""
  about = subprocess.run(["ffmpeg", "-hide_banner", "-f", "hevc", "-i", str(video)], capture_output=True, text=True).stderr
  size = re.search(r"Video:.*? (\d{3,5})x(\d{3,5})", about)
  if size is None:
    return []
  width, height = int(size[1]), int(size[2])
  result = []
  step = round(FPS * PERIOD)
  args = ["ffmpeg", "-v", "error", "-f", "hevc", "-i", str(video), "-vsync", "0", "-f", "rawvideo", "-pix_fmt", "yuv420p", "pipe:1"]
  bright, whole = width * height, width * height * 3 // 2  # the brightness comes first in each picture
  with subprocess.Popen(args, stdout=subprocess.PIPE) as proc:
    assert proc.stdout is not None
    n = 0
    while len(data := proc.stdout.read(whole)) == whole:
      n += 1
      if n % step != 1:
        continue
      gray = np.frombuffer(data, np.uint8, bright).reshape(height, width).copy()
      result.append({code: round(float(np.ptp(c[:, 0]))) for code, c in sorted(find_tags(gray).items())})
  return result


def exposure(folder: Path) -> str:
  for name in ("qlog.zst", "qlog"):
    if (folder / name).exists():
      seen = [(c.integLines, round(c.gain, 1)) for m in LogReader(str(folder / name)) if m.which() == "narrowRoadCameraState"
              for c in (m.narrowRoadCameraState,)]
      return " ".join(f"{lines}x{gain}" for lines, gain in seen[::max(len(seen) // 8, 1)])
  return "no log"


def main() -> None:
  os.nice(10)
  try:
    spots = json.loads((lanpilot_root() / "parking_spots.json").read_text())["spots"]
    for name, spot in spots.items():
      # 4 is a whole marker, 1 only its center
      print(f"{name} saved:", {code: len(corners) for code, corners in {**spot["far"], **spot["near"]}.items()})
  except (OSError, ValueError, KeyError):
    print("no spot saved")
  ways = sorted((lanpilot_root() / "parking_ways").glob("*.json"))
  if not ways:
    print("nothing recorded yet")
    return
  end = ways[-1].stat().st_mtime
  start = end - json.loads(ways[-1].read_text())["rows"][-1][0]
  found = segments(start, end)
  print(ways[-1].name, f"{end - start:.0f} s,", len(found), "minutes of video. t is from the start of the recording, then marker:width in px")
  for folder in found:
    print("exposure:", exposure(folder), flush=True)
    for camera, name in CAMERAS.items():
      video, line = folder / name, []
      if not video.exists():
        continue
      seen = looks(video)
      begin = video.stat().st_mtime - len(seen) * PERIOD
      for i, tags in enumerate(seen):
        t = begin + i * PERIOD - start
        if -5 <= t <= end - start + 5 and tags:
          line.append(f"{t:.1f} " + ",".join(f"{code}:{width}" for code, width in tags.items()))
      print(f"{camera}:", " | ".join(line) or "none", flush=True)


if __name__ == "__main__":
  main()
