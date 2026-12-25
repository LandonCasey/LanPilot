"""
Prints a short report on the last real drives: speed limits, distance to the car ahead, steering, road
edges and errors on the car's network. Run it on the comma, parked:

  PYTHONPATH=/data/openpilot python drive_report.py [how many drives, 2 if left out] [logs folder]

It only reads the drives' logs and a few settings, and writes nothing. It leaves out the VIN,
device ids, dates, road names and positions, so the output is safe to paste in a chat.
"""
import glob
import os
import sys
from collections import Counter, defaultdict

import numpy as np
import zstandard

from openpilot.cereal import log
from openpilot.common.params import Params

LOGS = "/data/media/0/realdata"
DRIVES = 2
MIN_MOVING = 2.  # minutes above MOVING_SPEED; less is the car parked with the ignition on, or being moved
MOVING_SPEED = 10 / 2.23694
MPH = 2.23694
INCH = 39.3701
HALF_WIDTH = 1.826 / 2  # m, 2023 Elantra body without mirrors
EDGE_STD_MAX = 0.3  # m, the model is sure enough of the road edge
CLOSE = 0.3  # m from the car's side to the edge
CURVE_LAT_ACC = 0.5  # m/s^2, above this the road counts as curving
SETTINGS = ("SpeedLimitMode", "SpeedLimitPolicy", "SpeedLimitAutoLower", "SpeedLimitOffsetType", "SpeedLimitValueOffset",
            "AlphaLongitudinalEnabled", "LaneTurnDesire", "CameraOffset", "LiveTorqueParamsToggle", "EnforceTorqueControl")
SPEEDS_MPH = set(range(15, 85, 5))
SPEEDS_KPH = {round(s * 1.609) for s in SPEEDS_MPH}
MAX_PAYLOADS = 400  # a message that changes more than this is not showing a speed limit
RULED_OUT = {(0, 0x48A), (0, 0x20C)}  # look like speed limits, but follow blind spot and low speed states
CAR_AHEAD, CAMERA_AHEAD = (1, 0x5ED), (2, 0x42D)  # distances the car sends, layouts found in public logs of this model
NOTHING_AHEAD, CAMERA_NOTHING = 50.2, 150.  # m, 0x5ED shows exactly this and the camera about 200 with no car ahead
MIN_POSITION = 120  # model frames, 6 s; less says little
MAX_ERRORS = 12  # lines per drive
PANDA_COUNTERS = ("rxBufferOverflow", "txBufferOverflow", "safetyRxInvalid", "safetyTxBlocked", "spiErrorCount")
BUS_COUNTERS = ("totalRxLostCnt", "totalTxLostCnt", "totalErrorCnt", "canCoreResetCnt")


def read_events(path, quiet=False):
  """Every event up to the first damaged one: a drive's last file is often cut short."""
  with open(path, "rb") as f:
    raw = f.read()
  if path.endswith(".zst"):
    raw = zstandard.ZstdDecompressor().decompressobj().decompress(raw)
  events = log.Event.read_multiple_bytes(raw)
  while True:
    try:
      yield next(events)
    except StopIteration:
      return
    except Exception as e:
      if not quiet:
        print(f"note: one log file ends early ({type(e).__name__})")
      return


def routes(root):
  """Each route's segment folders in order, newest route first."""
  found = defaultdict(list)
  for d in glob.glob(os.path.join(root, "*--*--*")):
    name, _, seg = d.rpartition("--")
    if seg.isdigit():
      found[name].append((int(seg), d))
  newest = sorted(found.values(), key=lambda r: max(os.path.getmtime(d) for _, d in r), reverse=True)
  return [[d for _, d in sorted(r)] for r in newest]


def log_file(segment, small=False):
  names = ("rlog", "qlog")
  for name in reversed(names) if small else names:
    for path in (os.path.join(segment, name + ".zst"), os.path.join(segment, name)):
      if os.path.exists(path):
        return path
  return None


def minutes_moving(segments):
  """From the small logs, which are quick to read."""
  seconds, last = 0., None
  for path in filter(None, (log_file(d, small=True) for d in segments)):
    for event in read_events(path, quiet=True):
      if event.which() == "carState":
        if last is not None and event.carState.vEgo > MOVING_SPEED:
          seconds += min(max(event.logMonoTime - last, 0) * 1e-9, 1.)
        last = event.logMonoTime
  return seconds / 60


