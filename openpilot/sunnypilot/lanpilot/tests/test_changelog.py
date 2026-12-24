"""The update screen shows LanPilot's own notes, not the ones that come in with zoompilot."""
from openpilot.common.basedir import BASEDIR
from openpilot.common.markdown import parse_markdown
from openpilot.common.version import get_changelog_path, get_release_notes
from openpilot.system.updated.updated import parse_release_notes


def test_update_screen_shows_lanpilot_notes():
  assert parse_release_notes(BASEDIR).startswith(b"<h1>LanPilot ")
  assert get_release_notes().startswith("LanPilot ")


def test_every_entry_parses():
  with open(get_changelog_path()) as f:
    for entry in f.read().split("\n\n"):
      html = parse_markdown(entry)
      assert html.startswith("<h1>LanPilot ")
      assert "<li>" in html


def test_falls_back_to_zoompilot_notes(tmp_path):
  # an earlier version staged as an update has no LanPilot file
  (tmp_path / "CHANGELOG.md").write_text("zoompilot v1\n============\n* One\n\nzoompilot v0\n============\n* Zero\n")
  assert get_release_notes(str(tmp_path)).startswith("zoompilot v1")
  notes = parse_release_notes(str(tmp_path))
  assert b"zoompilot v1" in notes and b"Zero" not in notes
