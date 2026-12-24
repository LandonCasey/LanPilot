"""
A satellite and the number the GPS is tracking, in the bottom corner across from the driver monitor.
White while it looks for a position, green once it has one.
"""
import math
import time

import numpy as np
import raylib_nb as rl

import openpilot.cereal.messaging as messaging
from openpilot.cereal import log
from openpilot.selfdrive.ui import UI_BORDER_SIZE
from openpilot.selfdrive.ui.onroad.hud_renderer import COLORS
from openpilot.selfdrive.ui.sunnypilot.onroad.developer_ui import DeveloperUiState, get_bottom_dev_ui_offset
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.polygon import draw_polygon
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget

GPS_SERVICES = ("gpsLocation", "gpsLocationExternal")
TIMEOUT = 3.0  # s; both receivers report about once a second
MAX_BACKLOG = 30  # messages worth reading after the view was hidden for a while

WIDTH, HEIGHT = 170, 76
ICON_SIZE = 52
FONT_SIZE = 52
DEV_COLUMN_WIDTH = 240  # the developer UI's right column, with its margin

LOCK_COLOR = rl.Color(26, 242, 66, 255)

# the icon in a unit box, before it is tilted: a panel each side of the body, the struts, and the dish below
_BOXES = ((-0.50, -0.15, -0.20, 0.15), (0.20, -0.15, 0.50, 0.15), (-0.13, -0.20, 0.13, 0.20), (-0.20, -0.03, 0.20, 0.03),
          (-0.025, 0.20, 0.025, 0.36))
_DISH = (0.14, 0.40)  # radius, distance below the center
_TILT = math.radians(-45)


def _tilted(points: np.ndarray) -> np.ndarray:
  c, s = math.cos(_TILT), math.sin(_TILT)
  return (points @ np.array([[c, s], [-s, c]])).astype(np.float32)


def _icon_shapes() -> list[np.ndarray]:
  """Ribbons as draw_polygon takes them: one edge, then the other edge backwards."""
  shapes = [np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]]) for x0, y0, x1, y1 in _BOXES]
  radius, y = _DISH
  arc = np.linspace(math.pi, 0, 12)
  bowl = np.column_stack([radius * np.cos(arc), y - radius * np.sin(arc) * 0.8])
  shapes.append(np.vstack([bowl, np.column_stack([bowl[:, 0], np.full(len(arc), y)])[::-1]]))
  return [_tilted(s) for s in shapes]


class SatelliteCounter:
  """Satellites being tracked. The comma's modem reports each constellation in its own message, so the
  UI's SubMaster, which keeps only the newest message, would miss some."""

  def __init__(self):
    self._sock = messaging.sub_sock("qcomGnss", conflate=False)
    self._tracked: dict[str, tuple[float, int]] = {}  # constellation: when it was reported, satellites

  def update(self, sm, now: float) -> int | None:
    """None if no receiver is reporting."""
    for raw in messaging.drain_sock_raw(self._sock)[-MAX_BACKLOG:]:
      gnss = messaging.log_from_bytes(raw).qcomGnss
      if gnss.which() == "measurementReport":
        report = gnss.measurementReport
        tracked = sum(sv.observationState == log.QcomGnss.SVObservationState.track for sv in report.sv)
        self._tracked[str(report.source)] = (now, tracked)
    if now - sm.recv_time["gpsLocationExternal"] < TIMEOUT and sm.seen["gpsLocationExternal"]:
      return sm["gpsLocationExternal"].satelliteCount
    counts = [count for reported, count in self._tracked.values() if now - reported < TIMEOUT]
    return sum(counts) if counts else None


def has_lock(sm, now: float) -> bool:
  return any(sm.seen[s] and now - sm.recv_time[s] < TIMEOUT and sm[s].hasFix for s in GPS_SERVICES)


class SatelliteIndicator(Widget):
  def __init__(self):
    super().__init__()
    self._font = gui_app.font(FontWeight.SEMI_BOLD)
    self._counter = SatelliteCounter()
    self._shapes = _icon_shapes()
    self.count: int | None = None
    self.locked = False

  def _update_state(self) -> None:
    now = time.monotonic()
    self.count = self._counter.update(ui_state.sm, now)
    self.locked = has_lock(ui_state.sm, now)

  def _render(self, rect: rl.Rectangle) -> None:
    # alerts cover this corner
    if ui_state.sm["selfdriveState"].alertSize != log.SelfdriveState.AlertSize.none:
      return

    is_rhd = ui_state.sm["driverMonitoringState"].isRHD
    margin = UI_BORDER_SIZE
    if ui_state.developer_ui == DeveloperUiState.BOTH:  # the column then reaches down to the bottom bar
      margin += DEV_COLUMN_WIDTH
    x = rect.x + (margin if is_rhd else rect.width - margin - WIDTH)
    y = rect.y + rect.height - UI_BORDER_SIZE - HEIGHT - get_bottom_dev_ui_offset()
    color = LOCK_COLOR if self.locked else COLORS.WHITE

    rl.draw_rectangle_rounded(rl.Rectangle(x, y, WIDTH, HEIGHT), 0.5, 10, COLORS.BLACK_TRANSLUCENT)
    center = np.array([x + 48, y + HEIGHT / 2], dtype=np.float32)
    for shape in self._shapes:
      draw_polygon(rect, shape * np.float32(ICON_SIZE) + center, color=color)

    text = "–" if self.count is None else str(self.count)
    size = measure_text_cached(self._font, text, FONT_SIZE)
    rl.draw_text_ex(self._font, text, rl.Vector2(x + 122 - size.x / 2, y + (HEIGHT - size.y) / 2), FONT_SIZE, 0, color)
