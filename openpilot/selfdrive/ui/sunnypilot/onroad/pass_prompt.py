"""
Asks about passing a slower car, on fast roads. Off by default.
The lane change itself is the usual one: it starts with the driver's turn signal, by the driver's lane change settings.
"""
import time

import raylib_nb as rl

from opendbc.sunnypilot.car.interfaces import has_bsm
from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.selfdrive.ui.onroad.hud_renderer import COLORS
from openpilot.selfdrive.ui.sunnypilot.onroad.mark_prompt import Icon, draw_prompt
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.lanpilot.chime import ring
from openpilot.sunnypilot.lanpilot.passing import PassAdvisor, Traffic
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.widgets import Widget

READ_PARAM = 2.0  # s
UNSET_KPH = 250  # the set speed reads 255 when there is none


def speed_limit(sm) -> float:
  """What speed assist uses, or else the car's or the map's own. 0 if none is known."""
  resolver = sm["longitudinalPlanSP"].speedLimit.resolver
  if sm.valid["longitudinalPlanSP"] and resolver.speedLimitValid:
    return resolver.speedLimit
  if sm.valid["carStateSP"] and sm["carStateSP"].speedLimit > 0:
    return sm["carStateSP"].speedLimit
  map_data = sm["liveMapDataSP"]
  return map_data.speedLimit if sm.valid["liveMapDataSP"] and map_data.speedLimitValid else 0.


def read_traffic(sm) -> Traffic:
  cs, lead = sm["carState"], sm["radarState"].leadOne
  lines = sm["modelV2"].laneLineProbs
  return Traffic(
    speed=cs.vEgo,
    set_speed=cs.vCruiseCluster * CV.KPH_TO_MS if sm["selfdriveState"].enabled and cs.vCruiseCluster < UNSET_KPH else 0.,
    limit=speed_limit(sm),
    steering=sm["carControl"].latActive,
    lead_distance=lead.dRel if lead.present and sm.valid["radarState"] else None,
    lead_speed=lead.vLead,
    far_left_line=lines[0] if len(lines) == 4 else 0.,
    left_blind_spot=cs.leftBlindspot,
    signaling=cs.leftBlinker or cs.rightBlinker,
  )


class PassPrompt(Widget):
  def __init__(self):
    super().__init__()
    self._advisor = PassAdvisor()
    self._enabled = False
    self._read_at = 0.0
    self.showing = False
    self.may_show = True  # False while a saved turn or stop sign has the place on the screen

  def _update_state(self) -> None:
    now = time.monotonic()
    if now >= self._read_at:
      self._read_at = now + READ_PARAM
      self._enabled = ui_state.params.get_bool("PassPrompt") and ui_state.CP is not None and has_bsm(ui_state.CP, ui_state.CP_SP)
    if not self._enabled:
      self.showing = False
      return
    sm = ui_state.sm
    no_alert = sm["selfdriveState"].alertSize == log.SelfdriveState.AlertSize.none
    showed = self.showing
    self.showing = self._advisor.update(now, read_traffic(sm), may_show=self.may_show and no_alert)
    if self.showing and not showed:
      ring()

  def _render(self, rect: rl.Rectangle) -> None:
    if self.showing:
      draw_prompt(rect, Icon.LEFT, tr("Pass?"), tr("Look, then signal left"), COLORS.WHITE)
