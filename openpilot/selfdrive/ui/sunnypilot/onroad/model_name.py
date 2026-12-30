"""
The driving model's short name in the top right corner of the driving screen, beside the Set Speed Assist button when
that shows. The name is the home screen's (home_model.py): whatever drives now, so it changes when the Jetson's model
takes over or drops out.
"""
import raylib_nb as rl

from openpilot.selfdrive.ui import UI_BORDER_SIZE
from openpilot.selfdrive.ui.onroad.hud_renderer import COLORS
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight, TextAlignment, gui_app
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import gui_label

HEIGHT = 76
FONT_SIZE = 44
PADDING = 28
GAP = 20
MAX_WIDTH = 460  # clear of the speed, also with the sidebar open


def model_name_rect(rect: rl.Rectangle, text_width: float, button_size: int) -> rl.Rectangle:
  """`button_size` is the Set Speed Assist button's, 0 while it is hidden."""
  width = min(text_width + 2 * PADDING, MAX_WIDTH)
  right, y = rect.x + rect.width - UI_BORDER_SIZE, rect.y + UI_BORDER_SIZE
  if button_size:
    right -= button_size + GAP
    y += (button_size - HEIGHT) / 2
  return rl.Rectangle(right - width, y, width, HEIGHT)


class ModelNameSign(Widget):
  def __init__(self):
    super().__init__()
    self.button_size = 0

  def _render(self, rect: rl.Rectangle) -> None:
    name = ui_state.home_model_name
    if not name:
      return
    text_width = measure_text_cached(gui_app.font(FontWeight.SEMI_BOLD), name, FONT_SIZE).x
    box = model_name_rect(rect, text_width, self.button_size)
    rl.draw_rectangle_rounded(box, 0.5, 10, COLORS.BLACK_TRANSLUCENT)
    # a little wider than the text needs, so only a name too long for the box is cut short
    text_box = rl.Rectangle(box.x + PADDING / 2, box.y, box.width - PADDING, box.height)
    gui_label(text_box, name, FONT_SIZE, COLORS.WHITE, font_weight=FontWeight.SEMI_BOLD, alignment=TextAlignment.CENTER)
