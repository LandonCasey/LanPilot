import struct
from types import SimpleNamespace

import pytest

import openpilot.cereal.messaging as messaging
from opendbc.car import gen_empty_fingerprint, structs
from opendbc.car.car_helpers import interfaces
from opendbc.car.hyundai.values import CAR
from openpilot.cereal import custom, log
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.common.realtime import DT_CTRL
from openpilot.selfdrive.car.helpers import convert_to_capnp
from openpilot.selfdrive.selfdrived.events import Events
from openpilot.sunnypilot.lanpilot import hand_steer
from openpilot.sunnypilot.lanpilot.gamepad import (ABS_RY, ABS_X, ABS_Z, ABS_RZ, BTN_C, BTN_SOUTH, BTN_TL2, EV_ABS, EV_KEY, EV_SYN, EVENT, GENERIC_LEFT_TRIGGER,
                                                   KEY_BYTES, SYN_DROPPED, Button, Gamepad, Reader, Stick, Trigger, make_message, shape)
from openpilot.sunnypilot.lanpilot.hand_steer import (END_SPEEDS, MAX_AGE, MAX_SPEED, PAD_SERVICE, SPEED_PARAM, STATE_SERVICE, TOP_SPEEDS, TURN_LIMIT,
                                                      State, cruise_events, guard)
from openpilot.sunnypilot.mads.tests.mads_harness import car_state, make_mads

EventName = log.OnroadEvent.EventName
EventNameSP = custom.OnroadEventSP.EventName
MADS_STATE = custom.ModularAssistiveDrivingSystem.ModularAssistiveDrivingSystemState


class Sent:
  def __init__(self):
    self.last = {}

  def send(self, service, msg):
    self.last[service] = msg


