import json
import math
import stat
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from opendbc.car.structs import car
from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.common.transformations.orientation import rot_from_euler
from openpilot.sunnypilot.lanpilot.parking import board, record, spot
from openpilot.sunnypilot.lanpilot.parking.ground import spot_fill, spot_lines, to_screen, wall_lines
from openpilot.sunnypilot.lanpilot.parking.guide import (
  LENGTH, NOSE, WIDTH, Fork, Picker, Place, Say, Walls, advise, at_fork, can_reach, curvature_to_wheel, path_curvature, wheel_to_curvature,
)
from openpilot.sunnypilot.lanpilot.parking.parkingd import LOOKS_TO_SAVE, Parking
from openpilot.sunnypilot.lanpilot.parking.motion import Motion
from openpilot.sunnypilot.lanpilot.parking.pose import Where, find_pose, locate_marker, upright
from openpilot.sunnypilot.lanpilot.parking.record import KEEP, LONGEST, Recorder, folder, summary
from openpilot.sunnypilot.lanpilot.parking.spot import Driveway, Spot, load_driveway, save_driveway
from openpilot.sunnypilot.lanpilot.parking.tags import _TURNED, CODES, draw_tag, find_tags
from openpilot.sunnypilot.lanpilot.tests.parking_scene import CONFIG, MARKERS, RPY, SIZE, WIDE, camera, corners_of, render, seen_from

ELANTRA = {"steer_ratio": 12.9, "wheelbase": 2.72}
KNOWN = {code: corners_of(*where) for code, where in MARKERS.items()}
CAMERAS = ("narrow_road", "wide_road")


def pose_at(x, y, yaw_deg, z=0.0, pitch_deg=0.0):
  return np.array([x, y, z, 0.0, math.radians(pitch_deg), math.radians(yaw_deg)])


def look(pose, seed=0, markers=MARKERS):
  return [(name, find_tags(render(name, pose, markers, seed))) for name in CAMERAS]


def exact_sights(pose, noise=0.0, codes=(0, 1, 2)):
  rng = np.random.default_rng(1)
  sights = []
  for name in CAMERAS:
    cam, tags = camera(name), {}
    for code in codes:
      pixels = cam.project(seen_from(pose, KNOWN[code]))
      if (pixels > 0).all() and (pixels < getattr(CONFIG, name).size).all() and np.ptp(pixels[:, 0]) > 14:
        tags[code] = pixels + rng.normal(0, noise, (4, 2))
    sights.append((cam, tags))
  return sights


class TestTags:
  def test_the_codes_can_not_be_mistaken_for_each_other(self):
    distance = (_TURNED[:, None, 0] != _TURNED[None].transpose(0, 2, 1, 3).reshape(1, -1, 36)).sum(axis=-1)
    assert np.sort(distance, axis=None)[len(CODES)] >= 11  # all but each code with itself

  @pytest.mark.parametrize("code,turns", [(0, 0), (5, 1), (7, 2), (11, 3)])
  def test_a_marker_is_read_whichever_way_it_is_turned(self, code, turns):
    image = np.full((240, 320), 120, dtype=np.uint8)
    image[40:140, 60:160] = np.rot90(draw_tag(code, 10), turns)
    found = find_tags(image)
    assert list(found) == [code]
    corners = np.array([(70, 50), (150, 50), (150, 130), (70, 130)]) - 0.5
    # rot90 turns counterclockwise, which takes the marker's top left to the bottom left
    assert found[code] == pytest.approx(np.roll(corners, turns, axis=0), abs=0.2)

  @pytest.mark.parametrize("cell", [2, 5, 30, 90])
  def test_far_and_near(self, cell):
    image = np.full((1208, 1928), 120, dtype=np.uint8)
    image[100:100 + 10 * cell, 100:100 + 10 * cell] = draw_tag(4, cell)
    assert np.ptp(find_tags(image)[4], axis=0) == pytest.approx([8 * cell] * 2, abs=0.5)

  def test_nothing_is_found_in_clutter_or_darkness(self):
    assert find_tags(render("narrow_road", pose_at(0, 0, 0), markers={})) == {}
    assert find_tags(np.zeros((1208, 1928), dtype=np.uint8)) == {}
    assert find_tags(np.random.default_rng(0).integers(0, 255, (1208, 1928), dtype=np.uint8)) == {}

  def test_a_number_seen_twice_is_dropped(self):
    image = np.full((240, 320), 120, dtype=np.uint8)
    image[20:120, 20:120] = image[20:120, 180:280] = draw_tag(3, 10)
    assert find_tags(image) == {}


