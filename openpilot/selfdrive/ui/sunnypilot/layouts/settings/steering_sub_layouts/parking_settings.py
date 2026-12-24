"""
The parking guide's settings: the switch, saving the spot, and the room around the parked car.
"""
import time
from collections.abc import Callable

import raylib_nb as rl

from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.lanpilot.parking.board import ask, read_status
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.system.ui.sunnypilot.widgets.list_view import LineSeparatorSP, button_item_sp, option_item_sp, toggle_item_sp
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.network import NavButton
from openpilot.system.ui.widgets.scroller_tici import Scroller

NOTE_TIME = 60.0  # s
CHECK_PERIOD = 0.5  # s
STALE = 5.0  # s

NOTES = {
  "looking": tr_noop("Looking for markers. Keep the car still..."),
  "no_markers": tr_noop("No markers found. Check that the windshield has a clear view of them."),
  "nothing_new": tr_noop("No new markers in view."),
  "no_spot": tr_noop("Save the spot first."),
  "lost": tr_noop("None of the saved markers can be read from here. Stop where a saved one and the new one are both in view."),
  "unclear": tr_noop("Found markers, but couldn't tell which way they face. Turn them a little, or move closer."),
  "moving": tr_noop("The car has to be stopped."),
  "not_calibrated": tr_noop("The comma hasn't finished calibrating. Drive a few miles first."),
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
    self._scroller = Scroller(self._initialize_items(), line_separator=False, spacing=0)

  def _initialize_items(self):
    self._guide = toggle_item_sp(
      param="ParkingGuide",
      title=lambda: tr("Parking Guide"),
      description=lambda: tr("Shows how to pull into your own parking spot, using printed markers you put up there. You do all of the " +
                             "steering, gas and braking. It can't see people, pets, cars or anything else in the way, so watch the driveway."),
    )
    self._save = button_item_sp(
      title=lambda: tr("Save This Spot"),
      button_text=lambda: tr("SAVE"),
      description=lambda: self._message or tr("Park exactly where you want to end up, with the markers in view and the car on. " +
                                              "Replaces the spot saved before. It stays on this device."),
      callback=lambda: self._ask("save"),
      enabled=lambda: self._running,
    )
    self._add = button_item_sp(
      title=lambda: tr("Add More Markers"),
      button_text=lambda: tr("ADD"),
      description=lambda: tr("For markers you can't see from the spot. Stop where a saved marker and the new one are both in view."),
      callback=lambda: self._ask("add"),
      enabled=lambda: self._running,
    )
    self._big = toggle_item_sp(
      param="ParkingBigMarkers",
      title=lambda: tr("Large Markers"),
      description=lambda: tr("On for black squares 13 inches wide, off for 6.5 inches. Don't mix sizes. " +
                             "Restart the car after changing this, then save the spot again."),
    )
    gaps = [option_item_sp(
      param=param,
      title=title,
      min_value=0,
      max_value=96,
      description=description,
      label_callback=lambda inches: tr("None") if inches == 0 else f'{inches} in',
    ) for param, title, description in (
      ("ParkingGapLeft", lambda: tr("Room on the Left"),
       lambda: tr("From the side of the parked car, not its mirror, to the wall or barrier. None if there isn't one.")),
      ("ParkingGapRight", lambda: tr("Room on the Right"),
       lambda: tr("From the side of the parked car, not its mirror, to the wall or barrier. None if there isn't one.")),
      ("ParkingGapFront", lambda: tr("Room in Front"),
       lambda: tr("From the front bumper of the parked car to the wall or barrier. None if there isn't one.")))]
    return [self._guide, LineSeparatorSP(40), self._save, self._add, self._big, LineSeparatorSP(40), *gaps]

  def _ask(self, what: str) -> None:
    ask(what, time.monotonic())
    self._message = tr(NOTES["looking"])
    self._checked_at = time.monotonic() + CHECK_PERIOD
    self._save.show_description(True)

  def _update_state(self):
    super()._update_state()
    now = time.monotonic()
    if now < self._checked_at:
      return
    self._checked_at = now + CHECK_PERIOD
    status = read_status() if ui_state.started else None
    self._running = status is not None and now - status.t < STALE and ui_state.params.get_bool("ParkingGuide")
    self._message = ""
    if status is not None and self._running and status.note and now - status.noted_at < NOTE_TIME:
      self._message = tr("Saved. Markers known: {}").format(status.saved) if status.note == "saved" else tr(NOTES.get(status.note, NOTES["failed"]))

  def _render(self, rect: rl.Rectangle):
    self._back_button.set_position(self._rect.x, self._rect.y + 20)
    self._back_button.render()
    top = self._back_button.rect.height + 40
    self._scroller.render(rl.Rectangle(rect.x, rect.y + top, rect.width, rect.height - top))

  def show_event(self):
    self._scroller.show_event()
