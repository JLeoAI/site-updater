import cards from "../../cards.json";
import { card, away } from "../../card.js";
const GROUND = { "Ascension": "dune", "Canyon": "canyon", "Coastal Outpost": "coastal-outpost", "Starsand": "starsand", "Tenebris": "swamp-fever" };
const RACES = new Set(["grell", "legion", "protectorate", "xol"]);
/* a replay's link. Who won is never said. */
export async function onRequestGet({ params, request }) {
  const gid = String(params.gid), u = new URL(request.url), g = /^\d{6,24}$/.test(gid) && Object.hasOwn(cards, gid) ? cards[gid] : null;
  if (!g) return away();
  const [p1, f1, p2, f2, map] = g, a = f1.toLowerCase(), b = f2.toLowerCase(), t = u.searchParams.get("t") || "", at = /^\d{1,5}$/.test(t) ? +t : 0;
  return card({ title: `${p1} v ${p2}`, words: `${f1} v ${f2} on ${map}`, pic: u.origin + (GROUND[map] && RACES.has(a) && RACES.has(b) ? `/static/cards/${GROUND[map]}-${a}-${b}.jpg` : "/static/share.png"), url: `${u.origin}/r/${gid}`, to: `/#replay/${gid}${at ? "/" + at : ""}` });
}
export const onRequestHead = onRequestGet;
