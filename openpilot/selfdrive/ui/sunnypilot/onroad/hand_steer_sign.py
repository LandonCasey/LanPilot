"""
What the game controller is doing, while the car is slow enough for it. See lanpilot/hand_steer.py.
"""
import time

import raylib_nb as rl

from openpilot.cereal import log
from openpilot.selfdrive.ui.onroad.hud_renderer import COLORS
from openpilot.selfdrive.ui.sunnypilot.onroad.mark_prompt import FONT_SIZE, HEIGHT, PADDING, ROW, SIGNALED_COLOR, TOP
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.lanpilot.hand_steer import START_SPEED, STATE_SERVICE, State, car_speed
from openpilot.sunnypilot.lanpilot.parking.board import read_status
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget

STALE = 0.5  # s
READ_PERIOD = 0.2  # s
RECORDER_STALE = 3.0  # s without news from parkingd
SAID_FOR = 6.0  # s


def recording_text(now: float) -> str:
  """What the A button did. The parking guide records, so with it off there is nothing."""
  status = read_status()
  if status is None or now - status.t > RECORDER_STALE:
    return ""
  if status.recording == "on":
    return tr("Recording the way in: {} s").format(int(max(now - status.recording_at, 0)))
  if now - status.recording_at < SAID_FOR:
    return {"saved": tr("Recording saved"), "failed": tr("Could not save the recording")}.get(status.recording, "")
  return ""


def sign_text() -> str:
  sm = ui_state.sm
  if not sm.seen[STATE_SERVICE] or time.monotonic() - sm.recv_time[STATE_SERVICE] > STALE:
    return ""
  state = sm[STATE_SERVICE].state
  if state == State.steering:
    return tr("Controller driving") if sm[STATE_SERVICE].drivesSpeed else tr("Controller steering")
  if state == State.stopping:
    return tr("Stopping. Press the brake to take over")
  if state == State.waiting and sm[STATE_SERVICE].held:
    return tr("Right stick up to go") if sm[STATE_SERVICE].drivesSpeed else tr("Steers once the car rolls")
  if state == State.waiting:
    return tr("Pull the left trigger to steer")
  if state == State.ready and car_speed(sm["carState"]) < START_SPEED:
    return tr("Pull the left trigger to steer") if sm["selfdriveStateSP"].mads.enabled else tr("Controller: turn on steering first")
  return ""


class HandSteerSign(Widget):
  def __init__(self):
    super().__init__()
    self._read_at = 0.0
    self._recording = ""

  def _render(self, rect: rl.Rectangle) -> None:
    now = time.monotonic()
    if now >= self._read_at:
      self._read_at = now + READ_PERIOD
      self._recording = recording_text(now) if ui_state.sm.seen[STATE_SERVICE] else ""
    color = SIGNALED_COLOR if ui_state.sm[STATE_SERVICE].state == State.steering else COLORS.WHITE
    self._draw(rect, sign_text(), 2, color)  # under the saved turns and stop signs
    self._draw(rect, self._recording, 3, COLORS.WHITE)

  @staticmethod
  def _draw(rect: rl.Rectangle, text: str, row: int, color: rl.Color) -> None:
    if not text or ui_state.sm["selfdriveState"].alertSize == log.SelfdriveState.AlertSize.full:
      return
    font = gui_app.font(FontWeight.SEMI_BOLD)
    size = measure_text_cached(font, text, FONT_SIZE)
    width = size.x + 2 * PADDING
    x, y = rect.x + (rect.width - width) / 2, rect.y + TOP + row * ROW
    rl.draw_rectangle_rounded(rl.Rectangle(x, y, width, HEIGHT), 0.4, 10, rl.Color(0, 0, 0, 200))
    rl.draw_text_ex(font, text, rl.Vector2(x + PADDING, y + (HEIGHT - size.y) / 2), FONT_SIZE, 0, color)
