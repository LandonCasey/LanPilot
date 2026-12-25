import os
from dataclasses import replace

import numpy as np
import pytest

from openpilot.common.constants import CV
from openpilot.sunnypilot.lanpilot import chime
from openpilot.sunnypilot.lanpilot.passing import SHOW_TIME, STUCK_TIME, PassAdvisor, Traffic

MPH = CV.MPH_TO_MS
STUCK = Traffic(speed=58 * MPH, set_speed=70 * MPH, limit=65 * MPH, steering=True, lead_distance=45., lead_speed=58 * MPH,
                far_left_line=0.9, left_blind_spot=False, signaling=False)
FREE = replace(STUCK, lead_distance=None, speed=70 * MPH)


class Drive:
  def __init__(self):
    self.advisor, self.now = PassAdvisor(), 100.

  def go(self, seconds, traffic=STUCK, may_show=True) -> float:
    """Seconds the question was up."""
    shown = 0
    for _ in range(round(seconds * 20)):
      self.now += 0.05
      shown += self.advisor.update(self.now, traffic, may_show)
    return shown / 20


class TestPassing:
  def test_it_asks_once_for_a_few_seconds(self):
    drive = Drive()
    assert drive.go(STUCK_TIME - 1) == 0
    assert drive.go(300) == pytest.approx(SHOW_TIME, abs=0.2)

  def test_it_asks_again_only_after_getting_free(self):
    drive = Drive()
    drive.go(60)
    drive.go(5, FREE)
    assert drive.go(60) == 0
    drive.go(15, FREE)
    assert drive.go(60) > 4

  @pytest.mark.parametrize("change", [
    {"limit": 55 * MPH}, {"limit": 0.}, {"steering": False}, {"set_speed": 0.}, {"set_speed": 60 * MPH}, {"lead_distance": None},
    {"lead_distance": 200.}, {"speed": 30 * MPH, "lead_speed": 30 * MPH}, {"lead_speed": 69 * MPH},
    {"far_left_line": 0.1}, {"left_blind_spot": True}, {"signaling": True}])
  def test_it_stays_quiet(self, change):
    assert Drive().go(60, replace(STUCK, **change)) == 0

  def test_a_60_limit_counts(self):
    assert Drive().go(30, replace(STUCK, limit=60 * MPH)) > 4

  def test_it_waits_for_the_blind_spot_to_clear(self):
    drive = Drive()
    assert drive.go(40, replace(STUCK, left_blind_spot=True)) == 0
    assert drive.go(1) > 0.9

  @pytest.mark.parametrize("change", [{"signaling": True}, {"left_blind_spot": True}])
  def test_it_goes_at_once_and_stays_gone(self, change):
    drive = Drive()
    assert drive.go(STUCK_TIME + 1) > 0
    assert drive.go(1, replace(STUCK, **change)) == 0
    assert drive.go(60) == 0

  def test_a_short_flicker_of_the_lead_is_forgiven(self):
    drive = Drive()
    drive.go(15)
    drive.go(1, replace(STUCK, lead_distance=None))
    assert drive.go(6) > 0


class TestChime:
  @pytest.fixture(autouse=True)
  def path(self, monkeypatch, tmp_path):
    monkeypatch.setattr(chime, "ring_path", lambda: tmp_path / "chime")

  def test_it_plays_once_and_quietly(self):
    player = chime.Chime(48000)
    player.poll(allowed=True)
    assert not player.get(4096).any()
    chime.ring()
    player.poll(allowed=True)
    played = np.concatenate([player.get(4096) for _ in range(20)])
    assert 0.2 < np.abs(played).max() <= 0.38
    player.poll(allowed=True)
    assert not player.get(4096).any()

  def test_an_old_ring_is_not_played_at_startup(self):
    chime.ring()
    player = chime.Chime(48000)
    player.poll(allowed=True)
    assert not player.get(4096).any()

  def test_an_alert_silences_and_drops_it(self):
    player = chime.Chime(48000)
    chime.ring()
    player.poll(allowed=True)
    assert player.get(4096).any()
    player.poll(allowed=False)
    assert not player.get(4096).any()
    os.utime(chime.ring_path(), (1, 1))
    player.poll(allowed=False)
    player.poll(allowed=True)
    assert not player.get(4096).any()
