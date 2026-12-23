// Li Chess: patterns across a player's Chess.com / Lichess games, mistakes found by Stockfish on this device,
// and puzzles made from those mistakes. Everything stays in this browser (IndexedDB + localStorage).
import { Chess } from './vendor/chess.js';
import { initReview } from './review.js';

const $ = (id) => document.getElementById(id);

// The service worker opens this page from its saved copy while the code comes fresh, so just after an update an old page
// can meet new code and fail to start. If starting fails, save the current page and open it again (once a minute at most).
let started = false;
async function freshPage() {
  try {
    if (Date.now() - (+sessionStorage.getItem('chesscoach.fresh') || 0) < 60000) return;
    sessionStorage.setItem('chesscoach.fresh', Date.now());
    const key = location.origin + location.pathname.replace(/index\.html$/, ''), res = await fetch(key, { cache: 'no-store' });
    if (!res.ok) return;
    if ('caches' in window) await (await caches.open('my-news-v1')).put(key, res);   // the cache and key sw.js uses
    location.reload();
  } catch (e) { /* offline: leave the page as it is */ }
}
window.addEventListener('error', () => { if (!started) freshPage(); });
const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const pct = (x) => Math.round(x * 100) + '%';
const MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const day = (ms) => { const d = new Date(ms); return d.getDate() + ' ' + MON[d.getMonth()] + ' ' + d.getFullYear(); };
const store = {
  get(k, d) { try { const v = localStorage.getItem('chesscoach.' + k); return v ? JSON.parse(v) : d; } catch (e) { return d; } },
  set(k, v) { try { localStorage.setItem('chesscoach.' + k, JSON.stringify(v)); } catch (e) { /* full or private mode */ } },
};
// Games can be thousands of records, so they go in IndexedDB (falls back to memory)
const idb = (() => {
  let dbp = null;
  const open = () => dbp || (dbp = new Promise((res, rej) => {
    const r = indexedDB.open('chesscoach', 1);
    r.onupgradeneeded = () => r.result.createObjectStore('kv');
    r.onsuccess = () => res(r.result);
    r.onerror = () => rej(r.error);
  }));
  const run = async (mode, fn) => {
    const db = await open();
    return new Promise((res, rej) => {
      const t = db.transaction('kv', mode), req = fn(t.objectStore('kv'));
      t.oncomplete = () => res(req && req.result);
      t.onerror = () => rej(t.error);
    });
  };
  return { get: (k) => run('readonly', (s) => s.get(k)).catch(() => null), set: (k, v) => run('readwrite', (s) => s.put(v, k)).catch(() => null) };
})();

/* ---------------- Loading games ---------------- */

// Opening family: "Sicilian Defense: Najdorf Variation" -> "Sicilian Defense"; Chess.com gives names in URLs
function openingFamily(name) {
  if (!name) return 'Unknown';
  if (name.includes(':')) return name.split(':')[0].trim();
  const w = name.split(/\s+/);
  const i = w.findIndex((x, j) => j < 5 && /^(Opening|Defense|Defence|Attack|Gambit|Game|System)$/.test(x));
  return (i >= 0 ? w.slice(0, i + 1) : w.slice(0, Math.min(3, w.length))).join(' ');
}
function openingFromUrl(url) {
  const slug = decodeURIComponent((url || '').split('/openings/')[1] || '');
  return slug.replace(/-\d+\.{1,3}.*$/, '').replace(/-/g, ' ').trim() || 'Unknown';
}
// SAN moves and clock times ([%clk h:mm:ss]) from a PGN
function parsePgnMoves(pgn) {
  const body = pgn.replace(/^\[.*\]\s*$/gm, ' ');
  const moves = [], clocks = [];
  for (const t of body.match(/\{[^}]*\}|[^\s{}]+/g) || []) {
    if (t[0] === '{') {
      const m = t.match(/%clk\s+(\d+):(\d+):(\d+(?:\.\d+)?)/);
      if (m && moves.length) clocks[moves.length - 1] = +m[1] * 3600 + +m[2] * 60 + +m[3];
    } else if (!/^\d+\.+$/.test(t) && !/^(1-0|0-1|1\/2-1\/2|\*)$/.test(t) && !/^\$\d+$/.test(t)) {
      moves.push(t.replace(/^\d+\.+/, ''));
    }
  }
  return { moves, clocks: clocks.length ? clocks : null };
}
const CC_LOSS = { checkmated: 'mate', resigned: 'resign', timeout: 'time', abandoned: 'abandon' };
const CC_DRAW = { agreed: 'agreed', repetition: 'repetition', stalemate: 'stalemate', insufficient: 'material', '50move': '50 moves', timevsinsufficient: 'time vs material' };
const START = 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1';

