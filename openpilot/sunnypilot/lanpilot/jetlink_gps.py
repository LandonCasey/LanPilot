"""
Takes the Jetson's GPS positions off Jetlink's USB cable, so they need no Wi-Fi.

On the Jetson, lanpilot_gps.py leaves its newest message in a file, and Jetlink's server adds that file to the telemetry
it sends back with the driving model's output. That needs a Jetlink server that has "extra" telemetry; with any other,
nothing arrives here and Wi-Fi is the only way. modeld holds the cable, so it passes each message on, unopened, to
usb_gps, which checks it exactly as it does one from Wi-Fi.

This runs in modeld's frame loop: it never waits and never raises.
"""
import socket

PORT = 5610  # usb_gps's
ASK_EVERY = 2  # frames; Jetlink's server reads its telemetry no more than 10 times a second


class JetlinkGps:
  def __init__(self, enabled: bool):
    self._sock: socket.socket | None = None
    self._frame = 0
    self._last = None
    if enabled:
      try:
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.setblocking(False)
      except OSError:
        pass

  def ask(self, model):
    """What to hand run() as after_enqueue: Jetlink asks for telemetry on the frames that have one."""
    if self._sock is None or getattr(model, "client", None) is None:
      return None
    self._frame += 1
    return _nothing if self._frame % ASK_EVERY == 0 else None

  def relay(self, model) -> None:
    if self._sock is None:
      return
    try:
      message = model.client.last_state["extra"]["gps"]
      if message == self._last:
        return
      # The first one may have been in the file for a while. One that changes is new
      first, self._last = self._last is None, message
      if not first:
        self._sock.sendto(bytes.fromhex(message), ("127.0.0.1", PORT))
    except Exception:  # the small model is driving, no positions in the telemetry, or usb_gps isn't listening yet
      pass


def _nothing() -> None:
  pass
