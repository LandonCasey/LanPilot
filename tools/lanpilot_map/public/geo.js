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

// Whether a road runs that way within so many meters of a spot.
export function covers(mark, at, hdg, meters = 30) {
  return mark.path.some((point, i) => {
    if (i === 0) return false;
    const from = mark.path[i - 1];
    const length = distance(from, point);
    const toward = degreesApart(heading(from, point), hdg);
    if (length < 1 || (toward > 40 && !(mark.both_ways && toward > 140))) return false;
    const share = Math.min(1, Math.max(0, (distance(from, at) * Math.cos(rad(heading(from, at) - heading(from, point)))) / length));
    return distance(at, [from[0] + (point[0] - from[0]) * share, from[1] + (point[1] - from[1]) * share]) < meters;
  });
}

const ROAD_GAP = 10; // points without the name, or with a crossing road's, that don't end a road

// The stretches of a drive on one named road, as { road, from, to, meters } with row numbers.
export function roadRuns(rows) {
  const out = [];
  rows.forEach(({ road }, i) => {
    if (!road) return;
    const known = out.findLast((r) => i - r.to <= ROAD_GAP && r.road === road);
    if (known) known.to = i;
    else out.push({ road, from: i, to: i });
  });
  // a crossing road's name, seen for a moment in the middle of another
  const real = out.filter((r) => !out.some((o) => o !== r && o.from < r.from && o.to > r.to));
  for (const r of real) {
    r.meters = 0;
    for (let i = r.from + 1; i <= r.to; i++) r.meters += distance([rows[i - 1].lat, rows[i - 1].lon], [rows[i].lat, rows[i].lon]);
  }
  return real;
}

// The way a drive was going at one of its points. Points on top of each other, from waiting, head nowhere.
export function headingAt(rows, i) {
  const at = (k) => [rows[k].lat, rows[k].lon];
  let [a, b] = [i, i];
  while (b < rows.length - 1 && distance(at(i), at(b)) < 10) b++;
  while (a > 0 && distance(at(a), at(b)) < 10) a--;
  return heading(at(a), at(b));
}

const MIN_GAP = 100; // meters without a mark that are worth offering

// The marked speeds along a driven road, in order, and its longest part without one ({ from, to } or null).
export function markedAlong(rows, { from, to }, marks) {
  const at = (i) => [rows[i].lat, rows[i].lon];
  const inside = rows.slice(from, to + 1);
  const box = (points) => [0, 1].map((k) => points.reduce(([low, high], p) => [Math.min(low, p[k]), Math.max(high, p[k])], [Infinity, -Infinity]));
  const here = box(inside.map((r) => [r.lat, r.lon]));
  const near = marks.filter((m) => m.kind === "speed" && box(m.path).every(([low, high], k) => low <= here[k][1] + 0.001 && high >= here[k][0] - 0.001));
  if (!near.length) return { found: [], gap: { from, to } };

  const step = Math.max(1, Math.ceil((to - from) / 200));
  const samples = [];
  for (let i = from; i < to; i += step) samples.push(i);
  samples.push(to);
  const found = [];
  let gap = null;
  let bare = null; // the part without a mark that is being walked, in samples
  samples.forEach((i, n) => {
    const hdg = headingAt(rows, i);
    const mark = near.filter((m) => covers(m, at(i), hdg)).sort((a, b) => a.speed_mph - b.speed_mph)[0];
    if (mark) {
      if (!found.includes(mark)) found.push(mark);
      bare = null;
      return;
    }
    if (bare) bare.last = n;
    else bare = { first: n, last: n };
    if (!gap || bare.last - bare.first > gap.last - gap.first) gap = bare;
  });
  if (!gap) return { found, gap: null };

  // a mark counts a little past its end, so go back to the end itself
  const ends = near.flatMap((m) => [m.path[0], m.path.at(-1)]);
  const toEnd = (i) => Math.min(...ends.map((end) => distance(end, at(i))));
  const meet = (inner, outer) => {
    let best = inner;
    const way = Math.sign(outer - inner);
    for (let i = inner; way && i !== outer + way; i += way) if (toEnd(i) < toEnd(best)) best = i;
    return best;
  };
  const first = gap.first === 0 ? from : meet(samples[gap.first], Math.max(from, samples[gap.first] - step - 10));
  const last = gap.last === samples.length - 1 ? to : meet(samples[gap.last], Math.min(to, samples[gap.last] + step + 10));
  return { found, gap: pathLength(pathAlong(rows, first, last)) >= MIN_GAP ? { from: first, to: last } : null };
}

