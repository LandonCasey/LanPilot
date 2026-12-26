"""
The parking guide's settings: the switch, saving the spot, and the room around the parked car.
"""
import time
from collections.abc import Callable

import raylib_nb as rl

from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.lanpilot.parking.board import ask, read_status
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.system.ui.sunnypilot.widgets.list_view import LineSeparatorSP, ListItemSP, button_item_sp, option_item_sp, toggle_item_sp
from openpilot.system.ui.widgets import DialogResult, Widget
from openpilot.system.ui.widgets.confirm_dialog import ConfirmDialog
from openpilot.system.ui.widgets.network import NavButton
from openpilot.system.ui.widgets.scroller_tici import Scroller

NOTE_TIME = 20.0  # s
CHECK_PERIOD = 0.5  # s
STALE = 5.0  # s

NOTES = {  # one line each
  "looking": tr_noop("Looking for markers. Keep the car still."),
  "saved": tr_noop("Saved."),
  "saved_fork": tr_noop("Stop point saved."),
  "removed": tr_noop("Removed."),
  "no_markers": tr_noop("No markers found."),
  "nothing_new": tr_noop("No new markers in view."),
  "no_spot": tr_noop("Save a spot first."),
  "lost": tr_noop("Can't read any saved marker from here."),
  "unclear": tr_noop("Can't tell how the markers face. Move closer."),
  "moving": tr_noop("The car has to be stopped."),
  "not_calibrated": tr_noop("The comma isn't calibrated yet. Drive a few miles."),
  "failed": tr_noop("That didn't work. Try again."),
}


class ParkingSettingsLayout(Widget):
  def __init__(self, back_btn_callback: Callable):
    super().__init__()
    self._back_button = NavButton(tr("Back"))
    self._back_button.set_click_callback(back_btn_callback)
    self._checked_at = 0.0
    self._running = False
    self._message = ""
    self._saved: dict[str, int] = {}
    self._has_fork = False
    self._scroller = Scroller(self._initialize_items(), line_separator=False, spacing=0)

  def _initialize_items(self):
    self._guide = toggle_item_sp(
      param="ParkingGuide",
      title=lambda: tr("Parking Guide"),
      description=lambda: tr("Shows how to pull into your own parking spot, using printed markers you put up there. You do all of the " +
                             "steering, gas and braking. It can't see people, pets, cars or anything else in the way, so watch the driveway."),
    )
    self._result = ListItemSP(title=lambda: self._message or self._summary())
    buttons = [button_item_sp(
      title=title,
      button_text=text,
      description=description,
      callback=lambda what=what: self._ask(what),
      enabled=lambda: self._running,
    ) for what, title, text, description in (
      ("carport", lambda: tr("Carport Spot"), lambda: tr("SAVE"),
       lambda: tr("Park in the carport exactly where you want to end up, with its markers in view and the car on. " +
                  "Replaces the one saved before. It stays on this device. If you have only one spot, save it here.")),
      ("house", lambda: tr("Spot by the House"), lambda: tr("SAVE"),
       lambda: tr("The same, parked beside the house. Give it its own markers, with numbers the carport doesn't use.")),
      ("fork", lambda: tr("Stop Point"), lambda: tr("SAVE"),
       lambda: tr("Stop just before the two ways split, facing the way you drive in, where you can see markers of either spot. " +
                  "Save it after both spots, and again after saving a spot again.")),
      ("add", lambda: tr("Add More Markers"), lambda: tr("ADD"),
       lambda: tr("For markers you can't see from a spot. Stop where a saved marker and the new one are both in view.")))]
    for name, title in (("carport", lambda: tr("Remove Carport Spot")), ("house", lambda: tr("Remove Spot by the House"))):
      item = button_item_sp(
        title=title,
        button_text=lambda: tr("REMOVE"),
        description=lambda: tr("Forgets this spot and its stop point. Your other spot stays."),
        callback=lambda name=name, title=title: self._confirm_removal(name, title()),
        enabled=lambda: self._running,
      )
      item.set_visible(lambda name=name: self._running and name in self._saved)
      buttons.append(item)
    self._side = toggle_item_sp(
      param="ParkingHouseOnRight",
      title=lambda: tr("House Is to the Right"),
      description=lambda: tr("Which turn signal picks the spot by the house at the stop point. The other one picks the carport."),
    )
    self._big = toggle_item_sp(
      param="ParkingBigMarkers",
      title=lambda: tr("Large Markers"),
      description=lambda: tr("On for black squares 13 inches wide, off for 6.5 inches. Don't mix sizes. " +
                             "Restart the car after changing this, then save the spots again."),
    )

    def side_text() -> str:
      return tr("From the side of the parked car, not its mirror, to the wall or barrier. None if there isn't one.")

    def front_text() -> str:
      return tr("From the front bumper of the parked car to the wall or barrier. None if there isn't one.")

    gaps = [option_item_sp(
      param=param,
      title=title,
      min_value=0,
      max_value=96,
      description=description,
      label_callback=lambda inches: tr("None") if inches == 0 else f'{inches} in',
    ) for param, title, description in (
      ("ParkingGapLeft", lambda: tr("Carport: Room on the Left"), side_text),
      ("ParkingGapRight", lambda: tr("Carport: Room on the Right"), side_text),
      ("ParkingGapFront", lambda: tr("Carport: Room in Front"), front_text),
      ("ParkingHouseGapLeft", lambda: tr("By the House: Room on the Left"), side_text),
      ("ParkingHouseGapRight", lambda: tr("By the House: Room on the Right"), side_text),
      ("ParkingHouseGapFront", lambda: tr("By the House: Room in Front"), front_text))]
    return [self._guide, LineSeparatorSP(40), self._result, *buttons, LineSeparatorSP(40), self._side, self._big, LineSeparatorSP(40), *gaps]

  def _summary(self) -> str:
    if not self._running:
      return tr("Turn on the guide and the car to save spots.")
    names = {"carport": tr("Carport"), "house": tr("By the house")}
    known = [tr("{} (markers: {})").format(names[name], count) for name, count in self._saved.items() if name in names]
    if self._has_fork:
      known.append(tr("Stop point"))
    return tr("Saved: {}").format(", ".join(known) or tr("nothing yet"))

  def _confirm_removal(self, name: str, title: str) -> None:
    def done(result: DialogResult) -> None:
      if result == DialogResult.CONFIRM:
        self._ask(f"remove_{name}")

    gui_app.push_widget(ConfirmDialog(title + "?", tr("Remove"), callback=done))

  def _ask(self, what: str) -> None:
    ask(what, time.monotonic())
    self._message = tr(NOTES["looking"])
    self._checked_at = time.monotonic() + CHECK_PERIOD

  def _update_state(self):
    super()._update_state()
    now = time.monotonic()
    if now < self._checked_at:
      return
    self._checked_at = now + CHECK_PERIOD
    status = read_status() if ui_state.started else None
    self._running = status is not None and now - status.t < STALE and ui_state.params.get_bool("ParkingGuide")
    if status is not None:
      self._saved, self._has_fork = status.saved, bool(status.forks)
    self._message = ""
    if status is not None and self._running and status.note and now - status.noted_at < NOTE_TIME:
      self._message = tr(NOTES.get(status.note, NOTES["failed"]))

  def _render(self, rect: rl.Rectangle):
    self._back_button.set_position(self._rect.x, self._rect.y + 20)
    self._back_button.render()
    top = self._back_button.rect.height + 40
    self._scroller.render(rl.Rectangle(rect.x, rect.y + top, rect.width, rect.height - top))

  def show_event(self):
    self._scroller.show_event()
