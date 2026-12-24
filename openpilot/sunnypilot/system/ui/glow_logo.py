"""
Copyright (c) 2026-, Zeph Leggett.

This file is part of zoompilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import math
from pathlib import Path

import raylib_nb as rl

from openpilot.common.hardware.hw import Paths
from openpilot.system.ui.lib.application import gui_app

# the LanPilot logo as three square cells: the white character lit, the blue lane lines lit, the whole logo unlit
ASSET = "../../sunnypilot/selfdrive/assets/images/spinner_lanpilot.png"
WHITE, BLUE, UNLIT = range(3)

# the light running up the logo. Lengths are fractions of the logo's size; it is off the logo at both ends, so it loops
LOOP = 2.5  # s
LIGHT_FROM, LIGHT_TO = 1.2, -0.2
LIGHT_WIDTH = 0.133
STRIPS = 240  # the light is drawn in about this many strips

# the finale, in seconds from its start: the character lights up, then the lane lines, then a short hold
WHITE_FADE = (0.0, 0.4)
BLUE_FADE = (0.9, 1.4)
FINALE_END = 1.8
INTRO_OUT = (1.8, 2.1)  # StartupLogo only: it clears to show the screen behind it
MAX_STEP = 0.1  # s; the UI's first frames are slow, and must not skip the animation


def fade(t: float, span: tuple[float, float]) -> float:
  x = min(max((t - span[0]) / (span[1] - span[0]), 0.0), 1.0)
  return x * x * (3.0 - 2.0 * x)


def draw_cell(texture: rl.Texture, cell: int, dst: rl.Rectangle, alpha: float, top: float = 0.0, height: float = 1.0) -> None:
  """Draws a cell, or only the part of its height from `top` on, where it would be in `dst`."""
  side = texture.height
  src = rl.Rectangle(cell * side, top * side, side, height * side)
  part = rl.Rectangle(dst.x, dst.y + top * dst.height, dst.width, height * dst.height)
  rl.draw_texture_pro(texture, src, part, rl.Vector2(0, 0), 0.0, rl.Color(255, 255, 255, round(255 * alpha)))


class GlowLogo:
  """The boot spinner's logo. The light's place comes from the global clock, so the loop keeps no
  per-frame state and skips ahead rather than slowing when the UI drops a frame."""

  def __init__(self):
    self._texture = gui_app.texture(ASSET)
    self._finale_start: float | None = None

  def finish(self) -> None:
    if self._finale_start is None:
      self._finale_start = rl.get_time()

  @property
  def finished(self) -> bool:
    return self._finale_start is not None and rl.get_time() - self._finale_start >= FINALE_END

  def draw(self, center: rl.Vector2, size: int) -> None:
    # whole pixels, so that the strips meet exactly
    dst = rl.Rectangle(round(center.x - size / 2), round(center.y - size / 2), size, size)
    draw_cell(self._texture, UNLIT, dst, 1.0)
    if self._finale_start is None:
      self._draw_light(dst, 1.0)
      return

    t = rl.get_time() - self._finale_start
    white = fade(t, WHITE_FADE)
    self._draw_light(dst, 1.0 - white)
    draw_cell(self._texture, WHITE, dst, white)
    draw_cell(self._texture, BLUE, dst, fade(t, BLUE_FADE))

  def _draw_light(self, dst: rl.Rectangle, strength: float) -> None:
    size = int(dst.height)
    light = LIGHT_FROM + (LIGHT_TO - LIGHT_FROM) * (rl.get_time() / LOOP % 1.0)
    strip = max(size // STRIPS, 1)
    for y in range(0, size, strip):
      height = min(strip, size - y)
      alpha = strength * math.exp(-(((y + height / 2) / size - light) / LIGHT_WIDTH) ** 2)
      if alpha > 0.01:
        for cell in (WHITE, BLUE):
          draw_cell(self._texture, cell, dst, alpha, y / size, height / size)


def shown_marker() -> Path:
  """In memory, so it is gone after a reboot."""
  return Path(Paths.shm_path()) / "lanpilot_logo_shown"


def mark_shown() -> None:
  try:
    shown_marker().touch()
  except OSError:
    pass


class StartupLogo:
  """A quick logo as the UI opens, for a boot that had nothing to build and so no spinner: the character
  fades up, then the lane lines. Once per boot, and never over the driving screen."""

  def __init__(self):
    self._time = 0.0
    self._last: float | None = None
    self.active = not shown_marker().exists()
    if self.active:
      mark_shown()
      self._texture = gui_app.texture(ASSET)
      self._size = 720 if gui_app.big_ui() else 140

  def draw(self, driving: bool) -> None:
    if not self.active:
      return
    now = rl.get_time()
    self._time += min(now - self._last, MAX_STEP) if self._last is not None else 0.0
    self._last = now
    if driving or self._time >= INTRO_OUT[1]:
      self.active = False
      return

    visible = 1.0 - fade(self._time, INTRO_OUT)
    rl.draw_rectangle(0, 0, gui_app.width, gui_app.height, rl.Color(0, 0, 0, round(255 * visible)))
    dst = rl.Rectangle((gui_app.width - self._size) / 2, (gui_app.height - self._size) / 2, self._size, self._size)
    for cell, span in ((WHITE, WHITE_FADE), (BLUE, BLUE_FADE)):
      draw_cell(self._texture, cell, dst, fade(self._time, span) * visible)
