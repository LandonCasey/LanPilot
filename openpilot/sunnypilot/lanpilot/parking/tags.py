"""
Finds the printed parking markers in a camera picture: AprilTags of the tag36h11 family, the first twelve only.

Written with numpy because the comma has no vision library. A marker is a black square ring around 6x6 bits,
with white around it. Corners come back in pixels, clockwise from the marker's own top left.
"""
import numpy as np

# 6x6 bits by rows from the top left, white = 1
CODES = (0x21a146bab, 0x92d18fe9b, 0x7089014bb, 0x193979e27, 0x44153d3d7, 0x35cd5b8cf,
         0xa10ba56a0, 0x2b874a608, 0xb57fb8d44, 0x4e20b5a64, 0x61d897f2c, 0xab3469ffc)
CELLS = 8  # across the black square, ring included
MAX_WRONG_BITS = 2  # any two codes, turned any way, differ in 11 or more

TILE = 8  # px
MIN_CONTRAST = 24  # of 255, between a tile's surroundings' darkest and lightest
MIN_SIZE = 14  # px across the black square; smaller has under 2 px per cell
MAX_CANDIDATES = 400


def code_bits(code: int) -> np.ndarray:
  return np.array([code >> (35 - i) & 1 for i in range(36)], dtype=bool).reshape(6, 6)


_TURNED = np.array([[np.rot90(code_bits(c), k).ravel() for k in range(4)] for c in CODES])  # (code, turns, bit)


