"use strict";
/* ZeroSpace ladder replays: the public site. J, 28 Nov 2026: "how do we put together a page somewhere to view ladder
   games? this ladder game viewer and watch as they come in ... along with like statistics etc on sstuff, like just
   straight replay statistics nothing contrived" / "ok do the cloudflare, set i tup".
   Static files only (Cloudflare Pages), built by site/build_site.py. The replay viewer is the dashboard's own viewer.js,
   unchanged; this file gives it the few helpers it borrows from the dashboard (copied from static/app.js) and
   points its two server calls at static files. */

/* ---------- helpers viewer.js uses (same as static/app.js) ---------- */
const $ = (s, e = document) => e.querySelector(s);
const SERIES = ["#3a96c6", "#cf7a2e", "#9677d6", "#a08f1c"], PLAYER = SERIES.slice(0, 2);
let NEUTRAL = "#7b858d";
function el(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") e.className = v;
    else if (k === "html") e.innerHTML = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (k === "style" && typeof v === "object") Object.assign(e.style, v);
    else e.setAttribute(k, v === true ? "" : v);
  }
  for (const c of kids.flat()) if (c != null && c !== false) e.append(c.nodeType ? c : document.createTextNode(String(c)));
  return e;
}
const svgEl = (tag, attrs) => {
  const e = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs || {})) if (v != null) e.setAttribute(k, v);
  return e;
};
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const fmt = v => v == null || v === "" ? "–" : typeof v === "number" ? v.toLocaleString("en-GB", { maximumFractionDigits: 1 }) : String(v);
const mmss = s => { if (s == null || isNaN(s)) return "–"; s = Math.max(0, Math.round(s)); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };
const thin = () => false;
function ago(iso) {
  if (!iso) return "–";
  const s = (Date.now() - Date.parse(iso)) / 1000;
  if (s < 50) return "now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  const d = Math.round(s / 86400);
  return d === 1 ? "yesterday" : `${d} days ago`;
}
function empty(title, text) { return el("div", { class: "empty" }, el("div", {}, el("b", {}, title), el("p", { html: text }))); }
function niceTicks(lo, hi, n = 5) {
  if (lo === hi) { lo -= 1; hi += 1; }
  const raw = (hi - lo) / n, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map(m => m * mag).find(s => s >= raw) || raw;
  const a = Math.floor(lo / step) * step, out = [];
  for (let v = a; v <= hi + step * 1e-9; v += step) if (v >= lo - step * 1e-9) out.push(+v.toPrecision(12));
  return { ticks: out, lo: Math.min(a, lo), hi: Math.max(out[out.length - 1], hi) };
}
const tip = $("#tip");
function showTip(html, x, y) {
  tip.innerHTML = html; tip.hidden = false;
  const w = tip.offsetWidth, h = tip.offsetHeight;
  tip.style.left = Math.min(window.innerWidth - w - 8, Math.max(8, x + 14)) + "px";
  tip.style.top = (y + h + 20 > window.innerHeight ? y - h - 12 : y + 14) + "px";
}
const hideTip = () => { tip.hidden = true; };
const main = $("#main");
let stopViewer = null;

/* ---------- the viewer's server calls, answered from static files ---------- */
const GAMES = new Map();   // gid -> row from games.json
const realFetch = window.fetch.bind(window);
window.fetch = async (url, o) => {
  const u = String(url), ev = u.match(/^\/events\/(\w+)\.jsonl/);
  if (ev) {   // replay events, stored gzipped: unpack in the browser
    const r = await realFetch(`/e/${ev[1]}.bin`);
    if (!r.ok) return r;
    return new Response(r.body.pipeThrough(new DecompressionStream("gzip")), { headers: { "content-type": "application/x-ndjson" } });
  }
  return realFetch(url, o);
};
async function getJSON(url) {
  const g = String(url).match(/^\/api\/game\?gid=(\w+)/);
  if (g) { const row = GAMES.get(g[1]); return { gid: g[1], events: !!row, saved: false, game: row || null }; }
  const r = await realFetch(url, { cache: "no-store" });
  if (!r.ok) { const e = new Error(r.status); e.status = r.status; throw e; }
  return r.json();
}

