import { compass, covers, decodeTrack, distance, heading, limitKind, LIMITS, mergeTurns, miles, nearest, pathAlong, roadRuns, runs, sameTurn, speedKind, SPEEDS, toMph } from "./geo.js";

const L = window.L;
const $ = (id) => document.getElementById(id);
const SNAP_METERS = 40;

const map = L.map("map", { zoomControl: true }).setView([39.5, -98.35], 4);
L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
  maxZoom: 19,
  attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
}).addTo(map);
map.attributionControl.setPrefix("Leaflet");
const driveLayer = L.layerGroup().addTo(map);
const markLayer = L.layerGroup().addTo(map);
const mergedLayer = L.layerGroup();
const draftLayer = L.layerGroup().addTo(map);

let drives = [];
let marks = [];
let open = null; // { drive, rows }
let colorBy = "speed";
let draft = null; // the mark being placed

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
  return response.json();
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
  open = { drive, rows: await decodeTrack(track) };
  drawDrive();
  showDriveDetail();
  showDriveList();
  $("drives").scrollTop = 0;
  map.fitBounds(L.latLngBounds(open.rows.map((r) => [r.lat, r.lon])), { padding: [30, 30], animate: false });
}

function closeDrive() {
  open = null;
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
  L.polyline(all, { color: "#2a1038", weight: 9, interactive: false }).addTo(driveLayer);
  for (const { kind, points } of runs(rows, classify)) {
    L.polyline(points, { color: kinds[kind].color, weight: 5, interactive: false }).addTo(driveLayer);
  }
  // a wide unseen line, so a finger can hit the road
  L.polyline(all, { opacity: 0, weight: 30, bubblingMouseEvents: true }).addTo(driveLayer)
    .on("click", (e) => { if (!draft) showPoint(rows[nearest(rows, [e.latlng.lat, e.latlng.lng]).index]); });

  for (const turn of drive.turns) {
    L.marker([turn.lat, turn.lon], { icon: pin(turn.dir === "left" ? "↰" : "↱", "", 30), title: `${turn.dir} turn`, bubblingMouseEvents: true })
      .addTo(driveLayer).on("click", () => { if (!draft) showTurn(turn); });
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

function showPoint(row) {
  const index = open.rows.indexOf(row);
  const run = roadRuns(open.rows).find((r) => r.from <= index && index <= r.to && r.to > r.from);
  popup([row.lat, row.lon], row.road || "Unnamed road", [
    ["Your speed", `${toMph(row.v)} mph`],
    ["Limit from car", limit(row.car)],
    ["Limit from map", limit(row.map)],
    ["Cruise set to", row.set ? `${toMph(row.set)} mph` : "off"],
  ], ...(run ? [roadButton(run, "Mark this road's speed")] : []));
}

const MIN_ROAD_METERS = 300;

// The marked speed for the middle of a road that was driven.
function speedOn({ from, to }) {
  const i = (from + to) >> 1;
  const [a, b] = [open.rows[Math.max(i - 1, 0)], open.rows[Math.min(i + 1, open.rows.length - 1)]];
  return marks.find((m) => m.kind === "speed" && covers(m, [open.rows[i].lat, open.rows[i].lon], heading([a.lat, a.lon], [b.lat, b.lon])));
}

// Starts a speed with both ends of the road already tapped. Undo takes back the end, to pick an earlier one.
function roadButton(run, text) {
  const mark = el("button", { type: "button", className: "small", textContent: text });
  mark.addEventListener("click", () => {
    startDraft("speed");
    draft.taps = [run.from, run.to].map((row) => ({ at: [open.rows[row].lat, open.rows[row].lon], row }));
    draft.whole = true;
    updateHint();
    map.fitBounds(L.latLngBounds(draftPath()), { padding: [40, 40], animate: false });
  });
  return mark;
}

function roadList() {
  const roads = roadRuns(open.rows).filter((r) => r.meters >= MIN_ROAD_METERS).sort((a, b) => b.meters - a.meters);
  return roads.map((run) => {
    const mark = speedOn(run);
    const limits = open.rows.slice(run.from, run.to + 1).filter((r) => r.map).length / (run.to - run.from + 1);
    const known = mark ? `marked ${mark.speed_mph} mph${mark.enabled ? "" : " (off)"}`
      : limits > 0.9 ? "limit known from the map" : limits > 0.1 ? "limit known for part of it" : "no limit known";
    const go = el("button", { type: "button", className: "row" },
      el("strong", { textContent: run.road }), el("span", { textContent: `${miles(run.meters)} mi, ${known}` }));
    go.addEventListener("click", () => map.fitBounds(L.latLngBounds(pathAlong(open.rows, run.from, run.to)), { padding: [30, 30], animate: false }));
    return el("li", {}, go, mark ? editButton(mark) : roadButton(run, "Mark speed"));
  });
}

// The saved mark for a turn that was driven: same corner, same side, arriving the same way.
const markOn = (turn) => marks.find((m) => m.kind === "turn" && sameTurn({ dir: m.dir, hdg: m.hdg, lat: m.at[0], lon: m.at[1] }, turn, 60));

const signalText = (turn) => (turn.signal_m === null ? "not used" : `${Math.round((turn.signal_m * 3.281) / 10) * 10} ft before`);

function showTurn(turn) {
  popup([turn.lat, turn.lon], markOn(turn)?.name || (turn.dir === "left" ? "Left turn" : "Right turn"), [
    ["Came in at", `${toMph(turn.v_approach)} mph`],
    ["Slowest", `${toMph(turn.v_min)} mph`],
    ["Blinker", signalText(turn)],
  ]);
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
    const go = el("button", { type: "button", className: "row" },
      el("strong", { textContent: mark?.name || speeds }),
      el("span", { textContent: mark?.name ? `${speeds}. ${blinker}` : blinker }));
    go.addEventListener("click", () => { map.setView([turn.lat, turn.lon], 17); showTurn(turn); });
    return el("li", {}, go, nameButton(turn));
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
    const show = () => popup([turn.lat, turn.lon], title, [
      ["Driven", `${turn.passes} times`],
      ["Usually", speeds],
      ["Blinker", `used ${turn.signaled} of ${turn.passes} times`],
    ]);
    L.marker([turn.lat, turn.lon], { icon: pin(`${turn.dir === "left" ? "↰" : "↱"}${turn.passes}`, "", 34), title, bubblingMouseEvents: true })
      .addTo(mergedLayer).on("click", () => { if (!draft) show(); });
    const go = el("button", { type: "button", className: "row" },
      el("strong", { textContent: title }),
      el("span", { textContent: `${side}, ${turn.passes} times, usually ${speeds}` }));
    go.addEventListener("click", () => { map.setView([turn.lat, turn.lon], 17); show(); });
    return el("li", {}, go, nameButton(turn));
  }));
}

