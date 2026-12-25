"""
Driving with a game controller, from the driver's seat, at low speed: the left stick steers, and with openpilot's
cruise on, the right stick works gas and brakes. Otherwise the driver works the pedals. How fast is a setting, from a
crawl to 15 mph. No setting allows it above MAX_SPEED.

It takes the steering over from lane keeping when the driver first pulls both of the controller's triggers, and gives it back
only through a full disengage. So nothing steers by itself after it ends: not at the speed limit, not when the
controller is unplugged.

controlsd decides (HandSteer). card, which sends the commands to the car, checks the speed once more against the wheel
speeds it has just read (guard). The panda can't tell these commands from openpilot's own, so it does not know the limit.

Gas and brakes need alpha longitudinal, and cruise turned on after the controller has taken the steering. The right
stick is the speed: up goes, the middle is a stop, down stops harder. Without both triggers, or the controller,
the car is stopped and held until the driver brakes, which turns cruise off as always. openpilot's own planner, and its set
speed with it, never gets gas and brakes back from it: only cruise turned off ends it.
"""
import math

import numpy as np

import openpilot.cereal.messaging as messaging
from openpilot.cereal import custom, log
from opendbc.car.structs import car
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_CTRL

PAD_SERVICE = "testJoystick"
STATE_SERVICE = "customReserved18"
State = custom.CustomReserved18.State
OpenpilotState = log.SelfdriveState.OpenpilotState
EventName = log.OnroadEvent.EventName

MAX_SPEED = 16.0 * CV.MPH_TO_MS  # never above this, whatever the setting
# the setting: how fast it goes with the right stick all the way up, and where it ends, also with the driver on the pedals
TOP_SPEEDS = tuple(mph * CV.MPH_TO_MS for mph in (2.5, 5.0, 7.5, 10.0, 15.0))
END_SPEEDS = tuple(mph * CV.MPH_TO_MS for mph in (3.7, 6.2, 8.7, 10.7, 15.7))  # so that the steering is out before MAX_SPEED
SPEED_PARAM = "GameControllerSpeed"  # an index into these
START_SPEED = 3.0 * CV.MPH_TO_MS
SLOWEST = 0.4  # m/s; the wheel speeds can't tell less from standing
STOPPED = 0.3  # m/s
GAS = (0.5, 0.8, 0.8, 0.8, 1.0)  # m/s^2 at most, by setting
# m/s^2, at the lowest END_SPEEDS and below, at 10 and at 15 mph: the way to a stop grows with the square of the speed
BRAKE_SPEEDS = (END_SPEEDS[0], TOP_SPEEDS[3], TOP_SPEEDS[4])
BRAKE = (1.0, 1.5, 2.0)  # stick in the middle
FULL_BRAKE = (2.0, 3.0, 3.5)  # stick all the way down
LET_GO_BRAKE = (1.5, 2.5, 3.0)  # triggers released, or the controller lost
# a stop that takes longer than these is on a steep hill, and brakes harder and harder
SLOW_STOP, SLOW_LET_GO_STOP = 6.0, 3.0  # s
HARDER = 0.5  # m/s^2 per s
HARDEST = 3.5
END_OF_STOP = 0.4  # at least, so that a stop doesn't drag on
GAIN = 1.0  # m/s^2 per m/s
GAIN_TOO_FAST = 2.0  # downhill
JERK_UP, JERK_DOWN = 1.0, 5.0  # m/s^3

# Sideways, m/s^2. The wheel all the way over would be over 4 at 10 mph, and 10 at 15. Never reached below 6 mph.
TURN_EASE, TURN_LIMIT = 1.5, 2.5  # torque that tightens the turn fades out from one to the other
TURN_LEAD = 0.5  # s that the wheel is taken to go on turning: the car lets torque out that slowly
RATE_FILTER = 0.1  # s
TURN_SLOWDOWN = 2.0  # the right stick goes no faster than this

MAX_AGE = 10  # frames at 100 Hz that a message may be old


def car_speed(CS) -> float:
  """The faster of the filtered speed and the wheels' own."""
  return max(abs(CS.vEgo), abs(CS.vEgoRaw))