export function pathLength(path) {
  let meters = 0;
  for (let i = 1; i < path.length; i++) meters += distance(path[i - 1], path[i]);
  return meters;
}

// The marked speeds as whole roads: stretches that meet end to end under one name are one road, in the order driven.
export function markedRoads(marks) {
  const speeds = marks.filter((m) => m.kind === "speed");
  const place = (m, end) => JSON.stringify([end, m.name, m.both_ways, m.enabled]);
  const starts = new Map(speeds.map((m) => [place(m, m.path[0]), m]));
  const ends = new Set(speeds.map((m) => place(m, m.path.at(-1))));
  const used = new Set();
  const walk = (first) => {
    const road = [];
    for (let m = first; m && !used.has(m); m = starts.get(place(m, m.path.at(-1)))) {
      used.add(m);
      road.push(m);
    }
    return road;
  };
  const first = speeds.filter((m) => !ends.has(place(m, m.path[0])));
  // what is left after those are loops, which start anywhere
  return [...first, ...speeds].map(walk).filter((road) => road.length);
}

// The spot on a path nearest to another spot, as meters along the path and meters away from it.
export function spotOn(path, at) {
  let best = { along: 0, away: Infinity };
  let before = 0;
  for (let i = 1; i < path.length; i++) {
    const [from, to] = [path[i - 1], path[i]];
    const length = distance(from, to);
    if (length === 0) continue;
    const share = Math.min(1, Math.max(0, (distance(from, at) * Math.cos(rad(heading(from, at) - heading(from, to)))) / length));
    const away = distance(at, [from[0] + (to[0] - from[0]) * share, from[1] + (to[1] - from[1]) * share]);
    if (away < best.away) best = { along: before + share * length, away };
    before += length;
  }
  return best;
}

// A path in pieces, cut at these meters along it (lowest first). Each piece starts on the very point the last one ends on.
export function cutPath(path, cuts) {
  const pieces = [[path[0]]];
  let before = 0;
  let next = 0;
  for (let i = 1; i < path.length; i++) {
    const [from, to] = [path[i - 1], path[i]];
    const length = distance(from, to);
    for (; next < cuts.length && cuts[next] < before + length; next++) {
      const share = (cuts[next] - before) / length;
      const spot = [0, 1].map((k) => Number((from[k] + (to[k] - from[k]) * share).toFixed(6)));
      if (String(pieces.at(-1).at(-1)) !== String(spot)) pieces.at(-1).push(spot);
      pieces.push([spot]);
    }
    if (pieces.at(-1).length > 1 || i === 1 || String(pieces.at(-1)[0]) !== String(to)) pieces.at(-1).push(to);
    before += length;
  }
  return pieces;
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
  { label: "Under 15", below: 15, color: "#c2ecff" },
  { label: "15–30", below: 30, color: "#5ccbff" },
  { label: "30–45", below: 45, color: "#009fe3" },
  { label: "45–60 mph", below: 60, color: "#0062b8" },
  { label: "Over 60", below: Infinity, color: "#002c5c" },
];
export const speedKind = (row) => SPEEDS.findIndex((s) => row.v / MPH < s.below);

export const LIMITS = [
  { label: "Car and map agree", color: "#1b9e77" },
  { label: "They differ", color: "#e6194b" },
  { label: "Car only", color: "#2f7ed8" },
  { label: "Map only", color: "#f0b429" },
  { label: "Neither", color: "#aab6bd" },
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
