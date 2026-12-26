"""
How the car has moved, from its speed and the comma's gyro, to know where it is while no marker can be read.
"""
import math
import threading
from bisect import bisect_right
from collections import deque
from dataclasses import dataclass

from openpilot.sunnypilot.lanpilot.parking.guide import Place

MAX_GAP = 0.5  # s without news from the car or the gyro, after which it could be anywhere
KEEP = 5.0  # s


@dataclass(frozen=True)
class Driven:
  """The car's place on a track of its own, which starts anywhere, and the meters driven on it."""
  t: float
  track: int  # a new one after each gap: places on different tracks have nothing to do with each other
  place: Place
  distance: float


class Motion:
  def __init__(self):
    self._past: deque[Driven] = deque()
    self._lock = threading.Lock()

  def drive(self, t: float, speed: float, yaw_rate: float) -> None:
    """The car at time t. speed is negative in reverse, and yaw_rate in rad/s to the right."""
    with self._lock:
      last = self._past[-1] if self._past else Driven(-math.inf, 0, Place(0.0, 0.0, 0.0), 0.0)
      dt = t - last.t
      if dt <= 0:
        return
      if dt > MAX_GAP:
        self._past.clear()
        self._past.append(Driven(t, last.track + 1, Place(0.0, 0.0, 0.0), 0.0))
        return
      ahead = speed * dt
      # a standing car doesn't turn, whatever the gyro drifts
      turned = yaw_rate * dt if ahead else 0.0
      self._past.append(Driven(t, last.track, last.place.turn(ahead, turned), last.distance + abs(ahead)))
      while t - self._past[0].t > KEEP:
        self._past.popleft()

  def at(self, t: float) -> Driven | None:
    """The nearest moment known to t, or None if there is none close enough."""
    with self._lock:
      if not self._past:
        return None
      i = bisect_right(self._past, t, key=lambda d: d.t)
      near = min((self._past[j] for j in (i - 1, i) if 0 <= j < len(self._past)), key=lambda d: abs(d.t - t))
      return near if abs(near.t - t) <= MAX_GAP else None