class Rises:
  """How far counters rose over the drive. They restart from zero when the panda does."""
  def __init__(self):
    self.last, self.total = {}, Counter()

  def update(self, key, value):
    self.total[key] += max(0, value - self.last.get(key, value))
    self.last[key] = value


def bits(dat, start, size):
  return int.from_bytes(dat, "little") >> start & (1 << size) - 1


class Report:
  def __init__(self):
    self.t0 = None
    self.t = 0.
    self.counts = Counter()
    self.v = self.angle = self.curvature = 0.
    self.lat_active = self.pressed = self.cruise = False
    self.blinker = ""
    self.car = {}
    # speed limits
    self.changes = defaultdict(list)  # what -> [(minute, value, mph)]
    self.shares = defaultdict(Counter)
    self.can = {}  # (bus, address) -> [count, last payload, {payloads} or None, [(minute, payload, mph)]]
    # distance to the car ahead
    self.ahead = []  # (car's distance, camera's distance or None), m
    self.camera_ahead = None
    # steering
    self.track = defaultdict(list)
    self.presses = 0
    self.learned = {}
    self.lane = defaultdict(list)
    self.edge = defaultdict(list)
    self.close = {}
    self.close_events = []
    # dropped messages
    self.rises = Rises()
    self.faults = set()
    self.bus_seen = None
    self.bus_errors = []  # [seconds, errors, resets, kind, mph, cruise, steering, seconds of the last rise]

  def change(self, what, value):
    seen = self.changes[what]
    if not seen or seen[-1][1] != value:
      seen.append((self.t / 60, value, round(self.v * MPH)))

  @property
  def road(self):
    if abs(self.curvature) * self.v ** 2 < CURVE_LAT_ACC:
      return "straight"
    return "left curve" if self.angle > 0 else "right curve"

  def add(self, event):
    which = event.which()
    self.counts[which] += 1
    handler = getattr(self, "on_" + which, None)
    if handler is None:
      return
    if which == "carState":  # the clock: some startup messages carry other times
      if self.t0 is None:
        self.t0 = event.logMonoTime
      self.t = (event.logMonoTime - self.t0) * 1e-9
    handler(getattr(event, which))

  def on_carParams(self, m):
    self.car = {"car": m.carFingerprint, "flags": m.flags, "openpilot gas/brake": m.openpilotLongitudinalControl,
                "steers down to mph": round(m.minSteerSpeed * MPH), "radar off": m.radarUnavailable} | \
               {k: v for k, v in self.car.items() if k.startswith("sp ")}

  def on_carParamsSP(self, m):
    self.car |= {"sp flags": m.flags, "sp nav limit msg": bool(m.flags & 2 ** 9), "sp camera limit msg": bool(m.flags & 2 ** 10),
                 "sp buttons": not m.pcmCruiseSpeed}

  def on_carState(self, m):
    self.v, self.angle = m.vEgo, m.steeringAngleDeg
    if m.steeringPressed and not self.pressed and self.lat_active and self.v > 2:
      self.presses += 1
    self.pressed = m.steeringPressed
    self.blinker = "left" if m.leftBlinker else "right" if m.rightBlinker else ""
    self.rises.update("carState canErrorCounter", m.canErrorCounter)
    self.shares["car messages valid"][m.canValid] += 1
    self.cruise = m.cruiseState.enabled
    if self.cruise:
      self.change("set speed", round(m.cruiseState.speedCluster * MPH))
    self.shares["cruise on"][m.cruiseState.enabled] += 1

  def on_carControl(self, m):
    self.lat_active = m.latActive
    self.shares["steering on"][m.latActive] += 1

  def on_carStateSP(self, m):
    self.change("limit from car", round(m.speedLimit * MPH))
    session = m.zoompilot.cruiseSession
    self.change("assist session", str(session.state))
    if str(session.lastIntent) not in ("none", "increment", "decrement"):
      self.shares["assist answers"][str(session.lastIntent)] += 1

  def on_liveMapDataSP(self, m):
    self.change("limit from map", round(m.speedLimit * MPH) if m.speedLimitValid else 0)

  def on_longitudinalPlanSP(self, m):
    resolver = m.speedLimit.resolver
    self.change("limit used", round(resolver.speedLimit * MPH) if resolver.speedLimitValid else 0)
    self.shares["limit source"][str(resolver.source)] += 1
    self.shares["speed decided by"][str(m.longitudinalPlanSource)] += 1

  def on_can(self, frames):
    for f in frames:
      bus = f.src
      if bus > 2:
        continue  # what the comma sent or forwarded
      key, dat = (bus, f.address), bytes(f.dat)
      entry = self.can.get(key)
      if entry is None:
        entry = self.can[key] = [0, None, set(), []]
      entry[0] += 1
      if key == CAMERA_AHEAD and len(dat) == 8:
        self.camera_ahead = bits(dat, 53, 11) * .1
      elif key == CAR_AHEAD and len(dat) >= 3:
        self.ahead.append((bits(dat, 8, 11) * .1, self.camera_ahead))
      if dat == entry[1]:
        continue
      entry[1] = dat
      if entry[2] is not None:
        entry[2].add(dat)
        if len(entry[2]) > MAX_PAYLOADS * 16:  # room for a rolling counter
          entry[2], entry[3] = None, []
        else:
          entry[3].append((self.t / 60, dat, round(self.v * MPH)))

  def on_controlsState(self, m):
    self.curvature = m.curvature
    if not self.lat_active or self.v < 2 or m.lateralControlState.which() != "torqueState":
      return
    s = m.lateralControlState.torqueState
    if not self.pressed:
      speed = "under 25" if self.v * MPH < 25 else "25 to 45" if self.v * MPH < 45 else "over 45"
      self.track[speed].append((s.desiredLateralAccel, s.actualLateralAccel, abs(s.output), s.saturated))

  def on_vehicleParameters(self, m):
    self.learned |= {"steer ratio": m.steerRatio, "stiffness": m.stiffnessFactor, "angle offset": m.angleOffsetAverageDeg}

  def on_lateralTorqueParameters(self, m):
    self.learned |= {"lat accel factor": m.latAccelFactorFiltered, "friction": m.frictionCoefficientFiltered,
                     "learned %": m.calPerc, "in use": m.useParams}

  def on_lateralDelay(self, m):
    self.learned |= {"steer delay s": m.lateralDelay}

  def on_modelV2(self, m):
    self.shares["big model"][m.big] += 1
    if self.v < 2:
      return
    who = "comma" if self.lat_active and not self.pressed else "you"
    probs, lanes = m.laneLineProbs, m.laneLines
    if len(probs) == 4 and len(lanes) == 4 and probs[1] > .5 and probs[2] > .5 and not self.blinker:
      # y points right and the car is at zero
      self.lane[who, self.road].append(-(lanes[1].y[0] + lanes[2].y[0]) / 2)
    edges, stds = m.roadEdges, m.roadEdgeStds
    for i, side in enumerate(("left", "right")):
      near = False
      if len(edges) == 2 and len(stds) == 2 and stds[i] < EDGE_STD_MAX and len(edges[i].y):
        gap = abs(edges[i].y[0]) - HALF_WIDTH
        self.edge[who, side].append(gap)
        near = gap < CLOSE
      self.track_close(side, near, gap if near else 0., who)

  def track_close(self, side, near, gap, who):
    if near:
      if side not in self.close:
        self.close[side] = [self.t, gap, round(self.v * MPH), who, self.blinker, self.road]
      elif gap < self.close[side][1]:
        self.close[side][1:] = [gap, round(self.v * MPH), who, self.blinker, self.road]
    elif side in self.close:
      event = self.close.pop(side)
      if self.t - event[0] >= .3:  # shorter is the model flickering
        self.close_events.append((side, *event))

  def on_pandaStates(self, pandas):
    for i, p in enumerate(pandas):
      for k in PANDA_COUNTERS:
        self.rises.update(f"panda {i} {k}", getattr(p, k))
      for bus in range(3):
        state = getattr(p, f"canState{bus}")
        for k in BUS_COUNTERS:
          self.rises.update(f"panda {i} bus {bus} {k}", getattr(state, k))
      self.faults |= {str(f) for f in p.faults}
      if i == 0:
        self.track_bus_errors(p.canState0)

  def track_bus_errors(self, state):
    seen = state.totalErrorCnt, state.canCoreResetCnt
    errors, resets = (max(0, now - before) for now, before in zip(seen, self.bus_seen or seen, strict=True))
    self.bus_seen = seen
    if not errors and not resets:
      return
    if self.bus_errors and self.t - self.bus_errors[-1][-1] < 1:  # one burst
      burst = self.bus_errors[-1]
      burst[1] += errors
      burst[2] += resets
      burst[-1] = self.t
    else:
      self.bus_errors.append([self.t, errors, resets, str(state.lastStoredError), round(self.v * MPH), self.cruise, self.lat_active, self.t])

  def limit_candidates(self):
    """Bytes that only ever show speed limit numbers. The signal may not be where we look today."""
    found = []
    for (bus, address), (count, _, payloads, history) in sorted(self.can.items()):
      if not payloads or count < 20 or (bus, address) in RULED_OUT:
        continue
      for i in range(min(map(len, payloads))):
        values = {p[i] for p in payloads} - {0, 254, 255}
        unit = "mph" if values <= SPEEDS_MPH else "km/h" if values <= SPEEDS_KPH else None
        if unit and len(values) >= 2:
          steps = []
          for minute, p, mph in history:
            if not steps or steps[-1][1] != p[i]:
              steps.append((minute, p[i], mph))
          if len(steps) <= MAX_PAYLOADS:
            found.append((len(values), bus, address, i, unit, steps))
    return sorted(found, key=lambda f: (-f[0], len(f[5])))[:8]

  def print(self):
    def steps(seen, limit=8):
      text = ", ".join(f"{m:.1f}m {v} @{mph}" for m, v, mph in seen[:limit])
      return text + (f" ... {len(seen)} in all" if len(seen) > limit else "") if seen else "never sent"

    def share(name):
      c = self.shares[name]
      return ", ".join(f"{k} {100 * n / c.total():.0f}%" for k, n in c.most_common()) or "no data"

    def on(name):
      c = self.shares[name]
      return f"{100 * c[True] / c.total():.0f}%" if c else "no data"

    print(f"{self.t / 60:.1f} minutes | steering on {on('steering on')} | cruise on {on('cruise on')} | big model {on('big model')}")

    print("\nSPEED LIMITS (minute value @your mph)")
    for what in ("limit from car", "limit from map", "limit used"):
      seen = self.changes[what]
      print(f"{what}: {steps(seen) if not seen or any(v for _, v, _ in seen) else 'none'}")
    print("set speed:", steps(self.changes["set speed"]))
    print("source:", share("limit source"), "| speed decided by:", share("speed decided by"))
    if answers := self.shares["assist answers"]:
      print("answers:", dict(answers))
    for name, address, i in (("camera sign message", 0x53E, 2), ("nav limit message", 0x544, 0)):
      entries = [self.can[bus, address] for bus in range(3) if (bus, address) in self.can]
      speeds = {p[i] for e in entries for p in e[2] or () if len(p) > i} - {0, 255}
      print(f"{name}: {('speeds ' + str(sorted(speeds)[:12]) if speeds else 'always blank') if entries else 'not sent'}")
    for _, bus, address, i, unit, seen in self.limit_candidates():
      print(f"maybe a limit: bus {bus} {address:#x} byte {i} {unit}: {steps(seen)}")

    print("\nCAR AHEAD (message 0x5ED)")
    self.print_ahead()

    print("\nSTEERING")
    print("learned:", {k: round(float(v), 3) for k, v in self.learned.items()}, "| you took the wheel:", self.presses)
    for speed, rows in self.track.items():
      want, got, output, limited = np.array(rows, dtype=float).T
      curve = np.abs(want) > CURVE_LAT_ACC
      ratio = f"{np.median(got[curve] / want[curve]):.2f}" if curve.sum() > 100 else "-"
      print(f"{speed} mph: {len(rows) / 6000:.1f} min, error {np.sqrt(np.mean((want - got) ** 2)):.2f} m/s2, turns {ratio} of what's asked, " +
            f"at the torque limit {100 * np.mean(output > .98):.1f}%, limited {100 * limited.mean():.1f}%")

    print("\nPOSITION (inches)")
    for (who, road), rows in sorted(self.lane.items()):
      if len(rows) >= MIN_POSITION:
        print(f"{who}, {road}: {np.median(rows) * INCH:+.0f} right of lane center, {len(rows) / 1200:.1f} min")
    for (who, side), rows in sorted(self.edge.items()):
      if len(rows) >= MIN_POSITION:
        p = np.percentile(rows, [1, 50]) * INCH
        print(f"{who}, gap to {side} road edge: closest 1% {p[0]:.0f}, usual {p[1]:.0f}")
    print(f"closer than {CLOSE * INCH:.0f} inches to an edge: {len(self.close_events)} times")
    for side, t, gap, mph, who, blinker, road in sorted(self.close_events, key=lambda e: e[2])[:5]:
      print(f"  {t / 60:.1f}m {side} edge {gap * INCH:.0f} in at {mph} mph, {road}, {who} steering{', blinker ' + blinker if blinker else ''}")

    print("\nCAR NETWORK")
    print(f"main bus errors: {sum(e[1] for e in self.bus_errors)} in {len(self.bus_errors)} bursts")
    biggest = sorted(self.bus_errors, key=lambda e: -e[1])[:MAX_ERRORS]
    for t, errors, resets, kind, mph, cruise, steering, end in sorted(biggest):
      print(f"  {t / 60:.2f}m {errors} errors, {resets} resets over {end - t:.1f} s, {kind}, {mph} mph, " +
            f"cruise {'on' if cruise else 'off'}, steering {'on' if steering else 'off'}")
    if len(self.bus_errors) > MAX_ERRORS:
      print(f"  only the {MAX_ERRORS} biggest are listed")
    print("counters that rose:", {k: n for k, n in self.rises.total.items() if n} or "none", "| faults:", sorted(self.faults) or "none")
    print("car messages valid:", on("car messages valid"))

  def print_ahead(self):
    if not self.ahead:
      return print("not sent by this car")
    seen = [(car, camera) for car, camera in self.ahead if abs(car - NOTHING_AHEAD) > .05]
    text = f"{len(self.ahead)} sent, a car ahead {100 * len(seen) / len(self.ahead):.0f}% of the time"
    if seen:
      distances = [car for car, _ in seen]
      text += f", {min(distances):.0f} to {max(distances):.0f} m"
    both = np.array([(car, camera) for car, camera in seen if camera is not None and camera < CAMERA_NOTHING])
    if len(both) >= 100:
      gap = np.abs(both[:, 0] - both[:, 1])
      text += f" | against the camera: usually {np.median(gap):.1f} m apart, 95% within {np.percentile(gap, 95):.1f} m"
      if both.std(axis=0).min() > .5:
        text += f", match {np.corrcoef(both.T)[0, 1]:.2f} of 1"
    print(text)


