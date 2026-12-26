// Runs the real Worker in Cloudflare's local runtime, with a stand-in for Access's signing keys.
import { readdir, readFile } from "node:fs/promises";
import { createSign, generateKeyPairSync } from "node:crypto";
import { fileURLToPath } from "node:url";
import { convertV4MiniflareOptions, Miniflare, Response } from "miniflare";

export const TEAM = "https://example-team.cloudflareaccess.com";
export const AUD = "test-aud";
const root = new URL("..", import.meta.url);
const TYPES = { html: "text/html", css: "text/css", js: "text/javascript", png: "image/png", webmanifest: "application/manifest+json" };

const { publicKey, privateKey } = generateKeyPairSync("rsa", { modulusLength: 2048 });
const stranger = generateKeyPairSync("rsa", { modulusLength: 2048 });
const encode = (x) => Buffer.from(JSON.stringify(x)).toString("base64url");

export function token(claims = {}, { key = privateKey, header = {} } = {}) {
  const now = Math.floor(Date.now() / 1000);
  const body = `${encode({ alg: "RS256", kid: "k1", ...header })}.${encode({ iss: TEAM, aud: [AUD], iat: now, nbf: now, exp: now + 600, ...claims })}`;
  return `${body}.${createSign("RSA-SHA256").update(body).sign(key, "base64url")}`;
}
export const ownerToken = () => token({ email: "owner@example.com", sub: "1" });
export const deviceToken = () => token({ common_name: "abc.access", sub: "" });
export const strangerToken = () => token({ email: "owner@example.com" }, { key: stranger.privateKey });

export async function start(bindings = { TEAM_DOMAIN: TEAM, POLICY_AUD: AUD }) {
  const mf = new Miniflare(convertV4MiniflareOptions({
    modulesRoot: fileURLToPath(new URL("src/", root)),
    modules: ["worker.js", "access.js", "validate.js"].map((name) => ({ type: "ESModule", path: fileURLToPath(new URL(`src/${name}`, root)) })),
    compatibilityDate: "2026-12-01",
    d1Databases: ["DB"],
    bindings,
    outboundService(request) {
      if (request.url !== `${TEAM}/cdn-cgi/access/certs`) return new Response("blocked", { status: 502 });
      return Response.json({ keys: [{ ...publicKey.export({ format: "jwk" }), kid: "k1", alg: "RS256", use: "sig" }] });
    },
    serviceBindings: {
      async ASSETS(request) {
        const path = new URL(request.url).pathname;
        const name = path === "/" ? "index.html" : path.slice(1);
        try {
          return new Response(await readFile(new URL(`public/${name}`, root)), { headers: { "Content-Type": TYPES[name.split(".").pop()] } });
        } catch {
          return new Response("Not found", { status: 404 });
        }
      },
    },
  }));
  const db = await mf.getD1Database("DB");
  for (const name of (await readdir(new URL("migrations/", root))).sort()) {
    const sql = await readFile(new URL(`migrations/${name}`, root), "utf8");
    for (const statement of sql.split(";").map((s) => s.trim()).filter(Boolean)) await db.prepare(statement).run();
  }
  return mf;
}
