"""
The way into the saved parking spot: drawn on the ground in the camera picture, and from above with the spot in green,
walls in red, the car in white, and in blue where the front wheels point now. Off by default. It only shows: the driver steers, brakes and watches the driveway.
"""
import time
from itertools import pairwise

import numpy as np
import raylib_nb as rl

from opendbc.car.structs import car
from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.selfdrive.locationd.calibrationd import HEIGHT_INIT
from openpilot.selfdrive.ui.onroad.hud_renderer import COLORS
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.lanpilot.chime import ring
from openpilot.sunnypilot.lanpilot.parking.board import Status, read_status
from openpilot.sunnypilot.lanpilot.parking.ground import spot_fill, spot_lines, to_screen, wall_lines
from openpilot.sunnypilot.lanpilot.parking.guide import LENGTH, NOSE, WIDTH, Advice, Place, Say, Walls, advise, wheel_to_curvature
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.system.ui.lib.polygon import draw_polygon
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget

READ_PARAMS = 2.0  # s
READ_STATUS = 0.05  # s
LOST_AFTER = 1.5  # s without the markers, until then the car's own motion carries it
GONE_AFTER = 5.0  # s
MAX_SPEED = 10 * CV.MPH_TO_MS
SHOW_FROM = 25.0  # m
RING_AGAIN = 60.0  # s
INCH = 0.0254

PANEL_WIDTH, PANEL_HEIGHT = 620, 690
MARGIN = 40
BELOW = 100  # px left for the satellite count
HEAD = 180  # px of the panel for words
SPOT_COLOR = rl.Color(26, 242, 66, 255)
WALL_COLOR = rl.Color(235, 60, 50, 255)
GROUND_FILL, GROUND_LINE, GROUND_WALL = rl.Color(26, 242, 66, 70), rl.Color(26, 242, 66, 220), rl.Color(235, 60, 50, 220)
PATH_COLOR = rl.Color(70, 160, 255, 255)

WORDS = {
  Say.STRAIGHT: tr_noop("Keep going"),
  Say.LEFT: tr_noop("Wheel more left"),
  Say.RIGHT: tr_noop("Wheel more right"),
  Say.STOP: tr_noop("Stop"),
  Say.BACK_UP: tr_noop("Too far, back up"),
  Say.TRY_AGAIN: tr_noop("Back up, try again"),
}
ROOM = {"left": tr_noop("Left side: {}"), "right": tr_noop("Right side: {}"), "front": tr_noop("In front: {}")}


def length_text(meters: float, metric: bool) -> str:
  meters = max(meters, 0.0)
  if metric:
    return f"{meters:.1f} m" if meters >= 1 else f"{round(meters * 20) * 5} cm"
  return f"{meters / INCH / 12:.0f} ft" if meters >= 0.9 else f"{meters / INCH:.0f} in"