def is_fresh(sm, service: str) -> bool:
  return sm.recv_frame[service] > 0 and sm.frame - sm.recv_frame[service] <= MAX_AGE


def speed_step(setting) -> int:
  """What is on file may be anything. The slowest then."""
  return setting if setting in range(len(TOP_SPEEDS)) else 0


class HandSteer:
  """In controlsd, once a frame."""

  def __init__(self, CP):
    self._torque_car = CP.steerControlType == car.CarParams.SteerControlType.torque
    self._long_car = CP.openpilotLongitudinalControl
    self.allowed = False  # the setting
    self.wanted_step = 0  # the other one, taken over when it next begins
    self._step = 0
    self.state = State.off
    self.torque = 0.
    self.drives_speed = False  # gas and brakes are ours, not the planner's
    self.accel = 0.
    self.should_stop = False
    self._last_curvature = 0.
    self._curvature_rate = 0.
    self._stop_time = 0.  # s that it has been braking to a stop
    self._sent = State.off
    self._held = True  # triggers already pulled when the controller shows up doesn't count
    self._armed = False  # pulled anew, and not interrupted since

  @property
  def owns_steering(self) -> bool:
    return self.state in (State.waiting, State.steering, State.ended, State.stopping)

  @property
  def end_speed(self) -> float:
    return END_SPEEDS[self._step]

  def update(self, sm, lat_active: bool, curvature: float) -> None:
    """lat_active: lane keeping could steer now. With owns_steering it must not. curvature: of the turn the wheels are
    in, to the right."""
    if not self.owns_steering:
      self._step = speed_step(self.wanted_step)
    CS = sm["carState"]
    rate = (curvature - self._last_curvature) / DT_CTRL
    self._last_curvature = curvature
    self._curvature_rate += (rate - self._curvature_rate) * DT_CTRL / RATE_FILTER
    pad = sm[PAD_SERVICE]
    plugged_in = is_fresh(sm, PAD_SERVICE) and sm.valid[PAD_SERVICE] and len(pad.axes) == 2 and len(pad.buttons) == 1
    held = plugged_in and pad.buttons[0]
    pressed = held and not self._held
    self._held = held or not plugged_in
    self._armed = held and (pressed or self._armed) and not CS.steeringPressed  # a hand on the wheel wins
    self.torque = 0.

    engaged = sm["selfdriveStateSP"].mads.enabled
    cruise = sm["selfdriveState"].enabled
    speed_known = is_fresh(sm, "carState") and CS.canValid
    possible = self._torque_car and self.allowed and plugged_in and speed_known

    if self.state in (State.waiting, State.steering):
      # cruise can only have come on after it began. Without alpha longitudinal that is the car's own
      if not (possible and engaged and car_speed(CS) < self.end_speed) or (cruise and not self._long_car):
        self.state = State.ended
    if self.state in (State.ended, State.stopping):
      if cruise and self._long_car:
        self.state = State.stopping
      else:
        self.state = State.ended if engaged else State.off
    if not self.owns_steering:
      self.state = State.ready if possible and not cruise else State.off
      if self.state == State.ready and engaged and pressed and car_speed(CS) < START_SPEED:
        self.state = State.waiting

    if self.state in (State.waiting, State.steering):
      self.state = State.steering if self._armed and lat_active else State.waiting
      if self.state == State.steering:
        self.torque = self._ease_turn(float(min(max(pad.axes[1], -1.), 1.)), car_speed(CS), curvature)

    self.drives_speed = self.owns_steering and cruise and self._long_car
    self._plan_speed(CS, pad.axes[0] if self._may_move(sm, CS) else None, curvature)

  def _ease_turn(self, torque: float, v: float, curvature: float) -> float:
    if torque * curvature >= 0:  # torque is to the left
      return torque
    tightening = max(math.copysign(1., curvature) * self._curvature_rate, 0.)
    return torque * float(np.interp(v ** 2 * (abs(curvature) + TURN_LEAD * tightening), (TURN_EASE, TURN_LIMIT), (1., 0.)))

  def _may_move(self, sm, CS) -> bool:
    return (self.state in (State.waiting, State.steering) and self._armed and sm["selfdriveStateSP"].mads.active and
            not CS.steerFaultTemporary and not CS.steerFaultPermanent and
            sm["selfdriveState"].state != OpenpilotState.softDisabling and
            not sm["driverMonitoringState"].noResponseForceDecel)

  def _plan_speed(self, CS, stick: float | None, curvature: float) -> None:
    """stick is None if the car has to stop."""
    if not self.drives_speed:
      self.accel, self.should_stop, self._stop_time = 0., False, 0.
      return
    v = car_speed(CS)
    top = TOP_SPEEDS[self._step]
    brake, full_brake, let_go_brake = (float(np.interp(v, BRAKE_SPEEDS, b)) for b in (BRAKE, FULL_BRAKE, LET_GO_BRAKE))
    self.should_stop = False
    if stick is None:
      wanted = -let_go_brake
    elif stick > 0:
      target = SLOWEST + (top - SLOWEST) * min(stick, 1.)
      target = min(target, math.sqrt(TURN_SLOWDOWN / max(abs(curvature), 1e-3)))
      wanted = min(max((GAIN if v < target else GAIN_TOO_FAST) * (target - v), -brake), GAS[self._step])
    else:
      wanted = -min(max(GAIN * v, END_OF_STOP), brake) + (full_brake - brake) * max(stick, -1.)
    if (stick is None or stick <= 0) and v < STOPPED:
      # the long controller takes it from here, and holds the car
      self.accel, self.should_stop, self._stop_time = 0., True, 0.
      return
    self._stop_time = self._stop_time + DT_CTRL if stick is None or stick <= 0 else 0.
    too_long = self._stop_time - (SLOW_LET_GO_STOP if stick is None else SLOW_STOP)
    if too_long > 0:
      wanted = max(wanted - HARDER * too_long, -HARDEST)
    self.accel = min(max(wanted, self.accel - JERK_DOWN * DT_CTRL), self.accel + JERK_UP * DT_CTRL)
    if v >= top:
      self.accel = min(self.accel, 0.)

  def publish(self, pm) -> None:
    """Every frame while the setting is on, and until the last word is off."""
    if self.allowed or self._sent != State.off:
      msg = messaging.new_message(STATE_SERVICE)
      msg.valid = True
      msg.customReserved18.state = self.state
      msg.customReserved18.torque = self.torque
      msg.customReserved18.held = self._armed
      msg.customReserved18.drivesSpeed = self.drives_speed
      msg.customReserved18.accel = self.accel
      msg.customReserved18.endSpeed = self.end_speed
      pm.send(STATE_SERVICE, msg)
      self._sent = self.state


def guard(CC, CS, sm):
  """In card, right before the command goes to the car."""
  hand = sm[STATE_SERVICE]
  if not is_fresh(sm, STATE_SERVICE) or car_speed(CS) < min(hand.endSpeed, END_SPEEDS[-1]):
    return CC
  no_steering = CC.latActive and hand.state == State.steering
  no_gas = hand.drivesSpeed and CC.actuators.accel > 0
  if no_steering or no_gas:
    CC = CC.as_builder()
    if no_steering:
      CC.latActive = False
      CC.actuators.torque = 0.
    if no_gas:
      CC.actuators.accel = 0.
    CC = CC.as_reader()
  return CC


def cruise_events(events, CP, CS, sm) -> None:
  """In selfdrived, before it decides about cruise."""
  if not CP.openpilotLongitudinalControl or not is_fresh(sm, STATE_SERVICE):
    return
  state = sm[STATE_SERVICE].state
  if state == State.ready and car_speed(CS) < sm[STATE_SERVICE].endSpeed:
    # cruise before the triggers would have openpilot drive off to its set speed, 25 mph, instead of the controller
    events.remove(EventName.buttonEnable)
  elif state == State.stopping and CS.gasPressed:
    events.add(EventName.buttonCancel)  # the driver takes over