class TestPose:
  @pytest.mark.parametrize("pose", [pose_at(0, 0, 0), pose_at(-6, 0.8, -7), pose_at(-9, -1.5, 9, z=0.08, pitch_deg=1.5), pose_at(-3, 0.3, 4)])
  def test_the_car_is_found_from_noisy_corners(self, pose):
    found = find_pose(exact_sights(pose, noise=0.3), KNOWN).pose
    assert found[:2] == pytest.approx(pose[:2], abs=0.12)
    assert found[5] == pytest.approx(pose[5], abs=math.radians(1.0))

  def test_no_known_marker_means_no_answer(self):
    assert find_pose(exact_sights(pose_at(-3, 0, 0)), {9: KNOWN[0]}) is None
    assert find_pose([], KNOWN) is None

  def test_a_moved_marker_is_noticed(self):
    moved = {**KNOWN, 1: KNOWN[1] + (0.0, 0.5, 0.0)}
    assert find_pose(exact_sights(pose_at(-1, 0, 0)), moved) is None

  def test_a_marker_is_located_from_the_spot(self):
    where = locate_marker(exact_sights(pose_at(0, 0, 0), noise=0.05), 2, SIZE, np.zeros(6))
    assert where == pytest.approx(KNOWN[2], abs=0.05)


  def test_a_small_marker_keeps_its_place_when_its_angle_is_unclear(self):
    sights = exact_sights(pose_at(0, 0, 0), noise=0.3)
    small = [(cam, {code: tags[code].mean(axis=0) + (tags[code] - tags[code].mean(axis=0)) * 0.3 for code in tags}) for cam, tags in sights]
    where = {code: locate_marker(small[1:], code, SIZE * 0.3, np.zeros(6)) for code in KNOWN}
    assert any(len(w) == 2 for w in where.values())
    for code, w in where.items():
      assert w.mean(axis=0) == pytest.approx(KNOWN[code].mean(axis=0), abs=0.25)

  def test_middle_lines_are_enough_from_two_places(self):
    pose = pose_at(-4, 0.8, -7)
    lines = {code: corners.mean(axis=0) + np.array([(0, 0, -SIZE / 2), (0, 0, SIZE / 2)]) for code, corners in KNOWN.items()}
    found = find_pose(exact_sights(pose, noise=0.3), lines).pose
    assert found[:2] == pytest.approx(pose[:2], abs=0.2)
    assert found[5] == pytest.approx(pose[5], abs=math.radians(2))
    one = exact_sights(pose, codes=(0,))
    assert find_pose(one, lines) is None  # the car could be anywhere around it
    off = pose + (0.3, 0.2, 0.0, 0.0, 0.0, math.radians(2))
    helped = find_pose(one, lines, Where(off, np.diag([0.1, 0.1, 1e-3, 1e-4, 1e-4, 2e-3])))
    assert np.hypot(*(helped.pose - pose)[:2]) < 0.6 * np.hypot(0.3, 0.2)
    far_off = Where(off + (3.0, 0, 0, 0, 0, 0), np.diag([0.01, 0.01, 1e-3, 1e-4, 1e-4, 1e-4]))
    assert find_pose(one, lines, far_off) is None

  @pytest.mark.parametrize("turns", range(4))
  def test_a_marker_hung_any_way_up_has_the_same_middle_line(self, turns):
    cam = camera("narrow_road")
    pixels = np.roll(cam.project(KNOWN[2]), turns, axis=0)
    center = KNOWN[2].mean(axis=0)
    assert upright(pixels) == pytest.approx(cam.project(center + np.array([(0, 0, -SIZE / 2), (0, 0, SIZE / 2)])), abs=0.1)


