"""
Where the car is, from the markers it sees.

Everything is measured from the comma's own place with the car parked in the saved spot: x forward, y right and
z down, in meters, along the directions openpilot's calibration gives. Parked is therefore (0, 0) facing 0.
A pose is six numbers: x, y, z, roll, pitch, yaw. Yaw is positive to the right.
A marker is its four corners, (4, 3), or only its center, (1, 3): a small one looks the same facing two ways, but where it
is can still be told.
"""
from dataclasses import dataclass

import numpy as np

from openpilot.common.transformations.orientation import rot_from_euler

PIXEL_ERROR = 0.7  # px a corner is usually off by, lens included
STILL_PIXEL_ERROR = 0.3  # px, averaged over several pictures from a stopped car
# how far the car may be from level with the parked spot: driveways slope a little
HEIGHT_ERROR, TILT_ERROR = 0.15, np.radians(3.0)
MAX_MISS = 6.0  # px, rms; more means a marker moved or the wrong thing was seen
FACING = np.radians([0.0, -25.0, 25.0, -50.0, 50.0])  # yaw to start looking from
CLEARLY_BETTER = 9.0  # in squared errors, between two different answers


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


def fit(residuals, start: np.ndarray, steps: int = 25) -> tuple[np.ndarray, float]:
  """Levenberg-Marquardt. Returns the answer and its sum of squares."""
  x, r = start.astype(float), residuals(start)
  cost, damping = r @ r, 1e-3
  for _ in range(steps):
    jac = np.stack([(residuals(x + d) - r) / 1e-5 for d in np.eye(len(x)) * 1e-5], axis=1)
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


def rough_distance(camera: Camera, corners: np.ndarray, size: float) -> float:
  rays = [ray(camera, c) for c in corners]
  spans = [np.arccos(np.clip(rays[i] @ rays[(i + 2) % 4], -1.0, 1.0)) for i in range(2)]
  return size * np.sqrt(2) / max(*spans, 1e-3)


def center_of(corners: np.ndarray) -> np.ndarray:
  """The pixel (1, 2) of a marker's center: where its diagonals cross."""
  a, b, c, d = np.column_stack((corners, np.ones(4)))
  x, y, w = np.cross(np.cross(a, c), np.cross(b, d))
  return np.array([[x / w, y / w]])


def best_of(residuals, starts: list[np.ndarray], same) -> tuple[np.ndarray, float, bool]:
  """The best answer from several starts, its sum of squares, and False if a different one fits about as well."""
  answers = sorted((fit(residuals, s) for s in starts), key=lambda a: a[1])
  best = answers[0]
  return *best, not any(cost < best[1] + CLEARLY_BETTER and not same(x, best[0]) for x, cost in answers[1:])


def find_pose(sights: list[Sight], markers: dict[int, np.ndarray], last: np.ndarray | None = None) -> np.ndarray | None:
  """The car's pose from known markers, or None if unknown or not certain."""
  seen = [(camera, code, corners) for camera, tags in sights for code, corners in tags.items() if code in markers]
  whole = [s for s in seen if len(markers[s[1]]) == 4]
  # centers alone need three, and even those may leave a way to turn that a guess would hide
  if not whole and (last is not None or len({code for _, code, _ in seen}) < 3):
    return None
  seen = [(camera, code, corners if len(markers[code]) == 4 else center_of(corners)) for camera, code, corners in seen]
  usual = np.array([HEIGHT_ERROR, TILT_ERROR, TILT_ERROR])

  def residuals(x):
    turn = rot_from_euler(x[3:])
    off = [(camera.project((markers[code] - x[:3]) @ turn) - corners).ravel() / PIXEL_ERROR for camera, code, corners in seen]
    return np.concatenate((*off, x[2:5] / usual))

  starts = [] if last is None else [last]
  if last is None:
    if whole:
      camera, code, corners = max(whole, key=lambda s: np.ptp(s[2], axis=0).max() / s[0].intrinsics[0, 0])
      center = markers[code].mean(axis=0)
      size = np.linalg.norm(markers[code][0] - markers[code][1])
      toward = ray(camera, corners.mean(axis=0)) * rough_distance(camera, corners, size)
    else:
      # as far as makes the two widest apart look as they do
      rays = [(ray(camera, pixels[0]), markers[code][0]) for camera, code, pixels in seen]
      (toward, center), (other, end) = min(((a, b) for a in rays for b in rays), key=lambda p: p[0][0] @ p[1][0])
      toward = toward * np.linalg.norm(center - end) / max(np.arccos(np.clip(toward @ other, -1.0, 1.0)), 1e-3)
    for yaw in FACING:
      xy = center - rot_from_euler([0.0, 0.0, yaw]) @ toward
      starts.append(np.array([xy[0], xy[1], 0.0, 0.0, 0.0, yaw]))
  pose, _, certain = best_of(residuals, starts, lambda a, b: np.hypot(*(a - b)[:2]) < 0.15 and abs(a[5] - b[5]) < np.radians(3))
  if not certain:
    return None
  miss = residuals(pose)[:-3] * PIXEL_ERROR
  return pose if np.sqrt((miss ** 2).mean() * 2) < MAX_MISS else None


def locate_marker(sights: list[Sight], code: int, size: float, pose: np.ndarray) -> np.ndarray | None:
  """A marker of a known size, seen from a known pose by a stopped car. Only its center if its angle isn't certain, None if nothing fits."""
  seen = [(camera, tags[code]) for camera, tags in sights if code in tags]
  flat = facing(size)

  def place(x):
    return flat @ rot_from_euler(x[3:]).T + x[:3]

  def residuals(x):
    return np.concatenate([(camera.project(place(x)) - corners).ravel() / STILL_PIXEL_ERROR for camera, corners in seen])

  camera, corners = seen[0]
  center = ray(camera, corners.mean(axis=0)) * rough_distance(camera, corners, size)
  top = corners[1] - corners[0]
  roll = np.arctan2(top[1], top[0])
  starts = [np.array([*center, roll, 0.0, yaw]) for yaw in np.radians([-45.0, -15.0, 15.0, 45.0])]
  answer, cost, certain = best_of(residuals, starts, lambda a, b: np.abs(place(a) - place(b)).max() < 0.1 * size)
  if np.sqrt(cost / (4 * len(seen))) * STILL_PIXEL_ERROR > MAX_MISS:
    return None
  return (place(answer) if certain else answer[None, :3]) @ rot_from_euler(pose[3:]).T + pose[:3]
