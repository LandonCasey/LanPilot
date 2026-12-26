import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { gzipSync } from "node:zlib";
import { after, before, test } from "node:test";
import { covers, cutPath, decodeTrack, distance, heading, limitKind, markedAlong, markedRoads, mergeTurns, MPH, nearest, pathAlong, pathLength, roadRuns, runs, speedKind, spotOn } from "../public/geo.js";
import { passAt, profile } from "../public/tuning.js";
import { cleanMark } from "../src/validate.js";
import { deviceToken, ownerToken, start, strangerToken, token } from "./harness.js";

const ORIGIN = "https://map.example.com";
const ID = "1766550000-0a1b2c3d";
const track = gzipSync(JSON.stringify({ columns: ["lat", "lon"], rows: [[39, -98], [39.001, -98]] })).toString("base64");
const turn = { t: 5, lat: 39, lon: -98, dir: "right", angle: 90, hdg: 0, v_min: 4, v_approach: 20, signal_m: null };
const drive = { id: ID, start_ms: 1766550000000, duration_s: 60, distance_m: 1000, car_limit_share: 0.5, map_limit_share: 1, turns: [turn], track };
const speedMark = { kind: "speed", name: "School", speed_mph: 25, path: [[39, -98], [39.001, -98]], both_ways: false };
const schoolMark = { kind: "school", name: "Elementary", speed_mph: 25, path: [[39, -98], [39.001, -98]], hours: [["07:15", "08:15"], ["14:45", "15:45"]], days: [1, 2, 3, 4, 5] };
const stopMark = { kind: "stop", name: "", at: [39.0005, -98], hdg: 0 };
const turnMark = { kind: "turn", name: "Home", speed_mph: 12, at: [39, -98], hdg: 90, dir: "left", chime: true };

let mf;
before(async () => { mf = await start(); });
after(() => mf.dispose());

