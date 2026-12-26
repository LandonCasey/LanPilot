#!/usr/bin/env python3
"""
Watches for the owner's parking markers and tells the screen where the car is from the saved spot.

It only looks. It publishes no messages, so nothing it does can reach steering, gas, brakes or cruise.
It runs with the car on and Parking Guide on, and looks at pictures only when slow and not known to be away from home.
"""
import os
import threading
import time
from dataclasses import dataclass, replace

import numpy as np

import openpilot.cereal.messaging as messaging
from msgq.visionipc import VisionIpcClient
from opendbc.car.structs import car
from openpilot.cereal import log
from openpilot.cereal.visionipc import VisionStreamType
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.realtime import set_core_affinity
from openpilot.common.swaglog import cloudlog
from openpilot.common.transformations.camera import DEVICE_CAMERAS, view_frame_from_device_frame
from openpilot.common.transformations.orientation import rot_from_euler
from openpilot.sunnypilot.lanpilot.hand_steer import STATE_SERVICE, State
from openpilot.sunnypilot.lanpilot.parking.board import Mark, Sighting, Status, take_ask, write_status
from openpilot.sunnypilot.lanpilot.parking.guide import Place
from openpilot.sunnypilot.lanpilot.parking.motion import Driven, Motion
from openpilot.sunnypilot.lanpilot.parking.pose import STILL_PIXEL_ERROR, Camera, Sight, Where, facing, find_pose, locate_marker, ray, rough_distance
from openpilot.sunnypilot.lanpilot.parking.record import Recorder
from openpilot.sunnypilot.lanpilot.parking.spot import NAMES, Driveway, Markers, Spot, load_driveway, save_driveway
from openpilot.sunnypilot.lanpilot.parking.tags import find_tags

SERVICES = ["carState", "extrinsicsCalibration", "deviceState", "narrowRoadCameraState", "gpsLocationSP"]
STREAMS = {"narrow_road": VisionStreamType.VISION_STREAM_NARROW_ROAD, "wide_road": VisionStreamType.VISION_STREAM_WIDE_ROAD}

MAX_SPEED = 10 * CV.MPH_TO_MS
PERIOD = 0.2  # s between looks
IDLE_PERIOD = 1.0  # s
GPS_TIMEOUT = 5.0  # s
SMALL_MARKER, BIG_MARKER = 6.5 * 0.0254, 13 * 0.0254  # m across the black square
LOOKS_TO_SAVE = 10
FORGET_POSE = 1.0  # s, when the car's motion isn't known
CARRY = 25.0  # m to go on by the car's motion alone
CARRY_TIME = 180.0  # s
# how far off the car's own motion can be, by the root of the meters driven, and what is wrong with every look
MOVE_ERROR, TURN_ERROR = 0.05, np.radians(0.3)
LOOK_ERROR, LOOK_TURN_ERROR = 0.02, np.radians(0.2)
MISFITS = 2  # looks
MORE_LOOKS = 2  # that a new place has to fit, if it is not certain by itself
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


def locate_new(sights: list[Sight], known: Markers, size: float, pose: np.ndarray) -> Markers:
  codes = {code for _, tags in sights for code in tags} - known.keys()
  return {code: corners for code in codes if (corners := locate_marker(sights, code, size, pose)) is not None}


def carry_over(markers: Markers, pose: np.ndarray, to: np.ndarray) -> Markers:
  """One spot's markers as measured from the other, given the car's pose from both at the same time."""
  turn, back = rot_from_euler(pose[3:]), rot_from_euler(to[3:])
  return {code: (corners - pose[:3]) @ turn @ back.T + to[:3] for code, corners in markers.items()}


