import { identify } from "./access.js";
import { cleanDrive, cleanMark, DRIVE_ID } from "./validate.js";

const MAX_BODY = 2_500_000;
const MAX_MARKS = 2000;
const MAX_STRETCHES = 20; // the free plan allows 50 database queries for one request
const MAX_REPLACED = 90; // and 100 values in one query

const SECURITY_HEADERS = {
  "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; " +
    "img-src 'self' data: https://tile.openstreetmap.org; manifest-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
  // the map tile server asks for a referrer; it gets the app's address and never the page
  "Referrer-Policy": "strict-origin-when-cross-origin",
  "X-Content-Type-Options": "nosniff",
  "X-Robots-Tag": "noindex",
};

const json = (body, status = 200) => Response.json(body, { status, headers: { "Cache-Control": "no-store" } });
const fail = (status, error) => json({ error }, status);

async function readJson(request) {
  if (Number(request.headers.get("Content-Length")) > MAX_BODY) return null;
  const text = await request.text();
  if (text.length > MAX_BODY) return null;
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

// When the comma last asked for anything, when it last took the marks, and when the owner last changed one.
async function note(db, ...columns) {
  try {
    await db.prepare(`UPDATE comma SET ${columns.map((name) => `${name} = ?1`).join(", ")}`).bind(Date.now()).run();
  } catch (e) { // only the "last checked" line needs it
    console.error("could not note the time", e);
  }
}

async function commaTimes(db) {
  try {
    return json(await db.prepare("SELECT seen_ms, marks_ms, changed_ms FROM comma").first());
  } catch (e) {
    console.error("no times", e);
    return json({ seen_ms: null, marks_ms: null, changed_ms: null });
  }
}

async function driveRoutes(request, db, who, [id, part]) {
  const { method } = request;
  if (id === undefined) {
    if (method !== "GET" || who !== "owner") return fail(403, "Not allowed");
    const { results } = await db.prepare(
      "SELECT id, start_ms, duration_s, distance_m, car_limit_share, map_limit_share, turns FROM drives ORDER BY start_ms DESC LIMIT 500").all();
    return json(results.map((d) => ({ ...d, turns: JSON.parse(d.turns) })));
  }
  if (!DRIVE_ID.test(id)) return fail(404, "Not found");

  if (method === "PUT" && part === undefined && who === "device") {
    const drive = cleanDrive(await readJson(request), id);
    if (!drive) return fail(400, "Not a drive");
    // the comma sends again when an answer was lost, so the same id replaces itself
    await db.prepare(
      "INSERT OR REPLACE INTO drives (id, start_ms, duration_s, distance_m, car_limit_share, map_limit_share, turns, track) VALUES (?, ?, ?, ?, ?, ?, ?, ?)")
      .bind(id, drive.start_ms, drive.duration_s, drive.distance_m, drive.car_limit_share, drive.map_limit_share, JSON.stringify(drive.turns), drive.track).run();
    return json({ ok: true }, 201);
  }
  if (who !== "owner") return fail(403, "Not allowed");
  if (method === "GET" && part === "track") {
    const row = await db.prepare("SELECT track FROM drives WHERE id = ?").bind(id).first();
    return row ? json(row) : fail(404, "Not found");
  }
  if (method === "DELETE" && part === undefined) {
    await db.prepare("DELETE FROM drives WHERE id = ?").bind(id).run();
    return json({ ok: true });
  }
  return fail(405, "Not allowed");
}

// Saves a road's stretches together, in place of its old marks if it has any: all of it or nothing.
async function saveStretches(db, { marks: sent, replaces = [] }) {
  if (!Array.isArray(sent) || sent.length < 1 || sent.length > MAX_STRETCHES) return fail(400, "Not stretches");
  const marks = sent.map(cleanMark);
  const ids = Array.isArray(replaces) ? [...new Set(replaces)] : null;
  if (marks.some((m) => m?.kind !== "speed") || !ids || ids.length > MAX_REPLACED || ids.some((id) => typeof id !== "string")) return fail(400, "Not stretches");
  const { n } = await db.prepare("SELECT COUNT(*) AS n FROM marks").first();
  if (n + marks.length > MAX_MARKS) return fail(409, "Too many marks");
  const these = `(${ids.map(() => "?").join()})`;
  const { results: old } = await db.prepare(`SELECT enabled FROM marks WHERE id IN ${these}`).bind(...ids).all();
  if (old.length !== ids.length) return fail(404, "Not found");

  const enabled = old.every((mark) => mark.enabled === 1);
  const now = Date.now();
  // the list shows the newest first, so the first stretch gets the latest time
  const rows = marks.map((mark, i) => ({ id: crypto.randomUUID(), created_ms: now + marks.length - 1 - i, enabled, ...mark }));
  await db.batch([
    ...rows.map((row, i) => db.prepare("INSERT INTO marks (id, created_ms, enabled, mark) VALUES (?, ?, ?, ?)")
      .bind(row.id, row.created_ms, enabled ? 1 : 0, JSON.stringify(marks[i]))),
    ...(ids.length ? [db.prepare(`DELETE FROM marks WHERE id IN ${these}`).bind(...ids)] : []),
  ]);
  return json(rows, 201);
}

async function markRoutes(request, db, who, [id]) {
  // the comma shows the turns and stop signs, and its speed assist uses the speeds and school hours, so it may read the marks that are on, and nothing else here
  if (who === "device" && id === undefined && request.method === "GET") {
    await note(db, "marks_ms"); // before reading them, so a change made meanwhile counts as not taken yet
    const { results } = await db.prepare("SELECT mark FROM marks WHERE enabled = 1 ORDER BY created_ms DESC").all();
    return json(results.map(({ mark }) => ({ enabled: true, ...JSON.parse(mark) })));
  }
  if (who !== "owner") return fail(403, "Not allowed");
  const { method } = request;
  if (id === undefined && method === "GET") {
    const { results } = await db.prepare("SELECT id, created_ms, enabled, mark FROM marks ORDER BY created_ms DESC").all();
    return json(results.map(({ mark, enabled, ...rest }) => ({ ...rest, enabled: enabled === 1, ...JSON.parse(mark) })));
  }
  if (id === undefined && method === "POST") {
    const body = await readJson(request);
    if (body?.marks !== undefined) return saveStretches(db, body);
    const mark = cleanMark(body);
    if (!mark) return fail(400, "Not a mark");
    const { n } = await db.prepare("SELECT COUNT(*) AS n FROM marks").first();
    if (n >= MAX_MARKS) return fail(409, "Too many marks");
    const row = { id: crypto.randomUUID(), created_ms: Date.now(), enabled: true };
    await db.prepare("INSERT INTO marks (id, created_ms, enabled, mark) VALUES (?, ?, 1, ?)").bind(row.id, row.created_ms, JSON.stringify(mark)).run();
    return json({ ...row, ...mark }, 201);
  }
  if (id !== undefined && method === "PUT") {
    const mark = cleanMark(await readJson(request));
    if (!mark) return fail(400, "Not a mark");
    const { meta } = await db.prepare("UPDATE marks SET mark = ? WHERE id = ?").bind(JSON.stringify(mark), id).run();
    return meta.changes ? json(mark) : fail(404, "Not found");
  }
  if (id !== undefined && method === "PATCH") {
    const body = await readJson(request);
    if (typeof body?.enabled !== "boolean") return fail(400, "Not a change");
    const { meta } = await db.prepare("UPDATE marks SET enabled = ? WHERE id = ?").bind(body.enabled ? 1 : 0, id).run();
    return meta.changes ? json({ ok: true }) : fail(404, "Not found");
  }
  if (id !== undefined && method === "DELETE") {
    await db.prepare("DELETE FROM marks WHERE id = ?").bind(id).run();
    return json({ ok: true });
  }
  return fail(405, "Not allowed");
}

async function route(request, env) {
  let who;
  try {
    who = await identify(request, env);
  } catch (e) {
    console.error("sign-in check failed", e);
    return fail(503, "Could not check the sign-in");
  }
  if (!who) return fail(403, "Not signed in");

  const url = new URL(request.url);
  const [api, resource, ...rest] = url.pathname.split("/").slice(1);
  if (api !== "api") {
    return who === "owner" ? env.ASSETS.fetch(request) : fail(403, "Not allowed");
  }
  // a signed-in browser must not be made to change things by another site
  if (who === "owner" && request.method !== "GET" && request.headers.get("Origin") !== url.origin) return fail(403, "Not allowed");
  if (rest.length > 2) return fail(404, "Not found");

  if (who === "device") await note(env.DB, "seen_ms");
  if (resource === "device" && request.method === "GET") return who === "device" ? json({ ok: true }) : commaTimes(env.DB);
  if (resource === "drives") return driveRoutes(request, env.DB, who, rest);
  if (resource === "marks" && rest.length < 2) {
    const answer = await markRoutes(request, env.DB, who, rest);
    if (request.method !== "GET" && answer.ok) await note(env.DB, "changed_ms");
    return answer;
  }
  return fail(404, "Not found");
}

export default {
  async fetch(request, env) {
    const answer = await route(request, env);
    const response = new Response(answer.body, answer);
    for (const [name, value] of Object.entries(SECURITY_HEADERS)) response.headers.set(name, value);
    return response;
  },
};
