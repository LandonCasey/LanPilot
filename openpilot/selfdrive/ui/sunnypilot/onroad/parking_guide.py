"""
The way into the saved parking spot: drawn on the ground in the camera picture, and from above with the spot in green,
walls in red, the car in white, and in blue where the front wheels point now. With two spots saved it first shows
where to stop at the fork, and the turn signal picks one. Off by default. It only shows: the driver steers, brakes and watches the driveway.
"""
import time
from dataclasses import dataclass
from itertools import pairwise

import numpy as np
import raylib_nb as rl

from opendbc.car.structs import car
from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.common.transformations.orientation import rot_from_euler
from openpilot.selfdrive.locationd.calibrationd import HEIGHT_INIT
from openpilot.selfdrive.ui.onroad.hud_renderer import COLORS
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.lanpilot.chime import ring
from openpilot.sunnypilot.lanpilot.parking.board import Mark, Sighting, Status, read_status
from openpilot.sunnypilot.lanpilot.parking.ground import Corners, fork_line, spot_fill, spot_lines, to_screen, wall_lines
from openpilot.sunnypilot.lanpilot.parking.guide import (
  LENGTH, NOSE, WIDTH, Advice, Fork, Picker, Place, Say, Walls, advise, at_fork, wheel_to_curvature,
)
from openpilot.sunnypilot.lanpilot.parking.spot import NAMES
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
STOP_AGAIN = 3.0  # s without "Stop"; a car standing right on the line is seen a little before and past it by turns
INCH = 0.0254
ROUGH = 2.0  # m driven since a marker was read, after which inches to a wall mean nothing

PANEL_WIDTH, PANEL_HEIGHT, FORK_HEIGHT = 620, 690, 370
MARGIN = 40
BELOW = 100  # px left for the satellite count
HEAD = 180  # px of the panel for words
SPOT_COLOR = rl.Color(26, 242, 66, 255)
WALL_COLOR = rl.Color(235, 60, 50, 255)
GROUND_FILL, GROUND_LINE, GROUND_WALL = rl.Color(26, 242, 66, 70), rl.Color(26, 242, 66, 220), rl.Color(235, 60, 50, 220)
PATH_COLOR = rl.Color(70, 160, 255, 255)
MISSING_COLOR = rl.Color(255, 180, 50, 255)

WORDS = {
  Say.STRAIGHT: tr_noop("Keep going"),
  Say.LEFT: tr_noop("Wheel more left"),
  Say.RIGHT: tr_noop("Wheel more right"),
  Say.STOP: tr_noop("Stop"),
  Say.BACK_UP: tr_noop("Too far, back up"),
  Say.TRY_AGAIN: tr_noop("Back up, try again"),
}
GAP_PARAMS = {"carport": "ParkingGap", "house": "ParkingHouseGap"}
MARK_SIZE = 40  # px of its words
MARK_NEAREST = 0.5  # m ahead
KEEP_CAMERA = 3.0  # s after the last marker, so one that comes and goes doesn't flip between cameras
LABELS = {"carport": tr_noop("carport"), "house": tr_noop("by the house")}
ROOM = {"left": tr_noop("Left side: {}"), "right": tr_noop("Right side: {}"), "front": tr_noop("In front: {}")}


def length_text(meters: float, metric: bool) -> str:
  meters = max(meters, 0.0)
  if metric:
    return f"{meters:.1f} m" if meters >= 1 else f"{round(meters * 20) * 5} cm"
  return f"{meters / INCH / 12:.0f} ft" if meters >= 0.9 else f"{meters / INCH:.0f} in"


@dataclass
class Track:
  """The car's place from one saved spot. Between looks the car's own motion carries it."""
  sighting: Sighting
  place: Place
  seen_at: float
  at: float

  def move(self, now: float, speed: float, curvature: float) -> None:
    if not self.lost(now):
      self.place = self.place.move(speed * (now - self.at), curvature)
      self.at = now

  def lost(self, now: float) -> bool:
    return now - self.seen_at > LOST_AFTER


