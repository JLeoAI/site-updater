import map from "../../downloads.json";
const no = (s, t) => new Response(t, { status: s, headers: { "content-type": "text/plain; charset=utf-8", "cache-control": "no-store" } });
export async function onRequestGet({ params }) {
  const gid = String(params.gid), pid = Object.hasOwn(map, gid) ? map[gid] : null;
  if (!/^\d{6,24}$/.test(gid) || !pid) return no(404, "This replay is no longer on playzerospace.");
  const to = `https://playzerospace.com/player/replay?id=${pid}&gid=${gid}&ver=1`;
  let st = 0;
  try { st = (await fetch(to, { redirect: "manual", cf: { cacheTtl: 900, cacheEverything: true } })).status; } catch { /* their site did not answer */ }
  if (st === 404) return no(404, "This replay is no longer on playzerospace.");
  if (st !== 302) return no(502, "playzerospace did not answer.");
  return new Response(null, { status: 302, headers: { location: to, "referrer-policy": "no-referrer", "cache-control": "no-store" } });
}
