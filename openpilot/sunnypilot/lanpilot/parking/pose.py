"""
Where the car is, from the markers it sees.

Everything is measured from the comma's own place with the car parked in the saved spot: x forward, y right and
z down, in meters, along the directions openpilot's calibration gives. Parked is therefore (0, 0) facing 0.
A pose is six numbers: x, y, z, roll, pitch, yaw. Yaw is positive to the right.
A marker is its four corners, (4, 3), or only its upright middle line, top and bottom, (2, 3). A small one looks the same
facing two ways, but both have that line in the same place, and its direction and height still tell where the car is.
"""
from dataclasses import dataclass
from typing import NamedTuple

import numpy as np

from openpilot.common.transformations.orientation import rot_from_euler
from openpilot.sunnypilot.lanpilot.parking.tags import CELLS, homography

PIXEL_ERROR = 0.7  # px a corner is usually off by, lens included
STILL_PIXEL_ERROR = 0.3  # px, averaged over several pictures from a stopped car
# how far the car may be from level with the parked spot: driveways slope a little
HEIGHT_ERROR, TILT_ERROR = 0.15, np.radians(3.0)
MAX_MISS = 6.0  # px, rms; more means a marker moved or the wrong thing was seen
FACING = np.radians([0.0, -25.0, 25.0, -50.0, 50.0])  # yaw to start looking from
CLEARLY_BETTER = 9.0  # in squared errors, between two different answers
SURPRISE = 25.0  # in squared errors, from where the car's motion put it
PLACE_ERROR = 0.03  # m, of a saved marker
# m, more by each meter from the spot, and the turn: one sigma
SETTLED, SETTLED_FAR, SETTLED_TURN = 0.35, 0.03, np.radians(2.5)
LEAN_ERROR, FACING_ERROR = np.radians(5.0), np.radians(25.0)  # how a marker hangs: about upright, and about facing the car


class Where(NamedTuple):
  pose: np.ndarray
  spread: np.ndarray  # (6, 6), how sure that is, as a covariance

  def settled(self, by: float = 1.0) -> bool:
    side = SETTLED + SETTLED_FAR * np.hypot(*self.pose[:2])
    return bool(np.sqrt(np.diag(self.spread)[:2]).max() < side * by and np.sqrt(self.spread[5, 5]) < SETTLED_TURN * by)


@dataclass(frozen=True)
class Camera:
  """Turns points around the car into pixels."""
  intrinsics: np.ndarray
  from_car: np.ndarray  # rotation, from calibrated car axes to the camera's

  def project(self, points: np.ndarray) -> np.ndarray:
    p = points @ self.from_car.T
    # a point behind the camera must not turn up mirrored in the picture
    p = p @ self.intrinsics.T
    return p[..., :2] / np.maximum(p[..., 2:], 0.05)


# what one camera saw: marker number -> corners in pixels
Sight = tuple[Camera, dict[int, np.ndarray]]


def slope(residuals, x: np.ndarray, r: np.ndarray) -> np.ndarray:
  return np.stack([(residuals(x + d) - r) / 1e-5 for d in np.eye(len(x)) * 1e-5], axis=1)


def fit(residuals, start: np.ndarray, steps: int = 25) -> tuple[np.ndarray, float]:
  """Levenberg-Marquardt. Returns the answer and its sum of squares."""
  x, r = start.astype(float), residuals(start)
  cost, damping = r @ r, 1e-3
  for _ in range(steps):
    jac = slope(residuals, x, r)
    a, g = jac.T @ jac, jac.T @ r
    for _ in range(6):
      step = np.linalg.solve(a + damping * np.diag(np.diag(a) + 1e-9), -g)
      new = residuals(x + step)
      if new @ new < cost:
        break
      damping *= 10
    else:
      break
    gained = cost - new @ new
    x, r, cost, damping = x + step, new, new @ new, damping / 10
    if gained < 1e-6 * cost + 1e-9:
      break
  return x, float(cost)


def ray(camera: Camera, pixel: np.ndarray) -> np.ndarray:
  """The direction from the car, 1 long, that a pixel looks in."""
  p = camera.from_car.T @ np.linalg.solve(camera.intrinsics, np.append(pixel, 1.0))
  return p / np.linalg.norm(p)


def facing(size: float) -> np.ndarray:
  """The corners of a marker facing the car, around its center: its own right is the car's right, and its up is up."""
  half = size / 2
  return np.array([(0, -half, -half), (0, half, -half), (0, half, half), (0, -half, half)])


def size_of(marker: np.ndarray) -> float:
  return float(np.linalg.norm(marker[0] - marker[1]))


def rough_distance(camera: Camera, corners: np.ndarray, size: float) -> float:
  rays = [ray(camera, c) for c in corners]
  spans = [np.arccos(np.clip(rays[i] @ rays[(i + 2) % 4], -1.0, 1.0)) for i in range(2)]
  return size * np.sqrt(2) / max(*spans, 1e-3)


def upright(corners: np.ndarray) -> np.ndarray:
  """The pixels (2, 2) of the middle of a marker's upper and lower edge, whichever way up it hangs."""
  h = homography(corners)
  if h is None:
    return np.array([corners[:2].mean(axis=0), corners[2:].mean(axis=0)])
  half = CELLS / 2
  p = np.array([(half, 0, 1), (CELLS, half, 1), (half, CELLS, 1), (0, half, 1)]) @ h.T
  p = p[:, :2] / p[:, 2:]
  top = int(np.argmin(p[:, 1]))
  return p[[top, (top + 2) % 4]]


