/* goes live as functions/api/zsc.js: high scores for #challenge. No address, no account: a random number kept by the browser, the name typed, a score. */
const HOST = "arrivalofthereplays.com", HOSTS = new Set([HOST, "arrivalofthereplays.pages.dev"]), GAMES = new Set(["sort", "sort2", "sort3", "scatter", "kite", "focus", "alarm", "who", "know", "szb"]);
const say = s => new Response(null, { status: s, headers: { "cache-control": "no-store" } });
const num = v => Number.isInteger(v) && v >= 0 && v <= 1e6;
function read(text) {
  let m; try { m = JSON.parse(text); } catch { return null; }
  if (!m || typeof m !== "object" || Array.isArray(m) || typeof m.d !== "string" || !/^[0-9a-f]{16}$/.test(m.d)) return null;
  if (m.a === "start") return GAMES.has(m.g) ? { a: "start", g: m.g, d: m.d } : null;
  if (m.a === "rec") return typeof m.t === "string" && /^[\w.-]{40,220}$/.test(m.t) && typeof m.z === "string" && /^[\w-]{20,65000}$/.test(m.z) ? { a: "rec", t: m.t, z: m.z, d: m.d } : null;
  if (m.a !== "end" || typeof m.t !== "string" || !/^[\w.-]{40,220}$/.test(m.t) || !num(m.s) || typeof m.n !== "string" || m.n.length > 60 || !m.x || typeof m.x !== "object" || Array.isArray(m.x)) return null;
  const x = {}, k = Object.keys(m.x); if (k.length > 6) return null;
  for (const i of k) { if (!/^[a-z]$/.test(i) || !num(m.x[i])) return null; x[i] = m.x[i]; }
  return { a: "end", t: m.t, s: m.s, x, n: m.n, d: m.d };
}
async function ask(env, path, init) {
  try {
    const r = await env.ZSV.get(env.ZSV.idFromName("scores")).fetch("https://zsv" + path, init), text = await r.text();
    return new Response(text || null, { status: r.status, headers: { ...(text ? { "content-type": "application/json" } : {}), "cache-control": "no-store" } });
  } catch { return say(503); }
}
export async function onRequest({ request, env }) {
  const H = request.headers, cf = request.cf || {}, u = new URL(request.url), l = /^[A-Z]{3}$/.test(cf.colo || "") ? cf.colo : "-";
  if (!HOSTS.has(u.host)) return say(404);
  if (request.method === "GET") { const g = u.searchParams.get("g"), r = u.searchParams.get("r"); if (r !== null && !/^[\w-]{8}$/.test(r)) return say(400); return g === "tops" || GAMES.has(g) ? ask(env, "/scores?g=" + g + "&l=" + l + (r ? "&r=" + r : "")) : say(400); }
  if (request.method !== "POST") return say(405);
  const sfs = H.get("sec-fetch-site");
  if ((sfs && sfs !== "same-origin") || H.get("origin") !== "https://" + u.host) return say(403);
  if (!(Number(H.get("content-length") || 99999) < 66000)) return say(413);
  const text = await request.text(); if (text.length >= 66000 || text.length >= 700 && !text.startsWith('{"a":"rec"')) return say(413);
  const m = read(text); if (!m || text.length >= 700 && m.a !== "rec") return say(400);
  if (cf.verifiedBotCategory || (cf.botManagement && cf.botManagement.verifiedBot)) return say(403);
  m.l = l; return ask(env, "/scores", { method: "POST", body: JSON.stringify(m) });
}
