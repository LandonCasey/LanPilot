#!/usr/bin/env python3
"""Run once over SSH: stores the map app's address and service token on the device and tests them."""
import getpass
import json
import os
import sys

from openpilot.sunnypilot.lanpilot.route_sync import MapApp, SyncError, check_config, config_path


def save_config(config: dict) -> None:
  path = config_path()
  path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
  tmp = path.with_suffix(".tmp")
  tmp.unlink(missing_ok=True)
  with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
    json.dump(config, f)
  tmp.replace(path)


def main() -> int:
  try:
    config = check_config({
      "url": input("App address (https://...): "),
      "client_id": input("Service token Client ID: "),
      "client_secret": getpass.getpass("Service token Client Secret (hidden): "),
    })
    MapApp(config).check()
  except (ValueError, SyncError) as e:
    print(f"Not saved: {e}")
    return 1
  save_config(config)
  print("Connected. Drives will be sent over Wi-Fi while the car is off.")
  return 0


if __name__ == "__main__":
  sys.exit(main())
