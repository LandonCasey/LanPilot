import { compass, cutPath, decodeTrack, distance, heading, limitKind, LIMITS, markedAlong, markedRoads, mergeTurns, miles, nearest, pathAlong, pathLength, roadRuns, runs, sameTurn, speedKind, SPEEDS, spotOn, toMph } from "./geo.js";
import { showTuner, tunerSpeed } from "./tuner.js";

const L = window.L;
const $ = (id) => document.getElementById(id);
const SNAP_METERS = 40;

const map = L.map("map", { zoomControl: true }).setView([39.5, -98.35], 4);
L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
  maxZoom: 19,
  attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
}).addTo(map);
map.attributionControl.setPrefix("Leaflet");
map.createPane("picked").style.zIndex = 390; // under the roads and signs
const pickedLayer = L.layerGroup().addTo(map);
const driveLayer = L.layerGroup().addTo(map);
const markLayer = L.layerGroup().addTo(map);
const mergedLayer = L.layerGroup();
const draftLayer = L.layerGroup().addTo(map);

let drives = [];
let marks = [];
let markItems = []; // the marks as the list shows them: a road's stretches are one item, { key, marks, path or at }
let open = null; // { drive, rows }
let colorBy = "speed";
let draft = null; // the mark being placed
let picked = null; // what was tapped last, on the map or in a list: { key, path or at }
let pickedBy = null; // the map tap that picked it

// ---------- helpers ----------

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

async function api(path, method = "GET", body) {
  const response = await fetch(`/api/${path}`, {
    method,
    redirect: "manual",
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body && JSON.stringify(body),
  });
  if (response.type === "opaqueredirect" || response.status === 403) {
    throw new Error("Your sign-in has expired. Reload the page to sign in again.");
  }
  if (!response.ok) throw new Error("That didn't work. Try again in a moment.");
  if (path.startsWith("marks") && method !== "GET") showComma(); // it now waits for the comma
  return response.json();
}

function ago(ms) {
  const minutes = Math.floor((Date.now() - ms) / 60_000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  return minutes < 24 * 60 ? `${Math.floor(minutes / 60)} hr ago` : when(ms);
}

// When the comma last checked in, and whether it has the latest marks.
async function showComma() {
  let times;
  try {
    times = await api("device");
  } catch {
    return; // the last answer stays; the next one may work
  }
  const { seen_ms, marks_ms, changed_ms } = times;
  $("comma-seen").textContent = seen_ms ? `Comma checked\n${ago(seen_ms)}` : "";
  $("comma-marks").textContent = marks_ms && marks_ms >= (changed_ms ?? 0) ? `The comma has your latest changes. Last download: ${ago(marks_ms)}.`
    : changed_ms ? "The comma hasn't downloaded your latest changes yet. It checks about every 5 minutes while it's on and online."
      : "The comma hasn't downloaded your marks since this line was added.";
}

let toastTimer;
function toast(text) {
  $("toast").textContent = text;
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => ($("toast").hidden = true), 5000);
}

// Runs a button's work once at a time, and shows what went wrong.
async function run(work) {
  try {
    await work();
  } catch (e) {
    toast(e instanceof TypeError ? "Can't reach the app. Check your connection." : e.message);
  }
}

function confirmDelete(text) {
  $("confirm-text").textContent = text;
  $("confirm-dialog").returnValue = "no";
  $("confirm-dialog").showModal();
  return new Promise((resolve) => {
    $("confirm-dialog").addEventListener("close", () => resolve($("confirm-dialog").returnValue === "yes"), { once: true });
  });
}