class TestGuide:
  def test_steering_signs(self):
    # openpilot's wheel angle is positive to the left, and curving right is positive here
    assert wheel_to_curvature(90.0, **ELANTRA) < 0
    assert curvature_to_wheel(wheel_to_curvature(123.0, **ELANTRA), **ELANTRA) == pytest.approx(123.0)
    assert Place(0, 0, 0).move(2.0, 0.1).y > 0

  @pytest.mark.parametrize("place,say", [
    (Place(-8, 0, 0), Say.STRAIGHT), (Place(-8, 1.0, 0), Say.LEFT), (Place(-8, -1.0, 0), Say.RIGHT),
    (Place(-3, 0.05, math.radians(-1)), Say.STRAIGHT), (Place(-0.05, 0, 0), Say.STOP),
    (Place(0.5, 0, 0), Say.BACK_UP), (Place(-1.0, 0.8, 0), Say.TRY_AGAIN), (Place(-3, 3.0, 0), Say.TRY_AGAIN)])
  def test_what_it_says(self, place, say):
    assert advise(place, Walls(), 0.0, **ELANTRA).say == say

  @pytest.mark.parametrize("start", [Place(-12, 1.5, 0), Place(-10, -1.0, math.radians(-8)), Place(-8, 0.6, math.radians(5))])
  def test_following_it_ends_in_the_spot(self, start):
    place = start
    while place.x < -0.05:
      place = place.move(0.05, float(np.clip(path_curvature(place), -0.18, 0.18)))
    assert abs(place.y) < 0.1
    assert abs(place.yaw) < math.radians(3)

  def test_walls(self):
    walls = Walls(left=0.5, front=0.6)
    assert walls.nearest(Place(0, 0, 0)) == ("left", pytest.approx(0.5))
    assert advise(Place(-1, 0, 0), walls, 0.0, **ELANTRA).wall is None
    assert advise(Place(-1, -0.3, 0), walls, 0.0, **ELANTRA).wall == ("left", pytest.approx(0.2))
    assert advise(Place(-1, -0.5, 0), walls, 0.0, **ELANTRA).say == Say.STOP
    assert Walls(front=0.4).nearest(Place(0.3, 0, 0)) == ("front", pytest.approx(0.1))
    # out on the street there is no wall beside the car
    assert advise(Place(-10, -2.0, 0), walls, 0.0, **ELANTRA).wall is None
    assert Place(0, 0, 0).corners()[0][0] == pytest.approx(NOSE)


class TestGround:
  LEVEL = (0.0, 0.0, 0.0)

  def screen(self, corners, place, tilt=LEVEL):
    cam = camera("wide_road")
    return to_screen(corners, place, tilt, 1.2, cam.intrinsics @ cam.from_car)

  def test_the_spot_is_where_the_camera_would_see_it(self):
    pose = pose_at(-9, 0.6, -4, z=0.05, pitch_deg=1.0)
    corners = np.array([(NOSE, -WIDTH / 2, 1.2), (NOSE, WIDTH / 2, 1.2), (NOSE - LENGTH, WIDTH / 2, 1.2), (NOSE - LENGTH, -WIDTH / 2, 1.2)])
    drawn = self.screen(spot_fill(), Place(*pose[[0, 1, 5]]), tuple(pose[2:5]))
    assert drawn == pytest.approx(camera("wide_road").project(seen_from(pose, corners)), abs=0.1)

  def test_it_slides_under_the_car_and_is_gone_once_parked(self):
    far, near = (self.screen(spot_fill(), Place(x, 0, 0)) for x in (-9, -2))
    assert far[:, 1].max() < near[:, 1].max()
    assert np.isfinite(near).all() and len(near) == 4
    assert len(self.screen(spot_fill(), Place(0.1, 0, 0))) == 0

  def test_walls_are_drawn_only_where_there_are_any(self):
    assert wall_lines(Walls()) == []
    left, front = wall_lines(Walls(left=0.5, front=0.6))
    assert max(y for _, y in left) == pytest.approx(-WIDTH / 2 - 0.5)
    assert min(x for x, _ in front) == pytest.approx(NOSE + 0.6)
    assert len(spot_lines()) == 4


