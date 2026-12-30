import os

import pytest

os.environ["BIG"] = "1"

pytestmark = pytest.mark.usefixtures("gui")

BUTTON = 192


@pytest.fixture
def drawn(monkeypatch):
  """What the sign writes and the box it draws, for a name and a button size."""
  import raylib_nb as rl
  from openpilot.selfdrive.ui.sunnypilot.onroad import model_name
  boxes, texts = [], []
  monkeypatch.setattr(model_name.rl, "draw_rectangle_rounded", lambda box, *_: boxes.append(box))
  monkeypatch.setattr(model_name, "gui_label", lambda _, text, *a, **k: texts.append(text))

  def _draw(name, button_size, width=2100):
    boxes.clear()
    texts.clear()
    monkeypatch.setattr(model_name.ui_state, "home_model_name", name)
    sign = model_name.ModelNameSign()
    sign.button_size = button_size
    sign.render(rl.Rectangle(30, 30, width, 1020))
    return texts, boxes
  return _draw


@pytest.mark.parametrize("name", [None, ""])
def test_nothing_without_a_name(drawn, name):
  assert drawn(name, 0) == ([], [])


def test_in_the_corner_or_beside_the_button(drawn):
  texts, (corner,) = drawn("MDMV3", 0)
  assert texts == ["MDMV3"]
  assert corner.x + corner.width == pytest.approx(2100)
  _, (beside,) = drawn("MDMV3", BUTTON)
  assert beside.x + beside.width < 2100 - BUTTON
  assert beside.y + beside.height / 2 == pytest.approx(60 + BUTTON / 2)


def test_a_long_name_stays_clear_of_the_speed(drawn):
  # the narrowest view, with the sidebar open; three digits of speed reach about 170 px from the center
  _, (box,) = drawn("A model with a very long name indeed", BUTTON, width=1800)
  assert box.x > 30 + 1800 / 2 + 170
