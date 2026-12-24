#!/usr/bin/env python3
"""
Makes the parking guide's markers as a PDF for letter paper.

  tools/lanpilot/print_markers.py markers.pdf            eight markers, one per sheet, 6.5 in black squares
  tools/lanpilot/print_markers.py markers.pdf --large    each on four sheets to join, 13 in black squares

Every marker has its own number. Use each number once: two spots need markers with different numbers.
"""
import argparse
from pathlib import Path

from openpilot.sunnypilot.lanpilot.parking.tags import CELLS, CODES, code_bits

INCH = 72
PAGE_W, PAGE_H = 8.5, 11.0
SMALL, LARGE = 6.5, 13.0  # in, as parkingd.py expects
JOIN = 0.5  # in from the sheet's edge to where four sheets meet, out of the way of printer margins


def text(x: float, y: float, size: int, words: str) -> str:
  return f"0 g BT /F {size} Tf {x * INCH:.2f} {y * INCH:.2f} Td ({words}) Tj ET"


def marker(code: int, left: float, top: float, size: float) -> list[str]:
  """Drawing commands. left and top are of the black square, in inches from the sheet's bottom left."""
  cell = size / CELLS
  bits = code_bits(CODES[code])
  draw = ["0 g", f"{left * INCH:.3f} {(top - size) * INCH:.3f} {size * INCH:.3f} {size * INCH:.3f} re f", "1 g"]
  for row in range(6):
    for column in range(6):
      if bits[row, column]:
        # a hair over, so neighbors don't show a seam
        x, y, side = (left + (column + 1) * cell) * INCH - 0.1, (top - (row + 2) * cell) * INCH - 0.1, cell * INCH + 0.2
        draw.append(f"{x:.3f} {y:.3f} {side:.3f} {side:.3f} re f")
  return draw


def small_pages(code: int) -> list[list[str]]:
  left, top = (PAGE_W - SMALL) / 2, PAGE_H - 1.5
  return [[*marker(code, left, top, SMALL),
           text(1, 2.6, 16, f"Marker {code}          top is up"),
           text(1, 2.2, 11, "Print at 100% \\(actual size\\). The black square must measure 6.5 inches across."),
           text(1, 1.9, 11, "Keep the white border around it. Mount it flat on something stiff, facing the car.")]]


def large_pages(code: int) -> list[list[str]]:
  pages = []
  for down in range(2):
    for across in range(2):
      # where the marker's middle lands on this sheet: near the corner where the four meet
      x = PAGE_W - JOIN if across == 0 else JOIN
      y = JOIN if down == 0 else PAGE_H - JOIN
      # cut lines stay off the marker: a pale line across it would look like a gap to the camera
      end_x, end_y = PAGE_W if across else 0, 0 if down else PAGE_H
      from_x, from_y = x + (LARGE / 2 if across else -LARGE / 2), y + (-LARGE / 2 if down else LARGE / 2)
      cut = [f"0.6 G 0.5 w {x * INCH} {from_y * INCH} m {x * INCH} {end_y * INCH} l S",
             f"{from_x * INCH} {y * INCH} m {end_x * INCH} {y * INCH} l S"]
      clip_x, clip_y = (0 if across == 0 else x), (y if down == 0 else 0)
      clip_w = x if across == 0 else PAGE_W - x
      clip_h = PAGE_H - y if down == 0 else y
      square = ["q", f"{clip_x * INCH} {clip_y * INCH} {clip_w * INCH} {clip_h * INCH} re W n",
                *marker(code, x - LARGE / 2, y + LARGE / 2, LARGE), "Q"]
      name = f"Marker {code}, {('top', 'bottom')[down]} {('left', 'right')[across]}"
      words_y = PAGE_H - 1.2 if down == 0 else 1.2
      pages.append([*square, *cut, text(1.8, words_y, 14, name),
                    text(1.8, words_y - 0.3, 10, "Print at 100%. Cut along the gray lines, then join the four with no white showing."),
                    text(1.8, words_y - 0.5, 10, "The whole black square must measure 13 inches.")])
  return pages


def make_pdf(pages: list[list[str]]) -> bytes:
  objects = ["<< /Type /Catalog /Pages 2 0 R >>",
             f"<< /Type /Pages /Count {len(pages)} /Kids [{' '.join(f'{4 + 2 * i} 0 R' for i in range(len(pages)))}] >>",
             "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
  for i, page in enumerate(pages):
    stream = "\n".join(page)
    box, fonts = f"[0 0 {PAGE_W * INCH:g} {PAGE_H * INCH:g}]", "<< /Font << /F 3 0 R >> >>"
    objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox {box} /Resources {fonts} /Contents {5 + 2 * i} 0 R >>")
    objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
  out, starts = "%PDF-1.4\n", []
  for i, body in enumerate(objects):
    starts.append(len(out))
    out += f"{i + 1} 0 obj\n{body}\nendobj\n"
  table = "".join(f"{s:010d} 00000 n \n" for s in starts)
  count, start = len(objects) + 1, len(out)
  out += f"xref\n0 {count}\n0000000000 65535 f \n{table}trailer << /Size {count} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n"
  return out.encode("ascii")


def main():
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument("output", type=Path)
  parser.add_argument("--large", action="store_true")
  parser.add_argument("--count", type=int, default=8, choices=range(1, len(CODES) + 1), metavar=f"1-{len(CODES)}")
  args = parser.parse_args()
  make = large_pages if args.large else small_pages
  args.output.write_bytes(make_pdf([page for code in range(args.count) for page in make(code)]))


if __name__ == "__main__":
  main()