class FakeMaster(dict):
  def __init__(self, speed=0.0, home=None, gear=car.CarState.GearShifter.drive):
    gps = SimpleNamespace(latitude=home[0], longitude=home[1], hasFix=True) if home else SimpleNamespace(hasFix=False)
    super().__init__(
      carState=SimpleNamespace(vEgo=speed, standstill=speed == 0, gearShifter=gear),
      extrinsicsCalibration=SimpleNamespace(calStatus=log.ExtrinsicsCalibration.Status.calibrated, rpyCalib=RPY.tolist(),
                                            wideFromDeviceEuler=WIDE.tolist()),
      deviceState=SimpleNamespace(deviceType="tizi"), narrowRoadCameraState=SimpleNamespace(sensor="ox03c10"), gpsLocationSP=gps)
    self.seen = dict.fromkeys(self, True)
    self.recv_time = dict.fromkeys(self, 100.0)


@pytest.fixture
def files(monkeypatch, tmp_path):
  for module in (spot, record):
    monkeypatch.setattr(module, "lanpilot_root", lambda: tmp_path / "lanpilot")
  monkeypatch.setattr(board.Paths, "shm_path", lambda: str(tmp_path))
  return tmp_path


CARPORT = Driveway({"carport": Spot(KNOWN)})


class TestDriveway:
  def test_it_is_kept_and_only_the_owner_can_read_it(self, files):
    assert load_driveway() == Driveway()
    save_driveway(Driveway({"carport": Spot({0: KNOWN[0]}, {1: KNOWN[1]}, Place(-9.0, 0.5, 0.1)), "house": Spot({2: KNOWN[2]})}, (10.0, 20.0)))
    kept = load_driveway()
    assert kept.home == (10.0, 20.0)
    assert kept.forks() == {"carport": Place(-9.0, 0.5, 0.1)}
    assert kept.spots["carport"].markers[1] == pytest.approx(KNOWN[1], abs=1e-3)
    assert list(kept.spots["house"].near) == [2]
    assert stat.S_IMODE(spot.spot_path().stat().st_mode) == 0o600

  def test_a_center_saved_before_becomes_a_middle_line(self, files):
    save_driveway(Driveway({"house": Spot({0: np.array([[3.0, -2.0, 0.1]])})}))
    assert load_driveway(0.2).spots["house"].near[0] == pytest.approx(np.array([[3.0, -2.0, 0.0], [3.0, -2.0, 0.2]]))

  @pytest.mark.parametrize("text", [
    "", "[]", "{}", '{"spots": 3, "home": null}', '{"spots": {}, "home": [1]}', '{"spots": {"house": {"near": {}, "far": {}, "fork": null}}, "home": null}',
    '{"spots": {"house": {"near": {"99": [[0,0,0]]}, "far": {}, "fork": null}}, "home": null}',
    '{"spots": {"house": {"near": {"1": [[0,0,1e9],[0,0,0],[0,0,0],[0,0,0]]}, "far": {}, "fork": null}}, "home": null}'])
  def test_a_broken_file_is_no_spot(self, files, text):
    spot.spot_path().parent.mkdir()
    spot.spot_path().write_text(text)
    assert load_driveway() == Driveway()

  def test_asks_are_taken_once_and_do_not_wait(self, files):
    board.ask("fork", 100.0)
    assert board.take_ask(101.0) == "fork"
    assert board.take_ask(101.0) is None
    board.ask("house", 100.0)
    assert board.take_ask(200.0) is None

  def test_status_round_trip(self, files):
    place = Place(1.0, 2.0, 3.0)
    status = board.Status(5.0, {"house": board.Sighting(place, (0.1, 0.2, 0.3))}, {"house": 3}, {"house": place},
                          [board.Mark(3, [[1.0, 2.0, 3.0]] * 4, True, False)], "saved", 4.0)
    board.write_status(status)
    assert board.read_status() == status
    for broken in ({"sightings": 3}, {}, {"sightings": {"house": {"place": 1, "tilt": [1]}}}):
      board.status_path().write_text(json.dumps(broken))
      assert board.read_status() is None


