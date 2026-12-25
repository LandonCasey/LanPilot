"""
Steering with a game controller, from the driver's seat, below 4 mph. The driver works the pedals.

It takes the steering over from lane keeping when the driver first pulls both of the controller's triggers, and gives it back
only through a full disengage. So nothing steers by itself after it ends: not at the speed limit, not when the
controller is unplugged.

controlsd decides (HandSteer). card, which sends the commands to the car, checks the speed once more against the wheel
speeds it has just read (guard). The panda can't tell this steering from lane keeping's, so it does not know the limit.
"""
import openpilot.cereal.messaging as messaging
from openpilot.cereal import custom
from opendbc.car.structs import car
from openpilot.common.constants import CV

PAD_SERVICE = "testJoystick"
STATE_SERVICE = "customReserved18"
State = custom.CustomReserved18.State

MAX_SPEED = 4.0 * CV.MPH_TO_MS  # never above this
END_SPEED = 3.7 * CV.MPH_TO_MS  # ends here, so that the steering is out before MAX_SPEED
START_SPEED = 3.0 * CV.MPH_TO_MS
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
    self.allowed = False  # the setting
    self.state = State.off
    self.torque = 0.
    self._sent = State.off
    self._held = True  # triggers already pulled when the controller shows up doesn't count
    self._armed = False  # pressed anew, and not interrupted since

  @property
  def owns_steering(self) -> bool:
    return self.state in (State.waiting, State.steering, State.ended)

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
    speed_known = is_fresh(sm, "carState") and CS.canValid
    possible = self._torque_car and self.allowed and plugged_in and speed_known and not sm["selfdriveState"].enabled

    if self.owns_steering:
      if not engaged:
        self.state = State.off
      elif self.state != State.ended and not (possible and car_speed(CS) < END_SPEED):
        self.state = State.ended
    if not self.owns_steering:
      self.state = State.ready if possible else State.off
      if possible and engaged and pressed and car_speed(CS) < START_SPEED:
        self.state = State.waiting

    if self.state in (State.waiting, State.steering):
      self.state = State.steering if self._armed and lat_active else State.waiting
      if self.state == State.steering:
        self.torque = float(min(max(pad.axes[1], -1.), 1.))

  def publish(self, pm) -> None:
    """Every frame while the setting is on, and until the last word is off."""
    if self.allowed or self._sent != State.off:
      msg = messaging.new_message(STATE_SERVICE)
      msg.valid = True
      msg.customReserved18.state = self.state
      msg.customReserved18.torque = self.torque
      pm.send(STATE_SERVICE, msg)
      self._sent = self.state


def guard(CC, CS, sm):
  """In card, right before the command goes to the car."""
  if CC.latActive and is_fresh(sm, STATE_SERVICE) and sm[STATE_SERVICE].state == State.steering and car_speed(CS) >= END_SPEED:
    CC = CC.as_builder()
    CC.latActive = False
    CC.actuators.torque = 0.
    CC = CC.as_reader()
  return CC
