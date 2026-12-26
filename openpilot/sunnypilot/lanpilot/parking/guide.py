"""
What to tell the driver on the way into the saved spot. It only advises: nothing here reaches the car.

Positions are of the comma in the car, as in pose.py. The car's own measurements are the Elantra's, and
where the comma sits in it is an estimate; both cancel out in the spot itself, because it was saved from the same place.
"""
import math
from dataclasses import dataclass
from enum import Enum

# m, a 2021-23 Hyundai Elantra
LENGTH, WIDTH = 4.68, 1.83
NOSE = 1.75  # comma to front bumper
REAR_AXLE = 1.86  # comma to rear axle

TIGHTEST = 0.18  # 1/m, the car's smallest turning circle at the rear axle
ARRIVED = 0.10  # m
TOO_FAR = 0.25  # m past the spot
CLOSE_TO_WALL = 0.30  # m
WALLS_FROM = 6.0  # m to go; the walls are only known to be there beside the spot
PICK_FROM = 6.0  # m before the fork; a signal from turning in off the street must not pick
STOP_WARNING = 0.3  # m before the fork
STEP, MAX_STEPS = 0.2, 200  # m of driving tried out, up to 40 m
END_SIDE, END_ANGLE = 0.30, math.radians(6.0)  # how far off the spot is still in it
GOOD_SIDE, GOOD_ANGLE = 0.15, math.radians(3.0)
WHEEL_HOLD = 20.0  # deg of steering wheel not worth mentioning
WHEEL_HOLD_LINED_UP = 60.0  # the same with the car already lined up, so it does not nag about an inch


@dataclass(frozen=True)
class Place:
  """The comma's place on the ground."""
  x: float
  y: float  # right
  yaw: float  # right

  def at(self, ahead: float, right: float) -> tuple[float, float]:
    """A point on the car, from the comma."""
    c, s = math.cos(self.yaw), math.sin(self.yaw)
    return self.x + ahead * c - right * s, self.y + ahead * s + right * c

  def seen_from(self, other: "Place") -> "Place":
    """This place with the other one as the origin."""
    dx, dy, c, s = self.x - other.x, self.y - other.y, math.cos(other.yaw), math.sin(other.yaw)
    return Place(dx * c + dy * s, dy * c - dx * s, self.yaw - other.yaw)

  def corners(self) -> list[tuple[float, float]]:
    side = WIDTH / 2
    return [self.at(NOSE, -side), self.at(NOSE, side), self.at(NOSE - LENGTH, side), self.at(NOSE - LENGTH, -side)]

  def move(self, distance: float, curvature: float) -> "Place":
    """Drive an arc, curving right for a positive curvature."""
    return self.turn(distance, distance * curvature)

  def turn(self, distance: float, angle: float) -> "Place":
    """Drive an arc, turning right by a positive angle. The rear axle is what follows it."""
    x, y = self.at(-REAR_AXLE, 0.0)
    middle = self.yaw + angle / 2
    x, y, yaw = x + distance * math.cos(middle), y + distance * math.sin(middle), self.yaw + angle
    return Place(x + REAR_AXLE * math.cos(yaw), y + REAR_AXLE * math.sin(yaw), yaw)


@dataclass(frozen=True)
class Walls:
  """Free space beside and ahead of the parked car, as the owner measured it. None where there is nothing."""
  left: float | None = None
  right: float | None = None
  front: float | None = None

  def nearest(self, place: Place) -> tuple[str, float] | None:
    """The wall the car's outline is closest to, and how close. Only as good as the measurements and the markers."""
    corners = place.corners()
    room = []
    if self.left is not None:
      room.append(("left", min(y for _, y in corners) + WIDTH / 2 + self.left))
    if self.right is not None:
      room.append(("right", WIDTH / 2 + self.right - max(y for _, y in corners)))
    if self.front is not None:
      room.append(("front", NOSE + self.front - max(x for x, _ in corners)))
    return min(room, key=lambda r: r[1], default=None)