class ParkingGuide(Widget):
  def __init__(self):
    super().__init__()
    self._enabled = False
    self._walls = Walls()
    self._params_at = 0.0
    self._status_at = 0.0
    self._place_at = 0.0
    self._status: Status | None = None  # the last one that knew the place
    self._shown_at = -RING_AGAIN
    self._stopped = False
    self.place: Place | None = None
    self.advice: Advice | None = None
    self.lost = False
    self._curvature = 0.0

  @property
  def showing(self) -> bool:
    return self.advice is not None

  def _read_params(self) -> None:
    self._enabled = ui_state.params.get_bool("ParkingGuide")
    if self._enabled:
      inches = [ui_state.params.get(f"ParkingGap{side}", return_default=True) for side in ("Left", "Right", "Front")]
      self._walls = Walls(*(i * INCH if i else None for i in inches))

  def _update_state(self) -> None:
    now = time.monotonic()
    if now >= self._params_at:
      self._params_at = now + READ_PARAMS
      self._read_params()
    if self._enabled and now >= self._status_at:
      self._status_at = now + READ_STATUS
      status = read_status()
      if status is not None and status.place is not None and (self._status is None or status.t > self._status.t):
        self._carry(status)

    self.advice = None
    cs, cp = ui_state.sm["carState"], ui_state.CP
    if not self._enabled or cp is None or self._status is None or self.place is None or now - self._status.t > GONE_AFTER:
      self.place = None
      return
    if cs.vEgo > MAX_SPEED or cs.gearShifter == car.CarState.GearShifter.park:
      return
    self.lost = now - self._status.t > LOST_AFTER
    self._curvature = wheel_to_curvature(cs.steeringAngleDeg, cp.steerRatio, cp.wheelbase)
    if not self.lost:
      # the picture is a little old by now, so drive on from it
      speed = -cs.vEgo if cs.gearShifter == car.CarState.GearShifter.reverse else cs.vEgo
      self.place = self.place.move(speed * (now - self._place_at), self._curvature)
      self._place_at = now
    if abs(self.place.x) > SHOW_FROM:
      return
    self.advice = advise(self.place, self._walls, cs.steeringAngleDeg, cp.steerRatio, cp.wheelbase)
    self._ring(now, stop=self.advice.say == Say.STOP and not self.lost)

  def _carry(self, status: Status) -> None:
    self._status, self.place, self._place_at = status, status.place, status.t

  def _ring(self, now: float, stop: bool) -> None:
    """When the guide comes up, and when it's time to stop."""
    if now - self._shown_at >= RING_AGAIN or (stop and not self._stopped):
      ring()
    self._shown_at, self._stopped = now, stop

  def _render(self, rect: rl.Rectangle) -> None:
    if self.advice is None or self.place is None or ui_state.sm["selfdriveState"].alertSize == log.SelfdriveState.AlertSize.full:
      return
    panel = rl.Rectangle(rect.x + rect.width - PANEL_WIDTH - MARGIN, rect.y + rect.height - PANEL_HEIGHT - BELOW, PANEL_WIDTH, PANEL_HEIGHT)
    rl.draw_rectangle_rounded(panel, 0.06, 10, rl.Color(0, 0, 0, 215))
    self._draw_words(panel, self.advice)
    self._draw_map(rl.Rectangle(panel.x + 20, panel.y + HEAD, panel.width - 40, panel.height - HEAD - 20), self.place)

  def draw_ground(self, rect: rl.Rectangle, transform: np.ndarray) -> None:
    """The spot and walls as if painted on the driveway. transform takes points around the car to the screen."""
    if self.advice is None or self.place is None or self._status is None or self.lost:
      return
    if ui_state.sm["selfdriveState"].alertSize == log.SelfdriveState.AlertSize.full:
      return
    heights = ui_state.sm["extrinsicsCalibration"].height
    height = heights[0] if len(heights) else HEIGHT_INIT[0]
    shapes = [(spot_fill(), GROUND_FILL), *((line, GROUND_LINE) for line in spot_lines()), *((line, GROUND_WALL) for line in wall_lines(self._walls))]
    for corners, color in shapes:
      points = to_screen(corners, self.place, self._status.tilt, height, transform)
      if len(points):
        draw_polygon(rect, points, color)

  def _draw_words(self, panel: rl.Rectangle, advice: Advice) -> None:
    if self.lost:
      title, note, color = tr("Can't see markers"), tr("Go by your own eyes"), COLORS.WHITE
    else:
      title = tr(WORDS[advice.say])
      color = {Say.STOP: SPOT_COLOR if advice.lined_up else WALL_COLOR, Say.STRAIGHT: COLORS.WHITE}.get(advice.say, PATH_COLOR)
      note = tr("{} to go").format(length_text(advice.to_go, ui_state.is_metric)) if advice.say not in (Say.STOP, Say.BACK_UP) else ""
      if advice.wall is not None:
        side, room = advice.wall
        note = tr(ROOM[side]).format(length_text(room, ui_state.is_metric))
    for text, size, y, fill in ((title, 64, 36, color), (note, 52, 116, WALL_COLOR if advice.wall and not self.lost else COLORS.WHITE_TRANSLUCENT)):
      font = gui_app.font(FontWeight.SEMI_BOLD)
      width = measure_text_cached(font, text, size).x
      rl.draw_text_ex(font, text, rl.Vector2(panel.x + (panel.width - width) / 2, panel.y + y), size, 0, fill)

  def _draw_map(self, area: rl.Rectangle, place: Place) -> None:
    """The spot stays put with its front up, and the view widens to keep the car in it."""
    corners = place.corners()
    back = min(x for x, _ in corners) - 0.5
    front = max(NOSE + min(self._walls.front or 1.0, 2.0), *(x for x, _ in corners)) + 0.5
    half = max(3.0, max(abs(y) for _, y in corners) + 0.5)
    scale = min(area.height / (front - back), area.width / (2 * half))
    middle = area.x + area.width / 2
    top = area.y + (area.height - scale * (front - back)) / 2

    def px(x: float, y: float) -> rl.Vector2:
      return rl.Vector2(middle + y * scale, top + (front - x) * scale)

    def outline(points, width: float, color: rl.Color) -> None:
      for a, b in zip(points, points[1:] + points[:1], strict=True):
        rl.draw_line_ex(px(*a), px(*b), width, color)

    spot = Place(0.0, 0.0, 0.0).corners()
    tail = NOSE - LENGTH
    walls = self._walls
    nose_wall = NOSE + walls.front if walls.front is not None else NOSE + 0.5
    for gap, side in ((walls.left, -1), (walls.right, 1)):
      if gap is not None:
        y = side * (WIDTH / 2 + gap)
        rl.draw_line_ex(px(tail, y), px(nose_wall, y), 10, WALL_COLOR)
    if walls.front is not None:
      left = -(WIDTH / 2 + (walls.left if walls.left is not None else 0.5))
      right = WIDTH / 2 + (walls.right if walls.right is not None else 0.5)
      rl.draw_line_ex(px(nose_wall, left), px(nose_wall, right), 10, WALL_COLOR)
    outline(spot, 8, SPOT_COLOR)

    if not self.lost and place.x < 0:
      for side in (-WIDTH / 2, WIDTH / 2):
        points = [place.move(d * -place.x / 12, self._curvature).at(NOSE, side) for d in range(13)]
        for a, b in pairwise(points):
          if rl.check_collision_point_rec(px(*a), area) and rl.check_collision_point_rec(px(*b), area):
            rl.draw_line_ex(px(*a), px(*b), 5, PATH_COLOR)
    outline(corners, 8, COLORS.GREY if self.lost else COLORS.WHITE)
    windshield = [place.at(0.3, -WIDTH * 0.4), place.at(0.3, WIDTH * 0.4)]
    rl.draw_line_ex(px(*windshield[0]), px(*windshield[1]), 6, COLORS.GREY if self.lost else COLORS.WHITE)