class Drive:
  """controlsd itself for this car, fed by hand. With `follow`, MADS turns off when it is told to, as in selfdrived."""

  def __init__(self, follow=True, alpha_long=False):
    from openpilot.selfdrive.controls.controlsd import Controls
    CI = interfaces[CAR.HYUNDAI_ELANTRA_HEV_2021]
    CP = CI.get_params(CAR.HYUNDAI_ELANTRA_HEV_2021, gen_empty_fingerprint(), [], alpha_long, False, False)
    CP_SP = CI.get_params_sp(CP, CAR.HYUNDAI_ELANTRA_HEV_2021, gen_empty_fingerprint(), [], alpha_long, False, False)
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
    self.crawl = 0.  # the right stick
    self.stick, self.held, self.plugged_in, self.sending = 0., False, True, True
    self.hand_on_wheel = False
    self.mph = 2.
    self.wheel_mph: float | None = None  # when it differs from the filtered speed
    self.wheel_angle = 0.  # degrees, to the left
    self.accel = 0.  # of the car
    self.plan = 2.  # what openpilot's own planner wants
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
      cs.steeringAngleDeg = self.wheel_angle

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
                  self.message("longitudinalPlan", lambda lp: setattr(lp, "aTarget", self.plan)),
                  # lane keeping wants to turn right all the time
                  self.message("modelV2", lambda m: setattr(m.action, "desiredCurvature", 0.05))]
      if self.sending:
        pad = SimpleNamespace(steering=SimpleNamespace(position=self.stick), speed=SimpleNamespace(position=self.crawl),
                              held=self.held) if self.plugged_in else None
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

  def roll(self, seconds, hill=0.):
    """The car follows the command with a lag, on a hill that pushes it by so many m/s^2. Returns the speeds."""
    speeds = []
    for _ in range(round(seconds / DT_CTRL)):
      self.step()
      self.accel += (self.CC.actuators.accel * self.CC.longActive - self.accel) * DT_CTRL / 0.3
      self.mph = max(self.mph + (self.accel + hill) * DT_CTRL * CV.MS_TO_MPH, 0.)
      speeds.append(self.mph)
    return speeds

  def setting(self, step):
    self.controls.hand_steer.wanted_step = step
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
  @pytest.mark.parametrize("step, limit", [(0, 4), (1, 6.5), (2, 9), (3, 11), (4, 16), (5, 4), (-1, 4), (None, 4), (99, 4)])
  def test_never_above_the_limit(self, drive, step, limit):
    """Every speed up to 80 mph, with the button held and the stick over. What is not a setting is the slowest."""
    drive.follow = False  # even if nothing turns MADS off
    drive.setting(step)
    drive.hold()
    steered = []
    for tenth in range(20, 800):
      drive.mph = tenth / 10
      if drive.step().torque != 0:
        steered.append(drive.mph)
    assert limit - 0.5 < max(steered) < limit
    assert drive.state == State.ended

  @pytest.mark.parametrize("mph", [3.0, 3.6, 3.7, 4.0, 4.1, 30, 70])
  def test_it_does_not_start_from_there(self, drive, mph):
    drive.mph = mph
    drive.hold()
    assert drive.state == State.ready and drive.torque <= 0  # lane keeping's, to the right

  def test_every_setting_ends_below_the_most_there_is(self):
    assert max(TOP_SPEEDS) == pytest.approx(15 * CV.MPH_TO_MS) and max(END_SPEEDS) < MAX_SPEED == pytest.approx(16 * CV.MPH_TO_MS)
    assert all(top < end for top, end in zip(TOP_SPEEDS, END_SPEEDS, strict=True))

  def test_the_setting_is_read_and_off_the_slowest_by_default(self, drive):
    hand = drive.controls.hand_steer
    assert hand.wanted_step == 0
    Params().put(SPEED_PARAM, 2, block=True)
    drive.controls._param_update_time = 0
    drive.controls.get_params_sp(drive.controls.sm)
    assert drive.step().controls.hand_steer.end_speed == END_SPEEDS[2]

  def test_a_new_setting_waits_until_it_begins_again(self, drive):
    drive.setting(3).hold()
    drive.mph = 9
    assert drive.setting(0).torque == 1
    drive.mads = False
    drive.step(2)
    assert drive.controls.hand_steer.end_speed == END_SPEEDS[0]

  def test_a_tight_turn_is_not_made_tighter_at_speed(self, drive):
    drive.follow = False
    drive.setting(3).hold(1.)
    lock = 480.
    for mph, kept in ((3.5, 1.), (5.5, 1.), (10., 0.)):
      drive.mph = mph
      for side in (1, -1):
        drive.wheel_angle, drive.stick = side * lock, side
        drive.step(100)  # it stands still there
        assert drive.step().torque == side * kept, mph
        drive.stick = -side  # back out of it is free
        assert drive.step().torque == -side
    drive.wheel_angle, drive.stick = 90., 1.  # a wide turn at 10 mph
    drive.step(100)
    assert drive.step().torque == 1

  @pytest.mark.parametrize("step", [3, 4])
  def test_the_stick_thrown_over_at_speed(self, drive, step):
    """With a wheel that nothing holds back: 400 degrees/s at full torque, which the car lets in and out at its own pace."""
    drive.follow = False
    drive.setting(step)
    drive.mph = 2.
    drive.hold(1.)
    drive.mph = TOP_SPEEDS[step] * CV.MS_TO_MPH
    torque = rate = most = 0.
    for _ in range(400):
      drive.step()
      torque += min(max(drive.torque * 384 - torque, -7), 3)
      rate += (400 * torque / 384 - rate) * DT_CTRL / 0.1
      drive.wheel_angle += rate * DT_CTRL
      most = max(most, (drive.mph * CV.MPH_TO_MS) ** 2 * abs(drive.controls.curvature))
    assert 1.5 < most < 3.  # m/s^2, what openpilot itself may ask for at most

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

  def test_the_cars_own_cruise_turned_on(self, drive):
    drive.follow = False
    drive.hold()
    drive.cruise = True
    assert drive.step().torque == 0 and drive.state == State.ended

  @pytest.mark.parametrize("state, off", [(State.ended, True), (State.stopping, True), (State.steering, False), (State.ready, False)])
  def test_mads_turns_off_when_it_ends(self, mocker, state, off):
    with OpenpilotPrefix():
      mads, sd = make_mads(mocker, "hyundai", True)
      mads.enabled = True
      sd.sm[STATE_SERVICE].state = state
      mads.update_events(car_state(True))
      assert sd.events_sp.has(EventNameSP.manualSteeringRequired) == off


@pytest.fixture
def crawl():
  """Alpha longitudinal, standing, trigger pulled first and cruise after."""
  with OpenpilotPrefix():
    drive = Drive(alpha_long=True)
    drive.mph = 0.
    drive.hold(0.)
    drive.cruise = True
    drive.roll(1)
    yield drive


CRAWL_MPH = TOP_SPEEDS[0] * CV.MS_TO_MPH


