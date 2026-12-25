"""
A quiet chime for LanPilot's messages on the driving screen. The screen rings it and soundd plays it.

It has no message of its own, so it stays out of openpilot's alerts, which always come first.
"""
import os
from pathlib import Path

import numpy as np

from openpilot.common.hardware.hw import Paths

# two soft bamboo taps, low then high
NOTES = ((392.0, 0.0, 0.075), (587.3, 0.14, 0.09))  # Hz, when each starts and how fast it fades, both in seconds
OVERTONES = ((3.0, 0.2, 0.05), (5.1, 0.05, 0.02))  # times the note's pitch, share of it, and seconds to fade: the hollow sound
LENGTH = 0.7  # s
FADE_IN = 0.004  # s
FADE_OUT = 0.08  # s
LOUDNESS = 0.37  # of the volume the other sounds play at


def ring_path() -> Path:
  return Path(Paths.shm_path()) / "lanpilot_chime"


def ring() -> None:
  try:
    ring_path().touch()
    os.utime(ring_path())
  except OSError:  # a message without its chime is still a message
    pass


def make_sound(sample_rate: int) -> np.ndarray:
  t = np.arange(int(LENGTH * sample_rate)) / sample_rate
  sound = np.zeros_like(t)
  for pitch, start, decay in NOTES:
    since = np.maximum(t - start, 0.0)
    rise = np.minimum(since / FADE_IN, 1.0)
    tap = sum(share * np.sin(2 * np.pi * pitch * times * since) * np.exp(-since / fade)
              for times, share, fade in ((1.0, 1.0, decay), *OVERTONES))
    sound += tap * rise * rise * (3 - 2 * rise)
  sound *= np.minimum((LENGTH - t) / FADE_OUT, 1.0)  # end in silence
  return (LOUDNESS * sound / np.abs(sound).max()).astype(np.float32)


class Chime:
  """soundd's side."""

  def __init__(self, sample_rate: int):
    self._sound = make_sound(sample_rate)
    self._at = len(self._sound)  # the next sample to play; past the end is silence
    self._rung = self._stamp()

  @staticmethod
  def _stamp() -> int | None:
    try:
      return ring_path().stat().st_mtime_ns
    except OSError:
      return None

  def poll(self, allowed: bool) -> None:
    """Start if the screen rang. A ring that is not allowed to play is dropped, not saved for later."""
    stamp = self._stamp()
    if stamp != self._rung:
      self._rung = stamp
      if allowed and stamp is not None:
        self._at = 0
    if not allowed:
      self._at = len(self._sound)

  def get(self, frames: int) -> np.ndarray:
    part = self._sound[self._at:self._at + frames]
    self._at += len(part)
    return np.pad(part, (0, frames - len(part)))
