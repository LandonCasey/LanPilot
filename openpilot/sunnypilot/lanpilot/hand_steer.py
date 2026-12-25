"""
Driving with a game controller, from the driver's seat, below 4 mph: the left stick steers, and with openpilot's
cruise on, the right stick works gas and brakes up to a crawl. Otherwise the driver works the pedals.

It takes the steering over from lane keeping when the driver first pulls both of the controller's triggers, and gives it back
only through a full disengage. So nothing steers by itself after it ends: not at the speed limit, not when the
controller is unplugged.

controlsd decides (HandSteer). card, which sends the commands to the car, checks the speed once more against the wheel
speeds it has just read (guard). The panda can't tell these commands from openpilot's own, so it does not know the limit.

Gas and brakes need alpha longitudinal, and cruise turned on after the controller has taken the steering. The right
stick is the speed: up is a crawl, the middle is a stop, down stops harder. Without both triggers, or the controller,
the car is stopped and held until the driver brakes, which turns cruise off as always. openpilot's own planner never gets
gas and brakes back from it, because its slowest set speed is faster than this.
"""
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

MAX_SPEED = 4.0 * CV.MPH_TO_MS  # never above this
END_SPEED = 3.7 * CV.MPH_TO_MS  # ends here, so that the steering is out before MAX_SPEED
START_SPEED = 3.0 * CV.MPH_TO_MS
CRAWL_SPEED = 2.5 * CV.MPH_TO_MS
SLOWEST = 0.4  # m/s; the wheel speeds can't tell less from standing
STOPPED = 0.3  # m/s
GAS = 0.5  # m/s^2 at most
BRAKE = 1.0  # stick in the middle
FULL_BRAKE = 2.0  # stick all the way down
LET_GO_BRAKE = 1.5  # triggers released, or the controller lost
END_OF_STOP = 0.4  # at least, so that a stop doesn't drag on
GAIN = 1.0  # m/s^2 per m/s
JERK_UP, JERK_DOWN = 1.0, 5.0  # m/s^3

MAX_AGE = 10  # frames at 100 Hz that a message may be old


def car_speed(CS) -> float:
  """The faster of the filtered speed and the wheels' own."""
  return max(abs(CS.vEgo), abs(CS.vEgoRaw))


def is_fresh(sm, service: str) -> bool:
  return sm.recv_frame[service] > 0 and sm.frame - sm.recv_frame[service] <= MAX_AGE


class HandSteer:
  """In controlsd, once a frame."""

  def __init__(self, CP):
    self._torque_car = CP.steerControlType == car.CarParams.SteerControlType.torque
    self._long_car = CP.openpilotLongitudinalControl
    self.allowed = False  # the setting
    self.state = State.off
    self.torque = 0.
    self.drives_speed = False  # gas and brakes are ours, not the planner's
    self.accel = 0.
    self.should_stop = False
    self._sent = State.off
    self._held = True  # triggers already pulled when the controller shows up doesn't count
    self._armed = False  # pulled anew, and not interrupted since

  @property
  def owns_steering(self) -> bool:
    return self.state in (State.waiting, State.steering, State.ended, State.stopping)

  def update(self, sm, lat_active: bool) -> None:
    """lat_active: lane keeping could steer now. With owns_steering it must not."""
    CS = sm["carState"]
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
      if not (possible and engaged and car_speed(CS) < END_SPEED) or (cruise and not self._long_car):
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
        self.torque = float(min(max(pad.axes[1], -1.), 1.))

    self.drives_speed = self.owns_steering and cruise and self._long_car
    self._plan_speed(sm, CS, pad.axes[0] if self._may_move(sm, CS) else None)

  def _may_move(self, sm, CS) -> bool:
    return (self.state in (State.waiting, State.steering) and self._armed and sm["selfdriveStateSP"].mads.active and
            not CS.steerFaultTemporary and not CS.steerFaultPermanent and
            sm["selfdriveState"].state != OpenpilotState.softDisabling and
            not sm["driverMonitoringState"].noResponseForceDecel)

  def _plan_speed(self, sm, CS, stick: float | None) -> None:
    """stick is None if the car has to stop."""
    if not self.drives_speed:
      self.accel, self.should_stop = 0., False
      return
    v = car_speed(CS)
    self.should_stop = False
    if stick is None:
      wanted = -LET_GO_BRAKE
    elif stick > 0:
      target = SLOWEST + (CRAWL_SPEED - SLOWEST) * min(stick, 1.)
      wanted = min(max(GAIN * (target - v), -BRAKE), GAS)
    else:
      wanted = -min(max(GAIN * v, END_OF_STOP), BRAKE) + (FULL_BRAKE - BRAKE) * max(stick, -1.)
    if (stick is None or stick <= 0) and v < STOPPED:
      # the long controller takes it from here, and holds the car
      self.accel, self.should_stop = 0., True
      return
    self.accel = min(max(wanted, self.accel - JERK_DOWN * DT_CTRL), self.accel + JERK_UP * DT_CTRL)
    if v >= CRAWL_SPEED:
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
      pm.send(STATE_SERVICE, msg)
      self._sent = self.state


def guard(CC, CS, sm):
  """In card, right before the command goes to the car."""
  if not is_fresh(sm, STATE_SERVICE) or car_speed(CS) < END_SPEED:
    return CC
  hand = sm[STATE_SERVICE]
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
  if state == State.ready and car_speed(CS) < START_SPEED:
    # cruise before the triggers would have openpilot drive off to its set speed, instead of the controller
    events.remove(EventName.buttonEnable)
  elif state == State.stopping and CS.gasPressed:
    events.add(EventName.buttonCancel)  # the driver takes over
