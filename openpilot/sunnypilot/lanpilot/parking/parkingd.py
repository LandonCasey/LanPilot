#!/usr/bin/env python3
"""
Watches for the owner's parking markers and tells the screen where the car is from the saved spot.

It only looks. It publishes no messages, so nothing it does can reach steering, gas, brakes or cruise.
It runs with the car on and Parking Guide on, and looks at pictures only when slow and not known to be away from home.
"""
import os
import time

import numpy as np

import openpilot.cereal.messaging as messaging
from msgq.visionipc import VisionIpcClient
from openpilot.cereal import log
from openpilot.cereal.visionipc import VisionStreamType
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.realtime import set_core_affinity
from openpilot.common.swaglog import cloudlog
from openpilot.common.transformations.camera import DEVICE_CAMERAS, view_frame_from_device_frame
from openpilot.common.transformations.orientation import rot_from_euler
from openpilot.sunnypilot.lanpilot.parking.board import Status, take_ask, write_status
from openpilot.sunnypilot.lanpilot.parking.guide import Place
from openpilot.sunnypilot.lanpilot.parking.pose import Camera, Sight, find_pose, locate_marker
from openpilot.sunnypilot.lanpilot.parking.spot import Spot, load_spot, save_spot
from openpilot.sunnypilot.lanpilot.parking.tags import find_tags

SERVICES = ["carState", "extrinsicsCalibration", "deviceState", "narrowRoadCameraState", "gpsLocationSP"]
STREAMS = {"narrow_road": VisionStreamType.VISION_STREAM_NARROW_ROAD, "wide_road": VisionStreamType.VISION_STREAM_WIDE_ROAD}

MAX_SPEED = 10 * CV.MPH_TO_MS
PERIOD = 0.2  # s between looks
IDLE_PERIOD = 1.0  # s
GPS_TIMEOUT = 5.0  # s
SMALL_MARKER, BIG_MARKER = 6.5 * 0.0254, 13 * 0.0254  # m across the black square
LOOKS_TO_SAVE = 10
FORGET_POSE = 1.0  # s
MAX_AGE = 0.5  # s a new picture can already be; its clock is not time.monotonic's

Picture = tuple[str, dict[int, np.ndarray]]  # camera name, and the markers in it


def average(looks: list[list[Picture]]) -> list[Picture]:
  """Each marker's middle corner positions over several looks, for markers in at least half of them."""
  result = []
  for name in STREAMS:
    seen: dict[int, list[np.ndarray]] = {}
    for look in looks:
      for camera, tags in look:
        if camera == name:
          for code, corners in tags.items():
            seen.setdefault(code, []).append(corners)
    result.append((name, {code: np.median(c, axis=0) for code, c in seen.items() if len(c) * 2 >= len(looks)}))
  return result


def learn(what: str, sights: list[Sight], spot: Spot | None, size: float, home: tuple[float, float] | None) -> tuple[Spot | None, str]:
  """A new spot, or the old one with more markers, and how it went."""
  codes = {code for _, tags in sights for code in tags}
  if what == "save":
    pose, known = np.zeros(6), {}
  else:
    if spot is None:
      return None, "no_spot"
    found = find_pose(sights, spot.markers)
    if found is None:
      return None, "lost"
    pose, known, home = found, spot.markers, spot.home
    codes -= known.keys()
  if not codes:
    return None, "nothing_new" if what == "add" else "no_markers"
  new = {code: corners for code in codes if (corners := locate_marker(sights, code, size, pose)) is not None}
  if not new:
    return None, "unclear"
  return Spot({**known, **new}, home), "saved"


class Eyes:
  """The two road cameras."""

  def __init__(self):
    self._clients = {name: VisionIpcClient("camerad", stream, True) for name, stream in STREAMS.items()}

  def look(self) -> tuple[float, list[Picture]]:
    """When the pictures were taken, by time.monotonic, and the markers in them."""
    age, pictures = 0.0, []
    start = time.monotonic()
    for name, client in self._clients.items():
      if not client.is_connected() and not client.connect(False):
        continue
      buf = client.recv(timeout_ms=100)
      if buf is None:
        continue
      age = max(age, (time.clock_gettime_ns(time.CLOCK_BOOTTIME) - client.timestamp_sof) * 1e-9 - (time.monotonic() - start))
      y = np.frombuffer(buf.data, dtype=np.uint8, count=buf.height * buf.stride).reshape(buf.height, buf.stride)
      pictures.append((name, find_tags(y[:, :buf.width].copy())))  # camerad reuses the buffer
    return start - min(age, MAX_AGE), pictures