class TestFork:
  def test_how_far_it_is(self):
    fork = Place(-10.0, 2.0, math.radians(90))
    assert at_fork(Place(-10.0, -8.0, math.radians(90)), fork) == (Fork.FAR, pytest.approx(10.0))
    assert at_fork(Place(-10.0, -2.0, math.radians(80)), fork) == (Fork.NEAR, pytest.approx(4.0))
    assert at_fork(Place(-10.2, 1.8, math.radians(90)), fork)[0] == Fork.STOP
    assert at_fork(Place(-10.0, 3.0, math.radians(90)), fork)[0] == Fork.STOP

  def test_only_a_signal_switched_on_at_the_fork_picks(self):
    picker = Picker()
    picker.update(True, False, False, False)  # turning in off the street
    picker.update(True, False, True, False)  # and still on at the fork
    assert picker.pick is None
    picker.update(False, False, True, False)
    picker.update(True, True, True, False)  # hazard lights
    assert picker.pick is None
    picker.update(False, False, True, False)
    picker.update(True, False, True, False)
    assert picker.pick == "house"
    picker.update(False, False, True, False)
    assert picker.pick == "house"
    picker.update(False, True, True, False)
    assert picker.pick == "carport"
    picker.reset()
    assert picker.pick is None

  def test_the_house_can_be_on_the_right(self):
    picker = Picker()
    picker.update(False, True, True, True)
    assert picker.pick == "house"

  @pytest.mark.parametrize("place,reached", [
    (Place(-10, 0, 0), True), (Place(-10, 5, math.radians(-80)), True), (Place(-4, 4, math.radians(-80)), False), (Place(-2, 1.5, 0), False)])
  def test_whether_the_turn_can_be_made(self, place, reached):
    assert can_reach(place) == reached


class TestRecorder:
  @staticmethod
  def drive(recorder, t=100.0, seconds=5.0, speed=1.0, parked=False):
    for i in range(int(seconds * 20)):
      recorder.add((t + i / 20, 1, i / 20 * speed, 0.0, 0.0, speed, 50.0, 30.0, 1.0, 1.0, 5.0, 0.0, 1, 0, 0.0, 0, 1), parked)

  def test_a_press_starts_and_another_saves(self, files):
    recorder = Recorder()
    self.drive(recorder)
    recorder.toggle(100.0)
    self.drive(recorder)
    recorder.spot(101.0, "house", -4.0, 0.2, 0.1)
    recorder.save_ended(105.0)
    assert (recorder.on, recorder.said) == (True, "on")
    recorder.toggle(105.0)
    recorder.save_ended(105.0)
    assert (recorder.on, recorder.said, recorder.said_at) == (False, "saved", 105.0)
    path, = folder().iterdir()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    lines = summary(json.loads(path.read_text()))
    assert "100 rows" in lines[0] and "wheel to 50 deg left" in lines[1] and "never" in lines[2]
    assert any("| h -4.00 0.20 0.100" in line for line in lines)

  def test_it_ends_by_itself(self, files):
    for how in ({"parked": True}, {"speed": 6.0}, {"seconds": LONGEST + 1}):
      recorder = Recorder()
      recorder.toggle(100.0)
      self.drive(recorder, **how)
      recorder.save_ended(300.0)
      assert recorder.said == "saved"
    recorder.toggle(100.0)
    self.drive(recorder, speed=0.0, parked=True)  # not driven off yet
    recorder.save_ended(300.0)
    assert recorder.on

  def test_nothing_from_the_car_and_old_ones(self, files):
    recorder = Recorder()
    for _ in range(KEEP + 2):
      recorder.toggle(100.0)
      self.drive(recorder)
      recorder.toggle(105.0)
      recorder.save_ended(105.0)
    assert len(list(folder().iterdir())) == KEEP
    recorder.toggle(100.0)
    recorder.toggle(101.0)
    recorder.save_ended(101.0)
    assert recorder.said == "failed"


