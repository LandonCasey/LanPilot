import { compass, decodeTrack, distance, heading, limitKind, LIMITS, miles, nearest, pathAlong, runs, speedKind, SPEEDS, toMph } from "./geo.js";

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
  L.popup().setLatLng(at).setContent(el("div", {}, el("strong", { textContent: title }), list, ...extra)).openOn(map);
}

const limit = (v) => (toMph(v) ? `${toMph(v)} mph` : "none seen");

function showPoint(row) {
  popup([row.lat, row.lon], row.road || "Unnamed road", [
    ["Your speed", `${toMph(row.v)} mph`],
    ["Limit from car", limit(row.car)],
    ["Limit from map", limit(row.map)],
    ["Cruise set to", row.set ? `${toMph(row.set)} mph` : "off"],
  ]);
}

// The saved mark for a turn that was driven: same corner, same side, arriving the same way.
const markOn = (turn) => marks.find((m) => m.kind === "turn" && m.dir === turn.dir && distance(m.at, [turn.lat, turn.lon]) < SNAP_METERS &&
  Math.abs(((m.hdg - turn.hdg + 540) % 360) - 180) < 60);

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
    const save = mark ? editButton(mark) : el("button", { type: "button", className: "small", textContent: "Name it" });
    if (!mark) save.addEventListener("click", () => openForm(turnMark(turn)));
    return el("li", {}, go, save);
  });

  $("drive-detail").replaceChildren(
    el("div", { className: "top" }, el("h2", { textContent: when(drive.start_ms) }), close),
    el("p", { textContent: `${miles(drive.distance_m)} mi in ${minutes(drive.duration_s)}, top speed ${toMph(top)} mph.` }),
    el("p", { textContent: `Speed limit known from the car for ${percent(drive.car_limit_share)} of the drive, and from the map for ${percent(drive.map_limit_share)}.` }),
    el("ul", { className: "list" }, ...turns),
    remove,
  );
  $("drive-detail").hidden = false;
}

// ---------- marks ----------

async function loadMarks() {
  marks = await api("marks");
  showMarks();
}

const markSpot = (m) => (m.kind === "turn" ? m.at : m.path[Math.floor(m.path.length / 2)]);

function markSummary(m) {
  if (m.kind === "turn") return `${m.dir === "left" ? "Left" : "Right"} turn at ${m.speed_mph} mph, heading ${compass(m.hdg)}`;
  let length = 0;
  for (let i = 1; i < m.path.length; i++) length += distance(m.path[i - 1], m.path[i]);
  const way = m.both_ways ? "both ways" : `heading ${compass(heading(m.path[0], m.path.at(-1)))}`;
  return `${m.speed_mph} mph for ${miles(length)} mi, ${way}`;
}

function editButton(mark) {
  const edit = el("button", { type: "button", className: "small", textContent: "Edit" });
  edit.addEventListener("click", () => openForm(mark));
  return edit;
}

