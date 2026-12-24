"""A made-up commute for the tests: 45 mph road, signaled right turn, unsignaled left turn, a stop, home."""
import math

from openpilot.sunnypilot.lanpilot.drive_log import EARTH_RADIUS

MPH = 0.44704
ORIGIN = (39.0000, -98.0000)  # an empty spot in Kansas


def simulate(dt: float = 0.2) -> list[dict]:
  """Rows at 1/dt Hz, before the recorder thins them."""
  # (meters, speed at the end in m/s, total heading change in deg, signal, road, map limit mph, car limit mph)
  legs = [
    (900, 45 * MPH, 0, "", "Prairie Road", 45, 45),
    (200, 10 * MPH, 0, "r", "Prairie Road", 45, 45),
    (18, 10 * MPH, 90, "r", "Prairie Road", 45, 45),
    (700, 35 * MPH, 0, "", "Mill Street", 35, 0),
    (400, 35 * MPH, 25, "", "Mill Street", 35, 0),  # a bend, not a turn
    (150, 12 * MPH, 0, "", "Mill Street", 35, 30),
    (22, 12 * MPH, -90, "", "Mill Street", 35, 30),
    (500, 30 * MPH, 0, "", "Orchid Lane", 0, 30),
    (120, 0.5, 0, "", "Orchid Lane", 0, 30),
  ]
  rows = []
  t, north, east, heading, v = 0., 0., 0., 0., 5.
  for length, v_end, turn, sig, road, map_mph, car_mph in legs:
    start_v, done = v, 0.
    while done < length:
      # speed settles in the last 200 m of a slowing leg, or the first 200 m of a quickening one
      span = min(length, 200.)
      x = (done - (length - span)) / span if v_end < start_v else done / span
      v = start_v + (v_end - start_v) * min(max(x, 0.), 1.)
      step = max(v, 0.5) * dt
      heading += turn * step / length
      north += step * math.cos(math.radians(heading))
      east += step * math.sin(math.radians(heading))
      done += step
      t += dt
      rows.append({
        "t": round(t, 1),
        "lat": round(ORIGIN[0] + math.degrees(north / EARTH_RADIUS), 6),
        "lon": round(ORIGIN[1] + math.degrees(east / (EARTH_RADIUS * math.cos(math.radians(ORIGIN[0])))), 6),
        "v": round(v, 2),
        "hdg": round(heading % 360, 1),
        "sig": sig,
        "brake": int(v_end < start_v and x > 0),
        "set": 0.,
        "car": round(car_mph * MPH, 2),
        "map": round(map_mph * MPH, 2),
        "road": road,
      })
  return rows
