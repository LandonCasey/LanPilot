// The part of a turn's form that shows how it was driven, and how the car will take it.
import { MPH, toMph } from "./geo.js";
import { atTurn, FEET, GRID, interpolate, passAt, profile } from "./tuning.js";

const $ = (id) => document.getElementById(id);
const MAX_PASSES = 7;
const MAX_DRIVES = 12; // to look through for them
const [WIDTH, HEIGHT, LEFT, RIGHT, TOP, BOTTOM] = [340, 190, 26, 8, 8, 34];
const [FAR, PAST] = [600, 60]; // ft shown before and after the turn
const EXAMPLE = 200; // ft, where the reading under the chart starts

let mark = null; // the turn in the form; it has early_ft once it is tuned
let passes = []; // on the owner's own pedals
let wayKnown = false;
let speeds = []; // m/s, for the car
let topMph = 50;

const x = (feet) => LEFT + ((FAR - feet) / (FAR + PAST)) * (WIDTH - LEFT - RIGHT);
const y = (mph) => TOP + (1 - mph / topMph) * (HEIGHT - TOP - BOTTOM);
const automatic = () => Math.max(5, toMph(atTurn(profile(passes, { speed_mph: 85 }))));

export const tunerSpeed = () => (mark.early_ft !== undefined || !passes.length || mark.speed_mph === undefined ? Number($("mark-speed").value) : mark.speed_mph);

export async function showTuner(turn, passesOf) {
  mark = turn;
  $("tuner").hidden = !turn;
  $("early").disabled = !turn; // so that it doesn't stop the other forms
  passes = [];
  wayKnown = false;
  if (!turn) return;
  $("early").value = turn.early_ft ?? 0;
  $("tuner-figure").hidden = true;
  $("tuner-status").textContent = "Looking for your drives through this turn…";
  $("untune").hidden = turn.early_ft === undefined;
  const found = [];
  let known = false;
  let failed = false;
  try {
    let looked = 0;
    for await (const { rows, times } of passesOf(turn)) {
      if (mark !== turn) return;
      for (const time of times) {
        const pass = passAt(rows, turn, time);
        known ||= Boolean(pass);
        if (pass?.own) found.push(pass);
      }
      if (found.length >= MAX_PASSES || ++looked >= MAX_DRIVES) break;
    }
  } catch {
    failed = true;
  }
  if (mark !== turn || !$("mark-dialog").open) return;
  passes = found.slice(0, MAX_PASSES);
  wayKnown = known;
  if (passes.length && turn.early_ft === undefined) $("mark-speed").value = Math.min(automatic(), turn.speed_mph);
  draw();
  if (failed) $("tuner-status").textContent = "Couldn't load your drives. You can still set the speeds.";
}

function status() {
  const times = `${passes.length} ${passes.length === 1 ? "time" : "times"}`;
  if (!wayKnown) return "No recorded drive takes this turn yet. The car needs one before it can slow for it.";
  if (mark.early_ft !== undefined) return "Tuned by you.";
  if (!passes.length) return "You had cruise on every time. Set the speeds here, or drive it once with cruise off.";
  return `Goes by how you drove it, ${times}. Change a number to tune it.`;
}

function svg(tag, attributes, text) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  if (text !== undefined) node.textContent = text;
  return node;
}

const grid = GRID.map((m) => m * FEET);
function line(values, className) {
  const points = grid.flatMap((feet, i) => (feet <= FAR && feet >= -PAST && !Number.isNaN(values[i]) && values[i] / MPH <= topMph ? [`${x(feet).toFixed(1)},${y(values[i] / MPH).toFixed(1)}`] : []));
  return svg("polyline", { points: points.join(" "), class: className });
}