function showMarks() {
  if (open) showDriveDetail(); // its turns show the names of their marks
  markLayer.clearLayers();
  for (const m of marks) {
    const off = m.enabled ? "" : " off";
    if (m.kind === "speed") {
      L.polyline(m.path, { color: "#1a1a1a", weight: 4, dashArray: "2 8", opacity: m.enabled ? 1 : 0.4, interactive: false }).addTo(markLayer);
    }
    const icon = m.kind === "speed" ? pin(String(m.speed_mph), `sign${off}`, 34) : pin(m.dir === "left" ? "↰" : "↱", `sign${off}`, 32);
    L.marker(markSpot(m), { icon, zIndexOffset: 1000, title: m.name || markSummary(m), bubblingMouseEvents: true }).addTo(markLayer)
      .on("click", () => { if (!draft) popup(markSpot(m), m.name || "Mark", [["Saved as", markSummary(m)]], editButton(m)); });
  }

  $("marks-empty").hidden = marks.length > 0;
  $("mark-list").replaceChildren(...marks.map((m) => {
    const go = el("button", { type: "button", className: "row" },
      el("strong", { textContent: m.name || (m.kind === "turn" ? "Turn" : "Speed section") }),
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
  const steps = draft.kind === "speed"
    ? ["Tap where this speed starts.", "Tap where it ends, in the direction you drive.", "Tap again to follow the road, or press Next."]
    : ["Tap the intersection.", "Now tap the road you arrive on."];
  $("hint-text").textContent = steps[Math.min(n, steps.length - 1)];
  $("hint-undo").hidden = n === 0;
  $("hint-next").hidden = !(draft.kind === "speed" && n >= 2);

  draftLayer.clearLayers();
  if (n > 1 && draft.kind === "speed") L.polyline(draftPath(), { color: "#e6194b", weight: 6, interactive: false }).addTo(draftLayer);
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

  if (draft.kind === "turn" && draft.taps.length === 2) {
    const [corner, road] = draft.taps;
    if (distance(corner.at, road.at) < 5) {
      draft.taps.pop();
      toast("Tap a little farther back on the road you arrive on.");
    } else {
      endDraft();
      openForm({ kind: "turn", name: "", at: corner.at, hdg: Math.round(heading(road.at, corner.at)) % 360, dir: null, speed_mph: 15 });
      return;
    }
  }
  updateHint();
});

function turnMark(turn) {
  const row = open.rows[nearest(open.rows, [turn.lat, turn.lon]).index];
  const speed = Math.min(85, Math.max(5, toMph(turn.v_min)));
  return { kind: "turn", name: row.road ? `Turn at ${row.road}`.slice(0, 80) : "", at: [turn.lat, turn.lon], hdg: turn.hdg, dir: turn.dir, speed_mph: speed };
}

let form = null; // the mark in the dialog; it has an id if it was saved before

function openForm(mark) {
  form = { ...mark };
  const isTurn = mark.kind === "turn";
  $("mark-title").textContent = `${mark.id ? "Edit" : "Save"} this ${isTurn ? "turn" : "speed"}`;
  $("mark-speed-label").textContent = isTurn ? "Comfortable speed (mph)" : "Speed limit (mph)";
  $("mark-name").placeholder = isTurn ? "Turn back towards the house" : "";
  $("mark-name").value = mark.name;
  $("mark-speed").value = mark.speed_mph;
  $("turn-side").hidden = !isTurn;
  $("both-ways-row").hidden = isTurn;
  $("both-ways").checked = mark.both_ways ?? false;
  $("mark-error").hidden = true;
  showSide();
  $("mark-dialog").showModal();
}

function openSpeedForm() {
  const path = draftPath();
  const row = open && draft.taps[0].row !== undefined ? open.rows[draft.taps[0].row] : null;
  const guess = row && (toMph(row.map) || toMph(row.car));
  endDraft();
  openForm({ kind: "speed", name: row?.road.slice(0, 80) ?? "", path, speed_mph: guess || 35 });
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
  const now = Number($("mark-speed").value) || 0;
  $("mark-speed").value = Math.min(85, Math.max(5, now + by));
}

$("mark-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (form.kind === "turn" && !form.dir) return formError("Choose left or right.");
  const mark = { ...form, name: $("mark-name").value.trim(), speed_mph: Number($("mark-speed").value) };
  if (mark.kind === "speed") mark.both_ways = $("both-ways").checked;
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
  for (const tab of ["drives", "marks"]) {
    $(tab).hidden = tab !== name;
    $(`tab-${tab}`).setAttribute("aria-selected", tab === name);
  }
}

const on = (id, work) => $(id).addEventListener("click", work);
on("tab-drives", () => showTab("drives"));
on("tab-marks", () => showTab("marks"));
on("by-speed", () => { colorBy = "speed"; drawDrive(); });
on("by-limits", () => { colorBy = "limits"; drawDrive(); });
on("add-speed", () => startDraft("speed"));
on("add-turn", () => startDraft("turn"));
on("hint-cancel", endDraft);
on("hint-undo", () => { draft.taps.pop(); updateHint(); });
on("hint-next", openSpeedForm);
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