// ---------- marks ----------

async function loadMarks() {
  marks = await api("marks");
  showMarks();
}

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

function markSummary(m) {
  if (m.kind === "stop") return `Stop sign, heading ${compass(m.hdg)}`;
  if (m.kind === "turn") return `${m.dir === "left" ? "Left" : "Right"} turn at ${m.speed_mph} mph, heading ${compass(m.hdg)}${m.chime === false ? ", no chime" : ""}`;
  let length = 0;
  for (let i = 1; i < m.path.length; i++) length += distance(m.path[i - 1], m.path[i]);
  if (m.kind === "school") {
    const hours = m.hours.map(([from, to]) => `${clock(from)} to ${clock(to)}`).join(", ");
    return `${m.speed_mph} mph for ${miles(length)} mi, ${dayText(m.days)}, ${hours}`;
  }
  const way = m.both_ways ? "both ways" : `heading ${compass(heading(m.path[0], m.path.at(-1)))}`;
  return `${m.speed_mph} mph for ${miles(length)} mi, ${way}`;
}

function nameButton(turn) {
  const mark = markOn(turn);
  if (mark) return editButton(mark);
  const save = el("button", { type: "button", className: "small", textContent: "Name it" });
  save.addEventListener("click", () => openForm(turnMark(turn)));
  return save;
}

function editButton(mark) {
  const edit = el("button", { type: "button", className: "small", textContent: "Edit" });
  edit.addEventListener("click", () => openForm(mark));
  return edit;
}

function showMarks() {
  if (open) showDriveDetail(); // its turns show the names of their marks
  showTurns();
  markLayer.clearLayers();
  for (const m of marks) {
    if (alongRoad(m.kind)) {
      L.polyline(m.path, { color: "#1a1a1a", weight: 4, dashArray: "2 8", opacity: m.enabled ? 1 : 0.4, interactive: false }).addTo(markLayer);
    }
    L.marker(markSpot(m), { icon: markPin(m), zIndexOffset: 1000, title: m.name || markSummary(m), bubblingMouseEvents: true }).addTo(markLayer)
      .on("click", () => { if (!draft) popup(markSpot(m), m.name || KIND_NAMES[m.kind], [["Saved as", markSummary(m)]], editButton(m)); });
  }

  $("marks-empty").hidden = marks.length > 0;
  $("mark-list").replaceChildren(...marks.map((m) => {
    const go = el("button", { type: "button", className: "row" },
      el("strong", { textContent: m.name || KIND_NAMES[m.kind] }),
      el("span", { textContent: markSummary(m) + (m.enabled ? "" : " (off)") }));
    go.addEventListener("click", () => map.setView(markSpot(m), 16));
    const toggle = el("button", { type: "button", className: "small", textContent: m.enabled ? "Turn off" : "Turn on" });
    toggle.addEventListener("click", () => run(async () => {
      await api(`marks/${m.id}`, "PATCH", { enabled: !m.enabled });
      m.enabled = !m.enabled;
      showMarks();
    }));
    const remove = el("button", { type: "button", className: "small danger", textContent: "Delete" });
    remove.addEventListener("click", () => run(async () => {
      if (!(await confirmDelete(`Delete the mark "${m.name || markSummary(m)}"?`))) return;
      await api(`marks/${m.id}`, "DELETE");
      marks = marks.filter((other) => other.id !== m.id);
      showMarks();
    }));
    return el("li", {}, go, editButton(m), toggle, remove);
  }));
}

