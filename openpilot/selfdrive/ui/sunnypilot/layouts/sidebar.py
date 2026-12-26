"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import math

import raylib_nb as rl
from dataclasses import dataclass
from openpilot.cereal import log
from openpilot.selfdrive.ui.ui_state import ui_state, ChestnutState
from openpilot.sunnypilot.lanpilot.link_status import last_contact, read_status
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.multilang import tr, tr_noop


METRIC_HEIGHT = 126
METRIC_MARGIN = 30
METRIC_START_Y = 300
HOME_BTN = rl.Rectangle(60, 860, 180, 180)

CHESTNUT_ICON_WIDTH = 180
CHESTNUT_ICON_HEIGHT = 133


# Color scheme
class Colors:
  WHITE = rl.WHITE
  WHITE_DIM = rl.Color(255, 255, 255, 85)
  GRAY = rl.Color(84, 84, 84, 255)

  # Status colors
  GOOD = rl.WHITE
  WARNING = rl.Color(218, 202, 37, 255)
  DANGER = rl.Color(201, 34, 49, 255)
  PROGRESS = rl.Color(0, 134, 233, 255)
  DISABLED = rl.Color(128, 128, 128, 255)

  # UI elements
  METRIC_BORDER = rl.Color(255, 255, 255, 85)
  BUTTON_NORMAL = rl.WHITE
  BUTTON_PRESSED = rl.Color(255, 255, 255, 166)


LANLINK_COLORS = {
  tr_noop("ONLINE"): Colors.GOOD,
  tr_noop("SENDING"): Colors.PROGRESS,
  "DOWNLOADING": Colors.PROGRESS,
  tr_noop("OFFLINE"): Colors.WARNING,
  tr_noop("NO KEY"): Colors.WARNING,
  tr_noop("ERROR"): Colors.DANGER,
  tr_noop("PAUSED"): Colors.DISABLED,
  tr_noop("OFF"): Colors.DISABLED,
}


@dataclass(slots=True)
class MetricData:
  label: str
  value: str
  color: rl.Color

  def update(self, label: str, value: str, color: rl.Color):
    self.label = label
    self.value = value
    self.color = color


class SidebarSP:
  def __init__(self):
    self._lanlink_status = MetricData(tr_noop("LANLINK"), tr_noop("OFFLINE"), Colors.WARNING)
    self._chestnut_green_img = gui_app.texture("icons_mici/chestnut_green.png", CHESTNUT_ICON_WIDTH, CHESTNUT_ICON_HEIGHT)
    self._chestnut_default_img = gui_app.texture("icons_mici/chestnut.png", CHESTNUT_ICON_WIDTH, CHESTNUT_ICON_HEIGHT)
    self._chestnut_orange_img = gui_app.texture("icons_mici/chestnut_orange.png", CHESTNUT_ICON_WIDTH, CHESTNUT_ICON_HEIGHT)

  def _update_lanlink_status(self, device_state):
    status = read_status(ui_state.params.get_bool("RouteRecorder"), ui_state.params.get_bool("RouteLive"), ui_state.started,
                         device_state.networkType != log.DeviceState.NetworkType.none)
    color = LANLINK_COLORS[status]
    if status == "ONLINE":  # say when it last checked
      minutes = int((last_contact() or 0.) // 60)
      status = tr("{} MIN AGO").format(minutes) if minutes else tr_noop("JUST NOW")
    elif status == "DOWNLOADING":  # that word is wider than the box
      status = tr_noop("LOADING")
    self._lanlink_status.update(tr_noop("LANLINK"), status, color)

  def _get_home_icon(self, default_img: rl.Texture) -> tuple[rl.Texture, rl.Vector2, float]:
    default_pos = rl.Vector2(HOME_BTN.x, HOME_BTN.y)
    state = ui_state.chestnut_state
    if state == ChestnutState.DISCONNECTED:
      return default_img, default_pos, 1.0

    if state == ChestnutState.LOADING:
      icon = self._chestnut_default_img
      opacity = 0.35 + 0.65 * (0.5 - 0.5 * math.cos(rl.get_time() * 6.0))
    elif state == ChestnutState.WAITING:
      # ready, and only a swap window away. Steady rather than the loading
      # pulse, dim rather than the solid green of a model that is driving
      icon, opacity = self._chestnut_green_img, 0.5
    elif state in (ChestnutState.UNCOMPILED, ChestnutState.FAILED):
      icon, opacity = self._chestnut_orange_img, 1.0
    else:
      icon, opacity = self._chestnut_green_img, 1.0

    x = HOME_BTN.x + (HOME_BTN.width - icon.width) / 2
    y = HOME_BTN.y + (HOME_BTN.height - icon.height) / 2
    return icon, rl.Vector2(x, y), opacity

  def _draw_metrics_w_lanlink(self, rect: rl.Rectangle, _temp, _panda, _connect):
    metrics = [_temp, _panda, _connect, self._lanlink_status]
    start_y = int(rect.y) + METRIC_START_Y
    available_height = max(0, int(HOME_BTN.y) - METRIC_MARGIN - METRIC_HEIGHT - start_y)
    spacing = available_height / max(1, len(metrics) - 1)

    return metrics, start_y, spacing