class TestParking:
  def save(self, what="carport", pose=None, sm=None, markers=MARKERS, parking=None):
    parking = parking or Parking(SIZE)
    parking.request(what, 100.0)
    pose = pose if pose is not None else pose_at(0, 0, 0)
    pictures = look(pose, markers=markers)
    for _ in range(LOOKS_TO_SAVE):
      status = parking.update(sm or FakeMaster(), 100.0, pictures, 100.0)
    return parking, status

  def test_park_once_and_be_guided_back_in(self, files):
    parking, status = self.save()
    assert (status.note, status.saved) == ("saved", {"carport": 3})
    assert status.sightings["carport"].place == Place(pytest.approx(0, abs=0.01), pytest.approx(0, abs=0.01), pytest.approx(0, abs=0.003))

    sm = FakeMaster(speed=1.5)
    parking = Parking(SIZE)  # another day
    for i, (x, y, yaw) in enumerate([(-12, 1.2, -5), (-9, 0.7, -5), (-6, 0.3, -3), (-3, 0.05, -1), (-0.5, 0, 0)]):
      place = parking.update(sm, 200.0 + 2 * i, look(pose_at(x, y, yaw), seed=i), 200.0 + 2 * i).sightings["carport"].place
      # closer is what matters, and it gets better on the way
      assert (place.x, place.y) == (pytest.approx(x, abs=0.05 - x * 0.03), pytest.approx(y, abs=0.05 - x * 0.03))
      assert place.yaw == pytest.approx(math.radians(yaw), abs=math.radians(1.5))

  def test_every_marker_it_reads_is_saved(self, files):
    """Small ones on two posts, where some look the same facing two ways."""
    size = 0.165
    posts = {0: (3.0, -2.0, -0.25), 1: (3.0, -2.0, 0.35), 2: (5.3, 1.9, -0.1), 3: (5.3, 1.9, 0.3)}

    def pictures(pose, seed):
      return [(n, find_tags(render(n, pose, {c: (*w, 0.0) for c, w in posts.items()}, seed, size))) for n in CAMERAS]

    parking = Parking(size)
    parking.request("house", 100.0)
    for i in range(LOOKS_TO_SAVE):
      status = parking.update(FakeMaster(), 100.0, pictures(pose_at(0, 0, 0), i % 3), 100.0)
    assert (status.note, status.saved) == ("saved", {"house": 4})
    parking = Parking(size)  # another day
    assert any(len(corners) == 2 for corners in parking.driveway.spots["house"].near.values())
    for i in range(5):
      place = parking.update(FakeMaster(), 200.0 + i / 2, pictures(pose_at(-4, 0.2, 2), 7 + i), 200.0 + i / 2)
    assert all(m.saved and len(m.corners) == 4 for m in place.marks)
    assert place.sightings["house"].place.x == pytest.approx(-4, abs=0.2)
    assert place.sightings["house"].place.y == pytest.approx(0.2, abs=0.2)

  def test_a_marker_can_be_added_from_farther_back(self, files):
    parking, _ = self.save(markers={0: MARKERS[0], 1: MARKERS[1]})
    parking, status = self.save("add", pose_at(-3, 0, 0), parking=parking)
    assert (status.note, status.saved) == ("saved", {"carport": 3})
    assert parking.driveway.spots["carport"].far[2].mean(axis=0) == pytest.approx(KNOWN[2].mean(axis=0), abs=0.15)
    assert self.save("add", pose_at(-3, 0, 0), parking=parking)[1].note == "nothing_new"

  def test_two_spots_and_a_fork(self, files):
    """The house spot is 4 m to the left of the carport and turned 35 degrees left. Its two markers stand ahead of it."""
    house = pose_at(-1.0, -4.0, -35)
    turn = rot_from_euler(house[3:])
    beside = {}
    for code, (x, y, z, yaw) in {4: (4.5, -0.8, 0.0, 5.0), 5: (4.8, 0.9, 0.1, -5.0)}.items():
      beside[code] = (*(turn @ (x, y, z) + house[:3]), yaw - 35.0)
    everything = MARKERS | beside

    parking, _ = self.save("carport", markers=MARKERS)
    parking, _ = self.save("house", house, markers=beside, parking=parking)
    fork = pose_at(-9.0, -1.0, -8)
    parking, status = self.save("fork", fork, markers=everything, parking=parking)
    assert status.note == "saved_fork"
    assert status.forks["carport"] == Place(pytest.approx(-9.0, abs=0.2), pytest.approx(-1.0, abs=0.2), pytest.approx(math.radians(-8), abs=0.03))
    assert status.forks.keys() == {"carport", "house"}

    # another day, 3 m before the fork, with only the carport's markers in sight
    parking = Parking(SIZE)
    status = parking.update(FakeMaster(speed=1.0), 300.0, look(pose_at(-11.8, -0.6, -8), seed=3), 300.0)
    for name, sighting in status.sightings.items():
      assert at_fork(sighting.place, status.forks[name])[1] == pytest.approx(2.8, abs=0.4)
    # what was learned at the fork places the car from the house spot too
    from_house = status.sightings["house"].place
    x, y = (rot_from_euler(house[3:]).T @ (pose_at(-11.8, -0.6, -8) - house)[:3])[:2]
    assert (from_house.x, from_house.y) == (pytest.approx(x, abs=0.5), pytest.approx(y, abs=0.5))

  def test_saving_a_spot_again_forgets_its_fork(self, files):
    parking, _ = self.save()
    parking, status = self.save("fork", pose_at(-6, 0, 0), parking=parking)
    assert status.forks
    assert not self.save(parking=parking)[1].forks

  def test_a_spot_saved_by_mistake_can_be_removed(self, files):
    parking, _ = self.save("carport")
    self.save("house", parking=parking)
    board.ask("remove_carport", 100.0)
    parking.request(board.take_ask(100.5), 100.5)
    status = parking.status(101.0)
    assert (status.note, status.saved) == ("removed", {"house": 3})
    assert load_driveway().spots.keys() == {"house"}
    assert "house" in Parking(SIZE).update(FakeMaster(), 102.0, look(pose_at(-3, 0, 0)), 102.0).sightings

  def test_the_screen_is_told_where_the_markers_are(self, files):
    parking = Parking(SIZE)
    pose = pose_at(-3, 0.2, 2)
    around = {code: (corners - pose[:3]) @ rot_from_euler(pose[3:]) for code, corners in KNOWN.items()}

    def marks():
      return {m.number: m for m in parking.update(FakeMaster(), 100.0, look(pose, markers={0: MARKERS[0], 1: MARKERS[1]}), 100.0).marks}

    new = marks()  # nothing is saved yet
    assert {n: (m.seen, m.saved) for n, m in new.items()} == {0: (True, False), 1: (True, False)}
    parking.driveway = CARPORT
    saved = marks()
    assert {n: (m.seen, m.saved) for n, m in saved.items()} == {0: (True, True), 1: (True, True), 2: (False, True)}
    assert np.array(saved[2].corners) == pytest.approx(around[2], abs=0.1)
    for n in (0, 1):  # in the right direction, at about the right distance
      corners = np.array(saved[n].corners)
      assert corners[:, 1:] / corners[:, :1] == pytest.approx(around[n][:, 1:] / around[n][:, :1], abs=0.002)
      assert corners[:, 0] == pytest.approx(around[n][:, 0], rel=0.1)

  def test_it_goes_on_without_the_markers(self, files):
    """Read once from 15 m back, then not again on a curved way in, with the speed 2% off and a drifting gyro."""
    motion = Motion()
    parking = Parking(SIZE, motion)
    parking.driveway = CARPORT
    car_at, t = Place(-15.0, 0.4, math.radians(-3)), 100.0
    sm = FakeMaster(speed=1.5)
    motion.drive(t, 0.0, 0.0)
    assert parking.update(sm, t, look(pose_at(car_at.x, car_at.y, -3)), t).sightings["carport"].carried == 0
    for i in range(180):  # 9 s
      t += 0.05
      rate = 0.15 * math.sin(i / 180 * 2 * math.pi)
      car_at = car_at.turn(1.5 * 0.05, rate * 0.05)
      motion.drive(t, 1.5 * 1.02, rate + math.radians(0.2))
    seen = parking.update(sm, t, [], t).sightings["carport"]
    assert seen.carried == pytest.approx(13.5, rel=0.05)
    assert (seen.place.x, seen.place.y) == (pytest.approx(car_at.x, abs=0.5), pytest.approx(car_at.y, abs=0.4))
    assert seen.place.yaw == pytest.approx(car_at.yaw, abs=math.radians(3))

    # one marker alone could face two ways, but only one fits how the car got here
    one = {0: MARKERS[0]}
    here = pose_at(car_at.x, car_at.y, math.degrees(car_at.yaw))
    seen = parking.update(sm, t, look(here, markers=one), t).sightings["carport"]
    assert seen.carried == 0
    assert (seen.place.x, seen.place.y) == (pytest.approx(car_at.x, abs=0.15), pytest.approx(car_at.y, abs=0.15))

    motion.drive(t + 5, 1.5, 0.0)  # it could be anywhere after a gap
    assert not parking.update(sm, t + 5, [], t + 5).sightings

  def test_it_does_not_go_on_forever(self, files):
    motion = Motion()
    parking = Parking(SIZE, motion)
    parking.driveway = CARPORT
    motion.drive(100.0, 0.0, 0.0)
    parking.update(FakeMaster(), 100.0, look(pose_at(-3, 0, 0)), 100.0)
    for i in range(1, 400):
      motion.drive(100 + i * 0.1, -1.0, 0.0)
      if i == 200:
        assert parking.update(FakeMaster(), 120.0, [], 120.0).sightings["carport"].place.x == pytest.approx(-23, abs=0.1)
    assert not parking.update(FakeMaster(), 139.9, [], 139.9).sightings

  def test_the_way_in_is_recorded_with_where_markers_put_the_car(self, files):
    parking, _ = self.save()
    parking.request("record", 100.0)
    TestRecorder.drive(parking.recorder)
    assert parking.update(FakeMaster(speed=1.0), 101.0, look(pose_at(-3, 0, 0)), 101.0).recording == "on"
    parking.request("record", 105.0)
    parking.recorder.save_ended(105.0)
    assert parking.status(105.0).recording == "saved"
    way = json.loads(next(folder().iterdir()).read_text())
    assert ["narrow_road", 0] in [r[1:3] for r in way["read"]] and any(" n0:" in line for line in summary(way))
    spotted, = way["spotted"]
    assert spotted[:2] == [1.0, "carport"] and spotted[2] == pytest.approx(-3, abs=0.15)

  def test_why_it_could_not_save(self, files):
    assert self.save(markers={})[1].note == "no_markers"
    assert self.save("add")[1].note == "no_spot"
    assert self.save("fork")[1].note == "no_spot"
    assert self.save(sm=FakeMaster(speed=1.0))[1].note == "moving"
    uncalibrated = FakeMaster()
    uncalibrated["extrinsicsCalibration"].calStatus = log.ExtrinsicsCalibration.Status.uncalibrated
    assert self.save(sm=uncalibrated)[1].note == "not_calibrated"
    assert load_driveway() == Driveway()

  def test_it_only_looks_slowly_and_at_home(self, files):
    home, away = (10.0, 20.0), (10.1, 20.0)
    parking = Parking(SIZE)
    assert not parking.should_look(FakeMaster(1.0), 100.0)  # nothing saved
    assert not parking.should_look(FakeMaster(), 100.0)
    assert parking.should_look(FakeMaster(gear=car.CarState.GearShifter.park), 100.0)  # to try new markers
    save_driveway(replace(CARPORT, home=home))
    parking = Parking(SIZE)
    assert parking.should_look(FakeMaster(1.0, home), 100.0)
    assert parking.should_look(FakeMaster(1.0), 100.0)  # no GPS: the markers decide
    assert not parking.should_look(FakeMaster(1.0, away), 100.0)
    assert not parking.should_look(FakeMaster(15 * CV.MPH_TO_MS, home), 100.0)
