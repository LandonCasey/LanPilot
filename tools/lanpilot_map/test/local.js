// The app on this computer only, with nothing on Cloudflare: node test/local.js [port]
// Stands in for Cloudflare Access: the comma's test token is the device, everyone else is the owner.
import http from "node:http";
import { deviceToken, ownerToken, start } from "./harness.js";

const port = Number(process.argv[2] ?? 8788);
const mf = await start();

http.createServer(async (request, response) => {
  const chunks = [];
  for await (const chunk of request) chunks.push(chunk);
  const isDevice = request.headers["cf-access-client-id"] === "test-id" && request.headers["cf-access-client-secret"] === "test-secret";
  const headers = { "Cf-Access-Jwt-Assertion": isDevice ? deviceToken() : ownerToken() };
  if (request.headers.origin) headers.Origin = request.headers.origin;
  const body = chunks.length ? Buffer.concat(chunks) : undefined;
  const answer = await mf.dispatchFetch(`http://127.0.0.1:${port}${request.url}`, { method: request.method, headers, body });
  response.writeHead(answer.status, Object.fromEntries(answer.headers));
  response.end(Buffer.from(await answer.arrayBuffer()));
}).listen(port, "127.0.0.1", () => console.log(`http://127.0.0.1:${port}`));