class ParkingGuide(Widget):
  def __init__(self):
    super().__init__()
    self._enabled = False
    self._house_on_right = False
    self._walls = dict.fromkeys(NAMES, Walls())
    self._params_at = 0.0
    self._status_at = 0.0
    self._status: Status | None = None
    self._tracks: dict[str, Track] = {}
    self._picker = Picker()
    self._since_look, self._moved_at = Place(0.0, 0.0, 0.0), 0.0  # how the car moved since the last look
    self._marks: list[Mark] = []  # to outline now
    self._marks_at = -KEEP_CAMERA
    self._shown_at = -RING_AGAIN
    self._stop_at = -STOP_AGAIN
    self._curvature = 0.0
    # what is on the screen: nothing, the way to the fork, or the way into a spot
    self.fork: tuple[Fork, float] | None = None
    self.target: str | None = None
    self.advice: Advice | None = None
    self.lost = False

  @property
  def showing(self) -> bool:
    return self.fork is not None or self.target is not None

  @property
  def on_picture(self) -> bool:
    """Something is drawn over the camera picture. Markers it reads are outlined even in Park or when the guide isn't up, to show what it sees."""
    return self.showing or time.monotonic() - self._marks_at < KEEP_CAMERA

  def _read_params(self) -> None:
    params = ui_state.params
    self._enabled = params.get_bool("ParkingGuide")
    if self._enabled:
      self._house_on_right = params.get_bool("ParkingHouseOnRight")
      for name, param in GAP_PARAMS.items():
        inches = [params.get(f"{param}{side}", return_default=True) for side in ("Left", "Right", "Front")]
        self._walls[name] = Walls(*(i * INCH if i else None for i in inches))

  def _read_status(self) -> None:
    status = read_status()
    if status is None or (self._status is not None and status.t <= self._status.t):
      return
    self._status = status
    self._since_look, self._moved_at = Place(0.0, 0.0, 0.0), status.t
    for name, sighting in status.sightings.items():
      self._tracks[name] = Track(sighting, sighting.place, status.t, status.t)

  def _update_state(self) -> None:
    now = time.monotonic()
    if now >= self._params_at:
      self._params_at = now + READ_PARAMS
      self._read_params()
    if self._enabled and now >= self._status_at:
      self._status_at = now + READ_STATUS
      self._read_status()

    self.fork = self.target = self.advice = None
    cs, cp = ui_state.sm["carState"], ui_state.CP
    if not self._enabled or cs.vEgo > MAX_SPEED:
      self._marks_at = -KEEP_CAMERA
    away = cs.vEgo > MAX_SPEED or cs.gearShifter == car.CarState.GearShifter.park
    self._marks = []
    if self._enabled and self._status is not None and cs.vEgo <= MAX_SPEED and now - self._status.t < LOST_AFTER:
      self._marks = self._status.marks
      if self._marks:
        self._marks_at = now
    if not self._enabled or cp is None or self._status is None or away:
      self._picker.reset()
      self._tracks.clear()
      return

    backing = cs.gearShifter == car.CarState.GearShifter.reverse
    speed = -cs.vEgo if backing else cs.vEgo
    self._curvature = wheel_to_curvature(cs.steeringAngleDeg, cp.steerRatio, cp.wheelbase)
    self._tracks = {name: t for name, t in self._tracks.items() if name in self._status.saved and now - t.seen_at < GONE_AFTER}
    self._since_look, self._moved_at = self._since_look.move(speed * (now - self._moved_at), self._curvature), now
    for track in self._tracks.values():
      track.move(now, speed, self._curvature)

    fork = self._find_fork(now)
    two = len(self._status.saved) > 1
    self._picker.update(cs.leftBlinker, cs.rightBlinker, two and not backing and (self._picker.pick is not None or self._at_fork(fork)), self._house_on_right)
    if two and self._picker.pick is None:
      if backing:  # leaving, most likely
        return
      if fork is not None and abs(fork[1]) < SHOW_FROM:
        self.fork = fork
      elif fork is None and self._tracks:  # with no stop point in sight, the choice still has to be made
        self.fork = Fork.NEAR, 0.0
    else:
      self.target = self._picker.pick if two else next(iter(self._status.saved), None)
      self._guide(now, cs.steeringAngleDeg, cp)
    if self.showing:
      self._ring(now, stop=(self.fork is not None and self.fork[0] == Fork.STOP) or (self.advice is not None and self.advice.say == Say.STOP))

  def _find_fork(self, now: float) -> tuple[Fork, float] | None:
    assert self._status is not None
    ways = [at_fork(t.place, self._status.forks[name]) for name, t in self._tracks.items() if name in self._status.forks and not t.lost(now)]
    return min(ways, key=lambda way: abs(way[1]), default=None)

  def _at_fork(self, fork: tuple[Fork, float] | None) -> bool:
    if fork is not None:
      return fork[0] != Fork.FAR
    return bool(self._tracks)

  def _guide(self, now: float, wheel_deg: float, cp) -> None:
    """The way into the target, or that its markers can't be seen."""
    if self.target is None:
      return
    track = self._tracks.get(self.target)
    self.lost = track is None or track.lost(now)
    if track is None:
      # a picked spot may come into view only after the turn
      if self._picker.pick is None:
        self.target = None
    elif abs(track.place.x) > SHOW_FROM:
      self.target = None
    elif not self.lost:
      walls = self._walls[self.target] if track.sighting.carried < ROUGH else Walls()
      self.advice = advise(track.place, walls, wheel_deg, cp.steerRatio, cp.wheelbase)

  def _ring(self, now: float, stop: bool) -> None:
    """When the guide comes up, and when it's time to stop."""
    if now - self._shown_at >= RING_AGAIN or (stop and now - self._stop_at >= STOP_AGAIN):
      ring()
    self._shown_at = now
    if stop:
      self._stop_at = now

  @staticmethod
  def _covered() -> bool:
    return ui_state.sm["selfdriveState"].alertSize == log.SelfdriveState.AlertSize.full

  def _render(self, rect: rl.Rectangle) -> None:
    if not self.showing or self._covered():
      return
    height = PANEL_HEIGHT if self.target is not None else FORK_HEIGHT
    panel = rl.Rectangle(rect.x + rect.width - PANEL_WIDTH - MARGIN, rect.y + rect.height - height - BELOW, PANEL_WIDTH, height)
    rl.draw_rectangle_rounded(panel, 0.06, 10, rl.Color(0, 0, 0, 215))
    if self.target is None:
      self._draw_fork(panel)
      return
    self._draw_advice(panel)
    track = self._tracks.get(self.target)
    if track is not None:
      self._draw_map(rl.Rectangle(panel.x + 20, panel.y + HEAD, panel.width - 40, panel.height - HEAD - 20), track.place, self._walls[self.target])

  def draw_ground(self, rect: rl.Rectangle, transform: np.ndarray) -> None:
    """The spots, walls and stop line as if painted on the driveway. transform takes points around the car to the screen."""
    if not self.showing or self._status is None or self._covered():
      return
    now = time.monotonic()
    heights = ui_state.sm["extrinsicsCalibration"].height
    height = heights[0] if len(heights) else HEIGHT_INIT[0]

    def draw(corners: Corners, color: rl.Color, place: Place, tilt: tuple[float, float, float]) -> None:
      points = to_screen(corners, place, tilt, height, transform)
      if len(points):
        draw_polygon(rect, points, color)

    line_drawn = False
    for name, track in self._tracks.items():
      if track.lost(now) or self.target not in (None, name):
        continue
      tilt = track.sighting.tilt
      draw(spot_fill(), GROUND_FILL, track.place, tilt)
      for line in spot_lines():
        draw(line, GROUND_LINE, track.place, tilt)
      if self.target is not None:
        for line in wall_lines(self._walls[name]):
          draw(line, GROUND_WALL, track.place, tilt)
      elif name in self._status.forks and not line_drawn:
        line_drawn = True
        draw(fork_line(), COLORS.WHITE, track.place.seen_from(self._status.forks[name]), tilt)

  def draw_marks(self, transform: np.ndarray) -> None:
    """An outline around each marker: green for a saved one it reads, orange where a saved one should be, blue for a new one."""
    if self._covered():
      return
    font = gui_app.font(FontWeight.SEMI_BOLD)
    moved = self._since_look
    for mark in self._marks:
      points = (np.array(mark.corners) - (moved.x, moved.y, 0.0)) @ rot_from_euler([0.0, 0.0, moved.yaw])
      if (points[:, 0] < MARK_NEAREST).any():
        continue
      p = points @ transform.T
      if (p[:, 2] <= 0).any():
        continue
      corners = [rl.Vector2(float(x), float(y)) for x, y in p[:, :2] / p[:, 2:]]
      if not mark.saved:
        text, color = tr("{} new").format(mark.number), PATH_COLOR
      elif mark.seen:
        text, color = str(mark.number), SPOT_COLOR
      else:
        text, color = tr("{} not seen").format(mark.number), MISSING_COLOR
      for a, b in pairwise([*corners, corners[0]]):
        rl.draw_line_ex(a, b, 6, color)
      size = measure_text_cached(font, text, MARK_SIZE)
      left, top = sum(c.x for c in corners) / 4 - size.x / 2, min(c.y for c in corners) - size.y - 16
      rl.draw_rectangle_rounded(rl.Rectangle(left - 12, top - 4, size.x + 24, size.y + 8), 0.3, 8, rl.Color(0, 0, 0, 190))
      rl.draw_text_ex(font, text, rl.Vector2(left, top), MARK_SIZE, 0, color)

  def _draw_fork(self, panel: rl.Rectangle) -> None:
    assert self.fork is not None
    where, to_go = self.fork
    title, color = {Fork.STOP: (tr("Stop"), WALL_COLOR), Fork.NEAR: (tr("Pick a spot"), COLORS.WHITE), Fork.FAR: (tr("Fork ahead"), COLORS.WHITE)}[where]
    if where == Fork.STOP:
      note = tr("Then signal your spot")
    else:
      note = tr("Stop in {}").format(length_text(to_go, ui_state.is_metric)) if to_go > 0 else tr("Stop first, then signal")
    left, right = ("carport", "house") if self._house_on_right else ("house", "carport")
    self._draw_lines(panel, [(title, 64, 36, color), (note, 48, 116, COLORS.WHITE_TRANSLUCENT),
                             (tr("Signal left: {}").format(tr(LABELS[left])), 48, 210, SPOT_COLOR),
                             (tr("Signal right: {}").format(tr(LABELS[right])), 48, 275, SPOT_COLOR)])

  def _draw_advice(self, panel: rl.Rectangle) -> None:
    advice = self.advice
    label = tr(LABELS[self.target]) if self._picker.pick is not None and self.target is not None else ""
    if advice is None:
      self._draw_lines(panel, [(tr("Can't see markers"), 64, 36, COLORS.WHITE), (label or tr("Go by your own eyes"), 52, 116, COLORS.WHITE_TRANSLUCENT)])
      return
    color = {Say.STOP: SPOT_COLOR if advice.lined_up else WALL_COLOR, Say.STRAIGHT: COLORS.WHITE}.get(advice.say, PATH_COLOR)
    note, note_color = label, COLORS.WHITE_TRANSLUCENT
    if advice.wall is not None:
      side, room = advice.wall
      note, note_color = tr(ROOM[side]).format(length_text(room, ui_state.is_metric)), WALL_COLOR
    elif advice.say not in (Say.STOP, Say.BACK_UP):
      note = tr("{} to go").format(length_text(advice.to_go, ui_state.is_metric))
    size = 52
    if self.target in self._tracks and self._tracks[self.target].sighting.carried >= ROUGH:
      note, note_color, size = tr("{} to go, no markers").format(length_text(advice.to_go, ui_state.is_metric)), MISSING_COLOR, 48
    self._draw_lines(panel, [(tr(WORDS[advice.say]), 64, 36, color), (note, size, 116, note_color)])

  @staticmethod
  def _draw_lines(panel: rl.Rectangle, lines: list) -> None:
    font = gui_app.font(FontWeight.SEMI_BOLD)
    for text, size, y, color in lines:
      width = measure_text_cached(font, text, size).x
      rl.draw_text_ex(font, text, rl.Vector2(panel.x + (panel.width - width) / 2, panel.y + y), size, 0, color)

  def _draw_map(self, area: rl.Rectangle, place: Place, walls: Walls) -> None:
    """The spot stays put with its front up, and the view widens to keep the car in it."""
    corners = place.corners()
    back = min(x for x, _ in corners) - 0.5
    front = max(NOSE + min(walls.front or 1.0, 2.0), *(x for x, _ in corners)) + 0.5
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