class TestGasAndBrakes:
  def test_it_stays_stopped_until_the_stick_goes_up(self, crawl):
    assert max(crawl.roll(5)) == 0  # with a planner that wants to go
    assert crawl.CC.actuators.accel <= -1.9 and crawl.CC.actuators.longControlState == "stopping"

  def test_up_crawls_and_the_middle_stops(self, crawl):
    crawl.crawl = 1.
    speeds = crawl.roll(12)
    assert max(speeds) < CRAWL_MPH + 0.2 and speeds[-1] == pytest.approx(CRAWL_MPH, abs=0.2)
    crawl.crawl = 0.3
    assert 1 < crawl.roll(8)[-1] < 2
    crawl.crawl = 0.
    assert crawl.roll(5)[-1] == 0

  def test_set_with_the_trigger_let_go_and_only_once(self):
    with OpenpilotPrefix():
      drive = Drive(alpha_long=True)
      drive.mph = 0.
      drive.hold(0.)
      drive.held = False
      drive.step(50)
      drive.cruise = True
      drive.crawl = 1.
      assert max(drive.roll(3)) == 0  # nothing moves without the trigger
      for _ in range(2):  # cruise stays on
        drive.hold(0.)
        assert drive.roll(6)[-1] > 2
        drive.held = False
        assert drive.roll(5)[-1] == 0

  def test_down_stops_sooner(self, crawl):
    way = {}
    for stick in (0., -1.):
      crawl.crawl = 1.
      crawl.roll(12)
      crawl.crawl = stick
      way[stick] = sum(crawl.roll(6)) * CV.MPH_TO_MS * DT_CTRL
      assert crawl.mph == 0
    assert way[-1.] < 0.8 * way[0.] < 2  # m

  @pytest.mark.parametrize("lose", ["trigger", "unplugged", "dead", "setting", "hand on the wheel", "mads", "distracted"])
  def test_losing_it_stops_the_car_and_holds_it(self, crawl, lose):
    crawl.crawl = 1.
    crawl.roll(12)
    if lose == "trigger":
      crawl.held = False
    elif lose == "unplugged":
      crawl.plugged_in = False
    elif lose == "dead":
      crawl.sending = False
    elif lose == "setting":
      crawl.controls.hand_steer.allowed = False
    elif lose == "hand on the wheel":
      crawl.hand_on_wheel = True
    elif lose == "mads":
      crawl.mads = False
    else:
      crawl.controls.sm.data["driverMonitoringState"] = crawl.message(
        "driverMonitoringState", lambda dm: setattr(dm, "noResponseForceDecel", True)).driverMonitoringState
    speeds = crawl.roll(5)
    assert sum(speeds) * CV.MPH_TO_MS * DT_CTRL < 1.5  # m
    # and nothing coming back moves it again, least of all the planner
    crawl.hand_on_wheel, crawl.plugged_in, crawl.sending, crawl.mads = False, True, True, True
    assert max(crawl.roll(5)) < 0.1

  @pytest.mark.parametrize("step, middle, let_go, down", [(0, 1.5, 1.2, 1.2), (1, 4., 3., 2.5), (2, 7.5, 5.5, 4.5), (3, 11., 7.5, 6.5), (4, 19., 13.5, 12.)])
  def test_each_setting_keeps_its_speed_and_stops(self, crawl, step, middle, let_go, down):
    """The ways to a stop in m, which docs/how-to/game-controller.md gives."""
    mph = TOP_SPEEDS[step] * CV.MS_TO_MPH
    # it stands with the trigger pulled, so the setting needs a new start
    crawl.cruise = crawl.mads = False
    crawl.setting(step).step(3)
    crawl.mads = True
    crawl.step()
    crawl.hold(0.)
    crawl.cruise = True

    def way(stick, held=True):
      crawl.hold(0.)
      crawl.crawl = 1.
      speeds = crawl.roll(20)
      assert speeds[-1] == pytest.approx(mph, abs=0.2) and max(speeds) < mph + 0.3
      crawl.crawl, crawl.held = stick, held
      way = sum(crawl.roll(8)) * CV.MPH_TO_MS * DT_CTRL
      assert crawl.mph == 0 and crawl.state != State.stopping
      return way
    assert way(0.) < middle and way(1., held=False) < let_go and way(-1.) < down

  def test_downhill_at_the_highest_setting(self, crawl):
    crawl.controls.hand_steer._step = 3
    crawl.crawl = 1.
    crawl.roll(12)
    speeds = crawl.roll(15, hill=1.5)  # a 15 % grade: it ends, and brakes
    assert max(speeds) < 11.5 and crawl.state == State.stopping and crawl.mph < 0.1

  @pytest.mark.parametrize("held", [True, False])
  def test_it_stops_on_a_steep_hill(self, crawl, held):
    crawl.crawl = 1.
    crawl.roll(6)
    crawl.crawl, crawl.held = 0., held
    crawl.roll(12, hill=1.5)
    assert crawl.mph < 0.1

  def test_it_slows_down_for_a_tight_turn(self, crawl):
    crawl.controls.hand_steer._step = 3
    crawl.crawl = 1.
    crawl.roll(20)
    crawl.wheel_angle = 480.
    crawl.roll(8)
    assert 5 < crawl.mph < 8.5
    assert (crawl.mph * CV.MPH_TO_MS) ** 2 * abs(crawl.controls.curvature) < TURN_LIMIT

  def test_no_gas_above_the_crawl_at_any_speed(self, crawl):
    crawl.follow = False
    crawl.crawl = 1.
    crawl.roll(3)
    for tenth in range(26, 800):
      crawl.mph = tenth / 10
      assert crawl.step().CC.actuators.accel <= 0
      assert crawl.torque == 0 or crawl.mph < 3.7
    assert crawl.state == State.stopping

  def test_a_steep_hill_ends_it_below_the_limit(self, crawl):
    crawl.crawl = 1.
    crawl.roll(8)
    assert max(crawl.roll(10, hill=0.8)) < 4  # an 8 % grade

  def test_the_foot_brake_hands_over_and_steering_goes_on(self, crawl):
    crawl.crawl = 1.
    crawl.roll(5)
    crawl.cruise = False
    crawl.step()
    assert not crawl.controls.hand_steer.drives_speed and crawl.state == State.steering and crawl.CC.actuators.accel == 0

  def test_cruise_off_ends_a_stop(self, crawl):
    crawl.plugged_in = False
    crawl.step()
    assert crawl.state == State.stopping
    crawl.cruise = False
    crawl.step(3)
    assert crawl.state == State.off and not crawl.controls.hand_steer.drives_speed

  @pytest.mark.parametrize("state, v, gas, kept, cancelled", [
    (State.ready, 0., False, False, False), (State.ready, END_SPEEDS[0] - 0.1, False, False, False),
    (State.ready, 5., False, True, False), (State.waiting, 0., False, True, False),
    (State.stopping, 1., False, True, False), (State.stopping, 1., True, True, True)])
  def test_what_selfdrived_does_with_cruise(self, crawl, state, v, gas, kept, cancelled):
    events = Events()
    events.add(EventName.buttonEnable)
    cruise_events(events, crawl.controls.CP, structs.CarState(vEgo=v, gasPressed=gas), TestCard.sm(state))
    assert events.has(EventName.buttonEnable) == kept and events.has(EventName.buttonCancel) == cancelled


