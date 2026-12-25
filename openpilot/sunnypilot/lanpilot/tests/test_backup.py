import importlib.util
import io
import tarfile
from pathlib import Path
from typing import Any

import pytest

from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params

spec = importlib.util.spec_from_file_location("lanpilot_backup", Path(BASEDIR) / "tools/lanpilot/backup.py")
assert spec is not None and spec.loader is not None
backup: Any = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backup)


@pytest.fixture
def saved(tmp_path):
  params = Params()
  params.put_bool("RouteRecorder", True, block=True)
  params.put_bool("FamilyMode", True, block=True)
  params.put("ParkingGapLeft", 30, block=True)
  params.put_bool("GameController", True, block=True)
  params.put_bool("FactoryCruiseReplaced", True, block=True)
  lanpilot = tmp_path / "lanpilot"
  (lanpilot / "routes").mkdir(parents=True)
  (lanpilot / "routes" / "drive.jsonl").write_text("{}")
  (lanpilot / "parking_spots.json").write_text('{"spot": 1}')
  (lanpilot / "map_app.json").write_text("key")
  (lanpilot / "map_app.json").chmod(0o600)
  target = tmp_path / "backups" / "backup.tgz"
  assert backup.save(params, lanpilot, target) >= 3
  for name in ("RouteRecorder", "FamilyMode", "ParkingGapLeft", "GameController", "FactoryCruiseReplaced"):
    params.remove(name)
  return params, target


def test_comes_back_after_a_reset(saved, tmp_path):
  params, target = saved
  params.put_bool("RouteRecorder", False, block=True)  # a fresh install writes defaults
  fresh = tmp_path / "fresh"
  backup.load(params, fresh, target)
  assert params.get_bool("RouteRecorder") and params.get_bool("FamilyMode")
  assert params.get("ParkingGapLeft") == 30
  assert (fresh / "parking_spots.json").read_text() == '{"spot": 1}'
  assert (fresh / "map_app.json").stat().st_mode & 0o777 == 0o600
  assert not (fresh / "routes").exists()


def test_never_switches_on_the_controller_or_a_stale_radar_state(saved, tmp_path):
  params, target = saved
  backup.load(params, tmp_path / "fresh", target)
  assert not params.get_bool("GameController")
  assert not params.get_bool("FactoryCruiseReplaced")


def test_the_file_is_private(saved):
  assert saved[1].stat().st_mode & 0o077 == 0


def test_ignores_unknown_settings_and_paths_outside(tmp_path):
  source = tmp_path / "odd.tgz"
  with tarfile.open(source, "w:gz") as tar:
    for name in ("settings/NoSuchSetting", "settings/../escaped", "lanpilot/../../escaped"):
      info = tarfile.TarInfo(name)
      info.size = 1
      tar.addfile(info, io.BytesIO(b"1"))
  assert backup.load(Params(), tmp_path / "in" / "lanpilot", source) == 0
  assert not list(tmp_path.rglob("escaped"))
