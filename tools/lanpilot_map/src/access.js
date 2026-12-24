// Checks the token Cloudflare Access adds to every request it lets through. Access already keeps
// strangers out; this keeps the app shut if Access is ever switched off or bypassed.

const KEYS_TTL_MS = 60 * 60 * 1000;
const REFETCH_MS = 60 * 1000;
const CLOCK_SKEW_S = 30;

let cache = { domain: null, keys: new Map(), fetchedAt: 0 };

function decodeBase64Url(text) {
  const binary = atob(text.replaceAll("-", "+").replaceAll("_", "/"));
  return Uint8Array.from(binary, (c) => c.charCodeAt(0));
}

const decodeJson = (text) => JSON.parse(new TextDecoder().decode(decodeBase64Url(text)));

async function signingKey(teamDomain, kid) {
  const age = Date.now() - cache.fetchedAt;
  const known = cache.domain === teamDomain && cache.keys.has(kid);
  // keys rotate, so an unknown one is worth a fresh look, but not on every request
  if (cache.domain !== teamDomain || age > KEYS_TTL_MS || (!known && age > REFETCH_MS)) {
    const response = await fetch(`${teamDomain}/cdn-cgi/access/certs`);
    if (!response.ok) throw new Error(`Access certs answered ${response.status}`);
    const { keys } = await response.json();
    cache = { domain: teamDomain, keys: new Map(keys.map((k) => [k.kid, k])), fetchedAt: Date.now() };
  }
  const jwk = cache.keys.get(kid);
  if (!jwk) return null;
  return crypto.subtle.importKey("jwk", { kty: jwk.kty, n: jwk.n, e: jwk.e }, { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" }, false, ["verify"]);
}

// "owner" for a signed-in person, "device" for the comma's service token, null for anyone else.
export async function identify(request, env) {
  const token = request.headers.get("Cf-Access-Jwt-Assertion");
  if (!token || !env.TEAM_DOMAIN || !env.POLICY_AUD) return null;
  const teamDomain = env.TEAM_DOMAIN.replace(/\/+$/, "");
  if (!teamDomain.startsWith("https://")) return null;

  let header, claims, signature;
  const parts = token.split(".");
  if (parts.length !== 3) return null;
  try {
    [header, claims, signature] = [decodeJson(parts[0]), decodeJson(parts[1]), decodeBase64Url(parts[2])];
  } catch {
    return null;
  }
  if (header.alg !== "RS256" || typeof header.kid !== "string") return null;

  const now = Date.now() / 1000;
  if (claims.iss !== teamDomain || ![claims.aud].flat().includes(env.POLICY_AUD)) return null;
  if (!(claims.exp > now - CLOCK_SKEW_S) || claims.nbf > now + CLOCK_SKEW_S) return null;

  const key = await signingKey(teamDomain, header.kid);
  if (!key) return null;
  const signed = new TextEncoder().encode(`${parts[0]}.${parts[1]}`);
  if (!(await crypto.subtle.verify("RSASSA-PKCS1-v1_5", key, signature, signed))) return null;

  return claims.email ? "owner" : "device";
}