const when = (ms) => new Date(ms).toLocaleString([], { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
const minutes = (seconds) => `${Math.max(1, Math.round(seconds / 60))} min`;
const percent = (share) => `${Math.round(share * 100)}%`;
const turnCount = (n) => (n === 1 ? "1 turn" : `${n} turns`);

function pin(text, className, size) {
  return L.divIcon({ className: `pin ${className}`, html: el("span", { textContent: text }), iconSize: [size, size] });
}

// ---------- the picked road, turn or mark ----------

// Lights a thing up on the map and in the lists. event is the tap, if it was on the map.
function pick(thing, event) {
  picked = thing;
  pickedBy = event?.originalEvent ?? null;
  showPicked();
  if (event) document.querySelector("[role=tabpanel]:not([hidden]) li.picked")?.scrollIntoView({ block: "nearest" });
}

function showPicked() {
  const color = getComputedStyle(document.documentElement).getPropertyValue("--picked");
  pickedLayer.clearLayers();
  if (picked?.path) L.polyline(picked.path, { pane: "picked", color, weight: 22, opacity: 0.85, interactive: false }).addTo(pickedLayer);
  if (picked?.at) L.circleMarker(picked.at, { pane: "picked", radius: 27, stroke: false, fillColor: color, fillOpacity: 0.85, interactive: false }).addTo(pickedLayer);
  for (const item of document.querySelectorAll("li[data-key]")) {
    const on = item.dataset.key === picked?.key;
    item.classList.toggle("picked", on);
    if (on) item.querySelector(".row").setAttribute("aria-current", "true");
    else item.querySelector(".row").removeAttribute("aria-current");
  }
}

// One line of a list that can be picked.
function item(key, title, text, onPick, ...buttons) {
  const go = el("button", { type: "button", className: "row" }, el("strong", { textContent: title }), el("span", { textContent: text }));
  go.addEventListener("click", onPick);
  const line = el("li", {}, go, ...buttons);
  line.dataset.key = key;
  return line;
}

// ---------- drives ----------

async function loadDrives() {
  drives = await api("drives");
  showDriveList();
  showTurns();
}

function showDriveList() {
  $("drives-empty").hidden = drives.length > 0;
  $("drive-list").replaceChildren(...drives.map((d) => {
    const row = el("button", { type: "button", className: `row${open?.drive.id === d.id ? " open" : ""}` },
      el("strong", { textContent: when(d.start_ms) }),
      el("span", { textContent: `${miles(d.distance_m)} mi, ${minutes(d.duration_s)}, ${turnCount(d.turns.length)}` }));
    row.addEventListener("click", () => run(() => openDrive(d)));
    return el("li", {}, row);
  }));
}

async function openDrive(drive) {
  const { track } = await api(`drives/${drive.id}/track`);
  pick(null);
  open = { drive, rows: await decodeTrack(track) };
  drawDrive();
  showDriveDetail();
  showDriveList();
  $("drives").scrollTop = 0;
  map.fitBounds(L.latLngBounds(open.rows.map((r) => [r.lat, r.lon])), { padding: [30, 30], animate: false });
}

function closeDrive() {
  open = null;
  pick(null);
  driveLayer.clearLayers();
  $("legend").hidden = true;
  $("drive-detail").hidden = true;
  showDriveList();
}

function drawDrive() {
  driveLayer.clearLayers();
  map.closePopup();
  $("legend").hidden = !open;
  if (!open) return;
  const { rows, drive } = open;
  const [kinds, classify] = colorBy === "speed" ? [SPEEDS, speedKind] : [LIMITS, limitKind];

  const all = rows.map((r) => [r.lat, r.lon]);
  L.polyline(all, { color: "#04263b", weight: 9, interactive: false }).addTo(driveLayer);
  for (const { kind, points } of runs(rows, classify)) {
    L.polyline(points, { color: kinds[kind].color, weight: 5, interactive: false }).addTo(driveLayer);
  }
  // a wide unseen line, so a finger can hit the road
  L.polyline(all, { opacity: 0, weight: 30, bubblingMouseEvents: true }).addTo(driveLayer)
    .on("click", (e) => { if (!draft) showPoint(rows[nearest(rows, [e.latlng.lat, e.latlng.lng]).index], e); });

  for (const turn of drive.turns) {
    L.marker([turn.lat, turn.lon], { icon: pin(turn.dir === "left" ? "↰" : "↱", "", 30), title: `${turn.dir} turn`, bubblingMouseEvents: true })
      .addTo(driveLayer).on("click", (e) => { if (!draft) showTurn(turn, e); });
  }

  $("legend-items").replaceChildren(...kinds.map(({ label, color }) => {
    const swatch = el("span", { className: "swatch" });
    swatch.style.background = color;
    return el("li", {}, swatch, label);
  }));
  $("by-speed").setAttribute("aria-pressed", colorBy === "speed");
  $("by-limits").setAttribute("aria-pressed", colorBy === "limits");
}

function popup(at, title, facts, ...extra) {
  const list = el("dl", {}, ...facts.flatMap(([name, value]) => [el("dt", { textContent: name }), el("dd", { textContent: value })]));
  L.popup({ minWidth: 220 }).setLatLng(at).setContent(el("div", {}, el("strong", { textContent: title }), list, ...extra)).openOn(map);
}

const limit = (v) => (toMph(v) ? `${toMph(v)} mph` : "none seen");

const runKey = (run) => `road ${open.drive.id} ${run.from}`;
const pickRun = (run, event) => pick({ key: runKey(run), path: pathAlong(open.rows, run.from, run.to) }, event);

function showPoint(row, event) {
  const index = open.rows.indexOf(row);
  const run = roadRuns(open.rows).find((r) => r.from <= index && index <= r.to && r.to > r.from);
  const mark = markedAlong(open.rows, { from: index, to: index }, marks).found[0];
  if (run) pickRun(run, event);
  else pick(null);
  const { gap } = run ? markedAlong(open.rows, run, marks) : {};
  popup([row.lat, row.lon], row.road || "Unnamed road", [
    ["Your speed", `${toMph(row.v)} mph`],
    ["Limit from car", limit(row.car)],
    ["Limit from map", limit(row.map)],
    ...(mark ? [["You marked", `${mark.speed_mph} mph${mark.enabled ? "" : " (off)"}`]] : []),
    ["Cruise set to", row.set ? `${toMph(row.set)} mph` : "off"],
  ], ...(mark ? [editButton(mark, "Edit this road's speeds")] : gap && gap.from <= index && index <= gap.to ? [roadButton(run, gap, "Mark this road's speed")] : []));
}

const MIN_ROAD_METERS = 300;

// Starts marking a driven road, or the part of it that has no mark yet.
function roadButton({ road }, { from, to }, text) {
  const mark = el("button", { type: "button", className: "small", textContent: text });
  mark.addEventListener("click", () => startSplit({ name: road.slice(0, 80), path: pathAlong(open.rows, from, to), speeds: [knownLimit(open.rows[from])], both_ways: true }));
  return mark;
}

const knownLimit = (row) => toMph(row.map) || toMph(row.car) || null;

function roadList() {
  const roads = roadRuns(open.rows).filter((r) => r.meters >= MIN_ROAD_METERS).sort((a, b) => b.meters - a.meters);
  return roads.map((run) => {
    const { found, gap } = markedAlong(open.rows, run, marks);
    const limits = open.rows.slice(run.from, run.to + 1).filter((r) => r.map).length / (run.to - run.from + 1);
    const speeds = found.map((m) => `${m.speed_mph}${m.enabled ? "" : " (off)"}`).join(", ");
    const known = found.length ? `marked ${speeds} mph${gap ? ", part of it unmarked" : ""}`
      : limits > 0.9 ? "limit known from the map" : limits > 0.1 ? "limit known for part of it" : "no limit known";
    const show = () => {
      pickRun(run);
      map.closePopup();
      map.fitBounds(L.latLngBounds(picked.path), { padding: [30, 30], animate: false });
    };
    let button;
    if (gap) button = roadButton(run, gap, found.length ? "Mark the rest" : "Mark speed");
    else if (new Set(found.map(markItem)).size === 1) button = editButton(found[0]);
    else {
      button = el("button", { type: "button", className: "small", textContent: "Edit" });
      button.addEventListener("click", () => { show(); toast("This road was marked in parts. Tap the part to edit on the map."); });
    }
    const buttons = gap && found.length ? [editButton(found[0]), button] : [button];
    return item(runKey(run), run.road, `${miles(run.meters)} mi, ${known}`, show, ...buttons);
  });
}

// The saved mark for a turn that was driven: same corner, same side, arriving the same way.
const markOn = (turn) => marks.find((m) => m.kind === "turn" && sameTurn({ dir: m.dir, hdg: m.hdg, lat: m.at[0], lon: m.at[1] }, turn, 60));

const signalText = (turn) => (turn.signal_m === null ? "not used" : `${Math.round((turn.signal_m * 3.281) / 10) * 10} ft before`);

const turnKey = (turn) => `turn ${turn.t}`;

function showTurn(turn, event) {
  pick({ key: turnKey(turn), at: [turn.lat, turn.lon] }, event);
  popup([turn.lat, turn.lon], markOn(turn)?.name || (turn.dir === "left" ? "Left turn" : "Right turn"), [
    ["Came in at", `${toMph(turn.v_approach)} mph`],
    ["Slowest", `${toMph(turn.v_min)} mph`],
    ["Blinker", signalText(turn)],
  ], tuneButton(turn));
}

function showDriveDetail() {
  const { drive, rows } = open;
  const close = el("button", { type: "button", textContent: "Close" });
  close.addEventListener("click", closeDrive);
  const remove = el("button", { type: "button", className: "small danger", textContent: "Delete drive" });
  remove.addEventListener("click", () => run(async () => {
    if (!(await confirmDelete("Delete this drive from the app? The comma keeps its own copy until it needs the space."))) return;
    await api(`drives/${drive.id}`, "DELETE");
    drives = drives.filter((d) => d.id !== drive.id);
    closeDrive();
    showTurns();
  }));

  const top = Math.max(...rows.map((r) => r.v));
  const turns = drive.turns.map((turn) => {
    const mark = markOn(turn);
    const speeds = `${turn.dir === "left" ? "Left" : "Right"}, ${toMph(turn.v_approach)} down to ${toMph(turn.v_min)} mph`;
    const blinker = `Blinker ${signalText(turn)}`;
    return item(turnKey(turn), mark?.name || speeds, mark?.name ? `${speeds}. ${blinker}` : blinker,
      () => { map.setView([turn.lat, turn.lon], 17); showTurn(turn); }, tuneButton(turn));
  });

  $("drive-detail").replaceChildren(
    el("div", { className: "top" }, el("h2", { textContent: when(drive.start_ms) }), close),
    el("p", { textContent: `${miles(drive.distance_m)} mi in ${minutes(drive.duration_s)}, top speed ${toMph(top)} mph.` }),
    el("p", { textContent: `Speed limit known from the car for ${percent(drive.car_limit_share)} of the drive, and from the map for ${percent(drive.map_limit_share)}.` }),
    el("h3", { textContent: "Roads" }),
    el("ul", { className: "list" }, ...roadList()),
    el("h3", { textContent: "Turns" }),
    el("ul", { className: "list" }, ...turns),
    remove,
  );
  $("drive-detail").hidden = false;
  showPicked();
}

// ---------- turns, from all drives together ----------

function showTurns() {
  const turns = mergeTurns(drives).filter((t) => t.passes > 1);
  $("turns-empty").hidden = turns.length > 0;
  mergedLayer.clearLayers();
  $("turn-list").replaceChildren(...turns.map((turn) => {
    const side = turn.dir === "left" ? "Left" : "Right";
    const title = markOn(turn)?.name || `${side} turn, heading ${compass(turn.hdg)}`;
    const speeds = `${toMph(turn.v_approach)} down to ${toMph(turn.v_min)} mph`;
    const key = `all ${turn.lat} ${turn.lon} ${turn.dir} ${turn.hdg}`;
    const show = (event) => {
      pick({ key, at: [turn.lat, turn.lon] }, event);
      popup([turn.lat, turn.lon], title, [
        ["Driven", `${turn.passes} times`],
        ["Usually", speeds],
        ["Blinker", `used ${turn.signaled} of ${turn.passes} times`],
      ], tuneButton(turn));
    };
    L.marker([turn.lat, turn.lon], { icon: pin(`${turn.dir === "left" ? "↰" : "↱"}${turn.passes}`, "", 34), title, bubblingMouseEvents: true })
      .addTo(mergedLayer).on("click", (e) => { if (!draft) show(e); });
    return item(key, title, `${side}, ${turn.passes} times, usually ${speeds}`, () => { map.setView([turn.lat, turn.lon], 17); show(); }, tuneButton(turn));
  }));
  showPicked();
}

// ---------- marks ----------

async function loadMarks() {
  marks = await api("marks");
  showMarks();
}

function groupMarks() {
  const roads = new Map(markedRoads(marks).flatMap((road) => road.map((m) => [m, road])));
  markItems = [];
  for (const m of marks) {
    const group = roads.get(m) ?? [m];
    if (markItems.some((other) => other.marks === group)) continue;
    const shape = m.at ? { at: m.at } : { path: group.flatMap((part, i) => (i ? part.path.slice(1) : part.path)) };
    markItems.push({ key: `mark ${group[0].id}`, marks: group, ...shape });
  }
}
const markItem = (m) => markItems.find((other) => other.marks.includes(m));

const markSpot = (m) => m.at ?? m.path[Math.floor(m.path.length / 2)];
const KIND_NAMES = { turn: "Turn", speed: "Speed section", stop: "Stop sign", school: "School zone" };
const alongRoad = (kind) => kind === "speed" || kind === "school";
const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const SCHOOL_DAYS = [1, 2, 3, 4, 5];
const MAX_WINDOWS = 6;
const clock = (time) => new Date(`2000-01-01T${time}`).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
const dayText = (days) => (days.join() === SCHOOL_DAYS.join() ? "Mon to Fri" : days.map((d) => DAYS[d - 1]).join(", "));

function markPin(m) {
  const off = m.enabled ? "" : " off";
  if (m.kind === "speed") return pin(String(m.speed_mph), `sign${off}`, 34);
  if (m.kind === "school") return pin(String(m.speed_mph), `school${off}`, 34);
  if (m.kind === "stop") return pin("STOP", `stop${off}`, 34);
  return pin(m.dir === "left" ? "↰" : "↱", `sign${off}`, 32);
}

// parts are the stretches of a road, or the one mark there is
function markSummary(...parts) {
  const [m] = parts;
  if (m.kind === "stop") return `Stop sign, heading ${compass(m.hdg)}`;
  if (m.kind === "turn") return `${m.dir === "left" ? "Left" : "Right"} turn at ${m.speed_mph} mph, ${m.early_ft === undefined ? "" : `slowed down ${m.early_ft} ft before, `}heading ${compass(m.hdg)}${m.chime === false ? ", no chime" : ""}`;
  const length = parts.reduce((sum, part) => sum + pathLength(part.path), 0);
  if (m.kind === "school") {
    const hours = m.hours.map(([from, to]) => `${clock(from)} to ${clock(to)}`).join(", ");
    return `${m.speed_mph} mph for ${miles(length)} mi, ${dayText(m.days)}, ${hours}`;
  }
  const way = m.both_ways ? "both ways" : `heading ${compass(heading(m.path[0], parts.at(-1).path.at(-1)))}`;
  return `${parts.map((part) => part.speed_mph).join(", ")} mph for ${miles(length)} mi, ${way}`;
}

function tuneButton(turn) {
  const mark = markOn(turn);
  if (mark) return editButton(mark);
  const save = el("button", { type: "button", className: "small", textContent: "Tune" });
  save.addEventListener("click", () => openForm(turnMark(turn)));
  return save;
}

// For a speed, the whole road opens with all its stretches.
function editButton(mark, text = mark.kind === "turn" ? "Tune" : "Edit") {
  const edit = el("button", { type: "button", className: "small", textContent: text });
  edit.addEventListener("click", () => {
    if (mark.kind === "speed") editRoad(markItem(mark));
    else openForm(mark);
  });
  return edit;
}

function showMark(m, event) {
  // on the open drive, its own details come with it
  if (event && open && !$("drives").hidden && alongRoad(m.kind)) {
    const { index, meters } = nearest(open.rows, [event.latlng.lat, event.latlng.lng]);
    if (m.kind === "speed" && meters < SNAP_METERS && event.target instanceof L.Polyline) return showPoint(open.rows[index], event);
  }
  const { key, path, at, marks: parts } = markItem(m);
  pick({ key, path, at }, event);
  const facts = [["Saved as", markSummary(...parts)], ...(parts.length > 1 ? [["This stretch", `${m.speed_mph} mph`]] : [])];
  const spot = event && event.target instanceof L.Polyline ? event.latlng : markSpot(m);
  popup(spot, m.name || KIND_NAMES[m.kind], facts, editButton(m, parts.length > 1 ? "Edit this road's speeds" : "Edit"));
}

function showMarks() {
  groupMarks();
  if (picked?.key.startsWith("mark ") && !markItems.some((other) => other.key === picked.key)) picked = null;
  if (open) showDriveDetail(); // its turns show the names of their marks
  showTurns();
  markLayer.clearLayers();
  for (const m of marks) {
    const tap = (e) => { if (!draft) showMark(m, e); };
    if (alongRoad(m.kind)) {
      L.polyline(m.path, { color: "#1a1a1a", weight: 4, dashArray: "2 8", opacity: m.enabled ? 1 : 0.4, interactive: false }).addTo(markLayer);
      L.polyline(m.path, { opacity: 0, weight: 30, bubblingMouseEvents: true }).addTo(markLayer).on("click", tap); // unseen, for a finger
    }
    L.marker(markSpot(m), { icon: markPin(m), zIndexOffset: 1000, title: m.name || markSummary(m), bubblingMouseEvents: true }).addTo(markLayer).on("click", tap);
  }

  $("marks-empty").hidden = marks.length > 0;
  $("mark-list").replaceChildren(...markItems.map(({ key, marks: parts, path }) => {
    const [m] = parts;
    const show = () => {
      if (path) map.fitBounds(L.latLngBounds(path), { padding: [40, 40], maxZoom: 17, animate: false });
      else map.setView(m.at, 17);
      if (path) pick({ key, path }); // its line here has the buttons, so no popup over the road
      else showMark(m);
    };
    const toggle = el("button", { type: "button", className: "small", textContent: m.enabled ? "Turn off" : "Turn on" });
    toggle.addEventListener("click", () => run(async () => {
      const enabled = !m.enabled;
      try {
        for (const part of parts) {
          await api(`marks/${part.id}`, "PATCH", { enabled });
          part.enabled = enabled;
        }
      } finally {
        showMarks();
      }
    }));
    const remove = el("button", { type: "button", className: "small danger", textContent: "Delete" });
    remove.addEventListener("click", () => run(async () => {
      const what = parts.length > 1 ? `all ${parts.length} stretches of "${m.name || markSummary(...parts)}"` : `the mark "${m.name || markSummary(m)}"`;
      if (!(await confirmDelete(`Delete ${what}?`))) return;
      map.closePopup();
      try {
        for (const part of parts) {
          await api(`marks/${part.id}`, "DELETE");
          marks = marks.filter((other) => other.id !== part.id);
        }
      } finally {
        showMarks();
      }
    }));
    const line = item(key, m.name || KIND_NAMES[m.kind], markSummary(...parts) + (m.enabled ? "" : " (off)"), show,
      el("div", { className: "tools" }, editButton(m), toggle, remove));
    line.classList.add("wide");
    return line;
  }));
  showPicked();
}

// Placing a mark: taps collect in draft.taps, then the form asks for the rest.
function startDraft(kind) {
  draft = { kind, taps: [] };
  pick(null);
  map.closePopup();
  $("hint").hidden = false;
  document.body.classList.add("placing");
  updateHint();
}

function endDraft() {
  draft = null;
  draftLayer.clearLayers();
  $("hint").hidden = $("split").hidden = true;
  markLayer.addTo(map);
  document.body.classList.remove("placing");
}

// Marking a road's speeds: a tap on the road cuts it where the sign changes, and each stretch gets its own number.
// draft.cuts are meters along draft.path; draft.speeds has one box's text for each stretch.
const STRETCH_COLORS = ["#b3131b", "#0b5cad", "#8a4b00", "#ad1457", "#00695c"];
const MIN_STRETCH = 50; // meters
const MAX_STRETCHES = 20;

function editRoad({ marks: parts, path }) {
  let along = 0;
  const cuts = parts.slice(0, -1).map((part) => (along += pathLength(part.path)));
  startSplit({ ids: parts.map((part) => part.id), name: parts[0].name, path, cuts, speeds: parts.map((part) => part.speed_mph), both_ways: parts[0].both_ways });
}

// ids are the saved marks that the stretches take the place of
function startSplit({ ids = [], name, path, cuts = [], speeds, both_ways }) {
  if (draft) endDraft();
  draft = { kind: "split", ids, path, length: pathLength(path), cuts, speeds: speeds.map((speed) => String(speed ?? "")) };
  pick(null);
  map.closePopup();
  $("toast").hidden = true;
  $("split").hidden = false;
  document.body.classList.add("placing");
  $("split-name").value = name;
  $("split-both").checked = both_ways;
  markLayer.remove(); // a sign would catch the taps on the road under it
  showSplit();
  map.invalidateSize();
  showStretch(path, cuts.length ? 0 : 110); // room for two more stretches
}

// Brings part of the road into the map that the panel leaves free.
function showStretch(path, spare = 0) {
  const beside = window.matchMedia("(min-width: 760px)").matches;
  const panel = beside ? [$("split").offsetWidth + 20, 0] : [0, $("split").offsetHeight + 24 + spare];
  map.fitBounds(L.latLngBounds(path), {
    paddingTopLeft: [beside ? panel[0] + 30 : 40, 40], paddingBottomRight: [40, panel[1] + 30], maxZoom: 17, animate: false });
}

const fits = (cut, others) => [0, draft.length, ...others].every((other) => Math.abs(other - cut) >= MIN_STRETCH);

function addCut(at, reach) {
  const { along, away } = spotOn(draft.path, at);
  if (away > reach) return toast("Tap on the colored road.");
  if (draft.cuts.length + 1 >= MAX_STRETCHES) return toast("That's as many stretches as one road can have.");
  if (!fits(along, draft.cuts)) return toast("That's too close to an end or another dot. Zoom in and try again.");
  const n = draft.cuts.filter((cut) => cut < along).length;
  draft.cuts.splice(n, 0, along);
  draft.speeds.splice(n + 1, 0, ""); // the number so far stays with the first part
  showSplit(n + 1);
}

function removeCut(n) {
  draft.cuts.splice(n, 1);
  const [before, after] = draft.speeds.splice(n, 2);
  draft.speeds.splice(n, 0, before || after);
  showSplit(n);
}

function moveCut(n, at) {
  const { along } = spotOn(draft.path, at);
  const [low, high] = [draft.cuts[n - 1] ?? 0, draft.cuts[n + 1] ?? draft.length];
  if (along > low && along < high && fits(along, draft.cuts.toSpliced(n, 1))) draft.cuts[n] = along;
  else toast("Keep the dot on its own part of the road.");
  showSplit();
}

function splitError(text) {
  $("split-error").textContent = text;
  $("split-error").hidden = !text;
}

function showSplit(changed) {
  const pieces = cutPath(draft.path, draft.cuts);
  const color = (i) => STRETCH_COLORS[i % STRETCH_COLORS.length];
  const badge = (i) => {
    const node = el("span", { className: "badge", textContent: i + 1 });
    node.style.background = color(i);
    return node;
  };
  draftLayer.clearLayers();
  L.polyline(draft.path, { color: "#fff", weight: 11, interactive: false }).addTo(draftLayer);
  pieces.forEach((piece, i) => {
    L.polyline(piece, { color: color(i), weight: 7, interactive: false }).addTo(draftLayer);
    const [middle] = cutPath(piece, [pathLength(piece) / 2]);
    L.marker(middle.at(-1), { icon: L.divIcon({ className: "", html: badge(i), iconSize: [28, 28] }), interactive: false, zIndexOffset: 2000 }).addTo(draftLayer);
    if (i === 0) return;
    L.marker(piece[0], { icon: L.divIcon({ className: "cut", iconSize: [26, 26] }), draggable: true, title: "Drag to move, tap to remove", zIndexOffset: 3000 })
      .addTo(draftLayer)
      .on("click", () => removeCut(i - 1))
      .on("dragend", (e) => moveCut(i - 1, [e.target.getLatLng().lat, e.target.getLatLng().lng]));
  });

  $("split-help").textContent = pieces.length === 1
    ? "Tap the road where the sign changes, or set one limit for all of it. The car can act on these numbers, so copy them from the signs."
    : "Drag a dot to move it, or tap it to remove it. Copy the numbers from the signs.";
  $("split-list").replaceChildren(...pieces.map((piece, i) => {
    const go = el("button", { type: "button", className: "go" }, badge(i), `${miles(pathLength(piece))} mi`);
    go.setAttribute("aria-label", `Show stretch ${i + 1}`);
    go.addEventListener("click", () => showStretch(piece));
    const box = el("input", { type: "number", inputMode: "numeric", min: 5, max: 85, step: 1, value: draft.speeds[i], placeholder: "mph" });
    box.setAttribute("aria-label", `Limit for stretch ${i + 1} (mph)`);
    const typed = () => { draft.speeds[i] = box.value; draft.skip = false; $("split-save").textContent = "Save"; splitError(""); };
    box.addEventListener("input", typed);
    const step = (by) => {
      const button = el("button", { type: "button", textContent: by < 0 ? "−5" : "+5" });
      button.setAttribute("aria-label", `5 mph ${by < 0 ? "slower" : "faster"} for stretch ${i + 1}`);
      button.addEventListener("click", () => { nudge(box, by); typed(); });
      return button;
    };
    return el("li", {}, go, el("div", { className: "stepper" }, step(-5), box, step(5)));
  }));
  draft.skip = false;
  $("split-save").textContent = "Save";
  splitError("");
  if (changed !== undefined) $("split-list").children[changed].scrollIntoView({ block: "nearest" });
}

$("split").addEventListener("submit", async (event) => {
  event.preventDefault();
  const { ids } = draft;
  const boxes = [...$("split-list").querySelectorAll("input")];
  const wrong = boxes.findIndex((box) => !box.validity.valid);
  if (wrong >= 0) return splitError(`Stretch ${wrong + 1} needs a whole number from 5 to 85.`);
  const pieces = cutPath(draft.path, draft.cuts);
  const stretches = pieces.map((path, i) => ({ kind: "speed", name: $("split-name").value.trim(), path, speed_mph: Number(boxes[i].value), both_ways: $("split-both").checked }))
    .filter((mark) => mark.speed_mph);
  if (!stretches.length) return splitError("Enter the limit on the sign.");
  if (stretches.length < pieces.length && !draft.skip) {
    draft.skip = true;
    $("split-save").textContent = "Save without it";
    return splitError(`Stretch ${boxes.findIndex((box) => !box.value) + 1} has no limit. Enter it, or leave it unmarked. The car may keep the limit from before it.`);
  }
  $("split-save").disabled = true;
  try {
    const saved = await api("marks", "POST", { marks: stretches, replaces: ids });
    marks = [...saved, ...marks.filter((m) => !ids.includes(m.id))];
    endDraft();
    showMarks();
    const { key, path } = markItem(saved[0]);
    pick({ key, path });
    toast(saved.length === 1 ? "Saved." : `Saved ${saved.length} stretches.`);
  } catch (e) {
    splitError(e instanceof TypeError ? "Can't reach the app. Check your connection." : e.message);
  } finally {
    $("split-save").disabled = false;
  }
});

function draftPath() {
  const [first, second] = draft.taps;
  if (draft.taps.length === 2 && first.row !== undefined && second.row !== undefined && first.row !== second.row) {
    return pathAlong(open.rows, first.row, second.row);
  }
  return draft.taps.map((t) => t.at);
}

function updateHint() {
  const n = draft.taps.length;
  const steps = alongRoad(draft.kind)
    ? [draft.kind === "school" ? "Tap where the school zone starts." : "Tap where this speed starts.",
      draft.kind === "school" ? "Tap where it ends." : "Tap where it ends, in the direction you drive.", "Tap again to follow the road, or press Next."]
    : [draft.kind === "stop" ? "Tap where you stop." : "Tap the intersection.", "Now tap the road you arrive on."];
  $("hint-text").textContent = steps[Math.min(n, steps.length - 1)];
  $("hint-undo").hidden = n === 0;
  $("hint-next").hidden = !(alongRoad(draft.kind) && n >= 2);

  draftLayer.clearLayers();
  if (n > 1 && alongRoad(draft.kind)) L.polyline(draftPath(), { color: "#e6194b", weight: 6, interactive: false }).addTo(draftLayer);
  for (const { at } of draft.taps) {
    L.circleMarker(at, { radius: 8, color: "#fff", weight: 3, fillColor: "#e6194b", fillOpacity: 1, interactive: false }).addTo(draftLayer);
  }
}

map.on("click", ({ latlng, originalEvent }) => {
  if (!draft) {
    if (originalEvent !== pickedBy) pick(null); // a tap beside everything
    return;
  }
  const at = [latlng.lat, latlng.lng].map((x) => Number(x.toFixed(6)));
  if (draft.kind === "split") {
    const finger = distance(at, Object.values(map.containerPointToLatLng(map.latLngToContainerPoint(latlng).add([28, 0]))).slice(0, 2));
    addCut(at, Math.max(SNAP_METERS, finger));
    return;
  }
  const near = open ? nearest(open.rows, at) : { meters: Infinity };

  if (draft.kind === "turn" && draft.taps.length === 0) {
    const known = open?.drive.turns.find((t) => distance([t.lat, t.lon], at) < SNAP_METERS);
    if (known) {
      endDraft();
      openForm(turnMark(known));
      return;
    }
  }
  const snapped = near.meters < SNAP_METERS;
  draft.taps.push(snapped ? { at: [open.rows[near.index].lat, open.rows[near.index].lon], row: near.index } : { at });

  if (!alongRoad(draft.kind) && draft.taps.length === 2) {
    const [corner, road] = draft.taps;
    if (distance(corner.at, road.at) < 5) {
      draft.taps.pop();
      toast("Tap a little farther back on the road you arrive on.");
    } else {
      const place = { kind: draft.kind, name: "", at: corner.at, hdg: Math.round(heading(road.at, corner.at)) % 360 };
      endDraft();
      openForm(place.kind === "stop" ? place : { ...place, dir: null, speed_mph: 15 });
      return;
    }
  }
  updateHint();
});

function turnMark(turn) {
  const near = open ? nearest(open.rows, [turn.lat, turn.lon]) : { meters: Infinity };
  const road = near.meters < SNAP_METERS ? open.rows[near.index].road : "";
  const speed = Math.min(85, Math.max(5, toMph(turn.v_min)));
  return { kind: "turn", name: road ? `Turn at ${road}`.slice(0, 80) : "", at: [turn.lat, turn.lon], hdg: turn.hdg, dir: turn.dir, speed_mph: speed };
}

let form = null; // the mark in the dialog; it has an id if it was saved before

function openForm(mark) {
  form = { ...mark };
  const isTurn = mark.kind === "turn";
  const isStop = mark.kind === "stop";
  const isSchool = mark.kind === "school";
  $("mark-title").textContent = isTurn ? "Tune this turn" : `${mark.id ? "Edit" : "Save"} this ${KIND_NAMES[mark.kind].toLowerCase()}`;
  $("mark-speed-label").textContent = isTurn ? "Speed in the turn (mph)" : "School speed on the sign (mph)";
  $("mark-name").placeholder = isTurn ? "Turn back towards the house" : isStop ? "Stop sign" : "School name";
  $("mark-name").value = mark.name;
  $("mark-speed").value = mark.speed_mph ?? "";
  $("mark-speed").disabled = isStop; // so the empty box does not stop the form
  $("mark-speed-label").hidden = $("mark-stepper").hidden = isStop;
  $("turn-side").hidden = $("chime-row").hidden = !isTurn;
  $("chime").checked = mark.chime ?? true;
  const step = isTurn ? 1 : 5;
  for (const [id, sign, word] of [["slower", "−", "slower"], ["faster", "+", "faster"]]) {
    $(id).textContent = `${sign}${step}`;
    $(id).setAttribute("aria-label", `${step} mph ${word}`);
  }
  $("school-days").hidden = $("school-hours").hidden = !isSchool;
  showDays(mark.days ?? SCHOOL_DAYS);
  $("hour-list").replaceChildren(); // a hidden empty time would stop the other forms
  if (isSchool) for (const hours of mark.hours ?? [["", ""], ["", ""]]) addHours(hours);
  $("mark-error").hidden = true;
  showSide();
  $("mark-dialog").showModal();
  showTuner(isTurn ? form : null, passesOf);
}

// The recorded drives that took this turn, newest first, each with the times it did.
const tracks = new Map();
async function* passesOf(mark) {
  const same = (turn) => sameTurn({ dir: mark.dir, hdg: mark.hdg, lat: mark.at[0], lon: mark.at[1] }, turn, 60);
  for (const drive of drives) {
    const times = drive.turns.filter(same).map((turn) => turn.t).reverse();
    if (!times.length) continue;
    if (!tracks.has(drive.id)) tracks.set(drive.id, await decodeTrack((await api(`drives/${drive.id}/track`)).track));
    yield { rows: tracks.get(drive.id), times };
  }
}

function showDays(days) {
  $("day-list").replaceChildren(...DAYS.map((name, i) =>
    el("label", { className: "check" }, el("input", { type: "checkbox", value: i + 1, checked: days.includes(i + 1) }), name)));
}

function addHours([from, to]) {
  const time = (label, value) => {
    const input = el("input", { type: "time", required: true, value });
    input.setAttribute("aria-label", label);
    return input;
  };
  const remove = el("button", { type: "button", className: "small", textContent: "×" });
  remove.setAttribute("aria-label", "Remove this time");
  const row = el("div", { className: "hours" }, time("From", from), "to", time("Until", to), remove);
  remove.addEventListener("click", () => { row.remove(); $("add-hours").hidden = false; });
  $("hour-list").append(row);
  $("add-hours").hidden = $("hour-list").children.length >= MAX_WINDOWS;
}

const formDays = () => [...$("day-list").querySelectorAll("input:checked")].map((box) => Number(box.value));
const formHours = () => [...$("hour-list").children].map((row) => [...row.querySelectorAll("input")].map((input) => input.value));

function openRoadForm() {
  const path = draftPath();
  const row = open && draft.taps[0].row !== undefined ? open.rows[draft.taps[0].row] : null;
  const { kind } = draft;
  endDraft();
  if (kind === "school") return openForm({ kind, name: "", path });
  startSplit({ name: row?.road.slice(0, 80) ?? "", path, speeds: [row && knownLimit(row)], both_ways: true });
}

function showSide() {
  $("side-left").setAttribute("aria-pressed", form.dir === "left");
  $("side-right").setAttribute("aria-pressed", form.dir === "right");
}

function formError(text) {
  $("mark-error").textContent = text;
  $("mark-error").hidden = !text;
}

function nudge(box, by) {
  const now = Number(box.value);
  box.value = now ? Math.min(85, Math.max(5, now + by)) : 35;
  box.dispatchEvent(new Event("input"));
}

$("mark-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (form.kind === "turn" && !form.dir) return formError("Choose left or right.");
  const mark = { ...form, name: $("mark-name").value.trim() };
  if (mark.kind === "turn") mark.speed_mph = tunerSpeed();
  else if (mark.kind !== "stop") mark.speed_mph = Number($("mark-speed").value);
  if (mark.kind === "turn") mark.chime = $("chime").checked;
  if (mark.kind === "school") {
    Object.assign(mark, { days: formDays(), hours: formHours() });
    if (!mark.days.length) return formError("Choose at least one day.");
    if (!mark.hours.length) return formError("Add the hours on the sign.");
    if (mark.hours.some(([from, to]) => from >= to)) return formError("Each time has to end after it starts.");
  }
  $("mark-save").disabled = true;
  formError("");
  try {
    if (mark.id) {
      Object.assign(marks.find((m) => m.id === mark.id), await api(`marks/${mark.id}`, "PUT", mark));
    } else {
      marks.unshift(await api("marks", "POST", mark));
    }
    $("mark-dialog").close();
    map.closePopup();
    showMarks();
  } catch (e) {
    formError(e instanceof TypeError ? "Can't reach the app. Check your connection." : e.message);
  } finally {
    $("mark-save").disabled = false;
  }
});

// ---------- controls ----------

function showTab(name) {
  for (const tab of ["drives", "turns", "marks"]) {
    $(tab).hidden = tab !== name;
    $(`tab-${tab}`).setAttribute("aria-selected", tab === name);
  }
  // the merged turns take the place of the open drive's own
  map.closePopup();
  pick(null);
  if (name === "turns") {
    driveLayer.remove();
    mergedLayer.addTo(map);
    const spots = mergedLayer.getLayers().map((m) => m.getLatLng());
    if (spots.length) map.fitBounds(L.latLngBounds(spots), { padding: [40, 40], maxZoom: 16, animate: false });
  } else {
    mergedLayer.remove();
    driveLayer.addTo(map);
  }
}

const on = (id, work) => $(id).addEventListener("click", work);
on("tab-drives", () => showTab("drives"));
on("tab-turns", () => showTab("turns"));
on("tab-marks", () => showTab("marks"));
on("by-speed", () => { colorBy = "speed"; drawDrive(); });
on("by-limits", () => { colorBy = "limits"; drawDrive(); });
on("add-speed", () => startDraft("speed"));
on("add-turn", () => startDraft("turn"));
on("add-stop", () => startDraft("stop"));
on("hint-cancel", endDraft);
on("hint-undo", () => { draft.taps.pop(); updateHint(); });
on("add-school", () => startDraft("school"));
on("add-hours", () => addHours(["", ""]));
on("hint-next", openRoadForm);
on("split-cancel", endDraft);
on("slower", () => nudge($("mark-speed"), form.kind === "turn" ? -1 : -5));
on("faster", () => nudge($("mark-speed"), form.kind === "turn" ? 1 : 5));
on("side-left", () => { form.dir = "left"; showSide(); showTuner(form, passesOf); });
on("side-right", () => { form.dir = "right"; showSide(); showTuner(form, passesOf); });
on("mark-cancel", () => $("mark-dialog").close());

showComma();
setInterval(() => { if (!document.hidden) showComma(); }, 30_000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) showComma(); });

new ResizeObserver(() => map.invalidateSize()).observe($("map"));
run(async () => {
  await Promise.all([loadDrives(), loadMarks()]);
  if (drives.length) await openDrive(drives[0]);
});
