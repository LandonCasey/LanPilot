"""
Notes between the parking process and the screen, in memory only.

Not cereal messages, because those are logged and uploaded, and where a driveway is stays private.
"""
import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

from openpilot.common.hardware.hw import Paths
from openpilot.sunnypilot.lanpilot.parking.guide import Place

ASK_TIMEOUT = 10.0  # s
ASKS = ("carport", "house", "fork", "add", "record", "remove_carport", "remove_house")


@dataclass(frozen=True)
class Sighting:
  place: Place  # of the comma, from the saved spot
  tilt: tuple[float, float, float] = (0.0, 0.0, 0.0)  # z, roll and pitch, as in pose.py
  carried: float = 0.0  # m driven since a marker placed it


@dataclass(frozen=True)
class Mark:
  """A marker, for the screen to outline."""
  number: int
  corners: list[list[float]]  # (4, 3), around the car as in pose.py, from its own top left
  seen: bool  # in this look, or only where a saved one should be
  saved: bool


@dataclass(frozen=True)
class Status:
  t: float  # s, time.monotonic when the picture was taken
  sightings: dict[str, Sighting] = field(default_factory=dict)  # by the spot's name
  saved: dict[str, int] = field(default_factory=dict)  # markers known for each saved spot
  forks: dict[str, Place] = field(default_factory=dict)  # the stop point from each spot that knows it
  marks: list[Mark] = field(default_factory=list)
  note: str = ""  # how the last request went: a key of the settings page's messages
  noted_at: float = 0.0
  recording: str = ""  # "on", "saved" or "failed", as in record.py
  recording_at: float = 0.0


def status_path() -> Path:
  return Path(Paths.shm_path()) / "lanpilot_parking"


def ask_path() -> Path:
  return Path(Paths.shm_path()) / "lanpilot_parking_ask"


def _write(path: Path, data: dict) -> None:
  partial = path.with_suffix(".partial")
  try:
    partial.touch(mode=0o600)
    partial.write_text(json.dumps(data))
    os.replace(partial, path)
  except OSError:  # the next one will do
    pass


def _read(path: Path) -> dict | None:
  try:
    data = json.loads(path.read_text())
    return data if isinstance(data, dict) else None
  except (OSError, ValueError):
    return None


def write_status(status: Status) -> None:
  _write(status_path(), asdict(status))


def read_status() -> Status | None:
  data = _read(status_path())
  if data is None:
    return None
  try:
    sightings = {}
    for name, seen in data["sightings"].items():
      z, roll, pitch = seen["tilt"]
      sightings[name] = Sighting(Place(**seen["place"]), (z, roll, pitch), seen["carried"])
    forks = {name: Place(**place) for name, place in data["forks"].items()}
    return Status(data["t"], sightings, data["saved"], forks, [Mark(**m) for m in data["marks"]], data["note"], data["noted_at"],
                  data["recording"], data["recording_at"])
  except (TypeError, KeyError, ValueError, AttributeError):
    return None


def ask(what: str, now: float) -> None:
  """what is a spot's name to save this place as it, "fork" for the stop point, "add" for more markers, "record" to start
  or end recording the way in, or "remove_"
  and a spot's name to forget it."""
  _write(ask_path(), {"what": what, "t": now})


def take_ask(now: float) -> str | None:
  data = _read(ask_path())
  if data is None:
    return None
  ask_path().unlink(missing_ok=True)
  what, t = data.get("what"), data.get("t")
  return what if what in ASKS and isinstance(t, float) and 0 <= now - t < ASK_TIMEOUT else None
