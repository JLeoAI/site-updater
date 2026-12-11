import { card, away } from "../../card.js";
const GAME = { kite: ["Kite", "Step back while it reloads"], scatter: ["Scatter", "Split. Do not be there."], focus: ["Focus fire", "Beat the same fight on attack-move"], sort: ["Sort", "Each color to its corner"], sort2: ["Sort 2.0", "Fast. Watch the floor."], sort3: ["Flood", "Keep the floor clear"], alarm: ["Alarm", "Gather. Watch the map."], who: ["Who’s that Xolkimon?", "Name the outline"], know: ["Know your units", "Which has more?"] };
const ON = { d: "today", w: "this week", a: "of all time" };
/* a challenge's link. A score goes on the card only when the site's own table holds it, so nobody can make up a card. */
export async function onRequestGet({ params, request, env }) {
  const id = String(params.game), u = new URL(request.url); if (!Object.hasOwn(GAME, id)) return away();
  const q = u.searchParams.get("s") || "", s = /^[1-9]\d{0,5}$/.test(q) ? +q : 0, [name, say] = GAME[id]; const rq = u.searchParams.get("r") || "", rr = /^[\w-]{8}$/.test(rq) ? rq : ""; let title = name, words = say, seen = "";
  if (rr) try {
    const r = await env.ZSV.get(env.ZSV.idFromName("scores")).fetch("https://zsv/scores?g=" + id + "&l=-&r=" + rr), t = r.ok ? await r.json() : null;
    if (t) { seen = rr; title = `${t.n}, ${String(t.s).replace(/(\d)(?=(\d{3})+$)/g, "$1,")} on ${name}`; words = "Watch the run"; }
  } catch { }
  if (s) try {
    const r = await env.ZSV.get(env.ZSV.idFromName("scores")).fetch("https://zsv/scores?g=" + id + "&l=-"), t = r.ok ? await r.json() : {};
    for (const k of ["a", "w", "d"]) { const i = (t[k] || []).findIndex(x => x[1] === s); if (i < 0) continue; title = `${name}: beat ${String(s).replace(/(\d)(?=(\d{3})+$)/g, "$1,")}`; words = `${t[k][i][0]}, #${i + 1} ${ON[k]}`; break; }
  } catch { }
  return card({ title, words, pic: `${u.origin}/static/cards/game-${id}.jpg`, url: `${u.origin}/c/${id}${seen ? "?r=" + seen : s ? "?s=" + s : ""}`, to: `/#challenge/${id}${seen ? "/" + seen : ""}`, keep: 60 });
}
export const onRequestHead = onRequestGet;
