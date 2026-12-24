"""
The saved spot as shapes on the ground, for drawing over the camera picture.

The ground is the plane the parked car stands on. A driveway that bends between here and there will look a little off.
"""
import numpy as np

from openpilot.common.transformations.orientation import rot_from_euler
from openpilot.sunnypilot.lanpilot.parking.guide import LENGTH, NOSE, WIDTH, Place, Walls

LINE = 0.10  # m wide
NEAREST = NOSE  # m ahead of the comma; anything closer is under the car

Corners = list[tuple[float, float]]


def _strip(x0: float, x1: float, y0: float, y1: float) -> Corners:
  return [(x1, y0), (x1, y1), (x0, y1), (x0, y0)]


def spot_fill() -> Corners:
  return _strip(NOSE - LENGTH, NOSE, -WIDTH / 2, WIDTH / 2)


def spot_lines() -> list[Corners]:
  """Its outline, with a heavier line where the front bumper ends up."""
  side, tail = WIDTH / 2, NOSE - LENGTH
  return [_strip(tail, NOSE, -side - LINE, -side), _strip(tail, NOSE, side, side + LINE),
          _strip(tail - LINE, tail, -side - LINE, side + LINE), _strip(NOSE, NOSE + 2 * LINE, -side - LINE, side + LINE)]


def fork_line() -> Corners:
  """Where the front bumper stops, from the stop point."""
  return _strip(NOSE, NOSE + 3 * LINE, -WIDTH * 0.75, WIDTH * 0.75)


def wall_lines(walls: Walls) -> list[Corners]:
  front = NOSE + (walls.front if walls.front is not None else 0.5)
  left = -WIDTH / 2 - (walls.left if walls.left is not None else 0.5)
  right = WIDTH / 2 + (walls.right if walls.right is not None else 0.5)
  lines = []
  if walls.left is not None:
    lines.append(_strip(NOSE - LENGTH, front, left - LINE, left))
  if walls.right is not None:
    lines.append(_strip(NOSE - LENGTH, front, right, right + LINE))
  if walls.front is not None:
    lines.append(_strip(front, front + LINE, left, right))
  return lines


def to_screen(corners: Corners, place: Place, tilt: tuple[float, float, float], height: float, transform: np.ndarray) -> np.ndarray:
  """
  A shape's corners on the screen, less any part under or behind the car. Empty if none is left.
  tilt is the comma's z, roll and pitch from the parked one's, height its height over the ground, and transform
  takes points around the car to the screen.
  """
  z, roll, pitch = tilt
  ground = np.array([(x, y, height) for x, y in corners])
  points = (ground - (place.x, place.y, z)) @ rot_from_euler([roll, pitch, place.yaw])
  kept = []
  for a, b in zip(points, np.roll(points, -1, axis=0), strict=True):
    if a[0] >= NEAREST:
      kept.append(a)
    if (a[0] >= NEAREST) != (b[0] >= NEAREST):
      kept.append(a + (b - a) * (NEAREST - a[0]) / (b[0] - a[0]))
  if len(kept) < 3:
    return np.empty((0, 2), dtype=np.float32)
  p = np.array(kept) @ transform.T
  return (p[:, :2] / p[:, 2:]).astype(np.float32)