class Parking:
  def __init__(self, size: float):
    self.size = size
    self.spot = load_spot()
    self.asked: str | None = None
    self.looks: list[list[Picture]] = []
    self.note, self.noted_at = "", 0.0
    self.pose: np.ndarray | None = None
    self.pose_at = 0.0

  @staticmethod
  def cameras(sm) -> dict[str, Camera] | None:
    calib = sm["extrinsicsCalibration"]
    if not (sm.seen["extrinsicsCalibration"] and sm.seen["deviceState"] and sm.seen["narrowRoadCameraState"]):
      return None
    if calib.calStatus != log.ExtrinsicsCalibration.Status.calibrated or len(calib.rpyCalib) != 3:
      return None
    config = DEVICE_CAMERAS.get((str(sm["deviceState"].deviceType), str(sm["narrowRoadCameraState"].sensor)))
    if config is None:
      return None
    device_from_car = rot_from_euler(np.array(calib.rpyCalib))
    cameras = {"narrow_road": Camera(config.narrow_road.intrinsics, view_frame_from_device_frame @ device_from_car)}
    if len(calib.wideFromDeviceEuler) == 3:
      wide = rot_from_euler(np.array(calib.wideFromDeviceEuler))
      cameras["wide_road"] = Camera(config.wide_road.intrinsics, view_frame_from_device_frame @ wide @ device_from_car)
    return cameras

  @staticmethod
  def position(sm, now: float) -> tuple[float, float] | None:
    gps = sm["gpsLocationSP"]
    fresh = sm.seen["gpsLocationSP"] and now - sm.recv_time["gpsLocationSP"] < GPS_TIMEOUT
    return (gps.latitude, gps.longitude) if fresh and gps.hasFix else None

  def tell(self, note: str, now: float) -> None:
    self.note, self.noted_at = note, now
    self.asked, self.looks = None, []

  def request(self, what: str | None, now: float) -> None:
    if what is not None:
      self.tell("looking", now)
      self.asked = what

  def should_look(self, sm, now: float) -> bool:
    if not sm.seen["carState"] or sm["carState"].vEgo > MAX_SPEED:
      if self.asked is not None:
        self.tell("moving", now)
      return False
    here = self.position(sm, now)
    # with no request, no saved spot means nothing to look for
    return self.asked is not None or (self.spot is not None and not (here is not None and self.spot.away(*here)))

  def update(self, sm, taken: float, pictures: list[Picture], now: float) -> Status:
    cameras = self.cameras(sm)
    in_view = len({code for _, tags in pictures for code in tags})
    if self.asked is not None:
      if cameras is None:
        self.tell("not_calibrated", now)
      elif not sm["carState"].standstill:
        self.tell("moving", now)
      else:
        self.looks.append(pictures)
        if len(self.looks) >= LOOKS_TO_SAVE:
          self._learn(self.asked, cameras, self.position(sm, now), now)

    place, tilt = None, (0.0, 0.0, 0.0)
    if cameras is not None and self.spot is not None:
      last = self.pose if taken - self.pose_at < FORGET_POSE else None
      sights = [(cameras[name], tags) for name, tags in pictures if name in cameras]
      pose = find_pose(sights, self.spot.markers, last)
      if pose is None and last is not None:
        pose = find_pose(sights, self.spot.markers)  # the last one may have been the mistake
      if pose is not None:
        self.pose, self.pose_at = pose, taken
        place = Place(float(pose[0]), float(pose[1]), float(pose[5]))
        tilt = float(pose[2]), float(pose[3]), float(pose[4])
    return Status(taken, place, tilt, in_view, len(self.spot.markers) if self.spot else 0, self.note, self.noted_at)

  def _learn(self, what: str, cameras: dict[str, Camera], home: tuple[float, float] | None, now: float) -> None:
    sights = [(cameras[name], tags) for name, tags in average(self.looks) if name in cameras]
    spot, note = learn(what, sights, self.spot, self.size, home)
    if spot is not None:
      save_spot(spot)
      self.spot, self.pose = spot, None
    self.tell(note, now)

  def resting(self, now: float) -> Status:
    return Status(now, saved=len(self.spot.markers) if self.spot else 0, note=self.note, noted_at=self.noted_at)


def main():
  os.nice(19)
  set_core_affinity([0, 1, 2, 3])
  sm = messaging.SubMaster(SERVICES)
  parking = Parking(BIG_MARKER if Params().get_bool("ParkingBigMarkers") else SMALL_MARKER)
  eyes = Eyes()
  while True:
    start = time.monotonic()
    sm.update(0)
    parking.request(take_ask(start), start)
    if parking.should_look(sm, start):
      try:
        taken, pictures = eyes.look()
        write_status(parking.update(sm, taken, pictures, time.monotonic()))
      except (OSError, ValueError, np.linalg.LinAlgError):
        cloudlog.exception("parkingd: could not use this look")
        parking.tell("failed", time.monotonic())
      took = time.monotonic() - start
      time.sleep(max(PERIOD - took, took))  # never more than half a core
    else:
      write_status(parking.resting(start))
      time.sleep(IDLE_PERIOD if parking.spot is None or not sm.seen["carState"] or sm["carState"].vEgo > 2 * MAX_SPEED else PERIOD)


if __name__ == "__main__":
  main()
