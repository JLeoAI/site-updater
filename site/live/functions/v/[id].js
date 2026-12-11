import cards from "../../castcards.json";
import { card, away } from "../../card.js";
/* a cast's link. Who won is never said. */
export async function onRequestGet({ params, request }) {
  const id = String(params.id), u = new URL(request.url), c = /^[\w-]{11}$/.test(id) && Object.hasOwn(cards, id) ? cards[id] : null;
  if (!c) return away();
  const [title, who, map] = c;
  return card({ title, words: `${who ? who + (map ? " on " + map : "") + ". " : ""}Cast by Aureil`, pic: `${u.origin}/static/casts/${id}.webp`, size: [1280, 720], url: `${u.origin}/v/${id}`, to: `/#cast/${id}` });
}
export const onRequestHead = onRequestGet;
