import os
import select
import subprocess
from openpilot.common.basedir import BASEDIR

FINISH = "<finish>"  # plays the logo's ending, then the spinner exits by itself
FINISH_TIMEOUT = 4.0  # s; a slow or broken screen must not hold up the boot


class StdinLines:
  """Non-blocking read of whole lines. Reads the descriptor itself: select() can't see lines that sys.stdin has buffered."""

  def __init__(self, fd: int):
    self._fd = fd
    self._partial = b""

  def read(self) -> list[str]:
    while select.select([self._fd], [], [], 0.0)[0]:
      data = os.read(self._fd, 4096)
      if not data:
        break
      self._partial += data
    *lines, self._partial = self._partial.split(b"\n")
    return [text for line in lines if (text := line.decode("utf8", "replace").strip())]


class Spinner:
  def __init__(self):
    try:
      self.spinner_proc = subprocess.Popen(["./spinner.py"],
                                           stdin=subprocess.PIPE,
                                           cwd=os.path.join(BASEDIR, "openpilot/system", "ui"),
                                           close_fds=True)
    except OSError:
      self.spinner_proc = None

  def __enter__(self):
    return self

  def update(self, spinner_text: str):
    if self.spinner_proc is not None and self.spinner_proc.stdin is not None:
      self.spinner_proc.stdin.write(spinner_text.encode('utf8') + b"\n")
      try:
        self.spinner_proc.stdin.flush()
      except BrokenPipeError:
        pass

  def update_progress(self, cur: float, total: float):
    self.update(str(round(100 * cur / total)))

  def finish(self):
    """Show the logo's ending and wait for it. Safe to call when the spinner never started."""
    if self.spinner_proc is not None:
      try:
        self.update(FINISH)
        self.spinner_proc.wait(timeout=FINISH_TIMEOUT)
      except (subprocess.TimeoutExpired, OSError):
        pass
    self.close()

  def close(self):
    if self.spinner_proc is not None:
      self.spinner_proc.terminate()  # lets it restore the display
      try:
        self.spinner_proc.communicate(timeout=2.)
      except subprocess.TimeoutExpired:
        self.spinner_proc.kill()
        print("WARNING: failed to stop spinner")
      self.spinner_proc = None

  def __del__(self):
    self.close()

  def __exit__(self, exc_type, exc_value, traceback):
    self.close()


if __name__ == "__main__":
  import time
  with Spinner() as s:
    s.update("Spinner text")
    time.sleep(5.0)
  print("gone")
  time.sleep(5.0)
