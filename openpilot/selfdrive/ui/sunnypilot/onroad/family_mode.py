"""
Family mode on the driving screen: a small sign once it is really on, and a message while the car still needs
something from the driver first. See lanpilot/family_mode.py.
"""
import raylib_nb as rl

from openpilot.cereal import log
from openpilot.selfdrive.ui import UI_BORDER_SIZE
from openpilot.selfdrive.ui.onroad.hud_renderer import COLORS
from openpilot.selfdrive.ui.sunnypilot.onroad.developer_ui import DeveloperUiState, get_bottom_dev_ui_offset
from openpilot.selfdrive.ui.sunnypilot.onroad.mark_prompt import FONT_SIZE, HEIGHT, PADDING, TOP
from openpilot.selfdrive.ui.sunnypilot.onroad.satellites import DEV_COLUMN_WIDTH
from openpilot.selfdrive.ui.sunnypilot.onroad.satellites import HEIGHT as SATELLITES_HEIGHT
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.lanpilot.family_mode import FamilyState
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget

MESSAGES = {
  FamilyState.RESTART: tr_noop("Factory radar still off. Park and restart the car."),
  FamilyState.CAR_FAULT: tr_noop("Car reports a cruise fault. Check the dash."),
}
WARN_COLOR = rl.Color(255, 190, 60, 255)
SIGN_HEIGHT = 76
SIGN_FONT_SIZE = 44
GAP = 16


class FamilyModeSign(Widget):
  def _render(self, rect: rl.Rectangle) -> None:
    state = ui_state.family_state
    alert = ui_state.sm["selfdriveState"].alertSize
    if state in MESSAGES and alert != log.SelfdriveState.AlertSize.full:
      self._draw_message(rect, tr(MESSAGES[state]))
    elif state == FamilyState.ON and alert == log.SelfdriveState.AlertSize.none:
      self._draw_sign(rect)

  @staticmethod
  def _draw_message(rect: rl.Rectangle, text: str) -> None:
    """In the place of the saved turns' messages, which family mode turns off."""
    font = gui_app.font(FontWeight.SEMI_BOLD)
    size = measure_text_cached(font, text, FONT_SIZE)
    width = size.x + 2 * PADDING
    x, y = rect.x + (rect.width - width) / 2, rect.y + TOP
    rl.draw_rectangle_rounded(rl.Rectangle(x, y, width, HEIGHT), 0.4, 10, rl.Color(0, 0, 0, 200))
    rl.draw_text_ex(font, text, rl.Vector2(x + PADDING, y + (HEIGHT - size.y) / 2), FONT_SIZE, 0, WARN_COLOR)

  @staticmethod
  def _draw_sign(rect: rl.Rectangle) -> None:
    """Over the satellite count."""
    font, text = gui_app.font(FontWeight.SEMI_BOLD), tr("Family mode")
    size = measure_text_cached(font, text, SIGN_FONT_SIZE)
    width = size.x + 56
    margin = UI_BORDER_SIZE + (DEV_COLUMN_WIDTH if ui_state.developer_ui == DeveloperUiState.BOTH else 0)
    x = rect.x + (margin if ui_state.sm["driverMonitoringState"].isRHD else rect.width - margin - width)
    y = rect.y + rect.height - UI_BORDER_SIZE - SATELLITES_HEIGHT - GAP - SIGN_HEIGHT - get_bottom_dev_ui_offset()
    rl.draw_rectangle_rounded(rl.Rectangle(x, y, width, SIGN_HEIGHT), 0.5, 10, COLORS.BLACK_TRANSLUCENT)
    rl.draw_text_ex(font, text, rl.Vector2(x + 28, y + (SIGN_HEIGHT - size.y) / 2), SIGN_FONT_SIZE, 0, COLORS.WHITE)