def binarize(gray: np.ndarray) -> np.ndarray:
  """Dark pixels, against the middle of the local range. Flat areas count as light."""
  h, w = gray.shape
  rows, cols = h // TILE, w // TILE
  tiles = gray[:rows * TILE, :cols * TILE].reshape(rows, TILE, cols, TILE)
  low, high = tiles.min(axis=1).min(axis=2), tiles.max(axis=1).max(axis=2)

  def spread(a, pick):
    a = np.pad(a, 1, mode="edge")
    a = pick(pick(a[:-2], a[1:-1]), a[2:])
    return pick(pick(a[:, :-2], a[:, 1:-1]), a[:, 2:])

  low, high = spread(low, np.minimum).astype(np.int16), spread(high, np.maximum).astype(np.int16)
  limit = np.where(high - low >= MIN_CONTRAST, (low + high) // 2, 0).astype(np.uint8)
  return (tiles < limit[:, None, :, None]).reshape(rows * TILE, cols * TILE)


def dark_shapes(dark: np.ndarray) -> list[np.ndarray]:
  """Outline points (x, y) of each connected dark shape that could be a marker, biggest first."""
  h, w = dark.shape
  padded = np.zeros((h, w + 1), dtype=bool)
  padded[:, :w] = dark
  flat = padded.ravel()
  edges = np.flatnonzero(flat[1:] != flat[:-1]) + 1
  if flat[0]:
    edges = np.concatenate(([0], edges))
  starts, ends = edges[::2], edges[1::2]  # a run of dark pixels never crosses a row, thanks to the padding
  if len(starts) == 0:
    return []

  # join each run to the runs it touches in the row below
  first = np.searchsorted(ends, starts + w + 1, side="right")
  last = np.searchsorted(starts, ends + w + 1, side="left")
  count = np.maximum(last - first, 0)
  above = np.repeat(np.arange(len(starts)), count)
  below = np.arange(count.sum()) - np.repeat(np.cumsum(count) - count, count) + np.repeat(first, count)
  label = np.arange(len(starts))
  while len(above):
    a, b = label[above], label[below]
    differ = a != b
    if not differ.any():
      break
    above, below, a, b = above[differ], below[differ], a[differ], b[differ]
    np.minimum.at(label, np.maximum(a, b), np.minimum(a, b))
    while True:
      shorter = label[label]
      if (shorter == label).all():
        break
      label = shorter

  _, label = np.unique(label, return_inverse=True)
  n = label.max() + 1
  y, x0, x1 = starts // (w + 1), starts % (w + 1), (ends - 1) % (w + 1)
  area = np.bincount(label, ends - starts, minlength=n)
  left, top = np.full(n, w), np.full(n, h)
  right, bottom = np.zeros(n, dtype=int), np.zeros(n, dtype=int)
  np.minimum.at(left, label, x0)
  np.maximum.at(right, label, x1)
  np.minimum.at(top, label, y)
  np.maximum.at(bottom, label, y)
  wide, tall = right - left + 1, bottom - top + 1
  box = wide * tall
  inside = (left > 0) & (top > 0) & (right < w - 1) & (bottom < h - 1)
  # a big marker's flat insides count as light, which leaves a thin ring
  fits = inside & (np.minimum(wide, tall) >= MIN_SIZE) & (wide < 4 * tall) & (tall < 4 * wide) & (area > np.minimum(0.2 * box, TILE * (wide + tall)))
  chosen = np.flatnonzero(fits)
  chosen = chosen[np.argsort(-box[chosen])][:MAX_CANDIDATES]

  order = np.argsort(label, kind="stable")
  bounds = np.searchsorted(label[order], np.stack((chosen, chosen + 1)))
  shapes = []
  for lo, hi in bounds.T:
    runs = order[lo:hi]
    shapes.append(np.concatenate((np.column_stack((x0[runs], y[runs])), np.column_stack((x1[runs], y[runs])))).astype(float))
  return shapes


def rough_corners(points: np.ndarray) -> np.ndarray | None:
  """The four corners of a roughly four-sided shape, clockwise on the screen."""
  a = points[np.argmax(((points - points.mean(axis=0)) ** 2).sum(axis=1))]
  c = points[np.argmax(((points - a) ** 2).sum(axis=1))]
  along = c - a
  side = along[0] * (points[:, 1] - a[1]) - along[1] * (points[:, 0] - a[0])
  b, d = points[np.argmax(side)], points[np.argmin(side)]
  length = np.hypot(*along)
  if side.max() < 0.15 * length ** 2 or side.min() > -0.15 * length ** 2:
    return None
  return np.array([a, d, c, b])


def homography(corners: np.ndarray) -> np.ndarray | None:
  """From marker cells, (0, 0) at its top left and (8, 8) at its bottom right, to pixels."""
  square = np.array([(0, 0), (CELLS, 0), (CELLS, CELLS), (0, CELLS)], dtype=float)
  rows = []
  for (x, y), (u, v) in zip(square, corners, strict=True):
    rows += [[x, y, 1, 0, 0, 0, -u * x, -u * y], [0, 0, 0, x, y, 1, -v * x, -v * y]]
  try:
    return np.append(np.linalg.solve(np.array(rows), corners.ravel()), 1.0).reshape(3, 3)
  except np.linalg.LinAlgError:
    return None


def bilinear(gray: np.ndarray, points: np.ndarray) -> np.ndarray:
  """gray at (..., 2) points in pixels, where whole numbers are pixel centers."""
  h, w = gray.shape
  x, y = np.clip(points[..., 0], 0, w - 1.001), np.clip(points[..., 1], 0, h - 1.001)
  xi, yi = x.astype(int), y.astype(int)
  fx, fy = x - xi, y - yi
  return ((gray[yi, xi] * (1 - fx) + gray[yi, xi + 1] * fx) * (1 - fy)
          + (gray[yi + 1, xi] * (1 - fx) + gray[yi + 1, xi + 1] * fx) * fy)


_ALONG = np.linspace(0.1, 0.9, 16)


def refine(gray: np.ndarray, corners: np.ndarray) -> np.ndarray | None:
  """Move the corners to where straight lines through the ring's outer edges meet."""
  sides = np.roll(corners, -1, axis=0) - corners
  lengths = np.hypot(sides[:, 0], sides[:, 1])
  if lengths.min() < MIN_SIZE / 2:
    return None
  outward = np.column_stack((sides[:, 1], -sides[:, 0])) / lengths[:, None]  # corners go clockwise on the screen
  reach = np.clip(lengths.min() / CELLS * 0.8, 1.5, 5.0)
  offsets = np.linspace(-reach, reach, 13)
  base = corners[:, None] + sides[:, None] * _ALONG[:, None]  # (side, sample, xy)
  values = bilinear(gray, base[:, :, None] + outward[:, None, None] * offsets[:, None])
  rise = np.maximum(np.diff(values, axis=2), 0.0) ** 2  # dark inside to light outside
  weight = rise.sum(axis=2)
  middle = (offsets[1:] + offsets[:-1]) / 2
  found = base + outward[:, None] * ((rise @ middle) / np.maximum(weight, 1e-6))[..., None]

  lines = []
  for points, w in zip(found, np.sqrt(weight), strict=True):
    if (w > 0).sum() < 8:
      return None
    for _ in range(2):  # the second time without the points that were off
      center = np.average(points, axis=0, weights=w)
      off = points - center
      normal = np.linalg.eigh((off * w[:, None]).T @ off)[1][:, 0]
      miss = np.abs(off @ normal)
      w = np.where(miss <= max(2 * np.median(miss), 0.3), w, 0.0)
    lines.append((normal, normal @ center))
  result = []
  for i in range(4):
    (n1, d1), (n2, d2) = lines[i - 1], lines[i]
    det = n1[0] * n2[1] - n1[1] * n2[0]
    if abs(det) < 0.05:
      return None
    result.append(((d1 * n2[1] - d2 * n1[1]) / det, (n1[0] * d2 - n2[0] * d1) / det))
  result = np.array(result)
  return result if np.abs(result - corners).max() < max(4.0, 0.2 * lengths.max()) else None


_cells = np.arange(-1, CELLS + 1) + 0.5
_GRID = np.stack(np.meshgrid(_cells, _cells), axis=-1)  # with the white cells around the ring
_edge = np.maximum(np.abs(_GRID[..., 0] - CELLS / 2), np.abs(_GRID[..., 1] - CELLS / 2))
_WHITE, _BLACK = _edge > CELLS / 2, (_edge < CELLS / 2) & (_edge > CELLS / 2 - 1)


def sample_cells(gray: np.ndarray, corners: np.ndarray, max_white: int, max_black: int) -> np.ndarray | None:
  """Which cells are white, border included, or None if more of the border and ring than that are the wrong color."""
  h = homography(corners)
  if h is None:
    return None
  p = _GRID @ h[:, :2].T + h[:, 2]
  if (p[..., 2] <= 0).any():
    return None
  values = bilinear(gray, p[..., :2] / p[..., 2:])
  white, black = np.sort(values[_WHITE]), np.sort(values[_BLACK])
  light, dark = white[len(white) // 2], black[len(black) // 2]
  middle = (light + dark) / 2
  if light - dark < MIN_CONTRAST or white[max_white] < middle or black[-1 - max_black] > middle:
    return None
  return values > middle


def read_code(gray: np.ndarray, corners: np.ndarray) -> tuple[int, int] | None:
  """Which marker it is, and by how many quarter turns the corners are off."""
  cells = sample_cells(gray, corners, max_white=4, max_black=2)
  if cells is None:
    return None
  wrong = (_TURNED != cells[2:-2, 2:-2].ravel()).sum(axis=2)
  code, turns = np.unravel_index(np.argmin(wrong), wrong.shape)
  return (int(code), int(turns)) if wrong[code, turns] <= MAX_WRONG_BITS else None


def find_tags(gray: np.ndarray) -> dict[int, np.ndarray]:
  """Corners (4, 2) of each marker by its number. A number seen twice is dropped: one of them isn't ours."""
  found: dict[int, np.ndarray] = {}
  twice = set()
  for points in dark_shapes(binarize(gray)):
    corners = rough_corners(points)
    # most shapes aren't markers: a loose look at the ring is cheaper than finding its exact corners
    if corners is None or sample_cells(gray, corners, max_white=12, max_black=8) is None:
      continue
    corners = refine(gray, corners)
    read = read_code(gray, corners) if corners is not None else None
    if read is None:
      continue
    code, turns = read
    assert corners is not None  # it was read
    if code in found:
      twice.add(code)
    # rot90 turns counterclockwise: the marker's own top left sits that many corners back
    found[code] = np.roll(corners, turns, axis=0)
  return {code: corners for code, corners in found.items() if code not in twice}


def draw_tag(code: int, cell: int) -> np.ndarray:
  """A marker with its white border, `cell` pixels per cell, for printing and tests."""
  cells = np.zeros((CELLS + 2, CELLS + 2), dtype=np.uint8)
  cells[_WHITE] = 255
  cells[2:-2, 2:-2] = code_bits(CODES[code]) * 255
  return np.kron(cells, np.ones((cell, cell), dtype=np.uint8))