// Placing a mark: taps collect in draft.taps, then the form asks for the rest.
function startDraft(kind) {
  draft = { kind, taps: [] };
  map.closePopup();
  $("hint").hidden = false;
  document.body.classList.add("placing");
  updateHint();
}

function endDraft() {
  draft = null;
  draftLayer.clearLayers();
  $("hint").hidden = true;
  document.body.classList.remove("placing");
}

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
  $("hint-text").textContent = draft.whole && n === 2 ? "If this whole stretch has one limit, press Next. If not, press Undo and tap where the first limit ends."
    : steps[Math.min(n, steps.length - 1)];
  $("hint-undo").hidden = n === 0;
  $("hint-next").hidden = !(alongRoad(draft.kind) && n >= 2);

  draftLayer.clearLayers();
  if (n > 1 && alongRoad(draft.kind)) L.polyline(draftPath(), { color: "#e6194b", weight: 6, interactive: false }).addTo(draftLayer);
  for (const { at } of draft.taps) {
    L.circleMarker(at, { radius: 8, color: "#fff", weight: 3, fillColor: "#e6194b", fillOpacity: 1, interactive: false }).addTo(draftLayer);
  }
}

map.on("click", ({ latlng }) => {
  if (!draft) return;
  const at = [latlng.lat, latlng.lng].map((x) => Number(x.toFixed(6)));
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
  $("mark-title").textContent = `${mark.id ? "Edit" : "Save"} this ${KIND_NAMES[mark.kind].toLowerCase()}`;
  $("mark-speed-label").textContent = isTurn ? "Comfortable speed (mph)" : isSchool ? "School speed on the sign (mph)" : "Speed limit on the sign (mph)";
  $("mark-name").placeholder = isTurn ? "Turn back towards the house" : isStop ? "Stop sign" : isSchool ? "School name" : "";
  $("mark-name").value = mark.name;
  $("mark-speed").value = mark.speed_mph ?? "";
  $("mark-speed").disabled = isStop; // so the empty box does not stop the form
  $("mark-speed-label").hidden = $("mark-stepper").hidden = isStop;
  $("turn-side").hidden = $("chime-row").hidden = !isTurn;
  $("chime").checked = mark.chime ?? true;
  $("both-ways-row").hidden = $("speed-note").hidden = mark.kind !== "speed";
  $("school-days").hidden = $("school-hours").hidden = !isSchool;
  showDays(mark.days ?? SCHOOL_DAYS);
  $("hour-list").replaceChildren(); // a hidden empty time would stop the other forms
  if (isSchool) for (const hours of mark.hours ?? [["", ""], ["", ""]]) addHours(hours);
  $("both-ways").checked = mark.both_ways ?? false;
  $("mark-error").hidden = true;
  showSide();
  $("mark-dialog").showModal();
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
  const guess = row && (toMph(row.map) || toMph(row.car));
  endDraft();
  if (kind === "school") return openForm({ kind, name: "", path });
  openForm({ kind, name: row?.road.slice(0, 80) ?? "", path, speed_mph: guess || null, both_ways: true });
}

function showSide() {
  $("side-left").setAttribute("aria-pressed", form.dir === "left");
  $("side-right").setAttribute("aria-pressed", form.dir === "right");
}

function formError(text) {
  $("mark-error").textContent = text;
  $("mark-error").hidden = !text;
}

function nudge(by) {
  const now = Number($("mark-speed").value);
  $("mark-speed").value = now ? Math.min(85, Math.max(5, now + by)) : 35;
}

$("mark-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (form.kind === "turn" && !form.dir) return formError("Choose left or right.");
  const mark = { ...form, name: $("mark-name").value.trim() };
  if (mark.kind !== "stop") mark.speed_mph = Number($("mark-speed").value);
  if (mark.kind === "turn") mark.chime = $("chime").checked;
  if (mark.kind === "speed") mark.both_ways = $("both-ways").checked;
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
on("hint-undo", () => { draft.taps.pop(); draft.whole = false; updateHint(); });
on("add-school", () => startDraft("school"));
on("add-hours", () => addHours(["", ""]));
on("hint-next", openRoadForm);
on("slower", () => nudge(-5));
on("faster", () => nudge(5));
on("side-left", () => { form.dir = "left"; showSide(); });
on("side-right", () => { form.dir = "right"; showSide(); });
on("mark-cancel", () => $("mark-dialog").close());

new ResizeObserver(() => map.invalidateSize()).observe($("map"));
run(async () => {
  await Promise.all([loadDrives(), loadMarks()]);
  if (drives.length) await openDrive(drives[0]);
});
