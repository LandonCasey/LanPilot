import struct
from types import SimpleNamespace

import pytest

import openpilot.cereal.messaging as messaging
from opendbc.car import gen_empty_fingerprint, structs
from opendbc.car.car_helpers import interfaces
from opendbc.car.hyundai.values import CAR
from openpilot.cereal import custom
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.common.realtime import DT_CTRL
from openpilot.selfdrive.car.helpers import convert_to_capnp
from openpilot.sunnypilot.lanpilot import hand_steer
from openpilot.sunnypilot.lanpilot.gamepad import (ABS_X, ABS_Z, ABS_RZ, BTN_C, BTN_TL2, BTN_TR2, EV_ABS, EV_KEY, EV_SYN, EVENT, GENERIC_TRIGGERS,
                                                   KEY_BYTES, SYN_DROPPED, Gamepad, Reader, Trigger, make_message, shape)
from openpilot.sunnypilot.lanpilot.hand_steer import MAX_AGE, MAX_SPEED, PAD_SERVICE, STATE_SERVICE, State, guard
from openpilot.sunnypilot.mads.tests.mads_harness import car_state, make_mads

EventNameSP = custom.OnroadEventSP.EventName
MADS_STATE = custom.ModularAssistiveDrivingSystem.ModularAssistiveDrivingSystemState


class Sent:
  def __init__(self):
    self.last = {}

  def send(self, service, msg):
    self.last[service] = msg


class Drive:
  """controlsd itself for this car, fed by hand. With `follow`, MADS turns off when it is told to, as in selfdrived."""

  def __init__(self, follow=True):
    from openpilot.selfdrive.controls.controlsd import Controls
    CI = interfaces[CAR.HYUNDAI_ELANTRA_HEV_2021]
    CP = CI.get_params(CAR.HYUNDAI_ELANTRA_HEV_2021, gen_empty_fingerprint(), [], False, False, False)
    CP_SP = CI.get_params_sp(CP, CAR.HYUNDAI_ELANTRA_HEV_2021, gen_empty_fingerprint(), [], False, False, False)
    self.car = CI(CP, CP_SP)
    params = Params()
    params.put("CarParams", CP.to_bytes(), block=True)
    params.put("CarParamsSP", convert_to_capnp(CP_SP).to_bytes(), block=True)
    params.put_bool("GameController", True, block=True)
    self.controls = Controls()
    self.controls.pm = Sent()
    self.controls.get_params_sp(self.controls.sm)
    self.follow = follow
    self.t = 100.
    self.mads = True
    self.cruise = False
    self.stick, self.held, self.plugged_in, self.sending = 0., False, True, True
    self.hand_on_wheel = False
    self.mph = 2.
    self.wheel_mph: float | None = None  # when it differs from the filtered speed
    self.step(2)

  def message(self, service, fill=None, valid=True):
    msg = messaging.new_message(service)
    msg.valid = valid
    if fill is not None:
      fill(getattr(msg, service))
    return msg.as_reader()

  def step(self, frames=1):
    def fill_car(cs):
      cs.vEgo = self.mph * CV.MPH_TO_MS
      cs.vEgoRaw = (self.mph if self.wheel_mph is None else self.wheel_mph) * CV.MPH_TO_MS
      cs.canValid = True
      cs.standstill = self.mph == 0
      cs.steeringPressed = self.hand_on_wheel

    def fill_mads(ss):
      ss.mads.available = True
      ss.mads.enabled = ss.mads.active = self.mads
      ss.mads.state = MADS_STATE.enabled if self.mads else MADS_STATE.disabled

    def fill_vehicle(lp):
      lp.stiffnessFactor, lp.steerRatio = 1., 13.

    for _ in range(frames):
      self.t += DT_CTRL
      messages = [self.message("carState", fill_car), self.message("selfdriveStateSP", fill_mads),
                  self.message("selfdriveState", lambda ss: setattr(ss, "enabled", self.cruise)),
                  self.message("vehicleParameters", fill_vehicle),
                  # lane keeping wants to turn right all the time
                  self.message("modelV2", lambda m: setattr(m.action, "desiredCurvature", 0.05))]
      if self.sending:
        pad = SimpleNamespace(steer=self.stick, held=self.held) if self.plugged_in else None
        messages.append(make_message(pad).as_reader())
      self.controls.sm.update_msgs(self.t, messages)
      self.CC, log = self.controls.state_control()
      self.controls.publish(self.CC, log)
      self.controls.run_ext(self.controls.sm, self.controls.pm)
      if self.follow and self.state == State.ended:
        self.mads = False
    return self

  def hold(self, stick=1.):
    self.held = False
    self.step()
    self.held, self.stick = True, stick
    return self.step()

  @property
  def state(self):
    return self.controls.hand_steer.state

  @property
  def torque(self):
    """What the car would be sent."""
    return self.CC.actuators.torque if self.CC.latActive else 0.