function normChessCom(g, user) {
  const u = user.toLowerCase();
  const color = g.white.username.toLowerCase() === u ? 'white' : g.black.username.toLowerCase() === u ? 'black' : null;
  if (!color || g.rules !== 'chess' || (g.initial_setup && g.initial_setup !== START)) return null;
  const me = g[color], op = g[color === 'white' ? 'black' : 'white'];
  let result, how;
  if (me.result === 'win') { result = 'win'; how = CC_LOSS[op.result] || 'other'; }
  else if (CC_DRAW[me.result]) { result = 'draw'; how = CC_DRAW[me.result]; }
  else { result = 'loss'; how = CC_LOSS[me.result] || 'other'; }
  const { moves, clocks } = parsePgnMoves(g.pgn || '');
  const tc = String(g.time_control || '').split('+');
  const full = openingFromUrl(g.eco || ((g.pgn || '').match(/\[ECOUrl "([^"]+)"\]/) || [])[1]);
  return {
    src: 'Chess.com', id: 'c' + (g.uuid || g.url), url: g.url, date: g.end_time * 1000, color,
    myRating: me.rating, oppRating: op.rating, opp: op.username, result, how,
    speed: g.time_class, opening: openingFamily(full), openingFull: full,
    moves, clocks, base: g.time_class === 'daily' ? null : (+tc[0] || null), evals: null, best: null,
  };
}
const LI_HOW = { mate: 'mate', resign: 'resign', outoftime: 'time', timeout: 'abandon', stalemate: 'stalemate', draw: 'agreed', insufficientMaterialClaim: 'material' };
function normLichess(g, user) {
  if (g.variant !== 'standard' || ['created', 'started', 'aborted', 'noStart', 'unknownFinish'].includes(g.status)) return null;
  const u = user.toLowerCase();
  const id = (c) => ((g.players[c] || {}).user || {}).id;
  const color = id('white') === u ? 'white' : id('black') === u ? 'black' : null;
  if (!color) return null;
  const oc = color === 'white' ? 'black' : 'white';
  const name = (g.opening || {}).name || 'Unknown';
  const an = g.analysis || null;
  return {
    src: 'Lichess', id: 'l' + g.id, url: 'https://lichess.org/' + g.id + (color === 'black' ? '/black' : ''), date: g.lastMoveAt || g.createdAt, color,
    myRating: g.players[color].rating, oppRating: g.players[oc].rating, opp: ((g.players[oc] || {}).user || {}).name || 'Anonymous',
    result: !g.winner ? 'draw' : g.winner === color ? 'win' : 'loss', how: LI_HOW[g.status] || 'other',
    speed: { ultraBullet: 'bullet', correspondence: 'daily' }[g.speed] || g.speed, opening: openingFamily(name), openingFull: name,
    moves: (g.moves || '').split(' ').filter(Boolean), clocks: g.clocks ? g.clocks.map((c) => c / 100) : null,
    base: g.clock ? g.clock.initial : null,
    // Lichess's own analysis, when the game was analysed there: the eval after each move (White's view), and the best move at mistakes
    evals: an ? an.map((a) => (a.mate != null ? { mate: a.mate } : a.eval != null ? { cp: a.eval } : null)) : null,
    best: an ? an.map((a) => a.best || null) : null,
  };
}

async function loadChessCom(user, max, progress) {
  const base = 'https://api.chess.com/pub/player/' + encodeURIComponent(user.toLowerCase());
  const r = await fetch(base + '/games/archives');
  if (r.status === 404) throw new Error('Chess.com has no player called "' + user + '"');
  if (!r.ok) throw new Error('Chess.com answered ' + r.status + '; try again later');
  const months = (await r.json()).archives || [];
  const out = [];
  for (let i = months.length - 1; i >= 0 && out.length < max; i--) {   // newest month first, one request at a time
    progress('Chess.com: ' + months[i].slice(-7).replace('/', '-') + ' (' + out.length + ' games so far)');
    const m = await fetch(months[i]);
    if (!m.ok) continue;
    const games = ((await m.json()).games || []).sort((a, b) => b.end_time - a.end_time);
    for (const g of games) {
      const n = normChessCom(g, user);
      if (n) out.push(n);
      if (out.length >= max) break;
    }
  }
  return out;
}

async function loadLichess(user, max, progress) {
  const url = 'https://lichess.org/api/games/user/' + encodeURIComponent(user) + '?max=' + max + '&moves=true&clocks=true&evals=true&opening=true';
  const r = await fetch(url, { headers: { Accept: 'application/x-ndjson' } });
  if (r.status === 404) throw new Error('Lichess has no player called "' + user + '", or it refused the download from this network');
  if (r.status === 429) throw new Error('Lichess asked us to slow down; try again in a minute');
  if (!r.ok) throw new Error('Lichess answered ' + r.status + '; try again later');
  const out = [], reader = r.body.getReader(), dec = new TextDecoder();
  let buf = '';
  const take = (line) => { if (line.trim()) { const n = normLichess(JSON.parse(line), user); if (n) out.push(n); } };
  for (;;) {   // the games stream in as one JSON object per line
    const { done, value } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let i;
    while ((i = buf.indexOf('\n')) >= 0) { take(buf.slice(0, i)); buf = buf.slice(i + 1); }
    progress('Lichess: ' + out.length + ' games');
  }
  take(buf);
  return out;
}

/* ---------------- The report ---------------- */

function tally(list) {
  const s = { n: list.length, w: 0, d: 0, l: 0 };
  for (const g of list) s[g.result[0]]++;
  s.score = s.n ? (s.w + s.d / 2) / s.n : 0;
  return s;
}
function groupBy(list, key) {
  const m = new Map();
  for (const g of list) { const k = key(g); if (k == null) continue; if (!m.has(k)) m.set(k, []); m.get(k).push(g); }
  return m;
}
const SPEED = { bullet: 'Bullet', blitz: 'Blitz', rapid: 'Rapid', classical: 'Classical', daily: 'Daily' };
const lowTime = (g) => {   // ran short of time: under 10% of the starting clock (and under a minute) at some point
  if (!g.clocks || !g.base) return null;
  const mine = g.clocks.filter((_, i) => (i % 2 === 0) === (g.color === 'white'));
  return mine.length > 5 && Math.min(...mine) < Math.min(60, g.base * 0.1);
};

function wdlRow(label, s, extra) {
  return '<tr><td>' + label + (extra || '') + '</td><td class="num">' + s.n + '</td><td class="num">' + s.w + ' / ' + s.d + ' / ' + s.l +
    '</td><td class="num"><b>' + pct(s.score) + '</b><div class="bar"><i style="width:' + Math.round(s.score * 100) + '%"></i></div></td></tr>';
}
const wdlHead = (first) => '<tr><th>' + first + '</th><th class="num">Games</th><th class="num">Won / drawn / lost</th><th class="num">Score</th></tr>';

function ratingChart(games) {
  const bySpeed = groupBy(games, (g) => g.speed);
  let main = null;
  for (const [k, v] of bySpeed) if (!main || v.length > bySpeed.get(main).length) main = k;
  const pts = (bySpeed.get(main) || []).filter((g) => g.myRating).sort((a, b) => a.date - b.date);
  if (pts.length < 3) return '';
  const W = 600, H = 130, P = 22;
  const rs = pts.map((g) => g.myRating), lo = Math.min(...rs), hi = Math.max(...rs), t0 = pts[0].date, t1 = pts[pts.length - 1].date || t0 + 1;
  const x = (t) => P + (W - 2 * P) * (t - t0) / Math.max(1, t1 - t0), y = (r) => H - P - (H - 2 * P) * (r - lo) / Math.max(1, hi - lo);
  const d = pts.map((g, i) => (i ? 'L' : 'M') + x(g.date).toFixed(1) + ' ' + y(g.myRating).toFixed(1)).join(' ');
  return '<div class="card wide"><h3>' + SPEED[main] + ' rating, last ' + pts.length + ' games</h3><svg class="chart" viewBox="0 0 ' + W + ' ' + H + '" preserveAspectRatio="none" role="img" aria-label="Rating over time">' +
    '<path class="ln" d="' + d + '"/><text x="2" y="' + (y(hi) + 4) + '">' + hi + '</text><text x="2" y="' + (y(lo) + 4) + '">' + lo + '</text>' +
    '<text x="' + P + '" y="' + (H - 4) + '">' + day(t0) + '</text><text x="' + (W - P) + '" y="' + (H - 4) + '" text-anchor="end">' + day(t1) + '</text></svg>' +
    '<p class="note">Now ' + rs[rs.length - 1] + ' (' + (rs[rs.length - 1] - rs[0] >= 0 ? '+' : '') + (rs[rs.length - 1] - rs[0]) + ' over these games).</p></div>';
}

function insights(games, parts) {
  const out = [];
  for (const color of ['white', 'black']) {
    const ops = [...groupBy(games.filter((g) => g.color === color), (g) => g.opening)].map(([k, v]) => [k, tally(v)]).filter(([, s]) => s.n >= 5);
    const worst = ops.slice().sort((a, b) => a[1].score - b[1].score)[0], best = ops.slice().sort((a, b) => b[1].score - a[1].score)[0];
    if (worst && worst[1].score <= 0.45) out.push('As ' + (color === 'white' ? 'White' : 'Black') + ' you score <b class="bad">' + pct(worst[1].score) + '</b> in the ' + esc(worst[0]) + ' (' + worst[1].n + ' games): your weakest opening.');
    if (best && best[1].score >= 0.6 && best !== worst) out.push('As ' + (color === 'white' ? 'White' : 'Black') + ' the ' + esc(best[0]) + ' works well: <b class="good">' + pct(best[1].score) + '</b> in ' + best[1].n + ' games.');
  }
  const w = parts.white, b = parts.black;
  if (w.n >= 10 && b.n >= 10 && Math.abs(w.score - b.score) >= 0.1) out.push('You score ' + pct(w.score) + ' as White but ' + pct(b.score) + ' as Black.');
  const vs = parts.vs;
  if (vs.lower && vs.lower.n >= 8 && vs.lower.score < 0.6) out.push('Against lower-rated players you score only ' + pct(vs.lower.score) + ': points slip away in games you should win.');
  if (vs.higher && vs.higher.n >= 8 && vs.higher.score >= 0.4) out.push('Against higher-rated players you score a strong ' + pct(vs.higher.score) + '.');
  const losses = games.filter((g) => g.result === 'loss');
  const onTime = losses.filter((g) => g.how === 'time').length;
  if (losses.length >= 10 && onTime / losses.length >= 0.15) out.push(pct(onTime / losses.length) + ' of your losses are on time: try to play the opening faster.');
  const lt = games.filter((g) => lowTime(g) === true), ok = games.filter((g) => lowTime(g) === false);
  if (lt.length >= 10 && ok.length >= 10 && tally(ok).score - tally(lt).score >= 0.15) out.push('When you get short of time you score ' + pct(tally(lt).score) + ', against ' + pct(tally(ok).score) + ' otherwise.');
  const quick = losses.filter((g) => g.moves.length <= 50 && g.how !== 'time' && g.how !== 'abandon');
  if (losses.length >= 10 && quick.length / losses.length >= 0.3) out.push(pct(quick.length / losses.length) + ' of your losses are over within 25 moves: check the Mistakes tab for early blunders.');
  return out;
}

function renderReport(games) {
  const el = $('tab-report');
  if (!games.length) { el.innerHTML = '<p class="empty">No games found for these usernames.</p>'; return; }
  const all = tally(games), white = tally(games.filter((g) => g.color === 'white')), black = tally(games.filter((g) => g.color === 'black'));
  const vs = {};
  for (const [k, v] of groupBy(games.filter((g) => g.myRating && g.oppRating), (g) => (g.oppRating - g.myRating > 100 ? 'higher' : g.oppRating - g.myRating < -100 ? 'lower' : 'similar'))) vs[k] = tally(v);
  const srcs = [...groupBy(games, (g) => g.src)].map(([k, v]) => v.length + ' on ' + k).join(', ');
  let h = '<div class="card"><div class="stats">' +
    '<div class="stat"><b>' + all.n + '</b><span>games (' + esc(srcs) + ')</span></div>' +
    '<div class="stat"><b>' + pct(all.score) + '</b><span>score · ' + all.w + ' won, ' + all.d + ' drawn, ' + all.l + ' lost</span></div>' +
    '<div class="stat"><b>' + pct(white.score) + '</b><span>as White (' + white.n + ')</span></div>' +
    '<div class="stat"><b>' + pct(black.score) + '</b><span>as Black (' + black.n + ')</span></div></div></div>';
  const tips = insights(games, { white, black, vs });
  h += '<h2>What to work on</h2><div class="card">' + (tips.length ? '<ul class="insights"><li>' + tips.join('</li><li>') + '</li></ul>' : '<p class="empty">No clear weak spots in these games: try loading more games.</p>') + '</div>';
  h += '<h2>Openings</h2><div class="grid">';
  for (const color of ['white', 'black']) {
    const ops = [...groupBy(games.filter((g) => g.color === color), (g) => g.opening)].map(([k, v]) => [k, tally(v)]).sort((a, b) => b[1].n - a[1].n).slice(0, 10);
    const rated = ops.filter(([, s]) => s.n >= 5), best = rated.slice().sort((a, b) => b[1].score - a[1].score)[0], worst = rated.slice().sort((a, b) => a[1].score - b[1].score)[0];
    h += '<div class="card"><h3>As ' + (color === 'white' ? 'White' : 'Black') + '</h3><table>' + wdlHead('Opening') +
      ops.map(([k, s]) => wdlRow(esc(k), s, (best && k === best[0] && rated.length > 1 ? '<span class="tag">best</span>' : '') + (worst && k === worst[0] && rated.length > 1 ? '<span class="tag">weakest</span>' : ''))).join('') + '</table></div>';
  }
  h += '</div><h2>Results</h2><div class="grid">';
  h += '<div class="card"><h3>By time control</h3><table>' + wdlHead('') + [...groupBy(games, (g) => g.speed)].sort((a, b) => b[1].length - a[1].length).map(([k, v]) => wdlRow(SPEED[k] || esc(k), tally(v))).join('') + '</table></div>';
  h += '<div class="card"><h3>By opponent rating</h3><table>' + wdlHead('Opponent') + [['lower', 'Lower (100+ below)'], ['similar', 'Similar (within 100)'], ['higher', 'Higher (100+ above)']].filter(([k]) => vs[k]).map(([k, label]) => wdlRow(label, vs[k])).join('') + '</table></div>';
  const len = groupBy(games, (g) => (g.moves.length <= 50 ? 'Up to 25 moves' : g.moves.length <= 120 ? '26 to 60 moves' : 'Over 60 moves'));
  h += '<div class="card"><h3>By game length</h3><table>' + wdlHead('') + ['Up to 25 moves', '26 to 60 moves', 'Over 60 moves'].filter((k) => len.has(k)).map((k) => wdlRow(k, tally(len.get(k)))).join('') + '</table></div>';
  const how = (res) => [...groupBy(games.filter((g) => g.result === res), (g) => g.how)].sort((a, b) => b[1].length - a[1].length).map(([k, v]) => k + ' ' + v.length).join(', ') || 'none';
  const lt = games.filter((g) => lowTime(g) === true), withClock = games.filter((g) => lowTime(g) !== null);
  h += '<div class="card"><h3>How games end</h3><table><tr><td>Wins</td><td>' + how('win') + '</td></tr><tr><td>Losses</td><td>' + how('loss') + '</td></tr><tr><td>Draws</td><td>' + how('draw') + '</td></tr></table>' +
    (withClock.length ? '<p class="note">Short of time (under 10% of your clock) in ' + lt.length + ' of ' + withClock.length + ' timed games; you scored ' + pct(tally(lt).score) + ' in those.</p>' : '') + '</div>';
  h += ratingChart(games) + '</div>';
  h += '<h2>Recent games</h2><div class="card"><table><tr><th>Date</th><th>Opponent</th><th>Opening</th><th class="num">Result</th></tr>' +
    games.slice(0, 15).map((g) => '<tr><td>' + day(g.date) + '</td><td>' + esc(g.opp) + ' (' + (g.oppRating || '?') + ')<br><span class="note">' + (SPEED[g.speed] || '') + ' · ' + g.color + ' · ' + g.src + '</span></td><td>' + esc(g.openingFull) +
      '</td><td class="num"><a href="' + esc(g.url) + '" target="_blank" rel="noopener" class="' + (g.result === 'win' ? 'good' : g.result === 'loss' ? 'bad' : '') + '">' + g.result + '</a></td></tr>').join('') + '</table></div>';
  el.innerHTML = h;
}

/* ---------------- Stockfish (WebAssembly, in a worker) ---------------- */

class Engine {
  constructor(url) {   // the small built-in engine, unless told otherwise (see engine-full.js)
    this.w = new Worker(url || 'vendor/stockfish-19-lite-single.js');
    this.listeners = [];
    this.w.onmessage = (e) => { const line = String(e.data); for (const f of this.listeners.slice()) f(line); };
    this.chain = this.cmd('uci', (l) => l === 'uciok').then(() => this.cmd('isready', (l) => l === 'readyok'));
    this.ready = Promise.race([this.chain, new Promise((_, no) => { this.w.onerror = (e) => { if (e.preventDefault) e.preventDefault(); no(new Error(e.message || 'the engine stopped')); }; })]);
    this.ready.catch(() => {});
  }
  cmd(c, until) {
    return new Promise((res) => {
      const f = (l) => { if (until(l)) { this.listeners = this.listeners.filter((x) => x !== f); res(l); } };
      this.listeners.push(f);
      this.w.postMessage(c);
    });
  }
  // Score from White's point of view, plus the best move (UCI, e.g. e2e4) and the main line
  evaluate(fen, depth) {
    const job = async () => {
      let last = {};
      const f = (l) => {
        const m = l.startsWith('info') && l.match(/ score (cp|mate) (-?\d+)/);
        if (m && !/ (lowerbound|upperbound)/.test(l)) { const pv = l.match(/ pv (.+)$/); last = { [m[1]]: +m[2], pv: pv ? pv[1].split(' ') : [] }; }
      };
      this.listeners.push(f);
      this.w.postMessage('position fen ' + fen);
      const bm = await this.cmd('go depth ' + depth, (l) => l.startsWith('bestmove'));
      this.listeners = this.listeners.filter((x) => x !== f);
      const sign = fen.split(' ')[1] === 'w' ? 1 : -1, best = bm.split(' ')[1];
      return { cp: last.cp != null ? last.cp * sign : null, mate: last.mate != null ? last.mate * sign : null, best: best && best !== '(none)' ? best : null, pv: last.pv || [] };
    };
    const p = this.chain.then(job);
    this.chain = p.catch(() => {});
    return p;
  }
  // The best few lines (scores from White's point of view), deepest first seen last; onInfo hears them as they deepen
  analyse(fen, { depth = 16, multipv = 1, onInfo } = {}) {
    const job = async () => {
      const sign = fen.split(' ')[1] === 'w' ? 1 : -1, lines = [];
      const f = (l) => {
        if (!l.startsWith('info') || / (lowerbound|upperbound)/.test(l)) return;
        const m = l.match(/ depth (\d+) .*?multipv (\d+) score (cp|mate) (-?\d+)/), pv = l.match(/ pv (.+)$/);
        if (!m || !pv) return;
        lines[+m[2] - 1] = { depth: +m[1], [m[3]]: +m[4] * sign, pv: pv[1].split(' ') };
        if (onInfo) onInfo(lines.filter(Boolean), +m[1]);
      };
      this.listeners.push(f);
      this.w.postMessage('setoption name MultiPV value ' + multipv);
      this.w.postMessage('position fen ' + fen);
      const bm = await this.cmd('go depth ' + depth, (l) => l.startsWith('bestmove'));
      this.listeners = this.listeners.filter((x) => x !== f);
      this.w.postMessage('setoption name MultiPV value 1');
      const best = bm.split(' ')[1];
      return { lines: lines.filter(Boolean), best: best && best !== '(none)' ? best : null };
    };
    const p = this.chain.then(job);
    this.chain = p.catch(() => {});
    return p;
  }
  stop() { this.w.postMessage('stop'); }   // ends the search in progress; it still reports its best so far
}

// Lichess's win-percentage scale: how much a move changes your winning chances (https://lichess.org/page/accuracy)
function winPct(e, me) {
  if (!e) return null;
  if (e.mate != null) { const m = me === 'w' ? e.mate : -e.mate; return m > 0 ? 100 : 0; }
  const cp = Math.max(-1000, Math.min(1000, me === 'w' ? e.cp : -e.cp));
  return 50 + 50 * (2 / (1 + Math.exp(-0.00368208 * cp)) - 1);
}
function phaseOf(fen, ply) {
  const v = { q: 9, r: 5, b: 3, n: 3 };
  let m = 0;
  for (const c of fen.split(' ')[0]) m += v[c.toLowerCase()] || 0;
  return m <= 26 ? 'endgame' : ply < 20 ? 'opening' : 'middlegame';
}
const DEPTH = 10, SKIP = 4;

function positions(moves) {
  const c = new Chess(), fens = [c.fen()], ucis = [];
  for (const san of moves) {
    let mv;
    try { mv = c.move(san); } catch (e) { break; }
    ucis.push(mv.from + mv.to + (mv.promotion || ''));
    fens.push(c.fen());
  }
  return { fens, ucis };
}
function endEval(fen) {   // checkmate / stalemate need no engine
  const c = new Chess(fen);
  if (c.isCheckmate()) return { cp: fen.split(' ')[1] === 'w' ? -100000 : 100000 };
  if (c.isDraw() || c.isStalemate()) return { cp: 0 };
  return null;
}

async function analyseGame(g, engine, onPly, stopped) {
  const { fens, ucis } = positions(g.moves);
  const ev = new Array(fens.length).fill(null), best = new Array(fens.length).fill(null);
  if (g.evals && g.evals.length >= ucis.length - 1) {   // already analysed on Lichess: use its evaluations
    ev[0] = { cp: 20 };
    for (let i = 1; i < fens.length; i++) ev[i] = endEval(fens[i]) || g.evals[i - 1];
    for (let i = 0; i < ucis.length; i++) best[i] = g.best ? g.best[i] : null;
  } else {
    for (let i = SKIP; i < fens.length; i++) {
      if (stopped()) return null;
      const end = endEval(fens[i]);
      if (end) { ev[i] = end; continue; }
      const r = await engine.evaluate(fens[i], DEPTH);
      ev[i] = r.mate != null ? { mate: r.mate } : { cp: r.cp };
      best[i] = r.best;
      onPly(i, fens.length);
    }
  }
  const me = g.color === 'white' ? 'w' : 'b', mistakes = [];
  let thrown = false;
  for (let i = 0; i < ucis.length; i++) {
    if (fens[i].split(' ')[1] !== me || !ev[i] || !ev[i + 1]) continue;
    const before = winPct(ev[i], me), after = winPct(ev[i + 1], me), drop = before - after;
    if (before >= 80 && g.result !== 'win') thrown = true;
    if (drop < 10) continue;
    const mateMissed = ev[i].mate != null && (me === 'w' ? ev[i].mate > 0 : ev[i].mate < 0) && !(ev[i + 1].mate != null && (me === 'w' ? ev[i + 1].mate > 0 : ev[i + 1].mate < 0));
    mistakes.push({ ply: i, san: g.moves[i], played: ucis[i], fen: fens[i], best: best[i], before: Math.round(before), after: Math.round(after),
      kind: drop >= 30 ? 'blunder' : drop >= 20 ? 'mistake' : 'inaccuracy', phase: phaseOf(fens[i], i), mateMissed, piece: /^[KQRBN]/.test(g.moves[i]) ? g.moves[i][0] : 'P' });
  }
  return { plies: ucis.length, myMoves: Math.ceil((ucis.length - (me === 'w' ? 0 : 1)) / 2), mistakes, thrown, depth: g.evals ? 'lichess' : DEPTH };
}

/* ---------------- Mistakes tab ---------------- */

let GAMES = [], running = false, stopFlag = false;
const ANALYSIS = store.get('analysis', {});
const PIECE = { K: 'king', Q: 'queen', R: 'rook', B: 'bishop', N: 'knight', P: 'pawn' };

function renderMistakes() {
  const done = GAMES.filter((g) => ANALYSIS[g.id]);
  const out = $('mistakesOut');
  if (!done.length) { out.innerHTML = ''; return; }
  const all = done.map((g) => ({ g, a: ANALYSIS[g.id] }));
  const ms = all.flatMap(({ a }) => a.mistakes), blunders = ms.filter((m) => m.kind === 'blunder');
  const per = (k) => (ms.filter((m) => m.kind === k).length / done.length).toFixed(1);
  const withBlunder = all.filter(({ a }) => a.mistakes.some((m) => m.kind === 'blunder')).length;
  const phases = ['opening', 'middlegame', 'endgame'].map((p) => [p, blunders.filter((m) => m.phase === p).length]);
  const pieces = [...groupBy(blunders, (m) => m.piece)].sort((a, b) => b[1].length - a[1].length);
  const thrown = all.filter(({ a }) => a.thrown), missed = all.filter(({ a }) => a.mistakes.some((m) => m.mateMissed));
  let h = '<h2>Mistakes in your last ' + done.length + ' checked games</h2><div class="card"><div class="stats">' +
    '<div class="stat"><b>' + per('blunder') + '</b><span>blunders a game</span></div><div class="stat"><b>' + per('mistake') + '</b><span>mistakes a game</span></div>' +
    '<div class="stat"><b>' + pct(withBlunder / done.length) + '</b><span>games with a blunder</span></div><div class="stat"><b>' + thrown.length + '</b><span>winning positions not won</span></div>' +
    '<div class="stat"><b>' + missed.length + '</b><span>games with a missed mate</span></div></div></div><div class="grid" style="margin-top:14px">';
  if (blunders.length) {
    const most = Math.max(...phases.map(([, n]) => n)), tops = phases.filter(([, n]) => n === most).map(([p]) => p);
    h += '<div class="card"><h3>When you blunder</h3><table>' + phases.map(([p, n]) => '<tr><td>' + p[0].toUpperCase() + p.slice(1) + '</td><td class="num">' + n + '</td><td class="num"><div class="bar"><i style="width:' + Math.round(100 * n / blunders.length) + '%"></i></div></td></tr>').join('') +
      '</table><p class="note">' + (tops.length === 1 ? 'Most blunders come in the <b>' + tops[0] + '</b> (' + pct(most / blunders.length) + ').' : 'Blunders come equally in the <b>' + tops.join('</b> and <b>') + '</b>.') + '</p></div>';
    h += '<div class="card"><h3>Piece moved when blundering</h3><table>' + pieces.map(([p, l]) => '<tr><td>' + PIECE[p] + '</td><td class="num">' + l.length + '</td><td class="num"><div class="bar"><i style="width:' + Math.round(100 * l.length / blunders.length) + '%"></i></div></td></tr>').join('') + '</table></div>';
  }
  const gameList = (rows, why) => rows.slice(0, 8).map(({ g, a }) => '<tr><td><a href="' + esc(g.url) + '" target="_blank" rel="noopener">' + day(g.date) + ' vs ' + esc(g.opp) + '</a><br><span class="note">' + esc(g.openingFull) + ' · ' + g.result + '</span></td><td class="num">' + why(a) + '</td></tr>').join('');
  if (thrown.length) h += '<div class="card"><h3>Winning positions not won</h3><table>' + gameList(thrown, (a) => { const m = a.mistakes.filter((x) => x.before >= 80).sort((x, y) => (y.before - y.after) - (x.before - x.after))[0]; return m ? 'move ' + (Math.floor(m.ply / 2) + 1) + ' ' + esc(m.san) : ''; }) + '</table></div>';
  if (missed.length) h += '<div class="card"><h3>Missed mates</h3><table>' + gameList(missed, (a) => { const m = a.mistakes.find((x) => x.mateMissed); return 'move ' + (Math.floor(m.ply / 2) + 1) + ' (played ' + esc(m.san) + ')'; }) + '</table></div>';
  out.innerHTML = h + '</div>';
}

async function analyseRecent() {
  if (running || !GAMES.length) return;
  const n = +$('nAnalyse').value, todo = GAMES.slice(0, n).filter((g) => !ANALYSIS[g.id] && g.moves.length >= 10);
  if (!todo.length) { $('anStatus').textContent = 'The last ' + n + ' games are already checked.'; renderMistakes(); renderPuzzles(); return; }
  running = true; stopFlag = false;
  $('analyse').disabled = true; $('stop').disabled = false;
  const engine = new Engine();
  const t0 = Date.now();
  try {
    for (let k = 0; k < todo.length; k++) {
      const g = todo[k];
      const show = (i, total) => {
        const frac = (k + (i || 0) / (total || 1)) / todo.length;
        $('bar').style.width = Math.round(frac * 100) + '%';
        const left = frac > 0.02 ? Math.round((Date.now() - t0) / frac * (1 - frac) / 1000) : null;
        $('anStatus').textContent = 'Game ' + (k + 1) + ' of ' + todo.length + ': vs ' + g.opp + ', ' + day(g.date) + (left != null ? ' · about ' + (left > 90 ? Math.round(left / 60) + ' min' : left + ' s') + ' left' : '');
      };
      show(0, 1);
      const res = await analyseGame(g, engine, show, () => stopFlag);
      if (!res) break;
      ANALYSIS[g.id] = res;
      store.set('analysis', ANALYSIS);
      renderMistakes();
    }
    $('anStatus').textContent = stopFlag ? 'Stopped. Checked games are kept; tap Check my games to carry on.' : 'Done: ' + GAMES.filter((g) => ANALYSIS[g.id]).length + ' games checked.';
    if (!stopFlag) $('bar').style.width = '100%';
  } catch (e) {
    $('anStatus').textContent = 'Stockfish stopped unexpectedly: ' + e.message;
  } finally {
    engine.w.terminate();
    running = false;
    $('analyse').disabled = false; $('stop').disabled = true;
    renderMistakes(); renderPuzzles();
  }
}

/* ---------------- Puzzles from your own games ---------------- */

let PUZZLES = [], pIndex = 0, pState = null, checker = null;
const SOLVED = store.get('solved', {});
function buildPuzzles() {
  const out = [];
  for (const g of GAMES) {
    const a = ANALYSIS[g.id];
    if (!a) continue;
    for (const m of a.mistakes) {
      if (!m.best || m.best === m.played || !(m.mateMissed || (m.kind === 'blunder' && m.before >= 50))) continue;
      out.push({ id: g.id + ':' + m.ply, g, m, cat: m.mateMissed ? 'Missed mate' : m.before >= 80 ? 'Winning move missed' : 'Blunder' });
    }
  }
  return out;
}
function boardHtml(fen, flip, sel, targets, last, hint) {
  const c = new Chess(fen), files = 'abcdefgh';
  let h = '';
  for (let r = 0; r < 8; r++) for (let f = 0; f < 8; f++) {
    const file = flip ? 7 - f : f, rank = flip ? r + 1 : 8 - r, sq = files[file] + rank, p = c.get(sq);
    const cls = ['sq', (file + rank) % 2 === 0 ? 'dk' : '', sq === sel ? 'sel' : '', last && last.includes(sq) ? 'last' : '', hint && hint.includes(sq) ? 'hint' : '',
      targets && targets[sq] ? (p ? 'cap' : 'dot') : ''].filter(Boolean).join(' ');
    h += '<button type="button" class="' + cls + '" data-sq="' + sq + '" aria-label="' + sq + (p ? ' ' + (p.color === 'w' ? 'white' : 'black') + ' ' + PIECE[p.type.toUpperCase()] : '') + '">' +
      (p ? '<img src="pieces/' + p.color + p.type.toUpperCase() + '.svg" alt="">' : '') +
      (r === 7 ? '<span class="co f">' + files[file] + '</span>' : '') + (f === 0 ? '<span class="co r">' + rank + '</span>' : '') + '</button>';
  }
  return h;
}
function renderPuzzles() {
  PUZZLES = buildPuzzles();
  const out = $('puzzleOut');
  if (!PUZZLES.length) {
    out.innerHTML = '<p class="empty">' + (GAMES.some((g) => ANALYSIS[g.id]) ? 'No puzzles yet: the checked games had no clear missed chances. Check more games on the Mistakes tab.' : 'Puzzles appear here after <b>Check my games</b> on the Mistakes tab finds positions where a better move was there.') + '</p>';
    return;
  }
  const filter = $('pFilter') ? $('pFilter').value : 'all';
  const list = PUZZLES.filter((p) => filter === 'all' || p.cat === filter);
  if (pIndex >= list.length) pIndex = 0;
  const p = list[pIndex];
  const cats = ['Missed mate', 'Winning move missed', 'Blunder'].filter((c) => PUZZLES.some((x) => x.cat === c));
  const solved = PUZZLES.filter((x) => SOLVED[x.id]).length;
  out.innerHTML = '<div class="puzzle"><div><div class="board" id="board"></div></div><div class="card">' +
    '<div class="row" style="justify-content:space-between"><h3 style="margin:0">Puzzle ' + (pIndex + 1) + ' of ' + list.length + '</h3>' +
    '<select id="pFilter" style="width:auto;margin:0"><option value="all">All (' + PUZZLES.length + ')</option>' + cats.map((c) => '<option' + (c === filter ? ' selected' : '') + '>' + c + '</option>').join('') + '</select></div>' +
    '<p style="margin:10px 0 4px"><span class="tag" style="margin:0">' + p.cat + '</span> ' + (SOLVED[p.id] ? '<span class="tag">solved</span>' : '') + '</p>' +
    '<p><b>' + (p.g.color === 'white' ? 'White' : 'Black') + ' to move.</b> Find a better move than the one you played.</p>' +
    '<p class="note">From your game vs ' + esc(p.g.opp) + ', ' + day(p.g.date) + ' (' + (SPEED[p.g.speed] || '') + ', move ' + (Math.floor(p.m.ply / 2) + 1) + '). You played <b>' + esc(p.m.san) + '</b>, which took your winning chances from ' + p.m.before + '% to ' + p.m.after + '%. <a href="' + esc(p.g.url) + '" target="_blank" rel="noopener">See the game</a></p>' +
    '<div class="verdict" id="verdict" aria-live="polite"></div>' +
    '<div class="row"><button class="btn ghost" type="button" id="pPrev">Previous</button><button class="btn ghost" type="button" id="pShow">Show answer</button><button class="btn" type="button" id="pNext">Next</button></div>' +
    '<p class="note">Solved ' + solved + ' of ' + PUZZLES.length + '. Tap a piece, then where it should go.</p></div></div>';
  pState = { p, fen: p.m.fen, sel: null, targets: null, last: null, hint: null, done: false };
  drawPuzzle();
  $('pFilter').onchange = () => { pIndex = 0; renderPuzzles(); };
  $('pPrev').onclick = () => { pIndex = (pIndex - 1 + list.length) % list.length; renderPuzzles(); };
  $('pNext').onclick = () => { pIndex = (pIndex + 1) % list.length; renderPuzzles(); };
  $('pShow').onclick = () => {
    const b = p.m.best, c = new Chess(p.m.fen);
    let san = b;
    try { san = c.move({ from: b.slice(0, 2), to: b.slice(2, 4), promotion: b[4] || 'q' }).san; } catch (e) { /* keep UCI */ }
    pState.hint = [b.slice(0, 2), b.slice(2, 4)];
    drawPuzzle();
    say('The engine\'s move: ' + san, '');
  };
}
function drawPuzzle() {
  const s = pState, el = $('board');
  if (!el) return;
  el.innerHTML = boardHtml(s.fen, s.p.g.color === 'black', s.sel, s.targets, s.last, s.hint);
  el.onclick = (e) => { const b = e.target.closest('[data-sq]'); if (b) tapSquare(b.getAttribute('data-sq')); };
}
function say(text, cls) { const v = $('verdict'); v.textContent = text; v.className = 'verdict' + (cls ? ' ' + cls : ''); }
async function tapSquare(sq) {
  const s = pState;
  if (s.done) return;
  const c = new Chess(s.fen);
  if (s.sel && s.targets && s.targets[sq]) {
    const mv = s.targets[sq];
    const promo = mv.promotion ? (s.p.m.best.slice(0, 4) === mv.from + mv.to && s.p.m.best[4] ? s.p.m.best[4] : 'q') : undefined;
    const done = c.move({ from: mv.from, to: mv.to, promotion: promo });
    const uci = done.from + done.to + (done.promotion || '');
    const fenAfter = c.fen();
    s.fen = fenAfter; s.sel = null; s.targets = null; s.last = [done.from, done.to];
    drawPuzzle();
    if (uci === s.p.m.best) return solved('Correct! That\'s the engine\'s best move.');
    if (uci === s.p.m.played) {   // the move from the game is the mistake itself
      say('That\'s the move you played in the game. Look for something better.', 'no');
      setTimeout(() => { if (!pState.done) { s.fen = s.p.m.fen; s.last = null; drawPuzzle(); } }, 1400);
      return;
    }
    // another move can be just as good: ask Stockfish
    say('Checking…', '');
    checker = checker || new Engine();
    const me = s.p.g.color === 'white' ? 'w' : 'b';
    const end = endEval(fenAfter), r = end || await checker.evaluate(fenAfter, DEPTH);
    const w = winPct(r.mate != null ? { mate: r.mate } : { cp: r.cp }, me);
    if (w >= Math.min(s.p.m.before, 99) - 5 || (s.p.m.mateMissed && w === 100)) return solved('Correct! ' + done.san + ' is as good as the engine\'s move.');
    say(done.san + ' isn\'t it: your winning chances would be ' + Math.round(w) + '%. Try again.', 'no');
    setTimeout(() => { if (!pState.done) { s.fen = s.p.m.fen; s.last = null; drawPuzzle(); } }, 1400);
    return;
  }
  const p = c.get(sq);
  if (p && p.color === c.turn()) {
    s.sel = sq; s.targets = {};
    for (const m of c.moves({ square: sq, verbose: true })) s.targets[m.to] = m;
  } else { s.sel = null; s.targets = null; }
  drawPuzzle();
}
function solved(text) {
  pState.done = true;
  SOLVED[pState.p.id] = Date.now();
  store.set('solved', SOLVED);
  say(text, 'ok');
}

/* ---------------- Start-up ---------------- */

let review = null;
try { review = initReview({ $, esc, Engine, boardHtml, endEval, idb, store, games: () => GAMES }); } catch (e) { console.error(e); freshPage(); }   // loading games must work even if this can't
function showAll() { renderReport(GAMES); renderMistakes(); renderPuzzles(); if (review) review.fillPick(); }
// once games are loaded, the form folds to one line (it takes the whole screen on a phone)
function showSetup(open, text) {
  $('setupCard').hidden = !open;
  $('setupSummary').hidden = open;
  if (text) $('summaryText').textContent = text;
}
function summary(at) {
  const cc = $('cc').value.trim(), li = $('li').value.trim();
  return [cc ? 'Chess.com: ' + cc : '', li ? 'Lichess: ' + li : ''].filter(Boolean).join(' · ') + ' · ' + GAMES.length + ' games, loaded ' + day(at);
}
async function loadGames() {
  const cc = $('cc').value.trim(), li = $('li').value.trim(), max = +$('max').value;
  if (!cc && !li) { $('loadStatus').textContent = 'Type at least one username.'; return; }
  store.set('user', { cc, li, max });
  $('load').disabled = true;
  const say2 = (t) => { $('loadStatus').textContent = t; };
  const got = [], problems = [];
  for (const [name, fn, user] of [['Chess.com', loadChessCom, cc], ['Lichess', loadLichess, li]]) {
    if (!user) continue;
    try { got.push(...await fn(user, max, say2)); } catch (e) {
      // a network or security block (no answer at all) shows up as a TypeError from fetch
      problems.push(e instanceof TypeError ? name + ' couldn\'t be reached from this browser just now (no connection, or it\'s blocking this network); try again later' : e.message);
    }
  }
  $('load').disabled = false;
  if (!got.length) { say2(problems.join('. ') || 'No games found.'); return; }
  GAMES = got.sort((a, b) => b.date - a.date);
  await idb.set('games', { games: GAMES, at: Date.now(), cc, li });
  say2('Loaded ' + GAMES.length + ' games just now.' + (problems.length ? ' ' + problems.join('. ') + '.' : ''));
  if (!problems.length) showSetup(false, summary(Date.now()));
  showAll();
}
document.querySelector('.tabs').onclick = (e) => {
  const b = e.target.closest('[data-tab]');
  if (!b) return;
  for (const x of document.querySelectorAll('.tabs button')) x.classList.toggle('on', x === b);
  for (const t of document.querySelectorAll('.tab')) t.classList.toggle('on', t.id === 'tab-' + b.getAttribute('data-tab'));
  if (b.getAttribute('data-tab') === 'review' && review) review.shown();
};
$('load').onclick = loadGames;
$('change').onclick = () => showSetup(true);
$('analyse').onclick = analyseRecent;
$('stop').onclick = () => { stopFlag = true; $('anStatus').textContent = 'Stopping after this position…'; };
for (const id of ['cc', 'li']) $(id).addEventListener('keydown', (e) => { if (e.key === 'Enter') loadGames(); });
(async () => {
  const u = store.get('user', null);
  if (u) { $('cc').value = u.cc || ''; $('li').value = u.li || ''; $('max').value = String(u.max || 300); }
  const saved = await idb.get('games');
  if (saved && saved.games && saved.games.length) {
    GAMES = saved.games;
    $('loadStatus').textContent = GAMES.length + ' games, loaded ' + day(saved.at) + '. Tap Load my games for the latest.';
    showSetup(false, summary(saved.at));
    showAll();
  }
})();
window.chessCoachDebug = { review: () => review && review.state(), puzzles: () => PUZZLES.map((p) => ({ id: p.id, fen: p.m.fen, best: p.m.best, played: p.m.played, cat: p.cat })) };   // for the tests
// Li Chess can be installed as an app of its own (its manifest is separate from the News app's). Where the browser
// offers that, show a button; it stays hidden once installed, and in browsers that only install from their own menu.
let installEvent = null;
window.addEventListener('beforeinstallprompt', (e) => { e.preventDefault(); installEvent = e; $('install').hidden = false; });
window.addEventListener('appinstalled', () => { installEvent = null; $('install').hidden = true; });
$('install').onclick = async () => {
  if (!installEvent) return;
  installEvent.prompt();
  try { await installEvent.userChoice; } catch (e) { /* closed */ }
  installEvent = null;
  $('install').hidden = true;
};
started = true;
if ('serviceWorker' in navigator) {   // the News app's offline support covers this page too
  try {
    navigator.serviceWorker.onmessage = (e) => {   // a newer version of this page was saved in the background
      if (e.data && e.data.type === 'new-version' && !$('reloadLink')) {
        $('loadStatus').insertAdjacentHTML('beforeend', ' <a href="#" id="reloadLink">Li Chess has been updated · Reload</a>');
        $('reloadLink').onclick = (ev) => { ev.preventDefault(); location.reload(); };
        showSetup(true);
      }
    };
    navigator.serviceWorker.register('../sw.js', { scope: '../' });
  } catch (e) { /* not available */ }
}
