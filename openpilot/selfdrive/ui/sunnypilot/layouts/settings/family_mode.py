"""
The family mode switch, first on the Toggles panel, with what it is doing right now. See lanpilot/family_mode.py.
"""
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.lanpilot import family_mode
from openpilot.sunnypilot.lanpilot.family_mode import FamilyState
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.system.ui.sunnypilot.lib.styles import style
from openpilot.system.ui.sunnypilot.widgets.list_view import toggle_item_sp

DESCRIPTION = tr_noop(
  "Drives with zoompilot's own features only. Turns off alpha longitudinal and what LanPilot added: Slow Without Asking, " +
  "Slow for My Turns, Ask to Pass, the parking guide, game controller steering, marked speeds, school zones, and turn and stop sign messages. " +
  "The car's own cruise and front radar take over. " +
  "Everything else stays as you set it, and drives are still saved. Your settings come back when you turn it off.")

STATUS = {
  FamilyState.OFF: "",
  FamilyState.READY: tr_noop("set for the next drive"),
  FamilyState.ON: tr_noop("on"),
  FamilyState.RESTART: tr_noop("restart the car"),
  FamilyState.CAR_FAULT: tr_noop("cruise fault"),
}
ADVICE = {
  FamilyState.RESTART: tr_noop("The factory front radar is still off. Park, turn the car off, then on again."),
  FamilyState.CAR_FAULT: tr_noop("The car reports a cruise fault. Check the dash. Turning the car off and on may clear it."),
}
WARN_COLOR = style.YELLOW


class FamilyModeToggle:
  """Not a panel: TogglesLayout lists `item`."""
  def __init__(self):
    self.item = toggle_item_sp(
      title=lambda: tr("Family Mode"),
      description=self._description,
      initial_state=ui_state.params.get_bool(family_mode.KEY),
      # the UI's params pass does the rest, within a fifth of a second
      callback=lambda on: ui_state.params.put_bool(family_mode.KEY, on, block=True),
      enabled=lambda: not ui_state.engaged)
    self.item.set_right_value(self._status)

  def show(self) -> None:
    self.item.action_item.set_state(ui_state.params.get_bool(family_mode.KEY))
    self.item.show_description(True)

  def _status(self) -> str:
    state = ui_state.family_state
    self.item._right_value_color = style.GREEN if state == FamilyState.ON else WARN_COLOR if state in ADVICE else style.ITEM_TEXT_VALUE_COLOR
    return tr(STATUS[state]) if STATUS[state] else ""

  @staticmethod
  def _description() -> str:
    advice = ADVICE.get(ui_state.family_state)
    return (f"<b>{tr(advice)}</b><br><br>" if advice else "") + tr(DESCRIPTION)
