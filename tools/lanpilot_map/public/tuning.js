// The speeds the car slows with for a saved turn, from the drives that took it. The comma works out the same ones:
// openpilot/sunnypilot/lanpilot/turn_slow.py, with the same names. test/turn_profile.json holds both to it.
import { distance, MPH } from "./geo.js";

export const FEET = 1 / 0.3048;
const [BEFORE, AFTER, STEP] = [450, 25, 5]; // m
export const GRID = Array.from({ length: (BEFORE + AFTER) / STEP + 1 }, (_, i) => i * STEP - AFTER); // meters left to the turn
const TURN = AFTER / STEP; // its place in GRID
export const NO_LIMIT = 255; // speeds here are in m/s, and this one asks for nothing
const AT_CORNER = 30;
const MIN_APPROACH = 60;
const OWN_PEDALS_FROM = 60;
const OWN_PEDALS = 0.8;
const MIN_CORNER_SPEED = 2.5;
const SLOWEST_BRAKING = 1;

export function interpolate(x, xs, ys, outside = false) {
  if (x < xs[0] || x > xs.at(-1)) return outside ? NaN : x < xs[0] ? ys[0] : ys.at(-1);
  let i = xs.findIndex((other) => other >= x);
  if (i === 0) i = 1;
  const width = xs[i] - xs[i - 1];
  return width ? ys[i - 1] + ((ys[i] - ys[i - 1]) * (x - xs[i - 1])) / width : ys[i];
}

// One time through the turn, at the time the drive's list of turns has for it: { v, own }, or null.
// v is the speed at each GRID distance (NaN off the drive), own whether it was on the driver's own pedals.
export function passAt(rows, { at }, time) {
  let corner = -1;
  let nearest = AT_CORNER;
  rows.forEach((row, i) => {
    const away = Math.abs(row.t - time) < 60 ? distance([row.lat, row.lon], at) : Infinity;
    if (away < nearest) [corner, nearest] = [i, away];
  });
  if (corner < 0) return null;
  const along = [0];
  for (let i = 1; i < rows.length; i++) along.push(along[i - 1] + distance([rows[i - 1].lat, rows[i - 1].lon], [rows[i].lat, rows[i].lon]));
  const left = along.map((m) => along[corner] - m);
  if (left[0] < MIN_APPROACH) return null;
  const close = rows.filter((_, i) => left[i] >= 0 && left[i] <= OWN_PEDALS_FROM);
  const [xs, ys] = [left.toReversed(), rows.map((r) => r.v).reverse()];
  return { v: GRID.map((m) => interpolate(m, xs, ys, true)), own: close.filter((r) => r.set === 0).length >= OWN_PEDALS * close.length };
}

function median(values) {
  const sorted = values.toSorted((a, b) => a - b);
  const middle = sorted.length >> 1;
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
}

// The speed to have at each GRID distance. early_ft is there once the turn was tuned: then speed_mph is the speed to
// turn at, reached that far before it. Without it, speed_mph can only lower the usual speed of the passes.
export function profile(passes, { speed_mph, early_ft }) {
  const usual = GRID.map((_, i) => (passes.length ? median(passes.map((p) => (Number.isNaN(p.v[i]) ? NO_LIMIT : p.v[i]))) : NO_LIMIT));
  const saved = speed_mph * MPH;
  const tuned = early_ft !== undefined;
  const corner = Math.max(tuned ? saved : Math.min(saved, ...usual.filter((_, i) => GRID[i] >= -20 && GRID[i] <= 0)), MIN_CORNER_SPEED);
  const speeds = usual.map((v) => Math.max(v, corner));
  // away from the turn, both ways, it never gets slower again
  for (let i = TURN + 1; i < speeds.length; i++) speeds[i] = Math.max(speeds[i], speeds[i - 1]);
  for (let i = TURN - 2; i >= 0; i--) speeds[i] = Math.max(speeds[i], speeds[i + 1]);
  for (const i of [TURN - 2, TURN - 1, TURN]) speeds[i] = corner;
  // no harder braking than this anywhere on the way
  const next = (v) => Math.sqrt(v ** 2 + 2 * SLOWEST_BRAKING * STEP);
  for (let i = TURN + 1; i < speeds.length; i++) speeds[i] = Math.min(speeds[i], next(speeds[i - 1]));
  for (let i = TURN - 1; i >= 0; i--) speeds[i] = Math.min(speeds[i], next(speeds[i + 1]));
  const [xs, ys] = [GRID.slice(TURN), speeds.slice(TURN)];
  return speeds.map((v, i) => (GRID[i] >= 0 ? interpolate(GRID[i] - (early_ft ?? 0) / FEET, xs, ys) : v));
}

export const atTurn = (speeds) => speeds[TURN];