def learn(what: str, sights: list[Sight], driveway: Driveway, size: float, home: tuple[float, float] | None) -> tuple[Driveway | None, str]:
  """The driveway with what was asked for added, or None, and how it went."""
  if not any(tags for _, tags in sights):
    return None, "no_markers"
  if what in NAMES:
    markers = locate_new(sights, {}, size, np.zeros(6))
    # it must be enough to find the way back
    if not any(len(corners) == 4 for corners in markers.values()) and find_pose(sights, markers, pixel_error=STILL_PIXEL_ERROR) is None:
      return None, "unclear"
    # the old stop point was measured from the old spot
    return replace(driveway.having(what, Spot(markers)), home=home or driveway.home), "saved"

  if not driveway.spots:
    return None, "no_spot"
  poses = {}
  for name, spot in driveway.spots.items():
    found = find_pose(sights, spot.markers, pixel_error=STILL_PIXEL_ERROR)
    if found is not None and found.settled():
      poses[name] = found.pose
  if not poses:
    return None, "lost"
  before, learned = driveway, 0
  for name, pose in poses.items():
    spot = driveway.spots[name]
    # either spot's markers then show the way to both
    new: Markers = {}
    for other, other_pose in poses.items():
      if other != name:
        new |= carry_over(before.spots[other].near, other_pose, pose)
    new = {code: corners for code, corners in new.items() if code not in spot.markers}
    new |= locate_new(sights, spot.markers | new, size, pose)
    learned += len(new)
    fork = Place(float(pose[0]), float(pose[1]), float(pose[5])) if what == "fork" else spot.fork
    driveway = driveway.having(name, replace(spot, far={**spot.far, **new}, fork=fork))
  if what == "fork":
    return driveway, "saved_fork"
  return (driveway, "saved") if learned else (None, "nothing_new")


@dataclass(frozen=True)
class Fix:
  """Where a marker last placed the car."""
  t: float
  where: Where
  driven: Driven | None

  def now(self, t: float, driven: Driven | None) -> tuple[Where, float] | None:
    """The pose since then, by the car's motion, and the meters driven. None if it's too long ago."""
    if self.driven is None or driven is None or driven.track != self.driven.track:
      return (self.where, 0.0) if t - self.t < FORGET_POSE else None
    distance = driven.distance - self.driven.distance
    if distance > CARRY or t - self.t > CARRY_TIME:
      return None
    step = driven.place.seen_from(self.driven.place)
    x0, y0, z, roll, pitch, yaw = self.where.pose
    x, y = Place(x0, y0, yaw).at(step.x, step.y)
    moved = np.eye(6)
    moved[0, 5], moved[1, 5] = y0 - y, x - x0  # facing a little off, it drifts sideways
    side, turn = LOOK_ERROR ** 2 + MOVE_ERROR ** 2 * distance, LOOK_TURN_ERROR ** 2 + TURN_ERROR ** 2 * distance
    spread = moved @ self.where.spread @ moved.T + np.diag([side, side, 1e-4, 1e-5, 1e-5, turn])
    return Where(np.array([x, y, z, roll, pitch, yaw + step.yaw]), spread), distance