function draw() {
  if (!mark) return;
  $("tuner-status").textContent = status();
  $("untune").hidden = mark.early_ft === undefined || !passes.length;
  const planned = wayKnown && (passes.length > 0 || mark.early_ft !== undefined);
  $("tuner-figure").hidden = !planned;
  if (!planned) return;
  const speed_mph = Number($("mark-speed").value) || mark.speed_mph;
  speeds = profile(passes, mark.early_ft === undefined ? { speed_mph: mark.speed_mph } : { ...mark, speed_mph });
  const shown = passes.flatMap((p) => p.v.filter((v, i) => grid[i] <= FAR && !Number.isNaN(v)));
  topMph = Math.max(30, Math.ceil(Math.max(...(shown.length ? shown : [50 * MPH]), atTurn(speeds)) / MPH / 10) * 10);

  const step = topMph > 50 ? 20 : 10;
  const marks = [];
  for (let mph = 0; mph <= topMph; mph += step) {
    marks.push(svg("line", { x1: LEFT, x2: WIDTH - RIGHT, y1: y(mph), y2: y(mph), class: "grid" }), svg("text", { x: LEFT - 5, y: y(mph) + 4, "text-anchor": "end" }, mph));
  }
  for (const feet of [600, 400, 200]) marks.push(svg("text", { x: x(feet), y: HEIGHT - 18, "text-anchor": feet === 600 ? "start" : "middle" }, feet));
  marks.push(svg("text", { x: x(0), y: HEIGHT - 18, "text-anchor": "middle" }, "turn"), svg("text", { x: x(300), y: HEIGHT - 3, "text-anchor": "middle" }, "feet before the turn, speed in mph"),
    svg("line", { x1: x(0), x2: x(0), y1: TOP, y2: HEIGHT - BOTTOM, class: "turn" }));
  $("tuner-chart").replaceChildren(...marks, ...passes.map((p) => line(p.v, "drove")), line(speeds, "plan"));

  $("tuner-legend").replaceChildren(...[["plan", "What the car aims for"], ...(passes.length ? [["", passes.length > 1 ? `Your last ${passes.length} times` : "How you drove it"]] : [])].map(([kind, text]) => {
    const item = document.createElement("li");
    const swatch = document.createElement("span");
    swatch.className = `swatch ${kind}`;
    item.append(swatch, text);
    return item;
  }));
  read(EXAMPLE);
}

function read(feet) {
  $("tuner-chart").querySelector(".cross")?.remove();
  $("tuner-chart").append(svg("line", { x1: x(feet), x2: x(feet), y1: TOP, y2: HEIGHT - BOTTOM, class: "cross" }));
  const at = (values) => interpolate(feet / FEET, GRID, values);
  const yours = passes.map((p) => at(p.v)).filter((v) => !Number.isNaN(v)).map(toMph).sort((a, b) => a - b);
  const car = toMph(at(speeds));
  const you = yours.length ? `, you ${yours[0] === yours.at(-1) ? yours[0] : `${yours[0]} to ${yours.at(-1)}`}` : "";
  const where = feet === 0 ? "At the turn" : feet > 0 ? `${feet} ft before` : `${-feet} ft after`;
  $("tuner-readout").textContent = `${where}: car ${car > topMph ? "at its set speed" : `up to ${car} mph`}${you}${you ? " mph" : ""}`;
}

function point(event) {
  const box = $("tuner-chart").getBoundingClientRect();
  const share = (((event.clientX - box.left) / box.width) * WIDTH - LEFT) / (WIDTH - LEFT - RIGHT);
  read(Math.round(Math.min(FAR, Math.max(-PAST, FAR - share * (FAR + PAST))) / 10) * 10);
}
$("tuner-chart").addEventListener("pointerdown", point);
$("tuner-chart").addEventListener("pointermove", point);

function tune() {
  if (!mark) return;
  mark.early_ft = Math.round(Math.min(300, Math.max(0, Number($("early").value) || 0)));
  draw();
}
$("early").addEventListener("input", tune);
$("mark-speed").addEventListener("input", tune);
for (const [id, by] of [["later", -25], ["earlier", 25]]) {
  $(id).addEventListener("click", () => {
    $("early").value = Math.min(300, Math.max(0, (Number($("early").value) || 0) + by));
    tune();
  });
}
$("untune").addEventListener("click", () => {
  delete mark.early_ft;
  $("early").value = 0;
  mark.speed_mph = automatic();
  $("mark-speed").value = mark.speed_mph;
  draw();
});
