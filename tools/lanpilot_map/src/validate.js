// Shapes of what the app stores. Each check returns a clean copy, or null.

export const DRIVE_ID = /^[0-9]{1,12}-[0-9a-f]{8}$/;
const MAX_TRACK_CHARS = 1_800_000; // a D1 row holds 2 MB
const MAX_TURNS = 1000;
const MAX_PATH = 2000;
const MAX_WINDOWS = 6;
const MAX_EARLY_FT = 300;
const CLOCK = /^([01][0-9]|2[0-3]):[0-5][0-9]$/;

const number = (x, min, max) => typeof x === "number" && x >= min && x <= max;
const point = (p) => Array.isArray(p) && p.length === 2 && number(p[0], -90, 90) && number(p[1], -180, 180);
const road = (p) => Array.isArray(p) && p.length >= 2 && p.length <= MAX_PATH && p.every(point);
const time = (x) => typeof x === "string" && CLOCK.test(x);
const window = (w) => Array.isArray(w) && w.length === 2 && w.every(time) && w[0] < w[1];
const optional = (x, check) => x === null || check(x);

function cleanTurn(t) {
  const ok = t && number(t.t, 0, 1e6) && point([t.lat, t.lon]) && ["left", "right"].includes(t.dir) && number(t.angle, 0, 720) &&
    number(t.hdg, 0, 360) && number(t.v_min, 0, 100) && number(t.v_approach, 0, 100) && optional(t.signal_m, (x) => number(x, 0, 5000));
  if (!ok) return null;
  const { t: time, lat, lon, dir, angle, hdg, v_min, v_approach, signal_m } = t;
  return { t: time, lat, lon, dir, angle, hdg, v_min, v_approach, signal_m };
}

export function cleanDrive(d, id) {
  if (!d || d.id !== id || !DRIVE_ID.test(id)) return null;
  if (!number(d.start_ms, 0, 1e14) || !number(d.duration_s, 0, 1e6) || !number(d.distance_m, 0, 1e8)) return null;
  if (!number(d.car_limit_share, 0, 1) || !number(d.map_limit_share, 0, 1)) return null;
  if (typeof d.track !== "string" || d.track.length > MAX_TRACK_CHARS || !/^[A-Za-z0-9+/]+=*$/.test(d.track)) return null;
  if (!Array.isArray(d.turns) || d.turns.length > MAX_TURNS) return null;
  const turns = d.turns.map(cleanTurn);
  if (turns.includes(null)) return null;
  return { ...d, turns };
}

export function cleanMark(m) {
  if (!m || typeof m.name !== "string" || m.name.length > 80) return null;
  if (m.kind === "stop") {
    return point(m.at) && number(m.hdg, 0, 360) ? { kind: "stop", name: m.name.trim(), at: m.at, hdg: m.hdg } : null;
  }
  if (!Number.isInteger(m.speed_mph) || !number(m.speed_mph, 5, 85)) return null;
  const common = { kind: m.kind, name: m.name.trim(), speed_mph: m.speed_mph };
  if (m.kind === "speed") {
    return road(m.path) && typeof m.both_ways === "boolean" ? { ...common, path: m.path, both_ways: m.both_ways } : null;
  }
  if (m.kind === "school") { // hours in local time, day 1 is Monday
    const ok = road(m.path) && Array.isArray(m.hours) && m.hours.length >= 1 && m.hours.length <= MAX_WINDOWS && m.hours.every(window) &&
      Array.isArray(m.days) && m.days.length >= 1 && m.days.every((d) => Number.isInteger(d) && number(d, 1, 7)) && new Set(m.days).size === m.days.length;
    return ok ? { ...common, path: m.path, hours: m.hours.toSorted(), days: m.days.toSorted() } : null;
  }
  if (m.kind === "turn") {
    const ok = point(m.at) && number(m.hdg, 0, 360) && ["left", "right"].includes(m.dir) && ["boolean", "undefined"].includes(typeof m.chime);
    if (!ok || !(m.early_ft === undefined || (Number.isInteger(m.early_ft) && number(m.early_ft, 0, MAX_EARLY_FT)))) return null;
    // early_ft is only there once the turn was tuned
    return { ...common, at: m.at, hdg: m.hdg, dir: m.dir, chime: m.chime ?? true, ...(m.early_ft === undefined ? {} : { early_ft: m.early_ft }) };
  }
  return null;
}
