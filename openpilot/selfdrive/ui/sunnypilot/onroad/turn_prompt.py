"""
The name of a turn saved in the map app, as the car comes up to it. Green once the turn signal points that way.
It only shows: the car does not slow down or turn because of it.
"""
import time

import numpy as np
import raylib_nb as rl

from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.selfdrive.ui.onroad.hud_renderer import COLORS
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.lanpilot.chime import ring
from openpilot.sunnypilot.lanpilot.marks import TurnMark, load_marks, marks_path, next_turn
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.polygon import draw_polygon
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget

GPS_TIMEOUT = 2.0  # s
CHECK_FILE = 5.0  # s between looks for newly saved turns
RING_AGAIN = 30.0  # s since the turn was last on the screen

TOP = 350  # px, under the speed
HEIGHT = 110
FONT_SIZE = 60
MAX_TEXT_WIDTH = 1000
ICON = 70
PADDING = 36

SIGNALED_COLOR = rl.Color(26, 242, 66, 255)

# a right-turn arrow in a unit box: up, across, then the head
_SHAFT = np.array([[-0.45, 0.5], [-0.45, -0.31], [0.1, -0.31], [0.1, -0.09], [-0.23, -0.09], [-0.23, 0.5]], dtype=np.float32)
_HEAD = np.array([[0.08, -0.5], [0.5, -0.2], [0.08, 0.1]], dtype=np.float32)


def distance_text(meters: float, metric: bool) -> str:
  if metric:
    return f"{max(round(meters / 10) * 10, 10)} m"
  return f"{max(round(meters * CV.METER_TO_FOOT / 50) * 50, 50)} ft"


def fit_text(font: rl.Font, text: str, width: float) -> str:
  if measure_text_cached(font, text, FONT_SIZE).x <= width:
    return text
  while text and measure_text_cached(font, text + "...", FONT_SIZE).x > width:
    text = text[:-1]
  return text.rstrip() + "..."


def draw_prompt(rect: rl.Rectangle, left: bool, text: str, note: str, color: rl.Color) -> None:
  """An arrow, a message and a quieter note, in a box under the speed."""
  font = gui_app.font(FontWeight.SEMI_BOLD)
  text = fit_text(font, text, MAX_TEXT_WIDTH)
  text_size, note_size = (measure_text_cached(font, s, FONT_SIZE) for s in (text, note))
  width = PADDING * 4 + ICON + text_size.x + note_size.x
  x, y = rect.x + (rect.width - width) / 2, rect.y + TOP
  rl.draw_rectangle_rounded(rl.Rectangle(x, y, width, HEIGHT), 0.4, 10, rl.Color(0, 0, 0, 200))

  center = np.array([x + PADDING + ICON / 2, y + HEIGHT / 2], dtype=np.float32)
  side = np.array([-ICON if left else ICON, ICON], dtype=np.float32)
  for shape in (_SHAFT, _HEAD):
    draw_polygon(rect, shape * side + center, color=color)
  text_y = y + (HEIGHT - text_size.y) / 2
  rl.draw_text_ex(font, text, rl.Vector2(x + PADDING * 2 + ICON, text_y), FONT_SIZE, 0, color)
  rl.draw_text_ex(font, note, rl.Vector2(x + width - PADDING - note_size.x, text_y), FONT_SIZE, 0, COLORS.WHITE_TRANSLUCENT)


class TurnPrompt(Widget):
  def __init__(self):
    super().__init__()
    self._turns: list[TurnMark] = []
    self._changed: float | None = None  # the file's time when it was read
    self._look_at = 0.0
    self.coming: tuple[TurnMark, float] | None = None
    self.signaled = False
    self._rung_for: TurnMark | None = None
    self._seen_at = 0.0

  def _reload(self, now: float) -> None:
    if now < self._look_at:
      return
    self._look_at = now + CHECK_FILE
    try:
      changed = marks_path().stat().st_mtime
    except OSError:
      changed = None
    if changed != self._changed:
      self._changed = changed
      self._turns = load_marks()

  def _update_state(self) -> None:
    now = time.monotonic()
    self._reload(now)
    sm = ui_state.sm
    gps, cs = sm["gpsLocationSP"], sm["carState"]
    located = sm.seen["gpsLocationSP"] and now - sm.recv_time["gpsLocationSP"] < GPS_TIMEOUT and gps.hasFix and gps.gpsOK
    self.coming = next_turn(self._turns, gps.latitude, gps.longitude, gps.bearingDeg, cs.vEgo) if located and self._turns else None
    if self.coming is not None:
      self.signaled = (cs.leftBlinker, cs.rightBlinker) == (self.coming[0].left, not self.coming[0].left)
    self._ring(now)

  def _ring(self, now: float) -> None:
    """Once on the way to a turn, even if the position flickers."""
    if self.coming is None:
      return
    turn = self.coming[0]
    if turn != self._rung_for or now - self._seen_at > RING_AGAIN:
      ring()
      self._rung_for = turn
    self._seen_at = now

  def _render(self, rect: rl.Rectangle) -> None:
    if self.coming is None or ui_state.sm["selfdriveState"].alertSize == log.SelfdriveState.AlertSize.full:
      return
    turn, meters = self.coming
    name = turn.name or (tr("Left turn") if turn.left else tr("Right turn"))
    draw_prompt(rect, turn.left, name, distance_text(meters, ui_state.is_metric), SIGNALED_COLOR if self.signaled else COLORS.WHITE)