/* ---------- the site ---------- */
const FAC = { Grell: "#9677d6", Legion: "#cf7a2e", Protectorate: "#3a96c6", Xol: "#4cc38a" };
let LIST = null, STATS = null, seen = new Set(), filt = { race: "", map: "", q: "" }, listTimer = 0;
async function loadList() {
  const d = await getJSON("/games.json?c=" + Date.now());
  for (const g of d.games) GAMES.set(g.gid, g);
  LIST = d;
  return d;
}
function nav(active) {
  return el("nav", { class: "pubnav" },
    el("a", { href: "#", class: active === "games" ? "on" : "" }, "Latest games"),
    el("a", { href: "#stats", class: active === "stats" ? "on" : "" }, "Stats"));
}
function gameRow(g, fresh) {
  const w1 = g.winner === g.p1;
  const side = (n, f, won) => el("span", { class: "pl" + (won ? " won" : "") }, el("i", { style: { background: FAC[f] || "#888" } }), el("b", {}, n), el("small", {}, f));
  return el("a", { class: "gr" + (fresh ? " fresh" : ""), href: `#replay/${g.gid}` },
    el("span", { class: "who" }, side(g.p1, g.f1, w1), el("em", {}, "v"), side(g.p2, g.f2, !w1)),
    el("span", { class: "mp" }, g.map), el("span", { class: "ln" }, mmss(g.len)),
    g.mmr ? el("span", { class: "mm", title: "the players' average ladder rating at the time" }, fmt(g.mmr)) : el("span", { class: "mm" }),
    el("span", { class: "ag", title: g.played }, ago(g.played)),
    el("span", { class: "wt" }, "▶ Watch"));
}
async function pageGames() {
  const box = el("div", { class: "games" }), info = el("p", { class: "sub" });
  const races = ["", "Grell", "Legion", "Protectorate", "Xol"];
  const pick = (k, opts, label) => el("select", { "aria-label": label, onchange: e => { filt[k] = e.target.value; paint(); } },
    ...opts.map(o => { const op = el("option", { value: o }, o || label); if (filt[k] === o) op.selected = true; return op; }));
  const search = el("input", { type: "search", placeholder: "Player", value: filt.q, oninput: e => { filt.q = e.target.value.trim().toLowerCase(); paint(); } });
  const bar = el("div", { class: "filters" });
  main.replaceChildren(nav("games"),
    el("div", { class: "head" }, el("h1", {}, "ZeroSpace ladder replays"), el("span", { class: "updated" }, "Top 500 ranked 1v1 · new games appear here as they finish")),
    bar, info, box);
  function paint() {
    const d = LIST; if (!d) return;
    if (!bar.childNodes.length) bar.append(pick("race", races, "Any race"), pick("map", ["", ...d.maps], "Any map"), search);
    const first = seen.size === 0;
    const rows = d.games.filter(g => (!filt.race || g.f1 === filt.race || g.f2 === filt.race) && (!filt.map || g.map === filt.map) &&
      (!filt.q || g.p1.toLowerCase().includes(filt.q) || g.p2.toLowerCase().includes(filt.q)));
    box.replaceChildren(...rows.slice(0, 200).map(g => { const f = !first && !seen.has(g.gid); return gameRow(g, f); }));
    for (const g of d.games) seen.add(g.gid);
    info.textContent = `${fmt(rows.length)} games${rows.length > 200 ? " (newest 200 shown)" : ""} · updated ${ago(d.updated)}`;
  }
  paint();
  await loadList().catch(() => null); paint();
  clearInterval(listTimer);
  listTimer = setInterval(async () => { if (location.hash && location.hash !== "#") return; await loadList().catch(() => null); paint(); }, 60000);
}

