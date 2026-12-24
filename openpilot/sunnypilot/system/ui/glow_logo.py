"""
Copyright (c) 2026-, Zeph Leggett.

This file is part of zoompilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import raylib_nb as rl

from openpilot.system.ui.lib.application import gui_app

# a glow travelling around the LanPilot logo, prebuilt as a square sprite-sheet atlas
ASSET = "../../sunnypilot/selfdrive/assets/images/spinner_lanpilot_glow.png"
# the whole logo lit, as two cells: the white character, then the blue lane lines
LIT_ASSET = "../../sunnypilot/selfdrive/assets/images/spinner_lanpilot_lit.png"
FRAMES = 75
GRID = 9
FPS = 30.0

# the finale, in seconds from its start: the character lights up, then the lane lines, then a short hold
WHITE_FADE = (0.0, 0.4)
BLUE_FADE = (0.9, 1.4)
FINALE_END = 1.8


def fade(t: float, span: tuple[float, float]) -> float:
  x = min(max((t - span[0]) / (span[1] - span[0]), 0.0), 1.0)
  return x * x * (3.0 - 2.0 * x)


class GlowLogo:
  """The boot spinner's logo. The frame comes from the global clock, so the loop keeps no
  per-frame state and skips frames rather than slowing when the UI drops one."""

  def __init__(self):
    self._atlas = gui_app.texture(ASSET)
    self._cell = self._atlas.width // GRID
    self._lit = gui_app.texture(LIT_ASSET)
    self._finale_start: float | None = None

  def finish(self) -> None:
    if self._finale_start is None:
      self._finale_start = rl.get_time()

  @property
  def finished(self) -> bool:
    return self._finale_start is not None and rl.get_time() - self._finale_start >= FINALE_END

  def draw(self, center: rl.Vector2, size: float) -> None:
    dst = rl.Rectangle(center.x - size / 2.0, center.y - size / 2.0, size, size)
    frame = int(rl.get_time() * FPS) % FRAMES
    if self._finale_start is None:
      self._draw_frame(frame, dst, 1.0)
      return

    t = rl.get_time() - self._finale_start
    white = fade(t, WHITE_FADE)
    self._draw_frame(0, dst, 1.0)  # unlit, so the lane lines stay dim until their turn
    self._draw_frame(frame, dst, 1.0 - white)
    self._draw_cell(self._lit, 0, 0, self._lit.height, dst, white)
    self._draw_cell(self._lit, 1, 0, self._lit.height, dst, fade(t, BLUE_FADE))

  def _draw_frame(self, frame: int, dst: rl.Rectangle, alpha: float) -> None:
    self._draw_cell(self._atlas, frame % GRID, frame // GRID, self._cell, dst, alpha)

  @staticmethod
  def _draw_cell(texture: rl.Texture, column: int, row: int, cell: int, dst: rl.Rectangle, alpha: float) -> None:
    src = rl.Rectangle(column * cell, row * cell, cell, cell)
    rl.draw_texture_pro(texture, src, dst, rl.Vector2(0, 0), 0.0, rl.Color(255, 255, 255, round(255 * alpha)))
