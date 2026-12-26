"""
The turns and stop signs saved in the map app, as the car comes up to them. A turn goes green once the turn signal
points that way. They only show here: Slow for My Turns (lanpilot/turn_slow.py) is what slows the car for one.
"""
import time
from enum import Enum

import numpy as np
import raylib_nb as rl

from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.selfdrive.ui.onroad.hud_renderer import COLORS
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.lanpilot.chime import ring
from openpilot.sunnypilot.lanpilot.family_mode import FamilyState
from openpilot.sunnypilot.lanpilot.marks import Mark, load_marks, marks_path, next_mark
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.polygon import draw_polygon
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget

GPS_TIMEOUT = 2.0  # s
CHECK_FILE = 5.0  # s between looks for newly saved marks
RING_AGAIN = 30.0  # s since the mark was last on the screen
RING_APART = 3.0  # s; a stop sign and a turn at one corner ring once

TOP = 350  # px, under the speed
HEIGHT = 110
ROW = HEIGHT + 20
FONT_SIZE = 60
MAX_TEXT_WIDTH = 1000
ICON = 70
PADDING = 36

SIGNALED_COLOR = rl.Color(26, 242, 66, 255)
STOP_COLOR = rl.Color(200, 20, 30, 255)

# a right-turn arrow in a unit box: up, across, then the head
_SHAFT = np.array([[-0.45, 0.5], [-0.45, -0.31], [0.1, -0.31], [0.1, -0.09], [-0.23, -0.09], [-0.23, 0.5]], dtype=np.float32)
_HEAD = np.array([[0.08, -0.5], [0.5, -0.2], [0.08, 0.1]], dtype=np.float32)


_OCTAGON = np.array([[0.5 * np.cos(a), 0.5 * np.sin(a)] for a in np.arange(8) * np.pi / 4 + np.pi / 8], dtype=np.float32)


class Icon(Enum):
  LEFT = 0
  RIGHT = 1
  STOP = 2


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


def draw_prompt(rect: rl.Rectangle, icon: Icon, text: str, note: str, color: rl.Color, row: int = 0) -> None:
  """An icon, a message and a quieter note, in a box under the speed."""
  font = gui_app.font(FontWeight.SEMI_BOLD)
  text = fit_text(font, text, MAX_TEXT_WIDTH)
  text_size, note_size = (measure_text_cached(font, s, FONT_SIZE) for s in (text, note))
  width = PADDING * 4 + ICON + text_size.x + note_size.x
  x, y = rect.x + (rect.width - width) / 2, rect.y + TOP + row * ROW
  rl.draw_rectangle_rounded(rl.Rectangle(x, y, width, HEIGHT), 0.4, 10, rl.Color(0, 0, 0, 200))

  center = np.array([x + PADDING + ICON / 2, y + HEIGHT / 2], dtype=np.float32)
  if icon == Icon.STOP:
    for size, fill in ((ICON, COLORS.WHITE), (ICON - 8, STOP_COLOR)):
      draw_polygon(rect, _OCTAGON * np.float32(size) + center, color=fill)
  else:
    side = np.array([-ICON if icon == Icon.LEFT else ICON, ICON], dtype=np.float32)
    for shape in (_SHAFT, _HEAD):
      draw_polygon(rect, shape * side + center, color=color)
  text_y = y + (HEIGHT - text_size.y) / 2
  rl.draw_text_ex(font, text, rl.Vector2(x + PADDING * 2 + ICON, text_y), FONT_SIZE, 0, color)
  rl.draw_text_ex(font, note, rl.Vector2(x + width - PADDING - note_size.x, text_y), FONT_SIZE, 0, COLORS.WHITE_TRANSLUCENT)


class MarkPrompt(Widget):
  def __init__(self):
    super().__init__()
    self._marks: list[Mark] = []
    self._changed: float | None = None  # the file's time when it was read
    self._look_at = 0.0
    self.turn: tuple[Mark, float] | None = None  # and the meters to it
    self.stop: tuple[Mark, float] | None = None
    self.signaled = False
    self.slowing = False
    self._seen: dict[Mark, float] = {}  # when each was last on the screen
    self._rung_at = 0.0

  @property
  def showing(self) -> bool:
    return self.turn is not None or self.stop is not None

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
      self._marks = load_marks()

  def _update_state(self) -> None:
    if ui_state.family_state != FamilyState.OFF:
      self.turn = self.stop = None
      return
    now = time.monotonic()
    self._reload(now)
    sm = ui_state.sm
    gps, cs = sm["gpsLocationSP"], sm["carState"]
    located = sm.seen["gpsLocationSP"] and now - sm.recv_time["gpsLocationSP"] < GPS_TIMEOUT and gps.hasFix and gps.gpsOK
    self.turn, self.stop = (next_mark(self._marks, kind, gps.latitude, gps.longitude, gps.bearingDeg, cs.vEgo)
                            if located and self._marks else None for kind in ("turn", "stop"))
    if self.turn is not None:
      self.signaled = (cs.leftBlinker, cs.rightBlinker) == (self.turn[0].left, not self.turn[0].left)
      self.slowing = self.signaled and sm["longitudinalPlanSP"].smartCruiseControl.map.active
    self._ring(now)

  def _ring(self, now: float) -> None:
    """Once on the way to a mark, even if the position flickers."""
    for coming in (self.turn, self.stop):
      if coming is None:
        continue
      mark = coming[0]
      if mark.chime and now - self._seen.get(mark, -RING_AGAIN) >= RING_AGAIN and now - self._rung_at >= RING_APART:
        self._rung_at = now
        ring()
      self._seen[mark] = now

  def _render(self, rect: rl.Rectangle) -> None:
    if not self.showing or ui_state.sm["selfdriveState"].alertSize == log.SelfdriveState.AlertSize.full:
      return
    row = 0
    if self.turn is not None:
      turn, meters = self.turn
      name = turn.name or (tr("Left turn") if turn.left else tr("Right turn"))
      color = SIGNALED_COLOR if self.signaled else COLORS.WHITE
      draw_prompt(rect, Icon.LEFT if turn.left else Icon.RIGHT, name, tr("slowing") if self.slowing else distance_text(meters, ui_state.is_metric), color)
      row = 1
    if self.stop is not None:
      stop, meters = self.stop
      draw_prompt(rect, Icon.STOP, stop.name or tr("Stop sign"), distance_text(meters, ui_state.is_metric), COLORS.WHITE, row)
