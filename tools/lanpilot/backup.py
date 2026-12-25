#!/usr/bin/env python3
"""
Saves your settings, parking spots, map marks and map app key in one file, or puts them back.
Run it on the comma, parked:

  cd /data/openpilot && python tools/lanpilot/backup.py save
  cd /data/openpilot && python tools/lanpilot/backup.py load /data/lanpilot_backups/<file>

Copy the file off the comma: a factory reset erases it. It holds keys and where you live, so keep it private.
Recorded drives aren't in it.
"""
import argparse
import datetime
import io
import os
import tarfile
import tempfile
from pathlib import Path

from openpilot.common.params import Params, ParamKeyFlag

BACKUPS = Path("/data/lanpilot_backups")
LANPILOT = Path("/data/lanpilot")
SKIPPED = ("routes", "settings_before_restore")  # recorded drives are large, and the map app has them
ALSO = ("Parking", "Family")  # LanPilot settings that sunnylink's backup leaves out


def setting_names(params: Params) -> list[str]:
  saved = set(params.all_keys(ParamKeyFlag.BACKUP))
  return sorted(k.decode() for k in params.all_keys() if k in saved or k.decode().startswith(ALSO))


def save(params: Params, lanpilot: Path, target: Path) -> int:
  """Returns how many settings were saved."""
  target.parent.mkdir(parents=True, exist_ok=True)
  count = 0
  part = target.with_suffix(".part")
  with tarfile.open(part, "w:gz") as tar:
    os.chmod(part, 0o600)
    for name in setting_names(params):
      path = Path(params.get_param_path(name))
      if path.is_file():
        value = path.read_bytes()
        info = tarfile.TarInfo(f"settings/{name}")
        info.size = len(value)
        tar.addfile(info, io.BytesIO(value))
        count += 1
    for path in sorted(lanpilot.iterdir()) if lanpilot.is_dir() else []:
      if path.name not in SKIPPED:
        tar.add(path, f"lanpilot/{path.name}")
  part.replace(target)
  return count


def write(path: Path, value: bytes, mode: int = 0o600) -> None:
  path.parent.mkdir(parents=True, exist_ok=True)
  fd, tmp = tempfile.mkstemp(dir=path.parent)
  with os.fdopen(fd, "wb") as f:
    f.write(value)
    os.fsync(f.fileno())
  os.chmod(tmp, mode)
  os.replace(tmp, path)


def load(params: Params, lanpilot: Path, source: Path) -> int:
  """Returns how many settings were put back. Ones this version doesn't have are left out."""
  names = set(setting_names(params))
  count = 0
  with tarfile.open(source) as tar:
    for member in tar.getmembers():
      kind, _, name = member.name.partition("/")
      if not member.isfile() or ".." in Path(name).parts:
        continue
      value = tar.extractfile(member).read()
      if kind == "settings" and name in names:
        write(Path(params.get_param_path(name)), value, 0o666)
        count += 1
      elif kind == "lanpilot":
        write(lanpilot / name, value, member.mode)
  return count


def main():
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument("action", choices=("save", "load"))
  parser.add_argument("file", type=Path, nargs="?")
  args = parser.parse_args()
  params = Params()

  if args.action == "save":
    target = args.file or BACKUPS / f"lanpilot-{datetime.datetime.now():%Y%m%d-%H%M%S}.tgz"
    print(f"Saved {save(params, LANPILOT, target)} settings to {target}")
    print("Copy it to your computer. It holds keys and where you live, so keep it private.")
  else:
    if args.file is None:
      parser.error("load needs a file")
    if not params.get_bool("IsOffroad"):
      parser.error("turn the car off first")
    print(f"Put back {load(params, LANPILOT, args.file)} settings. Restart the comma now.")


if __name__ == "__main__":
  main()