@pytest.fixture
def drive():
  with OpenpilotPrefix():
    yield Drive()


class TestSteering:
  @pytest.mark.parametrize("stick", [1., -0.5])
  def test_the_stick_steers_while_the_button_is_held(self, drive, stick):
    drive.hold(stick)
    assert drive.state == State.steering and drive.torque == stick
    drive.held = False
    drive.step(200)
    assert drive.state == State.waiting and drive.torque == 0

  def test_lane_keeping_is_as_usual_until_the_button_is_held(self, drive):
    drive.step(5)
    assert drive.state == State.ready and drive.torque < 0

  def test_the_setting_off_changes_nothing(self, drive):
    drive.controls.hand_steer.allowed = False
    drive.step()
    drive.controls.pm.last.clear()
    drive.hold()
    assert drive.state == State.off and drive.torque < 0
    assert STATE_SERVICE not in drive.controls.pm.last

  def test_a_hand_on_the_wheel_wins_until_the_button_is_pressed_again(self, drive):
    drive.hold()
    drive.hand_on_wheel = True
    assert drive.step().torque == 0
    drive.hand_on_wheel = False
    assert drive.step(50).torque == 0
    assert drive.hold().torque == 1

  def test_no_steering_at_a_standstill(self, drive):
    drive.mph = 0
    assert drive.hold().torque == 0
    drive.mph = 2
    assert drive.step().torque == 1

  def test_it_needs_steering_on_and_cruise_off(self, drive):
    drive.mads = False
    assert drive.hold().torque == 0 and drive.state == State.ready
    drive.mads = drive.cruise = True
    drive.hold()
    assert drive.state == State.off


class TestSpeedLimit:
  def test_never_above_the_limit(self, drive):
    """Every speed up to 80 mph, with the button held and the stick over."""
    drive.follow = False  # even if nothing turns MADS off
    drive.hold()
    steered = []
    for tenth in range(20, 800):
      drive.mph = tenth / 10
      if drive.step().torque != 0:
        steered.append(drive.mph)
    assert 3.5 < max(steered) < 4
    assert drive.state == State.ended

  @pytest.mark.parametrize("mph", [3.0, 3.6, 3.7, 4.0, 4.1, 30, 70])
  def test_it_does_not_start_from_there(self, drive, mph):
    drive.mph = mph
    drive.hold()
    assert drive.state == State.ready and drive.torque <= 0  # lane keeping's, to the right

  def test_a_button_held_from_a_higher_speed_does_not_start_it(self, drive):
    drive.mph = 10
    drive.hold()
    for tenth in range(100, 10, -1):
      drive.mph = tenth / 10
      drive.step()
      assert drive.state == State.ready

  def test_the_faster_of_the_two_speeds_counts(self, drive):
    drive.hold()
    drive.wheel_mph = 3.9
    assert drive.step().torque == 0 and drive.state == State.ended

  def test_nothing_steers_after_it_until_mads_is_turned_on_again(self, drive):
    drive.hold()
    drive.mph = 5
    assert drive.step().torque == 0
    assert drive.step(100).torque == 0 and not drive.mads
    drive.mph = 2
    assert drive.step(100).torque == 0
    drive.mads = True
    assert drive.step().torque < 0  # lane keeping
    assert drive.hold().torque == 1


