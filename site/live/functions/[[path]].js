/* Clean-URL SPA fallback for valid entity and tool routes.
 * Prerendered HTML files (e.g. /mods, /race/grell, /map/starsand, /commander/aster) are served
 * directly from static ASSETS first. Dynamic entity paths (/unit/*, /player/*, /hero/*, etc.)
 * serve the SPA shell (HTTP 200) with a tiny hash-bootstrap script so shell.js opens the exact
 * view without breaking clean URLs. Truly unknown paths keep HTTP 404. */

const SINGLE_ROUTES = new Set(["mods", "compare", "matchups", "lab"]);
const ONE_ARG_PREFIX = new Set([
  "race", "unit", "hero", "map", "player", "commander", "commanders",
  "mission", "mods", "matchup", "tournament",
  "merc", "building", "upgrade", "ability", "talent",
]);
const TWO_ARG_PREFIX = new Set(["compare", "replay", "cast"]);
const SKIP_PREFIX = new Set(["api", "r", "v", "c", "dl", "d", "e", "static"]);
const ASSET_EXT = /\.(?:js|mjs|css|png|jpg|jpeg|webp|gif|svg|ico|json|xml|txt|wasm|glb|bin|mp4|woff2?|map|php|env|asp|aspx)$/i;

function resolveSpaHash(pathname) {
  const raw = pathname.replace(/^\/+|\/+$/g, "");
  if (!raw) return null;
  const segs = raw.split("/").filter(Boolean);
  if (!segs.length || segs.length > 3) return null;

  const head = segs[0].toLowerCase();
  if (SKIP_PREFIX.has(head)) return null;

  const last = segs[segs.length - 1];
  if (ASSET_EXT.test(last)) return null;

  if (segs.length === 1) {
    return SINGLE_ROUTES.has(head) ? head : null;
  }

  const rest = segs.slice(1);
  if (segs.length === 2 && ONE_ARG_PREFIX.has(head)) {
    const target = head === "commanders" ? "commander" : head === "tournament" ? "tournaments" : head;
    return `${target}/${rest[0]}`;
  }
  if (segs.length <= 3 && TWO_ARG_PREFIX.has(head)) {
    return `${head}/${rest.join("/")}`;
  }
  return null;
}

export async function onRequestGet({ request, env }) {
  const url = new URL(request.url);
  const asset = await env.ASSETS.fetch(request);
  if (asset.status !== 404) return asset;

  const hashRoute = resolveSpaHash(url.pathname);
  if (!hashRoute) return asset;

  const idx = await env.ASSETS.fetch(new URL("/index.html", url));
  if (!idx.ok) return asset;

  const headers = {
    "content-type": "text/html; charset=utf-8",
    "cache-control": "public, max-age=300",
    "x-content-type-options": "nosniff",
    "referrer-policy": "strict-origin",
  };
  if (request.method === "HEAD") {
    return new Response(null, { status: 200, headers });
  }

  const html = await idx.text();
  const safeHash = JSON.stringify("#" + hashRoute).replace(/</g, "\\u003c");
  const boot = `<script>(()=>{if(!location.hash){try{history.replaceState(null,"",location.pathname+location.search+${safeHash})}catch{location.hash=${safeHash}}}})()</script>`;
  const out = html.includes("</head>") ? html.replace("</head>", boot + "\n</head>") : boot + html;
  return new Response(out, { status: 200, headers });
}

export const onRequestHead = onRequestGet;
