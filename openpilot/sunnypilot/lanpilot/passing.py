"""
When to ask the driver about passing a slower car. It only asks: the driver looks, and the driver signals.

It cannot tell a passing lane from an oncoming one, or see a car coming up from behind.
"""
from dataclasses import dataclass

from openpilot.common.constants import CV

MIN_LIMIT = 59.5 * CV.MPH_TO_MS  # a 60 mph limit, however it was rounded
MIN_SPEED = 45 * CV.MPH_TO_MS  # slower than this on such a road is traffic
SLOWER_BY = 5 * CV.MPH_TO_MS  # under the set speed
FOLLOW_TIME = 4.0  # s behind the car that still counts as following it
STUCK_TIME = 20.0  # s
FORGIVE_TIME = 2.0  # s a lead or a speed may flicker
SHOW_TIME = 5.0  # s
FREE_TIME = 10.0  # s of not being stuck before it may ask again
LINE_PROB = 0.5  # the far line of a lane on the left


@dataclass(frozen=True)
class Traffic:
  speed: float  # m/s, as all speeds here
  set_speed: float  # 0 without cruise
  limit: float  # 0 if unknown
  steering: bool  # the comma is steering, so the signal would change lanes
  lead_distance: float | None  # m, None with nobody ahead
  lead_speed: float
  far_left_line: float  # the model's probability of a line beyond the lane to the left
  left_blind_spot: bool
  signaling: bool


def is_stuck(t: Traffic) -> bool:
  return (t.steering and t.limit >= MIN_LIMIT and t.speed >= MIN_SPEED and t.lead_distance is not None
          and t.lead_distance < t.speed * FOLLOW_TIME and max(t.speed, t.lead_speed) <= t.set_speed - SLOWER_BY)


class PassAdvisor:
  """Asks once, for a few seconds, then stays quiet until the car has been free of slow traffic for a while."""

  def __init__(self):
    self._last: float | None = None
    self._stuck = 0.0  # s
    self._free = 0.0  # s
    self._asked_at: float | None = None
    self.showing = False

  def update(self, now: float, traffic: Traffic, may_show: bool = True) -> bool:
    """True while the question is up. may_show is False while something else has its place on the screen."""
    passed = min(now - self._last, 1.0) if self._last is not None else 0.0
    self._last = now
    if is_stuck(traffic):
      self._stuck += passed
      self._free = 0.0
    else:
      self._free += passed
      if self._free > FORGIVE_TIME:
        self._stuck = 0.0
      if self._free > FREE_TIME:
        self._asked_at = None

    room = traffic.far_left_line > LINE_PROB and not traffic.left_blind_spot and not traffic.signaling
    if self._asked_at is None:
      if self._stuck >= STUCK_TIME and self._free == 0.0 and room and may_show:
        self._asked_at = now
        self.showing = True
    elif self.showing:
      # once it goes, it stays gone
      self.showing = now - self._asked_at < SHOW_TIME and room and may_show and self._free <= FORGIVE_TIME
    return self.showing