def trust(camera: Camera, corners: np.ndarray, marker: np.ndarray, pixels: np.ndarray, pixel_error: float) -> np.ndarray:
  """What to multiply a marker's miss with: less counts of what its saved place being a little off would do, the same to all its points."""
  distance = rough_distance(camera, corners, size_of(marker))
  points = np.array([ray(camera, p) * distance for p in pixels])
  at = camera.project(points)
  moved = np.stack([(camera.project(points + d) - at).ravel() / 1e-3 for d in np.eye(3) * 1e-3], axis=1) * PLACE_ERROR
  return np.linalg.cholesky(np.linalg.inv(pixel_error ** 2 * np.eye(at.size) + moved @ moved.T)).T


def best_of(residuals, starts: list[np.ndarray], same, better: float = CLEARLY_BETTER) -> tuple[np.ndarray, float, bool]:
  """The best answer from several starts, its sum of squares, and False if a different one fits about as well."""
  answers = sorted((fit(residuals, s) for s in starts), key=lambda a: a[1])
  best = answers[0]
  return *best, not any(cost < best[1] + better and not same(x, best[0]) for x, cost in answers[1:])


def find_pose(sights: list[Sight], markers: dict[int, np.ndarray], last: Where | None = None, pixel_error: float = PIXEL_ERROR) -> Where | None:
  """
  Where the car is, from known markers, or None if unknown or not certain. With `last`, where it should be by its own
  motion, even a marker that doesn't settle it alone makes that better.
  """
  seen = [(camera, code, corners) for camera, tags in sights for code, corners in tags.items() if code in markers]
  if not seen:
    return None
  points = [(camera, markers[code], corners if len(markers[code]) == 4 else upright(corners)) for camera, code, corners in seen]
  trusts = [trust(camera, tags, marker, pixels, pixel_error) for (camera, _, tags), (_, marker, pixels) in zip(seen, points, strict=True)]
  usual = np.array([HEIGHT_ERROR, TILT_ERROR, TILT_ERROR])
  weigh = None if last is None else np.linalg.cholesky(np.linalg.inv(last.spread)).T

  def residuals(x):
    turn = rot_from_euler(x[3:])
    off = [t @ (camera.project((marker - x[:3]) @ turn) - pixels).ravel() for t, (camera, marker, pixels) in zip(trusts, points, strict=True)]
    return np.concatenate((*off, x[2:5] / usual if weigh is None or last is None else weigh @ (x - last.pose)))

  if last is not None:
    pose, _ = fit(residuals, last.pose)
    if (residuals(pose)[-6:] ** 2).sum() > SURPRISE:
      return None
  else:
    camera, code, corners = max(seen, key=lambda s: np.ptp(s[2], axis=0).max() / s[0].intrinsics[0, 0])
    marker = markers[code]
    toward = ray(camera, corners.mean(axis=0)) * rough_distance(camera, corners, size_of(marker))
    better = CLEARLY_BETTER if any(len(marker) == 4 for _, marker, _ in points) else SURPRISE
    starts = []
    for yaw in FACING:
      xy = marker.mean(axis=0) - rot_from_euler([0.0, 0.0, yaw]) @ toward
      starts.append(np.array([xy[0], xy[1], 0.0, 0.0, 0.0, yaw]))
    pose, _, certain = best_of(residuals, starts, lambda a, b: np.hypot(*(a - b)[:2]) < 0.15 and abs(a[5] - b[5]) < np.radians(3), better)
    if not certain:
      return None
  turn = rot_from_euler(pose[3:])
  off = np.concatenate([(camera.project((marker - pose[:3]) @ turn) - pixels).ravel() for camera, marker, pixels in points])
  if np.sqrt((off ** 2).mean() * 2) > MAX_MISS:
    return None
  jac = slope(residuals, pose, residuals(pose))
  spread = np.linalg.inv(jac.T @ jac + 1e-9 * np.eye(6))
  # a single upright leaves the car anywhere around it, even if all starts happened to end up in one place
  where = Where(pose, spread)
  return where if last is not None or where.settled(by=3.0) else None


def locate_marker(sights: list[Sight], code: int, size: float, pose: np.ndarray) -> np.ndarray | None:
  """A marker of a known size, seen from a known pose by a stopped car. Only its middle line if its angle isn't certain, None if nothing fits."""
  seen = [(camera, tags[code]) for camera, tags in sights if code in tags]
  flat = facing(size)

  def place(x):
    return flat @ rot_from_euler(x[3:]).T + x[:3]

  def residuals(x):
    off = [(camera.project(place(x)) - corners).ravel() / STILL_PIXEL_ERROR for camera, corners in seen]
    # upside down or on its side is as upright
    lean = np.array([np.sin(2 * x[3]) / 2, x[4]]) / LEAN_ERROR
    return np.concatenate((*off, lean, [(x[5] - straight) / FACING_ERROR]))

  camera, corners = max(seen, key=lambda s: s[0].intrinsics[0, 0])
  center = ray(camera, corners.mean(axis=0)) * rough_distance(camera, corners, size)
  straight = np.arctan2(center[1], center[0])
  top = corners[1] - corners[0]
  roll = np.arctan2(top[1], top[0])
  starts = [np.array([*center, roll, 0.0, yaw]) for yaw in np.radians([-45.0, -15.0, 15.0, 45.0])]
  answer, cost, certain = best_of(residuals, starts, lambda a, b: np.abs(place(a) - place(b)).max() < 0.1 * size)
  if np.sqrt(max(cost - 9.0, 0.0) / (4 * len(seen))) * STILL_PIXEL_ERROR > MAX_MISS:
    return None
  line = answer[:3] + np.array([(0.0, 0.0, -size / 2), (0.0, 0.0, size / 2)])
  return (place(answer) if certain else line) @ rot_from_euler(pose[3:]).T + pose[:3]