def follow_motion(motion: Motion, recorder: Recorder) -> None:
  """Runs beside the looks, which take too long to add up a turn between them."""
  sm = messaging.SubMaster(["carState", "deviceMotion", "carOutput", STATE_SERVICE], poll="deviceMotion")
  while True:
    sm.update()
    turning = sm["deviceMotion"].angularVelocityDevice
    if sm.updated["deviceMotion"] and turning.valid and sm.alive["carState"]:
      cs = sm["carState"]
      backing = cs.gearShifter == car.CarState.GearShifter.reverse
      now, speed = time.monotonic(), 0.0 if cs.standstill else -cs.vEgo if backing else cs.vEgo
      motion.drive(now, speed, turning.z)
      if recorder.on and (driven := motion.at(now)) is not None:
        pad, place = sm[STATE_SERVICE], driven.place
        recorder.add((now, driven.track, place.x, place.y, place.yaw, speed, cs.steeringAngleDeg, cs.steeringRateDeg,
                      pad.torque, sm["carOutput"].actuatorsOutput.torque, cs.steeringTorqueEps, cs.steeringTorque,
                      int(pad.state == State.steering), int(pad.drivesSpeed), pad.accel, int(cs.gasPressed), int(cs.brakePressed)),
                     cs.gearShifter == car.CarState.GearShifter.park)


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
  def __init__(self, size: float, motion: Motion | None = None):
    self.size = size
    self.motion = motion or Motion()
    self.recorder = Recorder()
    self.driveway = load_driveway(size)
    self.asked: str | None = None
    self.looks: list[list[Picture]] = []
    self.note, self.noted_at = "", 0.0
    self.fixes: dict[str, Fix] = {}  # the last from each spot
    self.maybe: dict[str, tuple[Fix, int]] = {}  # a new place, and the looks it fits
    self.misfits: dict[str, int] = {}  # looks in a row that the known place doesn't fit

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
    if what == "record":
      self.recorder.toggle(now)
    elif what is not None and what.startswith("remove_"):
      self._remove(what.removeprefix("remove_"), now)
    elif what is not None:
      self.tell("looking", now)
      self.asked = what

  def _remove(self, name: str, now: float) -> None:
    driveway = self.driveway.without(name)
    try:
      save_driveway(driveway)
    except OSError:
      cloudlog.exception("parkingd: could not save")
      self.tell("failed", now)
      return
    self.driveway, self.fixes = driveway, {}
    self.tell("removed", now)

  def should_look(self, sm, now: float) -> bool:
    if not sm.seen["carState"] or sm["carState"].vEgo > MAX_SPEED:
      if self.asked is not None:
        self.tell("moving", now)
      return False
    here = self.position(sm, now)
    if self.asked is not None:
      return True
    if not self.driveway.spots:
      # nothing to guide to, but the screen can show whether new markers are readable
      return sm["carState"].standstill and sm["carState"].gearShifter == car.CarState.GearShifter.park
    return not (here is not None and self.driveway.away(*here))

  def update(self, sm, taken: float, pictures: list[Picture], now: float) -> Status:
    cameras = self.cameras(sm)
    if self.asked is not None:
      if cameras is None:
        self.tell("not_calibrated", now)
      elif not sm["carState"].standstill:
        self.tell("moving", now)
      else:
        self.looks.append(pictures)
        if len(self.looks) >= LOOKS_TO_SAVE:
          self._learn(self.asked, cameras, self.position(sm, now), now)

    for name, tags in pictures:
      for code, corners in tags.items():
        self.recorder.read(taken, name, code, float(np.ptp(corners[:, 0])))

    sightings, marks, poses = {}, [], {}
    if cameras is not None:
      sights = [(cameras[name], tags) for name, tags in pictures if name in cameras]
      for name, spot in self.driveway.spots.items():
        found = self._find(name, spot, sights, taken)
        if found is not None:
          poses[name], carried = found
          x, y, z, roll, pitch, yaw = (float(v) for v in poses[name])
          sightings[name] = Sighting(Place(x, y, yaw), (z, roll, pitch), carried)
      marks = self._marks(sights, poses)
    return self.status(taken, sightings, marks)

  def _marks(self, sights: list[Sight], poses: dict[str, np.ndarray]) -> list[Mark]:
    """Every marker in the pictures, and the saved ones that should be there."""
    seen: Markers = {}
    for camera, tags in sights:
      for code, corners in tags.items():
        distance = rough_distance(camera, corners, self.size)
        seen[code] = np.array([ray(camera, c) * distance for c in corners])
    known: Markers = {}
    for exact in (False, True):  # the exact ones win
      for name, pose in poses.items():
        spot = self.driveway.spots[name]
        for code, corners in (spot.near if exact else spot.far).items():
          around = (corners - pose[:3]) @ rot_from_euler(pose[3:])
          known[code] = around if len(around) == 4 else around.mean(axis=0) + facing(self.size)
    saved = {code for spot in self.driveway.spots.values() for code in spot.markers}
    return [Mark(code, np.round((known | seen)[code], 3).tolist(), code in seen, code in saved) for code in sorted(known | seen)]

  def _find(self, name: str, spot: Spot, sights: list[Sight], taken: float) -> tuple[np.ndarray, float] | None:
    """The car's pose from a spot, and the meters driven since a marker placed it."""
    codes = {code for _, tags in sights for code in tags}
    # the markers around the spot itself are the exact ones: two of them do without the rest
    markers = spot.near if len(codes & spot.near.keys()) >= 2 else spot.markers
    driven = self.motion.at(taken)
    carried = self.fixes[name].now(taken, driven) if name in self.fixes else None
    # what the markers say goes together with how the car got here. If they disagree, one of the two was a mistake
    where = find_pose(sights, markers, carried[0]) if carried is not None else None
    if carried is not None and codes & markers.keys():
      self.misfits[name] = self.misfits.get(name, 0) + 1 if where is None else 0
      if self.misfits[name] >= MISFITS:
        # what was known can't be right: better to say so than to guide by it
        del self.fixes[name]
        self.misfits[name], carried = 0, None
    if where is None:
      where = self._try_new(name, sights, markers, taken, driven, carried is not None)
    if where is None:
      return (carried[0].pose, carried[1]) if carried is not None else None
    self.maybe.pop(name, None)
    self.fixes[name] = Fix(taken, where, driven)
    self.recorder.spot(taken, name, float(where.pose[0]), float(where.pose[1]), float(where.pose[5]))
    return where.pose, 0.0

  def _try_new(self, name: str, sights: list[Sight], markers: Markers, taken: float, driven: Driven | None, known: bool) -> Where | None:
    """A new place from middle lines alone, or against how the car got here, first gathers a few looks as the car moves."""
    before, looks = self.maybe.get(name, (None, 0))
    expected = before.now(taken, driven) if before is not None else None
    where = find_pose(sights, markers, expected[0]) if expected is not None else None
    if where is None:
      where, looks = find_pose(sights, markers), 0
    if where is None:
      return None
    whole = any(len(markers[code]) == 4 for _, tags in sights for code in tags if code in markers)
    if where.settled() and (looks >= MORE_LOOKS or (whole and not known)):
      return where
    self.maybe[name] = Fix(taken, where, driven), looks + 1
    return None

  def status(self, t: float, sightings: dict[str, Sighting] | None = None, marks: list[Mark] | None = None) -> Status:
    return Status(t, sightings or {}, {name: len(spot.markers) for name, spot in self.driveway.spots.items()}, self.driveway.forks(),
                  marks or [], self.note, self.noted_at, self.recorder.said, self.recorder.said_at)

  def _learn(self, what: str, cameras: dict[str, Camera], home: tuple[float, float] | None, now: float) -> None:
    sights = [(cameras[name], tags) for name, tags in average(self.looks) if name in cameras]
    driveway, note = learn(what, sights, self.driveway, self.size, home)
    if driveway is not None:
      save_driveway(driveway)
      self.driveway, self.fixes = driveway, {}
    self.tell(note, now)


def main():
  os.nice(19)
  set_core_affinity([0, 1, 2, 3])
  sm = messaging.SubMaster(SERVICES)
  parking = Parking(BIG_MARKER if Params().get_bool("ParkingBigMarkers") else SMALL_MARKER)
  threading.Thread(target=follow_motion, args=(parking.motion, parking.recorder), daemon=True).start()
  eyes = Eyes()
  while True:
    start = time.monotonic()
    sm.update(0)
    parking.request(take_ask(start), start)
    parking.recorder.save_ended(start)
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
      write_status(parking.status(start))
      time.sleep(IDLE_PERIOD if not parking.driveway.spots or not sm.seen["carState"] or sm["carState"].vEgo > 2 * MAX_SPEED else PERIOD)


if __name__ == "__main__":
  main()
