#!/usr/bin/env python3
"""
Finds which bit on the car's network is a steering wheel button. It only listens and sends nothing.

Park, turn the car on, then on the comma: cd /data/openpilot && python tools/lanpilot/find_button.py
"""
import time
from collections import defaultdict

import openpilot.cereal.messaging as messaging

ROUNDS = 4
SECONDS = 3.0
REACTION = 1.0  # s after each prompt that are ignored
MAX_SHOWN = 15

Key = tuple[int, int]  # bus, address


def listen(sock, seconds: float) -> dict[Key, tuple[int, int, int]]:
  """For each message: the bits that were always 1, the bits that were always 0, and its length in bits."""
  messaging.drain_sock_raw(sock)
  ones: dict[Key, int] = {}
  zeros: dict[Key, int] = {}
  sizes: dict[Key, int] = {}
  end = time.monotonic() + seconds
  while time.monotonic() < end:
    for event in messaging.drain_sock(sock, wait_for_one=True):
      for can in event.can:
        if can.src > 2:  # what the comma sent itself
          continue
        key, value, size = (can.src, can.address), int.from_bytes(can.dat, "little"), len(can.dat) * 8
        mask = (1 << size) - 1
        ones[key] = ones.get(key, mask) & value
        zeros[key] = zeros.get(key, mask) & ~value & mask
        sizes[key] = size
  return {key: (ones[key], zeros[key], sizes[key]) for key in ones}


def matching_bits(released: list[dict], held: list[dict]) -> dict[Key, list[int]]:
  """Bits that held one value whenever the button was down, and the other whenever it was up."""
  found = defaultdict(list)
  phases = released + held
  for key in set.intersection(*(set(p) for p in phases)):
    def always(which: int, group: list[dict], key=key) -> int:
      result = -1
      for phase in group:
        result &= phase[key][which]
      return result
    bits = (always(0, held) & always(1, released)) | (always(1, held) & always(0, released))
    found[key] = [bit for bit in range(phases[0][key][2]) if bits >> bit & 1]
  return {key: bits for key, bits in found.items() if bits}


def main():
  sock = messaging.sub_sock("can", timeout=1000)
  if not listen(sock, 1.0):
    print("Nothing from the car. Is it on, and is the comma connected?")
    return
  released, held = [], []
  for n in range(ROUNDS):
    for text, group in (("LET GO  of the button", released), ("HOLD    the button", held)):
      print(f"{n + 1}/{ROUNDS}  {text}", flush=True)
      time.sleep(REACTION)
      group.append(listen(sock, SECONDS))
  print("\nDone, you can let go.")
  found = matching_bits(released, held)
  if not found:
    print("No match: this button isn't on the wires the comma can hear.")
  for (bus, address), bits in sorted(found.items())[:MAX_SHOWN]:
    print(f"bus {bus}  message {address:#x}  bits {bits}")


if __name__ == "__main__":
  main()
