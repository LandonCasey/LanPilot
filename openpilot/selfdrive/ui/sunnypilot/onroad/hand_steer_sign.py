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
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget

STALE = 0.5  # s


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
  def _render(self, rect: rl.Rectangle) -> None:
    text = sign_text()
    if not text or ui_state.sm["selfdriveState"].alertSize == log.SelfdriveState.AlertSize.full:
      return
    font = gui_app.font(FontWeight.SEMI_BOLD)
    size = measure_text_cached(font, text, FONT_SIZE)
    width = size.x + 2 * PADDING
    x, y = rect.x + (rect.width - width) / 2, rect.y + TOP + 2 * ROW  # under the saved turns and stop signs
    rl.draw_rectangle_rounded(rl.Rectangle(x, y, width, HEIGHT), 0.4, 10, rl.Color(0, 0, 0, 200))
    color = SIGNALED_COLOR if ui_state.sm[STATE_SERVICE].state == State.steering else COLORS.WHITE
    rl.draw_text_ex(font, text, rl.Vector2(x + PADDING, y + (HEIGHT - size.y) / 2), FONT_SIZE, 0, color)
