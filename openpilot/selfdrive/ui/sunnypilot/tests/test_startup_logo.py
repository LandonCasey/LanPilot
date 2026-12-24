import os

import pytest

os.environ["BIG"] = "1"

from openpilot.sunnypilot.system.ui import glow_logo

pytestmark = pytest.mark.usefixtures("gui")


@pytest.fixture
def play(monkeypatch, tmp_path):
  """Runs the logo at 20 fps from a made-up clock, and returns how long it stayed on the screen."""
  monkeypatch.setattr(glow_logo, "shown_marker", lambda: tmp_path / "shown")
  clock = [100.0]
  monkeypatch.setattr(glow_logo.rl, "get_time", lambda: clock[0])

  def run(first_frame=0.05, driving_from=float("inf")) -> float:
    logo, start, step = glow_logo.StartupLogo(), clock[0], first_frame
    while logo.active and clock[0] - start < 10:
      logo.draw(driving=clock[0] - start >= driving_from)
      clock[0] += step
      step = 0.05
    return clock[0] - start
  return run


def test_it_is_quick_and_plays_once_per_boot(play):
  assert 2.0 < play() < 2.4
  assert play() == 0


def test_a_slow_first_frame_does_not_skip_it(play):
  assert play(first_frame=1.5) > 3.3


def test_the_driving_screen_ends_it(play):
  assert play(driving_from=0.5) < 0.65


def test_a_build_that_showed_the_logo_is_not_followed_by_it_again(play):
  glow_logo.mark_shown()
  assert play() == 0