class TestLosingIt:
  def test_unplugged(self, drive):
    drive.follow = False
    drive.hold()
    drive.plugged_in = False
    assert drive.step().torque == 0 and drive.state == State.ended
    drive.plugged_in = True
    assert drive.step(50).torque == 0

  def test_the_controller_process_dies(self, drive):
    drive.follow = False
    drive.hold()
    drive.sending = False
    assert drive.step(MAX_AGE + 1).torque == 0 and drive.state == State.ended

  def test_the_setting_turned_off(self, drive):
    drive.hold()
    drive.controls.hand_steer.allowed = False
    assert drive.step().torque == 0 and drive.state == State.ended
    drive.step(5)
    assert drive.state == State.off and drive.controls.pm.last[STATE_SERVICE].customReserved18.state == State.off

  def test_cruise_turned_on(self, drive):
    drive.follow = False
    drive.hold()
    drive.cruise = True
    assert drive.step().torque == 0 and drive.state == State.ended

  @pytest.mark.parametrize("state, off", [(State.ended, True), (State.steering, False), (State.ready, False)])
  def test_mads_turns_off_when_it_ends(self, mocker, state, off):
    with OpenpilotPrefix():
      mads, sd = make_mads(mocker, "hyundai", True)
      mads.enabled = True
      sd.sm[STATE_SERVICE].state = state
      mads.update_events(car_state(True))
      assert sd.events_sp.has(EventNameSP.manualSteeringRequired) == off


class TestCard:
  """The second check, on the way to the car."""

  @staticmethod
  def sm(state, age=0):
    msg = custom.CustomReserved18.new_message(state=state)

    class SM(dict):
      frame = 100
      recv_frame = {STATE_SERVICE: 100 - age}
    return SM({STATE_SERVICE: msg})

  @staticmethod
  def command():
    CC = structs.CarControl.new_message(latActive=True)
    CC.actuators.torque = 1.
    return CC.as_reader()

  def test_it_stops_a_command_that_came_too_fast(self, drive):
    slow, fast = (structs.CarState(vEgo=1., vEgoRaw=v) for v in (1., MAX_SPEED))
    assert guard(self.command(), slow, self.sm(State.steering)).latActive
    CC = guard(self.command(), fast, self.sm(State.steering))
    assert not CC.latActive and CC.actuators.torque == 0
    # lane keeping is not its business, nor is what an earlier controlsd said
    assert guard(self.command(), fast, self.sm(State.ready)).latActive
    assert guard(self.command(), fast, self.sm(State.steering, age=MAX_AGE + 1)).latActive

  def test_the_car_is_sent_nothing_in_the_same_frame(self, drive):
    drive.hold()
    drive.car.update([])  # the car's messages, all zero
    sm = self.sm(State.steering)
    CC_SP = structs.CarControlSP()

    def sent(v):
      CS = structs.CarState(vEgo=v, vEgoRaw=v)
      return drive.car.apply(guard(drive.CC.as_reader(), CS, sm), CC_SP, 0)[0].torqueOutputCan
    slow = [sent(1.) for _ in range(150)]
    assert slow[0] == 3 and slow[-1] == 384  # the car's own ramp, 1.3 s to the most it takes
    assert sent(MAX_SPEED) == 0


