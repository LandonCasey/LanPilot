// Pure helpers, shared with the tests.

export const MPH = 0.44704;
const EARTH_RADIUS = 6371008.8;
const rad = (deg) => (deg * Math.PI) / 180;

export const toMph = (metersPerSecond) => Math.round(metersPerSecond / MPH);
export const miles = (meters) => (meters / 1609.344).toFixed(1);

export function distance([lat1, lon1], [lat2, lon2]) {
  const north = rad(lat2 - lat1) * EARTH_RADIUS;
  const east = rad(lon2 - lon1) * EARTH_RADIUS * Math.cos(rad((lat1 + lat2) / 2));
  return Math.hypot(north, east);
}

// Degrees clockwise from north.
export function heading([lat1, lon1], [lat2, lon2]) {
  const east = (lon2 - lon1) * Math.cos(rad((lat1 + lat2) / 2));
  return ((Math.atan2(east, lat2 - lat1) * 180) / Math.PI + 360) % 360;
}

export function compass(degrees) {
  return ["north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest"][Math.round(degrees / 45) % 8];
}

export async function decodeTrack(base64) {
  const bytes = Uint8Array.from(atob(base64), (c) => c.charCodeAt(0));
  const text = await new Response(new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"))).text();
  const { columns, rows } = JSON.parse(text);
  return rows.map((row) => Object.fromEntries(columns.map((name, i) => [name, row[i]])));
}

export function nearest(rows, at) {
  let best = { index: -1, meters: Infinity };
  rows.forEach((row, index) => {
    const meters = distance([row.lat, row.lon], at);
    if (meters < best.meters) best = { index, meters };
  });
  return best;
}

// The drive's own points between two spots on it, in the direction it was driven, thinned to at most max.
export function pathAlong(rows, from, to, max = 1500) {
  const [a, b] = from < to ? [from, to] : [to, from];
  const points = rows.slice(a, b + 1).map((r) => [r.lat, r.lon]);
  const step = Math.ceil(points.length / max);
  return points.filter((_, i) => i % step === 0 || i === points.length - 1);
}

// Consecutive rows of one color, each run sharing its last point with the next so the line has no gaps.
export function runs(rows, classify) {
  const out = [];
  for (let i = 1; i < rows.length; i++) {
    const kind = classify(rows[i]);
    const point = [rows[i].lat, rows[i].lon];
    const last = out.at(-1);
    if (last?.kind === kind) last.points.push(point);
    else out.push({ kind, points: [[rows[i - 1].lat, rows[i - 1].lon], point] });
  }
  return out;
}

export const SPEEDS = [
  { label: "Under 15", below: 15, color: "#f6c9ff" },
  { label: "15–30", below: 30, color: "#dc8cf2" },
  { label: "30–45", below: 45, color: "#b04fd6" },
  { label: "45–60 mph", below: 60, color: "#7a22a8" },
  { label: "Over 60", below: Infinity, color: "#3d0a5e" },
];
export const speedKind = (row) => SPEEDS.findIndex((s) => row.v / MPH < s.below);

export const LIMITS = [
  { label: "Car and map agree", color: "#1b9e77" },
  { label: "They differ", color: "#e6194b" },
  { label: "Car only", color: "#2f7ed8" },
  { label: "Map only", color: "#f0b429" },
  { label: "Neither", color: "#b8b0bd" },
];
export function limitKind(row) {
  const [car, map] = [toMph(row.car), toMph(row.map)];
  if (car && map) return Math.abs(car - map) <= 1 ? 0 : 1;
  if (car) return 2;
  return map ? 3 : 4;
}

const SAME_TURN_METERS = 40;
const SAME_TURN_DEGREES = 45;

const degreesApart = (a, b) => Math.abs(((a - b + 540) % 360) - 180);

// The same corner taken the same way.
export const sameTurn = (a, b, degrees = SAME_TURN_DEGREES) =>
  a.dir === b.dir && degreesApart(a.hdg, b.hdg) < degrees && distance([a.lat, a.lon], [b.lat, b.lon]) < SAME_TURN_METERS;

function median(values) {
  const sorted = values.toSorted((a, b) => a - b);
  const middle = sorted.length >> 1;
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
}

// Every drive's turns with the repeats joined, most driven first. Each has the usual place and speeds of its passes.
export function mergeTurns(drives) {
  const groups = [];
  for (const drive of drives) {
    for (const turn of drive.turns) {
      const known = groups.find((g) => sameTurn(g[0], turn));
      if (known) known.push(turn);
      else groups.push([turn]);
    }
  }
  return groups.map((passes) => {
    const usual = (name) => median(passes.map((t) => t[name]));
    const signaled = passes.filter((t) => t.signal_m !== null);
    // headings are averaged as offsets, so that 359 and 1 make 0
    const offset = median(passes.map((t) => ((t.hdg - passes[0].hdg + 540) % 360) - 180));
    return {
      dir: passes[0].dir, passes: passes.length, signaled: signaled.length,
      lat: usual("lat"), lon: usual("lon"), hdg: (passes[0].hdg + offset + 360) % 360,
      v_min: usual("v_min"), v_approach: usual("v_approach"),
    };
  }).sort((a, b) => b.passes - a.passes);
}
