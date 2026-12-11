import gids from "../../gids.json";
const GIDS = new Set(gids), HOST = "arrivalofthereplays.com", HOSTS = new Set([HOST, "arrivalofthereplays.pages.dev"]);
const ROUTES = new Set(["home", "replays", "races", "units", "maps", "patch", "players", "race", "unit", "hero", "merc", "building", "upgrade", "ability", "talent", "compare", "map", "matchup", "matchups", "player", "replay", "theatre", "lab", "challenge", "twovtwo", "galaxy", "coop", "frontline", "coop-boards", "survival", "coop-calc", "commander", "mission", "casts", "cast", "tournaments", "wardi", "mods"]);
const say = s => new Response(null, { status: s, headers: { "cache-control": "no-store" } });
const gidOk = g => typeof g === "string" && GIDS.has(g);
/* a host name only; addresses, single words and private networks count as no host */
function host(h) {
  if (typeof h !== "string" || !/^(?=.{4,60}$)([a-z0-9-]+\.)+[a-z]{2,24}$/.test(h) || HOSTS.has(h) || h === "www." + HOST) return "";
  const p = h.split(".").slice(-2);
  return p.join("") === "tsnet" || /^(local|lan|internal|home|arpa)$/.test(p[1]) ? "" : h.replace(/^www\./, "");
}
function read(text) {
  let m;
  try { m = JSON.parse(text); } catch { return null; }
  if (!m || typeof m !== "object" || typeof m.i !== "string" || !/^[0-9a-f]{16}$/.test(m.i) || !ROUTES.has(m.r)) return null;
  if (m.g != null && !gidOk(m.g)) return null;
  const o = m.o == null ? [] : m.o;
  if (!Array.isArray(o) || o.length > 5) return null;
  for (const x of o) { const [r, g, more] = String(x).split("/"); if (typeof x !== "string" || more != null || !ROUTES.has(r) || (g != null && !gidOk(g))) return null; }
  return { i: m.i, r: m.r, g: m.g || "", o, f: m.f === 1 ? 1 : 0, x: m.x === 1 ? 1 : 0, h: host(m.h) };
}
async function ask(env, init) {
  try {
    const r = await env.ZSV.get(env.ZSV.idFromName("1")).fetch("https://zsv/", init);
    return r.ok ? new Response(await r.text(), { headers: { "content-type": "application/json", "cache-control": "no-store" } }) : say(r.status);
  } catch { return say(503); }
}
export async function onRequest({ request, env }) {
  const H = request.headers, cf = request.cf || {}, u = new URL(request.url);
  if (!HOSTS.has(u.host)) return say(404);
  if (request.method === "GET") { const k = H.get("zsv-key"); return k && k.length === 64 ? ask(env, { headers: { "zsv-key": k } }) : say(404); }
  if (request.method !== "POST") return say(405);
  if (H.get("sec-fetch-site") !== "same-origin" || H.get("origin") !== "https://" + u.host) return say(403);
  if (!(Number(H.get("content-length") || 999) < 300)) return say(413);
  const text = await request.text();
  if (text.length >= 300) return say(413);
  const m = read(text);
  if (!m) return say(400);
  if (cf.verifiedBotCategory || (cf.botManagement && cf.botManagement.verifiedBot)) return say(204);
  m.c = /^[A-Z][A-Z0-9]$/.test(cf.country || "") ? cf.country : "XX";
  m.l = /^[A-Z]{3}$/.test(cf.colo || "") ? cf.colo : "-";
  m.d = H.get("sec-ch-ua-mobile") === "?1" || /Mobi|Android|iPhone|iPad/i.test(H.get("user-agent") || "") ? "phone" : "desktop";
  return ask(env, { method: "POST", body: JSON.stringify(m) });
}