class TestGamepad:
  @staticmethod
  def pad():
    pad = Gamepad.__new__(Gamepad)
    pad.name, pad.x, pad.low, pad.high = "test", 128, 0, 255
    pad.triggers = Trigger(EV_ABS, ABS_Z, 0, 255), Trigger(EV_ABS, ABS_RZ, 0, 255)
    return pad

  @staticmethod
  def events(*events):
    return b"".join(EVENT.pack(0, 0, *event) for event in events)

  def test_events(self):
    pad = self.pad()
    assert pad.handle(self.events((EV_ABS, ABS_X, 0), (EV_ABS, ABS_Z, 255), (EV_ABS, ABS_RZ, 255), (EV_SYN, 0, 0)))
    assert pad.steer == 1 and pad.held
    assert pad.handle(self.events((EV_ABS, ABS_X, 255), (EV_ABS, ABS_RZ, 0), (EV_ABS, ABS_X + 1, 0)))
    assert pad.steer == -1 and not pad.held
    assert not pad.handle(self.events((EV_SYN, SYN_DROPPED, 0)))

  @pytest.mark.parametrize("low, high", [(0, 255), (0, 1023), (-32768, 32767)])
  def test_both_triggers_have_to_be_pulled(self, low, high):
    pad = self.pad()
    pad.triggers = Trigger(EV_ABS, ABS_Z, low, high), Trigger(EV_ABS, ABS_RZ, low, high)
    assert not pad.held  # neither has reported
    pad.handle(self.events((EV_ABS, ABS_Z, high)))
    assert not pad.held
    pad.handle(self.events((EV_ABS, ABS_RZ, high)))
    assert pad.held
    half = (low + high) // 2
    pad.handle(self.events((EV_ABS, ABS_Z, half)))
    assert pad.held
    pad.handle(self.events((EV_ABS, ABS_Z, low + (high - low) // 4)))
    assert not pad.held
    pad.handle(self.events((EV_ABS, ABS_Z, half)))
    assert not pad.held  # a half pull doesn't count again

  @pytest.mark.parametrize("keys, axes, events", [
    ((), (ABS_X, ABS_Z, ABS_RZ), [(EV_ABS, ABS_Z), (EV_ABS, ABS_RZ)]),  # Xbox, or PlayStation with its driver
    ((BTN_TL2, BTN_TR2), (ABS_X,), [(EV_KEY, BTN_TL2), (EV_KEY, BTN_TR2)]),
    ((BTN_C,), (ABS_X, ABS_Z, ABS_RZ), [(EV_KEY, code) for code in GENERIC_TRIGGERS]),  # there Z and RZ are the right stick
  ])
  def test_where_the_triggers_are(self, keys, axes, events):
    def bits(codes, size):
      return sum(1 << code for code in codes).to_bytes(size, "little")
    pad = self.pad()
    pad._axis = lambda code: (0, 0, 255, 0, 0, 0)
    assert [t.event for t in pad._find_triggers(bits(keys, KEY_BYTES), bits(axes, 8))] == events

  def test_dropped_events_keep_an_unreported_trigger_released(self):
    pad = self.pad()
    pad._axis = lambda code: (255, 0, 255, 0, 0, 0)
    pad._ioctl = lambda number, size: bytes(size)
    pad.triggers[0].report(0)
    pad._sync()
    assert pad.triggers[0].pulled and not pad.triggers[1].pulled

  def test_shape(self):
    assert shape(128, 0, 255) == 0 and shape(-32768, -32768, 32767) == 1 and shape(5, 5, 5) == 0
    assert 0 < shape(100, 0, 255) < 1 - 200 / 255

  def test_unplugged_and_plugged_in_again(self):
    class Pad:
      name = "test"
      steer, held = 0.5, True
      gone = False

      def update(self):
        if self.gone:
          raise OSError

      def close(self):
        pass

    pads, now = [Pad(), Pad()], [0.]
    first, second = pads
    reader = Reader(find=lambda: pads.pop(0), now=lambda: now[0])
    assert reader.update() is first
    msg = make_message(first)
    assert msg.valid and list(msg.testJoystick.axes) == [0, 0.5] and list(msg.testJoystick.buttons) == [True]
    first.gone = True
    assert reader.update() is None
    assert not make_message(None).valid and list(make_message(None).testJoystick.buttons) == [False]
    now[0] = 2.
    assert reader.update() is second

  def test_the_kernel_layout(self):
    assert EVENT.size == struct.calcsize("qqHHi") == 24


def test_the_controller_topics():
  assert {PAD_SERVICE, hand_steer.STATE_SERVICE} <= set(messaging.SERVICE_LIST)