/* ---------- stats: straight counts from the ladder games, 10+ games for anything shown ---------- */
async function pageStats() {
  STATS = STATS || await getJSON("/stats.json?c=" + Date.now());
  const S = STATS, wrap = el("div", { class: "stats" });
  const per = el("select", { "aria-label": "Period", onchange: e => draw(e.target.value) },
    ...S.periods.map(p => el("option", { value: p.key }, p.label)));
  main.replaceChildren(nav("stats"),
    el("div", { class: "head" }, el("h1", {}, "Ladder stats"), el("span", { class: "updated" }, `Top 500 ranked 1v1 · updated ${ago(S.updated)}`)),
    el("div", { class: "filters" }, per), wrap);
  function bar(a, b, aw, n) {
    return el("div", { class: "mubar", title: `${a} ${aw}–${n - aw} ${b}` },
      el("i", { style: { flex: aw, background: FAC[a] } }), el("i", { style: { flex: n - aw, background: FAC[b] } }));
  }
  function draw(key) {
    const P = S.data[key];
    const card = (title, sub, ...kids) => el("section", { class: "card" }, el("h2", {}, title, sub ? el("small", {}, sub) : null), ...kids);
    const races = el("div", { class: "rgrid" }, ...P.races.map(r => el("div", { class: "rt" },
      el("b", { style: { color: FAC[r.race] } }, r.race), el("span", { class: "big" }, `${r.pct}%`),
      el("small", {}, `${fmt(r.w)}–${fmt(r.n - r.w)} in non-mirror games · ${r.share}% of players`))));
    const mus = el("div", { class: "mus" }, ...P.matchups.flatMap(m => [
      el("span", { class: "mn" }, el("b", { style: { color: FAC[m.a] } }, m.a), " v ", el("b", { style: { color: FAC[m.b] } }, m.b)),
      bar(m.a, m.b, m.aw, m.n), el("span", { class: "mv" }, `${m.aw}–${m.n - m.aw}`, el("small", {}, ` · ${Math.round(100 * m.aw / m.n)}%`))]));
    const maps = el("div", { class: "maptab" });
    const mm = P.maps;
    const hdr = el("div", { class: "mrow h" }, el("span", {}, ""), ...mm.matchups.map(m => el("span", {}, `${m[0].slice(0, 4)} v ${m[1].slice(0, 4)}`)));
    maps.append(hdr, ...mm.rows.map(r => el("div", { class: "mrow" }, el("b", {}, r.map), ...r.cells.map((c, i) => c && c.n >= 10 ?
      el("span", { title: `${mm.matchups[i][0]} ${c.aw}–${c.n - c.aw} ${mm.matchups[i][1]} on ${r.map}` }, `${Math.round(100 * c.aw / c.n)}%`, el("small", {}, ` ${c.n}`)) :
      el("span", { class: "few" }, c ? `${c.n} game${c.n === 1 ? "" : "s"}` : "–")))));
    const LMAX = 1800;   // bar runs 0 to 30 minutes
    const len = el("div", { class: "lens" }, ...P.lengths.map(l => el("div", { class: "lr" },
      el("span", {}, `${l.a.slice(0, 4)} v ${l.b.slice(0, 4)}`),
      el("div", { class: "lt", title: `middle half ${mmss(l.p25)}–${mmss(l.p75)}` }, el("i", { style: { left: `${Math.min(l.p25, LMAX) / LMAX * 100}%`, width: `${(Math.min(l.p75, LMAX) - Math.min(l.p25, LMAX)) / LMAX * 100}%` } }), el("b", { style: { left: `${Math.min(l.med, LMAX) / LMAX * 100}%` } })),
      el("span", {}, `${mmss(l.med)}`, el("small", {}, ` · ${l.n}`)))));
    wrap.replaceChildren(
      card("Win % by race", `${fmt(P.games)} games`, races),
      card("Matchups", "first race's wins–losses", mus),
      card("By map", "first race's win %, number of games beside it; under 10 games not shown", maps),
      card("Game length", "middle line = median, bar = middle half of games", len));
  }
  draw(S.periods[0].key);
}

/* ---------- router ---------- */
function route() {
  if (stopViewer) { stopViewer(); stopViewer = null; }
  hideTip();
  const h = location.hash.slice(1);
  if (h.startsWith("replay/")) {
    const gid = h.split("/")[1];
    const go = () => pageViewer(gid).then(() => main.prepend(nav("")));
    return GAMES.size ? go() : loadList().then(go);
  }
  if (h === "stats") return pageStats();
  return pageGames();
}
addEventListener("hashchange", route);
route();