class Picker:
  """Which spot the driver wants, by the turn signal. Only a signal switched on at the fork counts, and the other way changes it."""

  def __init__(self):
    self.pick: str | None = None
    self._was = (False, False)

  def update(self, left: bool, right: bool, listening: bool, house_on_right: bool) -> None:
    signal, before = (left, right), self._was
    self._was = signal
    if listening and signal != before and left != right:  # both at once are the hazard lights
      self.pick = "house" if right == house_on_right else "carport"

  def reset(self) -> None:
    self.pick = None


class Say(Enum):
  STRAIGHT = 0
  LEFT = 1
  RIGHT = 2
  STOP = 3
  BACK_UP = 4  # rolled past the spot
  TRY_AGAIN = 5  # can't be steered into the spot from here


@dataclass(frozen=True)
class Advice:
  say: Say
  to_go: float  # m
  lined_up: bool
  wall: tuple[str, float] | None  # a wall that is close


def wheel_to_curvature(wheel_deg: float, steer_ratio: float, wheelbase: float) -> float:
  """Curving right is positive here; openpilot's steering angle is positive to the left."""
  return -math.tan(math.radians(wheel_deg) / steer_ratio) / wheelbase


def curvature_to_wheel(curvature: float, steer_ratio: float, wheelbase: float) -> float:
  return -math.degrees(math.atan(curvature * wheelbase)) * steer_ratio


def path_curvature(place: Place) -> float:
  """The arc from the rear axle to a point farther along the spot's center line, as tight as the car can turn at most."""
  _, y = place.at(-REAR_AXLE, 0.0)
  dx, dy = max(2.0, min(0.6 * -place.x, 5.0)), -y
  right = -math.sin(place.yaw) * dx + math.cos(place.yaw) * dy
  return min(max(2 * right / (dx * dx + dy * dy), -TIGHTEST), TIGHTEST)


def can_reach(place: Place) -> bool:
  """Whether driving forward this way still ends up in the spot."""
  for _ in range(MAX_STEPS):
    if place.x > -ARRIVED:
      return abs(place.y) < END_SIDE and abs(place.yaw) < END_ANGLE
    place = place.move(STEP, path_curvature(place))
  return False


class Fork(Enum):
  """Where the car is at the fork between the spots."""
  FAR = 0
  NEAR = 1  # the turn signal picks from here on
  STOP = 2


def at_fork(place: Place, fork: Place) -> tuple[Fork, float]:
  """And the meters to the stop point, along the way the car faced when it was saved."""
  to_go = -place.seen_from(fork).x
  return (Fork.STOP if to_go < STOP_WARNING else Fork.NEAR if to_go < PICK_FROM else Fork.FAR), to_go


def advise(place: Place, walls: Walls, wheel_deg: float, steer_ratio: float, wheelbase: float) -> Advice:
  to_go = -place.x
  lined_up = abs(place.y) < GOOD_SIDE and abs(place.yaw) < GOOD_ANGLE
  nearest = walls.nearest(place) if to_go < WALLS_FROM else None
  wall = nearest if nearest is not None and nearest[1] < CLOSE_TO_WALL else None

  if nearest is not None and nearest[1] <= 0.05:
    say = Say.STOP
  elif to_go < -TOO_FAR:
    say = Say.BACK_UP
  elif to_go < ARRIVED:
    say = Say.STOP
  else:
    curvature = path_curvature(place)
    turn = curvature_to_wheel(curvature, steer_ratio, wheelbase) - wheel_deg  # positive is more to the left
    if not can_reach(place):
      say = Say.TRY_AGAIN
    elif abs(turn) <= (WHEEL_HOLD_LINED_UP if lined_up else WHEEL_HOLD):
      say = Say.STRAIGHT
    else:
      say = Say.LEFT if turn > 0 else Say.RIGHT
  return Advice(say, to_go, lined_up, wall)