function call(path, { method = "GET", as = ownerToken(), body, origin = ORIGIN } = {}) {
  const headers = {};
  if (as) headers["Cf-Access-Jwt-Assertion"] = as;
  if (origin && method !== "GET") headers.Origin = origin;
  return mf.dispatchFetch(ORIGIN + path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
}
const status = async (...args) => (await call(...args)).status;

test("nobody gets in without a good token, not even to the page", async () => {
  const bad = {
    none: null,
    garbage: "a.b.c",
    stranger: strangerToken(),
    expired: token({ email: "a@b.c", exp: 1000 }),
    "not yet valid": token({ email: "a@b.c", nbf: 1e11 }),
    "another app": token({ email: "a@b.c", aud: ["other"] }),
    "another team": token({ email: "a@b.c", iss: "https://evil.cloudflareaccess.com" }),
    "no signature": token({ email: "a@b.c" }, { header: { alg: "none" } }),
    "unknown key": token({ email: "a@b.c" }, { header: { kid: "k2" } }),
  };
  for (const [name, as] of Object.entries(bad)) {
    for (const path of ["/", "/app.js", "/api/drives", "/api/device"]) assert.equal(await status(path, { as }), 403, `${name} ${path}`);
  }
});

test("the app stays shut until the sign-in settings are filled in", async () => {
  const unset = await start({});
  try {
    const response = await unset.dispatchFetch(`${ORIGIN}/`, { headers: { "Cf-Access-Jwt-Assertion": ownerToken() } });
    assert.equal(response.status, 403);
  } finally {
    await unset.dispose();
  }
});

test("the page is served with its protections", async () => {
  const response = await call("/");
  assert.equal(response.status, 200);
  assert.match(await response.text(), /LanPilot map/);
  assert.match(response.headers.get("Content-Security-Policy"), /script-src 'self';/);
});

test("the comma can send drives, read turns and do nothing else", async () => {
  const as = deviceToken();
  assert.equal(await status("/api/device", { as }), 200);
  assert.equal(await status(`/api/drives/${ID}`, { as, method: "PUT", body: drive, origin: null }), 201);
  assert.equal(await status(`/api/drives/${ID}`, { as, method: "PUT", body: drive, origin: null }), 201, "sending again is fine");
  assert.equal(await status("/", { as }), 403);
  assert.equal(await status("/api/drives", { as }), 403);
  assert.equal(await status(`/api/drives/${ID}/track`, { as }), 403);
  assert.equal(await status(`/api/drives/${ID}`, { as, method: "DELETE" }), 403);
  assert.equal(await status("/api/marks", { as }), 200);
  assert.equal(await status("/api/marks", { as, method: "POST", body: turnMark }), 403);
});

test("the owner sees and deletes drives", async () => {
  await call(`/api/drives/${ID}`, { as: deviceToken(), method: "PUT", body: drive });
  const list = await (await call("/api/drives")).json();
  assert.equal(list.length, 1);
  assert.deepEqual(list[0].turns, [turn]);
  assert.equal(list[0].track, undefined);
  const rows = await decodeTrack((await (await call(`/api/drives/${ID}/track`)).json()).track);
  assert.deepEqual(rows, [{ lat: 39, lon: -98 }, { lat: 39.001, lon: -98 }]);
  assert.equal(await status(`/api/drives/${ID}`, { method: "PUT", body: drive }), 405, "only the comma sends drives");
  assert.equal(await status(`/api/drives/${ID}`, { method: "DELETE" }), 200);
  assert.equal(await status(`/api/drives/${ID}/track`), 404);
});

test("malformed drives are refused", async () => {
  const bad = [
    { ...drive, id: "1766550000-ffffffff" }, { ...drive, distance_m: "1000" }, { ...drive, track: "<script>" }, { ...drive, track: "A".repeat(1_800_001) },
    { ...drive, turns: [{ ...turn, dir: "<b>" }] }, { ...drive, turns: [null] }, { ...drive, car_limit_share: 2 }, null, "x",
  ];
  for (const body of bad) assert.equal(await status(`/api/drives/${ID}`, { as: deviceToken(), method: "PUT", body }), 400);
  assert.equal(await status("/api/drives/..%2Fx", { as: deviceToken(), method: "PUT", body: drive }), 404);
});

test("a drive near the size limit is stored", async () => {
  const body = { ...drive, track: "A".repeat(1_800_000) };
  assert.equal(await status(`/api/drives/${ID}`, { as: deviceToken(), method: "PUT", body }), 201);
  assert.equal((await (await call(`/api/drives/${ID}/track`)).json()).track.length, 1_800_000);
  await call(`/api/drives/${ID}`, { method: "DELETE" });
});

test("marks are saved, switched off and deleted", async () => {
  for (const body of [speedMark, turnMark]) {
    const saved = await (await call("/api/marks", { method: "POST", body })).json();
    assert.equal(saved.enabled, true);
    assert.equal(await status(`/api/marks/${saved.id}`, { method: "PATCH", body: { enabled: false } }), 200);
    const { created_ms, id, ...rest } = (await (await call("/api/marks")).json()).find((m) => m.id === saved.id);
    assert.deepEqual(rest, { ...body, enabled: false });
    assert.equal(await status(`/api/marks/${id}`, { method: "DELETE" }), 200);
  }
  assert.deepEqual(await (await call("/api/marks")).json(), []);
  assert.equal(await status("/api/marks/nope", { method: "PATCH", body: { enabled: true } }), 404);
});

test("malformed marks are refused", async () => {
  const bad = [
    { ...speedMark, speed_mph: 200 }, { ...speedMark, speed_mph: 25.5 }, { ...speedMark, path: [[39, -98]] }, { ...speedMark, path: [[39, -98], [99, 0]] },
    { ...turnMark, dir: "up" }, { ...turnMark, chime: "no" }, { ...turnMark, name: "x".repeat(81) }, { ...turnMark, kind: "other" }, [], null,
  ];
  for (const body of bad) assert.equal(await status("/api/marks", { method: "POST", body }), 400);
});

test("another site can't change things through a signed-in browser", async () => {
  for (const origin of [null, "https://evil.example", "null"]) {
    assert.equal(await status("/api/marks", { method: "POST", body: turnMark, origin }), 403);
  }
});

test("map helpers", () => {
  const rows = [0, 1, 2, 3].map((i) => ({ lat: 39 + i / 1000, lon: -98, v: (i * 20 + 1) * MPH, car: 0, map: 45 * MPH }));
  assert.equal(nearest(rows, [39.0021, -98]).index, 2);
  assert.deepEqual(pathAlong(rows, 3, 1), [[39.001, -98], [39.002, -98], [39.003, -98]]);
  assert.ok(pathAlong(Array(5000).fill(rows[0]), 0, 4999).length <= 1501);
  assert.equal(Math.round(heading([39, -98], [39, -97.9])), 90);
  assert.deepEqual(rows.map(speedKind), [0, 1, 2, 4]);
  const colored = runs(rows, speedKind);
  assert.deepEqual(colored.map((r) => r.kind), [1, 2, 4]);
  assert.deepEqual(colored[0].points.at(-1), colored[1].points[0]);
  const limits = (car, map) => limitKind({ car: car * MPH, map: map * MPH });
  assert.deepEqual([limits(45, 45), limits(35, 45), limits(35, 0), limits(0, 45), limits(0, 0)], [0, 1, 2, 3, 4]);
});

test("a mark's name and speed can be changed, only by the owner", async () => {
  const { id } = await (await call("/api/marks", { method: "POST", body: turnMark })).json();
  const edited = { ...turnMark, name: "Stop for gas?", speed_mph: 10 };
  assert.equal(await status(`/api/marks/${id}`, { method: "PUT", body: edited, as: deviceToken() }), 403);
  assert.equal(await status(`/api/marks/${id}`, { method: "PUT", body: { ...edited, speed_mph: 500 } }), 400);
  assert.equal(await status("/api/marks/nope", { method: "PUT", body: edited }), 404);
  await call(`/api/marks/${id}`, { method: "PATCH", body: { enabled: false } });
  assert.equal(await status(`/api/marks/${id}`, { method: "PUT", body: { id, ...edited } }), 200);
  const saved = (await (await call("/api/marks")).json()).find((m) => m.id === id);
  assert.deepEqual([saved.name, saved.speed_mph, saved.enabled, saved.dir], ["Stop for gas?", 10, false, "left"]);
  await call(`/api/marks/${id}`, { method: "DELETE" });
});

test("a turn keeps its chime until it is turned off", async () => {
  const { chime, ...before } = turnMark;
  const { id, ...saved } = await (await call("/api/marks", { method: "POST", body: before })).json();
  assert.equal(saved.chime, true);
  assert.equal(await status(`/api/marks/${id}`, { method: "PUT", body: { ...before, chime: false } }), 200);
  assert.equal((await (await call("/api/marks", { as: deviceToken() })).json())[0].chime, false);
  await call(`/api/marks/${id}`, { method: "DELETE" });
});

test("the comma reads the marks that are on", async () => {
  const made = [];
  for (const body of [turnMark, { ...turnMark, name: "Off" }, speedMark, stopMark, schoolMark]) made.push(await (await call("/api/marks", { method: "POST", body })).json());
  await call(`/api/marks/${made[1].id}`, { method: "PATCH", body: { enabled: false } });
  const seen = await (await call("/api/marks", { as: deviceToken() })).json();
  assert.deepEqual(seen.sort((a, b) => a.kind.localeCompare(b.kind)), [schoolMark, speedMark, stopMark, turnMark].map((m) => ({ enabled: true, ...m })));
  assert.equal(await status("/api/marks", { method: "POST", body: { ...stopMark, at: [100, 0] } }), 400);
  assert.equal(await status("/api/marks", { method: "POST", as: deviceToken(), body: turnMark }), 403);
  assert.equal(await status(`/api/marks/${made[0].id}`, { method: "DELETE", as: deviceToken() }), 403);
  for (const { id } of made) await call(`/api/marks/${id}`, { method: "DELETE" });
});

test("a drive splits into its named roads", () => {
  const rows = [];
  const add = (road, n) => { for (let i = 0; i < n; i++) rows.push({ road, lat: 39 + rows.length * 0.0002, lon: -98 }); };
  add("Main", 20); add("Crossing", 2); add("", 3); add("Main", 15); add("Oak", 30); add("", 20); add("Oak", 5);
  assert.deepEqual(roadRuns(rows).map(({ road, from, to }) => [road, from, to]), [["Main", 0, 39], ["Oak", 40, 69], ["Oak", 90, 94]]);
  assert.ok(Math.abs(roadRuns(rows)[0].meters - 39 * 22.24) < 1);
});

test("a marked road is found by place and direction", () => {
  const mark = { path: [[39, -98], [39.01, -98]], both_ways: false };
  assert.ok(covers(mark, [39.005, -98.0001], 5));
  assert.ok(!covers(mark, [39.005, -98.001], 5)); // 86 m beside it
  assert.ok(!covers(mark, [39.005, -98], 180));
  assert.ok(covers({ ...mark, both_ways: true }, [39.005, -98], 180));
  assert.ok(!covers({ ...mark, both_ways: true }, [39.005, -98], 90));
  assert.ok(!covers(mark, [39.012, -98], 0));
});

test("the same turn in several drives becomes one", () => {
  const at = (change) => ({ ...turn, ...change });
  const drives = [
    { turns: [turn, at({ dir: "left" })] },
    { turns: [at({ lat: 39.0001, hdg: 358, v_min: 6, signal_m: 40 }), at({ hdg: 90 })] },
    { turns: [at({ lat: 39.0002, hdg: 4, v_min: 5 }), at({ lat: 39.002 })] },
  ];
  const merged = mergeTurns(drives);
  assert.deepEqual(merged.map((t) => t.passes), [3, 1, 1, 1]);
  const [usual] = merged;
  assert.deepEqual([usual.lat, usual.hdg, usual.v_min, usual.signaled, usual.dir], [39.0001, 0, 5, 1, "right"]);
  assert.deepEqual(mergeTurns([]), []);
});

test("a school zone needs real hours and days", () => {
  assert.deepEqual(cleanMark(schoolMark), schoolMark);
  assert.deepEqual(cleanMark({ ...schoolMark, hours: schoolMark.hours.toReversed(), days: [5, 1] }), { ...schoolMark, days: [1, 5] });
  const wrong = [
    { hours: [] }, { hours: [["8:15", "09:00"]] }, { hours: [["09:00", "08:00"]] }, { hours: [["08:00", "08:00"]] }, { hours: [["08:00", "24:00"]] },
    { hours: Array(7).fill(["08:00", "09:00"]) }, { hours: undefined }, { days: [] }, { days: [0] }, { days: [1, 1] }, { days: [8] },
    { path: [[39, -98]] }, { speed_mph: 0 },
  ];
  for (const change of wrong) assert.equal(cleanMark({ ...schoolMark, ...change }), null, JSON.stringify(change));
});

test("a cut road's pieces meet exactly and keep its whole length", () => {
  const path = [[39, -98], [39.005, -98], [39.005, -98], [39.005, -97.99], [39.01, -97.99]];
  const { along, away } = spotOn(path, [39.0051, -97.995]);
  assert.ok(away > 10 && away < 12);
  const pieces = cutPath(path, [200, along, pathLength(path) - 100]);
  assert.equal(pieces.length, 4);
  for (let i = 1; i < pieces.length; i++) assert.deepEqual(pieces[i][0], pieces[i - 1].at(-1));
  assert.deepEqual([pieces[0][0], pieces.at(-1).at(-1)], [path[0], path.at(-1)]);
  assert.ok(Math.abs(pathLength(pieces[0]) - 200) < 0.2);
  assert.ok(distance(pieces[1].at(-1), [39.005, -97.995]) < 0.2);
  assert.ok(Math.abs(pieces.reduce((sum, p) => sum + pathLength(p), 0) - pathLength(path)) < 0.5);
  assert.deepEqual(cutPath(path, []), [path]);
});

test("the part of a road without a mark is found", () => {
  const rows = Array.from({ length: 200 }, (_, i) => ({ lat: 39 + i * 0.0002, lon: -98 }));
  const path = pathAlong(rows, 0, 199);
  const [a, b, c] = cutPath(path, [1000, 2500]);
  const mark = (path, speed_mph) => ({ kind: "speed", path, speed_mph, both_ways: false });
  const run = { from: 0, to: 199 };
  assert.deepEqual(markedAlong(rows, run, [turnMark, mark([[10, 0], [10.1, 0]], 30)]), { found: [], gap: run });
  assert.deepEqual(markedAlong(rows, run, [mark(c, 55), mark(a, 35), mark(b, 45)]).found.map((m) => m.speed_mph), [35, 45, 55]);
  assert.equal(markedAlong(rows, run, [mark(a, 35), mark(b, 45), mark(c, 55)]).gap, null);
  const { gap } = markedAlong(rows, run, [mark(a, 35), mark(c, 55)]);
  assert.ok(distance(path[gap.from], a.at(-1)) < 12 && distance(path[gap.to], c[0]) < 12);
  assert.deepEqual(markedAlong(rows.toReversed(), run, [mark(path, 35)]).gap, run); // the other way
  const waiting = [...rows.slice(0, 50), ...Array(20).fill(rows[50]), ...rows.slice(51)];
  assert.equal(markedAlong(waiting, { from: 0, to: 218 }, [mark(path, 35)]).gap, null);
});

test("a road's stretches are saved together, in place of the mark they came from", async () => {
  const post = (body, as) => call("/api/marks", { method: "POST", body, ...(as && { as }) });
  const list = async () => (await call("/api/marks")).json();
  const { id } = await (await post(speedMark)).json();
  const parts = [{ ...speedMark, speed_mph: 45 }, { ...speedMark, speed_mph: 35 }, { ...speedMark, speed_mph: 55 }];
  const refused = [
    [{ marks: [] }, 400], [{ marks: "x" }, 400], [{ marks: [parts[0], { ...parts[1], speed_mph: 0 }], replaces: [id] }, 400], [{ marks: [turnMark] }, 400],
    [{ marks: Array(21).fill(speedMark) }, 400], [{ marks: parts, replaces: 5 }, 400], [{ marks: parts, replaces: ["nope", id] }, 404], [{ marks: parts, replaces: id }, 400], [{ marks: parts, replaces: Array.from({ length: 91 }, (_, i) => `${i}`) }, 400],
  ];
  for (const [body, expected] of refused) assert.equal((await post(body)).status, expected);
  assert.equal((await post({ marks: parts, replaces: [id] }, deviceToken())).status, 403);
  assert.deepEqual((await list()).map((m) => m.id), [id]);

  await call(`/api/marks/${id}`, { method: "PATCH", body: { enabled: false } });
  const saved = await (await post({ marks: parts, replaces: [id] })).json();
  assert.deepEqual(await list(), saved);
  assert.deepEqual(saved.map((m) => [m.speed_mph, m.enabled]), [[45, false], [35, false], [55, false]]); // a mark that was off stays off
  const again = await (await post({ marks: [speedMark], replaces: saved.map((m) => m.id) })).json(); // a whole road, back to one
  assert.deepEqual(await list(), again);
  assert.equal((await (await post({ marks: [speedMark] })).json())[0].enabled, true);
  for (const m of await list()) await call(`/api/marks/${m.id}`, { method: "DELETE" });
});

test("stretches that meet are one road", () => {
  const path = [[39, -98], [39.01, -98], [39.02, -98], [39.03, -98]];
  const part = (from, to, more) => ({ kind: "speed", name: "Main", both_ways: true, enabled: true, speed_mph: 35, path: path.slice(from, to + 1), ...more });
  const [a, b, c] = [part(0, 1), part(1, 2), part(2, 3)];
  assert.deepEqual(markedRoads([c, turnMark, a, b]), [[a, b, c]]);
  for (const other of [{ name: "Oak" }, { enabled: false }, { both_ways: false }]) assert.equal(markedRoads([a, { ...b, ...other }, c]).length, 3);
  assert.deepEqual(markedRoads([a, c]), [[a], [c]]);
  const back = part(1, 2, { path: [path[1], path[0]] });
  assert.deepEqual(markedRoads([a, back]), [[a, back]]); // a loop
  assert.deepEqual(markedRoads([a, { ...a }]).flat().length, 2);
});

test("cutting a road where it was cut before gives the same stretches", () => {
  const path = Array.from({ length: 40 }, (_, i) => [39 + i * 0.0002, Number((-98 + Math.sin(i / 5) / 3000).toFixed(6))]);
  const once = cutPath(path, [200, 513]);
  const joined = once.flatMap((p, i) => (i ? p.slice(1) : p));
  for (const nudge of [0, 1e-9, -1e-9]) { // a sum of lengths can land on either side of the point
    let along = 0;
    assert.deepEqual(cutPath(joined, once.slice(0, -1).map((p) => (along += pathLength(p)) + nudge)), once);
  }
});

test("a tuned turn keeps its distance, and an untuned one has none", async () => {
  assert.deepEqual(cleanMark({ ...turnMark, early_ft: 100 }), { ...turnMark, early_ft: 100 });
  assert.ok(!("early_ft" in cleanMark(turnMark)));
  for (const early_ft of [-1, 301, 2.5, "100", null]) assert.equal(cleanMark({ ...turnMark, early_ft }), null);
});

test("the app draws the speeds the comma slows with", async () => {
  const known = JSON.parse(await readFile(new URL("turn_profile.json", import.meta.url), "utf8"));
  const drives = known.drives.map((rows) => rows.map((row) => Object.fromEntries(known.columns.map((name, i) => [name, row[i]]))));
  const passes = drives.map((rows) => passAt(rows, known.mark, known.time));
  assert.deepEqual(passes.map((p) => p.own), known.own);
  assert.equal(passAt(drives[0], known.mark, 500), null, "another time of the drive");
  assert.equal(passAt(drives[0], { at: [34, -150] }, known.time), null, "another place");
  for (const { mark, passes: count, speeds } of known.cases) {
    const drawn = profile(passes.filter((p) => p.own).slice(0, count), mark);
    assert.equal(drawn.length, speeds.length);
    drawn.forEach((v, i) => assert.ok(Math.abs(v - speeds[i]) < 0.02, `${JSON.stringify(mark)} at ${i}: ${v}, not ${speeds[i]}`));
  }
});

test("the owner sees when the comma checked in, and whether it has the latest marks", async () => {
  const as = deviceToken();
  const times = async () => (await call("/api/device")).json();
  const asked = async (path) => { await new Promise((done) => setTimeout(done, 5)); assert.equal(await status(path, { as }), 200); };
  const before = Date.now();
  await asked("/api/device");
  const checked = await times();
  assert.ok(checked.seen_ms >= before);
  assert.equal((await times()).seen_ms, checked.seen_ms, "the owner looking doesn't count");
  await asked("/api/marks");
  const { id } = await (await call("/api/marks", { method: "POST", body: turnMark })).json();
  let now = await times();
  assert.ok(now.changed_ms >= now.marks_ms);
  await asked("/api/marks");
  now = await times();
  assert.ok(now.marks_ms > now.changed_ms && now.seen_ms > checked.seen_ms);
  await call("/api/marks", { method: "POST", body: { kind: "turn" } });
  assert.equal((await times()).changed_ms, now.changed_ms, "a refused mark changes nothing");
  for (const [method, body] of [["PUT", turnMark], ["PATCH", { enabled: false }], ["DELETE", undefined]]) {
    await asked("/api/marks");
    await call(`/api/marks/${id}`, { method, body });
    now = await times();
    assert.ok(now.changed_ms >= now.marks_ms, method);
  }
  assert.deepEqual(await (await call("/api/device", { as })).json(), { ok: true });
});

test("without the times' table the comma still gets its marks", async () => {
  const other = await start();
  try {
    await (await other.getD1Database("DB")).prepare("DROP TABLE comma").run();
    const get = (path, as) => other.dispatchFetch(ORIGIN + path, { headers: { "Cf-Access-Jwt-Assertion": as } });
    assert.equal((await get("/api/marks", deviceToken())).status, 200);
    assert.deepEqual(await (await get("/api/device", ownerToken())).json(), { seen_ms: null, marks_ms: null, changed_ms: null });
  } finally {
    await other.dispose();
  }
});