def main(root=LOGS, drives=DRIVES):
  params = Params()
  if not params.get_bool("IsOffroad"):
    return print("The car is on. Turn it off, wait a minute, and run this again.")
  os.nice(19)
  print("LANPILOT DRIVE REPORT 3")
  print("settings now:", {k: params.get(k, return_default=True) for k in SETTINGS})
  found = parked = 0
  for segments in routes(root):
    print("looking for your drives   ", end="\r", file=sys.stderr, flush=True)
    if minutes_moving(segments) < MIN_MOVING:
      parked += 1
      continue
    found += 1
    report_drive(found, segments)
    if found == drives:
      break
  print(f"\n{found} drives reported, {parked} parked or very short logs skipped")


def report_drive(number, segments):
  report, used = Report(), Counter()
  for n, segment in enumerate(segments, 1):
    print(f"drive {number}: reading {n} of {len(segments)}   ", end="\r", file=sys.stderr, flush=True)
    if (path := log_file(segment)) is None:
      used["missing"] += 1
      continue
    used[os.path.basename(path).split(".")[0]] += 1
    for event in read_events(path):
      report.add(event)
  print(f"\n===== DRIVE {number} (1 is the newest), files", dict(used))
  print(report.car)
  report.print()


if __name__ == "__main__":
  options = sys.argv[1:]
  count = int(options.pop(0)) if options and options[0].isdigit() else DRIVES
  main(options[0] if options else LOGS, max(count, 1))
