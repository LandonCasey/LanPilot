"""
Notes between the parking process and the screen, in memory only.

Not cereal messages, because those are logged and uploaded, and where a driveway is stays private.
"""
import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path

from openpilot.common.hardware.hw import Paths
from openpilot.sunnypilot.lanpilot.parking.guide import Place

ASK_TIMEOUT = 10.0  # s


@dataclass(frozen=True)
class Status:
  t: float  # s, time.monotonic when the picture was taken
  place: Place | None = None  # of the comma, from the saved spot
  tilt: tuple[float, float, float] = (0.0, 0.0, 0.0)  # with it: z, roll and pitch, as in pose.py
  in_view: int = 0  # markers
  saved: int = 0  # markers in the saved spot
  note: str = ""  # how the last request went: a key of the settings page's messages
  noted_at: float = 0.0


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
  try:
    if data is not None and data["place"] is not None:
      data["place"] = Place(**data["place"])
    if data is not None:
      z, roll, pitch = data["tilt"]
      data["tilt"] = (z, roll, pitch)
    return Status(**data) if data is not None else None
  except (TypeError, KeyError, ValueError):
    return None


def ask(what: str, now: float) -> None:
  """what is "save" for this place as the spot, or "add" for more markers to it."""
  _write(ask_path(), {"what": what, "t": now})


def take_ask(now: float) -> str | None:
  data = _read(ask_path())
  if data is None:
    return None
  ask_path().unlink(missing_ok=True)
  what, t = data.get("what"), data.get("t")
  return what if what in ("save", "add") and isinstance(t, float) and 0 <= now - t < ASK_TIMEOUT else None
