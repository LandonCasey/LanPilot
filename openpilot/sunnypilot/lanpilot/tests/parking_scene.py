"""A made-up driveway for the parking tests: markers standing in clutter, as the two road cameras would see them."""
import numpy as np

from openpilot.common.transformations.camera import DEVICE_CAMERAS, view_frame_from_device_frame
from openpilot.common.transformations.orientation import rot_from_euler
from openpilot.sunnypilot.lanpilot.parking.pose import Camera
from openpilot.sunnypilot.lanpilot.parking.tags import CELLS, bilinear, draw_tag

SIZE = 13 * 0.0254
CONFIG = DEVICE_CAMERAS["tizi", "ox03c10"]
RPY, WIDE = np.radians([0.0, 1.5, -1.0]), np.radians([0.3, -0.5, 0.4])

# x, y, z of the center in meters from the parked comma, and how far each is turned. Not anyone's real driveway.
MARKERS = {0: (5.0, -1.1, -0.1, 8.0), 1: (5.2, 1.0, 0.1, -6.0), 2: (4.6, 0.1, 0.4, 20.0)}


def camera(name: str) -> Camera:
  turn = rot_from_euler(RPY)
  if name == "wide_road":
    turn = rot_from_euler(WIDE) @ turn
  return Camera(getattr(CONFIG, name).intrinsics, view_frame_from_device_frame @ turn)


def corners_of(x: float, y: float, z: float, yaw_deg: float, size: float = SIZE) -> np.ndarray:
  half = size / 2
  flat = np.array([(0, -half, -half), (0, half, -half), (0, half, half), (0, -half, half)])
  return flat @ rot_from_euler([0.0, 0.0, np.radians(yaw_deg)]).T + (x, y, z)


def seen_from(pose, points: np.ndarray) -> np.ndarray:
  return (points - np.asarray(pose[:3])) @ rot_from_euler(pose[3:])


def render(name: str, pose, markers=MARKERS, seed: int = 0, size: float = SIZE) -> np.ndarray:
  """One camera's picture, with the car at a pose (as in pose.py)."""
  config, cam, rng = getattr(CONFIG, name), camera(name), np.random.default_rng(seed)
  w, h = config.size
  coarse = rng.uniform(20, 200, (h // 32 + 2, w // 32 + 2))
  image = np.kron(coarse, np.ones((32, 32)))[:h, :w]
  for code, where in sorted(markers.items(), key=lambda m: -m[1][0]):
    corners = seen_from(pose, corners_of(*where, size))
    if (corners[:, 0] < 0.3).any():
      continue
    # cells to pixels: a flat marker's plane through the camera
    origin, right, down = corners[0], (corners[1] - corners[0]) / CELLS, (corners[3] - corners[0]) / CELLS
    to_pixels = cam.intrinsics @ cam.from_car @ np.column_stack((right, down, origin))
    border = np.array([(-1, -1, 1), (CELLS + 1, -1, 1), (CELLS + 1, CELLS + 1, 1), (-1, CELLS + 1, 1)]) @ to_pixels.T
    border = border[:, :2] / border[:, 2:]
    x0, y0 = np.maximum(np.floor(border.min(axis=0)).astype(int) - 1, 0)
    x1, y1 = np.minimum(np.ceil(border.max(axis=0)).astype(int) + 2, (w, h))
    if x0 >= x1 or y0 >= y1:
      continue
    fine = (np.arange(4) + 0.5) / 4 - 0.5  # 16 looks per pixel
    xs, ys = (np.arange(x0, x1)[:, None] + fine).ravel(), (np.arange(y0, y1)[:, None] + fine).ravel()
    points = np.stack((*np.meshgrid(xs, ys), np.ones((len(ys), len(xs)))), axis=-1) @ np.linalg.inv(to_pixels).T
    cells = points[..., :2] / points[..., 2:]
    on = (np.abs(cells - CELLS / 2) < CELLS / 2 + 1).all(axis=-1)
    paint = bilinear(draw_tag(code, 16), (cells + 1) * 16 - 0.5) * 0.6 + 40

    def shrink(a, rows=y1 - y0, columns=x1 - x0):
      return a.reshape(rows, 4, columns, 4).mean(axis=(1, 3))

    cover = shrink(on.astype(float))
    image[y0:y1, x0:x1] = image[y0:y1, x0:x1] * (1 - cover) + shrink(np.where(on, paint, 0.0))
  return np.clip(image + rng.normal(0, 3, image.shape), 0, 255).astype(np.uint8)