class TestCard:
  """The second check, on the way to the car."""

  @staticmethod
  def sm(state, age=0, drives_speed=False, end_speed=END_SPEEDS[0]):
    msg = custom.CustomReserved18.new_message(state=state, drivesSpeed=drives_speed, endSpeed=end_speed)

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

  def test_whatever_controlsd_says_there_is_a_limit(self, drive):
    CS = structs.CarState(vEgo=END_SPEEDS[-1] + 0.01)
    assert not guard(self.command(), CS, self.sm(State.steering, end_speed=50.)).latActive
    CS = structs.CarState(vEgo=1.)
    assert not guard(self.command(), CS, self.sm(State.steering, end_speed=0.)).latActive

  def test_it_stops_gas_too(self, drive):
    CC = self.command().as_builder()
    for accel, sent in ((0.5, 0.), (-1., -1.)):
      CC.actuators.accel = accel
      fast = structs.CarState(vEgo=END_SPEEDS[0] + 0.01, vEgoRaw=0.)
      assert guard(CC.as_reader(), fast, self.sm(State.waiting, drives_speed=True)).actuators.accel == sent
    CC.actuators.accel = 0.5
    assert guard(CC.as_reader(), fast, self.sm(State.ready)).actuators.accel == 0.5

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
    pad.name = "test"
    pad.steering, pad.speed = Stick(ABS_X, 0, 255), Stick(ABS_RY, 0, 255)
    pad.trigger = Trigger(EV_ABS, ABS_Z, 0, 255)
    pad.record = Button(BTN_SOUTH)
    return pad

  @staticmethod
  def events(*events):
    return b"".join(EVENT.pack(0, 0, *event) for event in events)

  def test_events(self):
    pad = self.pad()
    assert pad.handle(self.events((EV_ABS, ABS_X, 0), (EV_ABS, ABS_Z, 255), (EV_SYN, 0, 0)))
    assert pad.steering.position == 1 and pad.held
    assert pad.handle(self.events((EV_ABS, ABS_X, 255), (EV_ABS, ABS_Z, 0), (EV_ABS, ABS_X + 1, 0)))
    assert pad.steering.position == -1 and not pad.held
    assert pad.handle(self.events((EV_ABS, ABS_RY, 0)))
    assert pad.speed.position == 1  # up
    assert not pad.handle(self.events((EV_SYN, SYN_DROPPED, 0)))

  def test_a_stick_that_has_not_reported_is_in_the_middle(self):
    pad = self.pad()
    pad._axis = lambda code: (0, 0, 255, 0, 0, 0)  # which would be full left and full up
    pad._ioctl = lambda number, size: bytes(size)
    pad._sync()
    assert pad.steering.position == pad.speed.position == 0

  @pytest.mark.parametrize("low, high", [(0, 255), (0, 1023), (-32768, 32767)])
  def test_the_left_trigger_alone(self, low, high):
    pad = self.pad()
    pad.trigger = Trigger(EV_ABS, ABS_Z, low, high)
    assert not pad.held  # it has not reported
    pad.handle(self.events((EV_ABS, ABS_RZ, high)))
    assert not pad.held  # the right one
    half = (low + high) // 2
    for value, held in ((high, True), (half, True), (low + (high - low) // 4, False), (half, False)):  # a half pull doesn't count again
      pad.handle(self.events((EV_ABS, ABS_Z, value)))
      assert pad.held == held

  @pytest.mark.parametrize("keys, axes, event", [
    ((), (ABS_X, ABS_Z, ABS_RZ), (EV_ABS, ABS_Z)),  # Xbox, or PlayStation with its driver
    ((BTN_TL2,), (ABS_X,), (EV_KEY, BTN_TL2)),
    ((BTN_C,), (ABS_X, ABS_Z, ABS_RZ), (EV_KEY, GENERIC_LEFT_TRIGGER)),  # there Z and RZ are the right stick
  ])
  def test_where_the_trigger_is(self, keys, axes, event):
    def bits(codes, size):
      return sum(1 << code for code in codes).to_bytes(size, "little")
    pad = self.pad()
    pad._axis = lambda code: (0, 0, 255, 0, 0, 0)
    assert pad._find_trigger(bits(keys, KEY_BYTES), bits(axes, 8)).event == event

  def test_dropped_events_keep_an_unreported_trigger_released(self):
    pad = self.pad()
    pad._axis = lambda code: (255, 0, 255, 0, 0, 0)
    pad._ioctl = lambda number, size: bytes(size)
    pad._sync()
    assert not pad.held
    pad.trigger.report(0)
    pad._sync()
    assert pad.held

  def test_each_press_of_a_counts_once(self):
    pad = self.pad()
    assert not pad.record.take()
    pad.handle(self.events((EV_KEY, BTN_SOUTH, 1), (EV_KEY, BTN_SOUTH, 2), (EV_KEY, BTN_SOUTH, 0)))
    assert pad.record.take() and not pad.record.take()
    pad.handle(self.events((EV_KEY, BTN_SOUTH, 1)))
    pad._axis, pad._ioctl = lambda code: (0, 0, 255, 0, 0, 0), lambda number, size: b"\xff" * size
    pad.record.take()
    pad._sync()  # still down
    assert not pad.record.take()

  def test_shape(self):
    assert shape(128, 0, 255) == 0 and shape(-32768, -32768, 32767) == 1 and shape(5, 5, 5) == 0
    assert 0 < shape(100, 0, 255) < 1 - 200 / 255

  def test_unplugged_and_plugged_in_again(self):
    class Pad:
      name = "test"
      steering, speed, held = SimpleNamespace(position=0.5), SimpleNamespace(position=-1.), True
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
    assert msg.valid and list(msg.testJoystick.axes) == [-1, 0.5] and list(msg.testJoystick.buttons) == [True]
    first.gone = True
    assert reader.update() is None
    assert not make_message(None).valid and list(make_message(None).testJoystick.buttons) == [False]
    now[0] = 2.
    assert reader.update() is second

  def test_the_kernel_layout(self):
    assert EVENT.size == struct.calcsize("qqHHi") == 24


def test_the_controller_topics():
  assert {PAD_SERVICE, hand_steer.STATE_SERVICE} <= set(messaging.SERVICE_LIST)
