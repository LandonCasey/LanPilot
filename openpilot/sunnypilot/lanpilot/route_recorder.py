#!/usr/bin/env python3
"""
Records where the car went and what it saw, for the LanPilot map app.

It only listens. It publishes no messages and sets no params, so nothing it does can reach
steering, gas, brakes or the cruise set speed.
"""
import os

import openpilot.cereal.messaging as messaging
from openpilot.common.realtime import Ratekeeper, set_core_affinity
from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.lanpilot.drive_log import DriveWriter, distance_m, lanpilot_root, note_missing_gps, routes_dir

SERVICES = ["gpsLocationSP", "carState", "carStateSP", "liveMapDataSP"]
RATE = 5.0  # Hz
MAX_GAP = 1.0  # s between rows while moving
MAX_STEP = 10.0  # m between rows
MIN_STEP = 2.0  # m; closer than this is GPS noise, unless a signal or the brake changed


def make_row(sm, t: float) -> dict:
  gps, cs, map_data = sm["gpsLocationSP"], sm["carState"], sm["liveMapDataSP"]
  car_limit = sm["carStateSP"].speedLimit if sm.valid["carStateSP"] else 0.
  has_map = sm.valid["liveMapDataSP"]
  return {
    "t": round(t, 1),
    "lat": round(gps.latitude, 6),
    "lon": round(gps.longitude, 6),
    "v": round(max(cs.vEgo, 0.), 2),
    "hdg": round(gps.bearingDeg, 1),
    "sig": ("l" if cs.leftBlinker else "") + ("r" if cs.rightBlinker else ""),
    "brake": int(cs.brakePressed),
    "set": round(cs.cruiseState.speedCluster, 2) if cs.cruiseState.enabled else 0.,
    "car": round(car_limit, 2),
    "map": round(map_data.speedLimit, 2) if has_map and map_data.speedLimitValid else 0.,
    "road": map_data.roadName if has_map else "",
  }


def worth_keeping(row: dict, last: dict | None) -> bool:
  if last is None:
    return True
  if (row["sig"], row["brake"]) != (last["sig"], last["brake"]):
    return True
  moved = distance_m(last["lat"], last["lon"], row["lat"], row["lon"])
  return moved >= MAX_STEP or (moved >= MIN_STEP and row["t"] - last["t"] >= MAX_GAP)


class RouteRecorder:
  def __init__(self, writer: DriveWriter):
    self.writer = writer
    self.start: int | None = None  # logMonoTime of the first row
    self.last: dict | None = None
    self.driven = 0.  # m, from the car's own speed
    self.missed = 0.  # m of that without a GPS position
    self.car_time: int | None = None

  def measure(self, sm, has_position: bool) -> None:
    if not sm.valid["carState"]:
      return
    now = sm.logMonoTime["carState"]
    if self.car_time is not None:
      moved = max(sm["carState"].vEgo, 0.) * min(max((now - self.car_time) * 1e-9, 0.), MAX_GAP)
      self.driven += moved
      if not has_position:
        self.missed += moved
    self.car_time = now

  def update(self, sm) -> None:
    has_position = sm.updated["gpsLocationSP"] and sm.valid["gpsLocationSP"] and sm["gpsLocationSP"].hasFix
    self.measure(sm, has_position)
    if not (has_position and sm.valid["carState"]):
      return
    now = sm.logMonoTime["gpsLocationSP"]
    if self.start is None:
      self.start = now
    row = make_row(sm, (now - self.start) * 1e-9)
    if worth_keeping(row, self.last):
      self.writer.write(row)
      self.last = row


def main():
  os.nice(10)
  set_core_affinity([0, 1, 2, 3])
  sm = messaging.SubMaster(SERVICES)
  recorder = RouteRecorder(DriveWriter(routes_dir()))
  rk = Ratekeeper(RATE, print_delay_threshold=None)
  try:
    while True:
      sm.update(0)
      recorder.update(sm)
      rk.keep_time()
  except OSError:
    # a full disk ends the recording, not the drive
    cloudlog.exception("route_recorder: stopped recording")
    while True:
      rk.keep_time()
  finally:
    recorder.writer.close()
    note_missing_gps(lanpilot_root(), recorder.driven, recorder.missed)


if __name__ == "__main__":
  main()
