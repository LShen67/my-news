// Game review: every move of one game checked by Stockfish on this device and given a label (brilliant, great, best,
// excellent, good, book, inaccuracy, mistake, miss, blunder), with an evaluation bar and graph, accuracy for both
// players, the engine's better move, and a deeper look at any position. The labels are this app's own rules (they are
// described on the page); the win-chance scale and the accuracy formula are the ones Lichess publishes.
import { Chess } from './vendor/chess.js';
import { haveFull, downloadFull, removeFull, startFull } from './engine-full.js';

/* ---------------- Reading a PGN ---------------- */

// A tolerant reader: headers, the main line's moves, and the clock and evaluation notes after each move. Comments {…}
// may follow one another (Lichess writes two), variations (…) may nest and are skipped, and marks (!, ?, $1) are dropped.
export function parsePgn(text) {
  const headers = {};
  const body = String(text || '').replace(/^\s*\[(\w+)\s+"((?:[^"\\]|\\.)*)"\]\s*$/gm, (_, k, v) => { headers[k] = v.replace(/\\(.)/g, '$1'); return ' '; });
  const moves = [], clocks = [];
  let depth = 0, i = 0;
  while (i < body.length) {
    const ch = body[i];
    if (ch === '{') {
      const end = body.indexOf('}', i), note = body.slice(i + 1, end < 0 ? body.length : end);
      const c = depth === 0 && moves.length && note.match(/%clk\s+(\d+):(\d+):(\d+(?:\.\d+)?)/);
      if (c) clocks[moves.length - 1] = +c[1] * 3600 + +c[2] * 60 + +c[3];
      i = end < 0 ? body.length : end + 1;
    } else if (ch === ';') { const end = body.indexOf('\n', i); i = end < 0 ? body.length : end + 1; }
    else if (ch === '(') { depth++; i++; }
    else if (ch === ')') { depth = Math.max(0, depth - 1); i++; }
    else if (/\s/.test(ch)) { i++; }
    else {
      let j = i;
      while (j < body.length && !/[\s{}()]/.test(body[j])) j++;
      let tok = body.slice(i, j);
      i = j;
      if (depth > 0 || /^\$\d+$/.test(tok) || /^(1-0|0-1|1\/2-1\/2|\*)$/.test(tok)) continue;
      tok = tok.replace(/^\d+\.+/, '').replace(/[!?]+$/, '');
      if (tok && !/^\.+$/.test(tok)) moves.push(tok.replace(/0-0-0/g, 'O-O-O').replace(/0-0/g, 'O-O'));
    }
  }
  return { headers, moves, clocks };
}

/* ---------------- The labels ---------------- */

export const KINDS = {
  brilliant: { label: 'Brilliant', sym: '!!', text: 'a brilliant move' },
  great: { label: 'Great', sym: '!', text: 'a great move' },
  best: { label: 'Best', sym: '★', text: 'the best move' },
  excellent: { label: 'Excellent', sym: '✓', text: 'an excellent move' },
  good: { label: 'Good', sym: '·', text: 'a good move' },
  book: { label: 'Book', sym: 'B', text: 'a book move' },
  forced: { label: 'Forced', sym: '→', text: 'the only legal move' },
  inaccuracy: { label: 'Inaccuracy', sym: '?!', text: 'an inaccuracy' },
  mistake: { label: 'Mistake', sym: '?', text: 'a mistake' },
  miss: { label: 'Miss', sym: '✗', text: 'a missed chance' },
  blunder: { label: 'Blunder', sym: '??', text: 'a blunder' },
};
const ORDER = ['brilliant', 'great', 'best', 'excellent', 'good', 'book', 'forced', 'inaccuracy', 'mistake', 'miss', 'blunder'];
const KEY = { brilliant: 1, great: 1, inaccuracy: 0, mistake: 1, miss: 1, blunder: 1 };   // the moments worth stopping at
const VAL = { p: 1, n: 3, b: 3, r: 5, q: 9, k: 0 };

// Lichess's win-percentage scale (https://lichess.org/page/accuracy): the chance of winning, 0-100, for one side
export function winOf(e, side) {
  if (!e) return null;
  if (e.mate != null) { const m = side === 'w' ? e.mate : -e.mate; return m > 0 ? 100 : 0; }
  const cp = Math.max(-1000, Math.min(1000, side === 'w' ? e.cp : -e.cp));
  return 50 + 50 * (2 / (1 + Math.exp(-0.00368208 * cp)) - 1);
}
const capCp = (e) => (e.mate != null ? (e.mate > 0 ? 1000 : -1000) : Math.max(-1000, Math.min(1000, e.cp)));

// What the side to move wins by capturing with `mv`, if both sides then keep capturing on that square while it pays
// (least valuable piece first). In pawns: 3 for a clean knight, 0 for an even trade.
function exchange(fen, mv, limit = 8) {
  const c = new Chess(fen);
  let done;
  try { done = c.move(mv); } catch (e) { return 0; }
  const won = VAL[done.captured] || 0;
  if (!limit) return won;
  const back = c.moves({ verbose: true }).filter((m) => m.to === done.to && m.captured).sort((a, b) => VAL[a.piece] - VAL[b.piece])[0];
  return won - (back ? Math.max(0, exchange(c.fen(), back, limit - 1)) : 0);
}
// The most material the side to move can win at once by capturing a piece (not a pawn)
function hanging(fen) {
  const c = new Chess(fen);
  let most = 0;
  for (const m of c.moves({ verbose: true })) if (m.captured && m.captured !== 'p') most = Math.max(most, exchange(fen, m));
  return most;
}

// One move's label. p: { fenBefore, fenAfter, move (chess.js), prev (the move before), before, after (evaluations from
// White's side), lines (the engine's best lines before the move), inBook, prevKind, prevGave }
export function classify(p) {
  const side = p.move.color, uci = p.move.from + p.move.to + (p.move.promotion || '');
  const wb = winOf(p.lines[0] || p.before, side), wa = winOf(p.after, side);
  const isBest = !!(p.lines[0] && p.lines[0].pv[0] === uci);
  const loss = isBest ? 0 : Math.max(0, wb - wa);
  const second = p.lines[1] ? winOf(p.lines[1], side) : null;
  const out = { loss, wb, wa, isBest };
  const legal = new Chess(p.fenBefore).moves().length;
  if (new Chess(p.fenAfter).isCheckmate()) return { ...out, loss: 0, wa: 100, isBest: true, kind: legal === 1 ? 'forced' : 'best' };   // mate on the board
  if (p.inBook && loss < 10) return { ...out, kind: 'book' };
  if (legal === 1) return { ...out, kind: 'forced' };
  const recapture = !!(p.prev && p.prev.captured && p.move.captured && p.prev.to === p.move.to);
  if (isBest || loss <= 2) {
    // A piece offered: what the opponent can now win at once, less what this move took
    const offered = hanging(p.fenAfter) - (VAL[p.move.captured] || 0);
    const without = isBest ? second : wb;   // how things stood without this move
    if (offered >= 2 && wa >= 45 && (without == null || without < 90)) return { ...out, kind: 'brilliant', offered };
  }
  if (isBest) {
    const free = p.move.captured && exchange(p.fenBefore, p.move) >= 1;   // simply taking something is not "great"
    if (second != null && wb - second >= 10 && second < 75 && wb >= 45 && !recapture && !free) return { ...out, kind: 'great', second };
    return { ...out, kind: 'best' };
  }
  // A forced mate was there and is gone
  const hadMate = p.lines[0] && p.lines[0].mate != null && (side === 'w' ? p.lines[0].mate > 0 : p.lines[0].mate < 0);
  const stillMate = p.after.mate != null && (side === 'w' ? p.after.mate > 0 : p.after.mate < 0);
  let kind = loss < 0.5 ? 'best' : loss <= 2 ? 'excellent' : loss <= 5 ? 'good' : loss <= 10 ? 'inaccuracy' : loss <= 20 ? 'mistake' : 'blunder';
  // A miss: the opponent had just gone wrong, leaving a real advantage, and this move let it go (without ending up
  // worse off than before the opponent's slip, which would be a mistake of its own)
  if (loss > 10 && p.prevGave >= 10 && wb >= 60 && wa >= wb - p.prevGave - 5) kind = 'miss';
  if (hadMate && !stillMate && loss <= 10 && p.lines[0].mate * (side === 'w' ? 1 : -1) <= 5) kind = 'miss';
  return { ...out, kind, hadMate: hadMate && !stillMate };
}

// Lichess's game accuracy: each move's accuracy from the drop in winning chances, then the mean of a
// volatility-weighted mean and a harmonic mean (lila, AccuracyPercent.scala). evals: White's side, one per position.
export function accuracy(evals) {
  const wp = evals.map((e) => winOf({ cp: capCp(e) }, 'w')), n = wp.length;
  if (n < 3) return null;
  const size = Math.max(2, Math.min(8, Math.floor((n - 1) / 10)));
  const windows = [];
  for (let k = 0; k < Math.min(size, n) - 2; k++) windows.push(wp.slice(0, size));
  for (let k = 0; k + size <= n; k++) windows.push(wp.slice(k, k + size));
  const sd = (a) => { const m = a.reduce((x, y) => x + y, 0) / a.length; return Math.sqrt(a.reduce((x, y) => x + (y - m) * (y - m), 0) / a.length); };
  const moveAcc = (before, after) => (after >= before ? 100 : Math.max(0, Math.min(100, 103.1668100711649 * Math.exp(-0.04354415386753951 * (before - after)) - 3.166924740191411 + 1)));
  const sides = { w: [], b: [] };
  for (let i = 0; i + 1 < n && i < windows.length; i++) {
    const white = i % 2 === 0, a = white ? moveAcc(wp[i], wp[i + 1]) : moveAcc(100 - wp[i], 100 - wp[i + 1]);
    sides[white ? 'w' : 'b'].push([a, Math.max(0.5, Math.min(12, sd(windows[i])))]);
  }
  const one = (list) => {
    if (!list.length) return null;
    const weighted = list.reduce((s, [a, w]) => s + a * w, 0) / list.reduce((s, [, w]) => s + w, 0);
    const harmonic = list.length / list.reduce((s, [a]) => s + 1 / Math.max(a, 1), 0);
    return (weighted + harmonic) / 2;
  };
  return { w: one(sides.w), b: one(sides.b) };
}

/* ---------------- The page ---------------- */

export function initReview(api) {
  const { $, esc, Engine, boardHtml, endEval, idb, store } = api;
  const root = $('tab-review');
  if (!root) return;
  let R = null;            // the game on screen
  let engine = null, run = 0, deep = null, BOOK = null, awake = null;
  const wanted = () => (store.get('engine', 'lite') === 'full' ? 'full' : 'lite');
  // The engine this device has chosen; if the full one won't run here, say so and go back to the built-in one
  async function getEngine() {
    const kind = wanted();
    if (engine && engine.kind === kind) return engine;
    if (engine) { engine.w.terminate(); engine = null; }
    let e = null;
    if (kind === 'full') {
      status('Starting the full engine…', 0);
      try { e = await startFull(Engine); } catch (err) {
        store.set('engine', 'lite');
        engineBox((await haveFull()) ? 'This device couldn\'t run the full engine, so the standard one is being used.' : 'The full engine is no longer stored on this device, so the standard one is being used.');
      }
    }
    if (!e) { e = new Engine(); e.kind = 'lite'; } else e.kind = 'full';
    engine = e;
    return e;
  }
  // Keep the screen on while a review runs: a phone that sleeps pauses it
  async function stayAwake(on) {
    try {
      if (on && navigator.wakeLock && !awake) awake = await navigator.wakeLock.request('screen');
      if (!on && awake) { const a = awake; awake = null; await a.release(); }
    } catch (e) { /* not available */ }
  }
  const fmt = (e) => (!e ? '' : Math.abs(e.cp) >= 100000 ? '#' : e.mate != null ? (e.mate > 0 ? 'M' : '−M') + Math.abs(e.mate) : (e.cp > 0 ? '+' : e.cp < 0 ? '−' : '') + (Math.abs(e.cp) / 100).toFixed(Math.abs(e.cp) >= 1000 ? 0 : 1));
  const clock = (s) => (s == null ? '' : (s >= 3600 ? Math.floor(s / 3600) + ':' + String(Math.floor(s % 3600 / 60)).padStart(2, '0') : Math.floor(s / 60)) + ':' + String(Math.floor(s % 60)).padStart(2, '0'));
  const moveNo = (i) => Math.floor(i / 2) + 1 + (i % 2 ? '…' : '.');
  const badge = (k, big) => '<span class="rv-k k-' + k + (big ? ' big' : '') + '" title="' + KINDS[k].label + '">' + KINDS[k].sym + '</span>';
  // The engine's line in ordinary notation
  function sanLine(fen, pv, max) {
    const c = new Chess(fen), out = [];
    for (const u of (pv || []).slice(0, max || 8)) {
      let m;
      try { m = c.move({ from: u.slice(0, 2), to: u.slice(2, 4), promotion: u[4] }); } catch (e) { break; }
      out.push((m.color === 'w' ? c.moveNumber() - (c.turn() === 'w' ? 1 : 0) + '. ' : out.length ? '' : (c.moveNumber() - 1) + '… ') + m.san);
    }
    return out.join(' ');
  }

  // Build the game from a list of moves; returns null (with a message) if a move can't be played
  function build(moves, meta, clocks) {
    const c = new Chess(), fens = [c.fen()], played = [];
    for (const san of moves) {
      let m;
      try { m = c.move(san); } catch (e) { m = null; }
      if (!m) return { error: 'Move ' + moveNo(played.length) + ' ' + san + ' can\'t be played in this position. Is the game complete and standard chess?' };
      played.push(m);
      fens.push(c.fen());
    }
    if (!played.length) return { error: 'No moves found. Paste the whole PGN, including the moves.' };
    const key = (c) => c.split(' ').slice(0, 4).join(' ');
    let bookTo = 0, opening = '';
    if (BOOK) for (let i = 1; i < fens.length; i++) { if (BOOK[key(fens[i])]) { bookTo = i; opening = BOOK[key(fens[i])]; } else if (i > bookTo + 2) break; }
    return { meta, fens, played, clocks: clocks || [], bookTo, opening: opening || meta.opening || '', ev: new Array(fens.length).fill(null),
      info: new Array(fens.length).fill(null), cls: new Array(played.length).fill(null), ply: 0, flip: meta.me === 'b', arrow: true, depth: 0, done: false };
  }
  const idOf = (r) => { let h = 0; const s = r.played.map((m) => m.san).join(' '); for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) | 0; return 'g' + (h >>> 0).toString(36) + r.played.length; };

  function label(i) {   // label move i once the positions either side of it are known
    if (!R.ev[i] || !R.ev[i + 1] || !R.info[i]) return;
    const prev = i ? R.cls[i - 1] : null;
    R.cls[i] = classify({ fenBefore: R.fens[i], fenAfter: R.fens[i + 1], move: R.played[i], prev: i ? R.played[i - 1] : null, before: R.ev[i], after: R.ev[i + 1],
      lines: R.info[i].lines, inBook: i + 1 <= R.bookTo, prevGave: prev ? prev.loss : 0 });
  }

  async function analyse(depth) {
    const mine = ++run, r = R;
    stopDeep();
    r.depth = depth; r.done = false;
    $('rvStop').hidden = false;
    status('Checking the first position' + (depth >= 20 ? ' (each one takes a while at this depth)' : '') + '…', 0);
    const eng = await getEngine();
    if (mine !== run) return;
    r.eng = eng.kind;
    stayAwake(true);
    const t0 = Date.now();
    let did = 0;
    for (let i = 0; i < r.fens.length; i++) {
      if (mine !== run) return;
      if (r.ev[i] && r.info[i] && r.info[i].depth >= depth) { label(i - 1); continue; }
      const end = endEval(r.fens[i]);
      if (end) { r.ev[i] = end; r.info[i] = { lines: [], depth }; }   // checkmate or a draw on the board: nothing to search
      else {
        const res = await eng.analyse(r.fens[i], { depth, multipv: 2 });
        if (mine !== run) return;
        const top = res.lines[0] || { cp: 0, pv: [] };
        r.ev[i] = top.mate != null ? { mate: top.mate } : { cp: top.cp };
        r.info[i] = { depth, lines: res.lines.map((l) => ({ ...(l.mate != null ? { mate: l.mate } : { cp: l.cp }), pv: l.pv.slice(0, 12) })) };
      }
      did++;
      if (i) label(i - 1);
      const left = (Date.now() - t0) / did * (r.fens.length - 1 - i) / 1000;
      status('Checking move ' + i + ' of ' + (r.fens.length - 1) + (did > 3 && left > 5 ? ' · about ' + (left > 90 ? Math.round(left / 60) + ' min' : Math.round(left / 5) * 5 + ' s') + ' left' : ''), i / (r.fens.length - 1));
      if (r === R) draw(true);
    }
    for (let i = 0; i < r.played.length; i++) label(i);   // a miss depends on the move before, so label in order once more
    r.done = true;
    $('rvStop').hidden = true;
    stayAwake(false);
    status('Checked ' + r.played.length + ' moves at depth ' + depth + (r.eng === 'full' ? ' with the full engine' : '') + '.', 1);
    save(r);
    if (r === R) draw();
  }
  function stopReview() {   // leave what has been checked on screen; nothing is saved
    if (!R || R.done) return;
    run++;
    if (engine) engine.stop();
    $('rvStop').hidden = true;
    stayAwake(false);
    status('Stopped after ' + R.cls.filter(Boolean).length + ' of ' + R.played.length + ' moves.');
  }
  function status(text, share) { $('rvStatus').textContent = text; if (share != null) $('rvBar').style.width = Math.round(share * 100) + '%'; }

  async function save(r) {
    const all = (await idb.get('reviews')) || { order: [], items: {} }, id = idOf(r);
    all.items[id] = { at: Date.now(), meta: r.meta, moves: r.played.map((m) => m.san), clocks: r.clocks, depth: r.depth, eng: r.eng, ev: r.ev, info: r.info };
    all.order = [id, ...all.order.filter((x) => x !== id)].slice(0, 12);
    for (const k of Object.keys(all.items)) if (!all.order.includes(k)) delete all.items[k];
    await idb.set('reviews', all);
    recent();
  }
  async function recent() {
    const all = (await idb.get('reviews')) || { order: [], items: {} };
    $('rvRecent').innerHTML = all.order.length ? '<span class="note" style="margin:0">Reviewed before:</span> ' + all.order.map((id) => {
      const m = all.items[id].meta;
      return '<button type="button" class="rv-chip" data-open="' + id + '">' + esc((m.white || 'White') + ' v ' + (m.black || 'Black')) + (m.date ? ' · ' + esc(m.date) : '') + '</button>';
    }).join(' ') : '';
  }
  async function open(id) {
    const all = (await idb.get('reviews')) || { items: {} }, it = all.items[id];
    if (!it) return;
    const r = build(it.moves, it.meta, it.clocks);
    if (r.error) return;
    r.ev = it.ev; r.info = it.info; r.depth = it.depth; r.eng = it.eng; r.done = true;
    show(r);
    for (let i = 0; i < r.played.length; i++) label(i);
    status('Checked ' + r.played.length + ' moves at depth ' + r.depth + (r.eng === 'full' ? ' with the full engine' : '') + ' on ' + new Date(it.at).toLocaleDateString('en-GB', { day: 'numeric', month: 'short' }) + '.', 1);
    draw();
  }

  function show(r) {
    if (R && !R.done && engine) engine.stop();   // a review still running gives way to this one
    run++;
    $('rvStop').hidden = true;
    stayAwake(false);
    stopDeep();
    R = r;
    $('rvOut').hidden = false;
    $('rvSetup').classList.add('folded');
    draw();
  }
  async function start(moves, meta, clocks) {
    if (!BOOK) { try { BOOK = await (await fetch('vendor/openings.json')).json(); } catch (e) { BOOK = {}; } }
    const r = build(moves, meta, clocks);
    if (r.error) { status(r.error, 0); return; }
    const depth = +$('rvDepth').value;
    if (wanted() === 'full' && !(await haveFull())) { status('Download the full engine first, or choose the standard one.', 0); return; }
    const all = (await idb.get('reviews')) || { items: {} }, it = all.items[idOf(r)];
    if (it && it.depth >= depth && (it.eng === 'full' || wanted() === 'lite')) {   // already done at least this well
      open(idOf(r)); return; }
    show(r);
    analyse(depth);
  }
  function fromPgn() {
    const text = $('rvPgn').value.trim();
    if (!text) { status('Paste a game first: the PGN text from Lichess or Chess.com.', 0); return; }
    const p = parsePgn(text), h = p.headers, user = store.get('user', {}) || {};
    const mine = [user.li, user.cc].filter(Boolean).map((x) => x.toLowerCase());
    const me = mine.includes((h.Black || '').toLowerCase()) ? 'b' : 'w';
    start(p.moves, { white: h.White || 'White', black: h.Black || 'Black', whiteElo: h.WhiteElo || '', blackElo: h.BlackElo || '', result: h.Result || '',
      date: (h.UTCDate || h.Date || '').replace(/\./g, '-').replace(/-\?\?/g, ''), opening: h.Opening || '', me }, p.clocks);
  }
  function fromGame(g) {
    const user = store.get('user', {}) || {}, name = (g.src === 'Lichess' ? user.li : user.cc) || 'You', w = g.color === 'white';
    start(g.moves, { white: w ? name : g.opp, black: w ? g.opp : name, whiteElo: w ? g.myRating : g.oppRating, blackElo: w ? g.oppRating : g.myRating,
      result: g.result === 'draw' ? '1/2-1/2' : (g.result === 'win') === w ? '1-0' : '0-1', date: new Date(g.date).toISOString().slice(0, 10), opening: g.openingFull || '', me: w ? 'w' : 'b' }, g.clocks || []);
  }

  /* ----- drawing ----- */
  let drawTimer = null;
  function draw(soon) {
    if (soon) { if (!drawTimer) drawTimer = setTimeout(() => { drawTimer = null; draw(); }, 250); return; }
    if (!R) return;
    const r = R, i = r.ply - 1, mv = i >= 0 ? r.played[i] : null, c = i >= 0 ? r.cls[i] : null, ev = r.ev[r.ply];
    // board, badge and arrow
    const bestUci = i >= 0 && r.info[i] && r.info[i].lines[0] ? r.info[i].lines[0].pv[0] : null;
    $('rvBoard').innerHTML = boardHtml(r.fens[r.ply], r.flip, null, null, mv ? [mv.from, mv.to] : null, null);
    if (mv && c) { const sq = $('rvBoard').querySelector('[data-sq="' + mv.to + '"]'); if (sq) sq.insertAdjacentHTML('beforeend', '<span class="rv-badge rv-k k-' + c.kind + '">' + KINDS[c.kind].sym + '</span>'); }
    const xy = (sq) => { const f = 'abcdefgh'.indexOf(sq[0]), rk = +sq[1] - 1; return [(r.flip ? 7 - f : f) * 10 + 5, (r.flip ? rk : 7 - rk) * 10 + 5]; };
    let arrows = '';
    if (r.arrow && c && !c.isBest && bestUci && c.kind !== 'book') {
      const [x1, y1] = xy(bestUci.slice(0, 2)), [x2, y2] = xy(bestUci.slice(2, 4)), d = Math.hypot(x2 - x1, y2 - y1) || 1;
      arrows = '<line x1="' + x1 + '" y1="' + y1 + '" x2="' + (x2 - (x2 - x1) / d * 3.2) + '" y2="' + (y2 - (y2 - y1) / d * 3.2) + '" marker-end="url(#rvHead)"/>';
    }
    $('rvArrows').innerHTML = '<defs><marker id="rvHead" viewBox="0 0 10 10" refX="5" refY="5" markerWidth="3.2" markerHeight="3.2" orient="auto"><path d="M0,0 L10,5 L0,10 z"/></marker></defs>' + arrows;
    // evaluation bar: White's share from the bottom (or the top when the board is turned)
    const w = ev ? winOf(ev, 'w') : 50;
    $('rvEval').style.setProperty('--w', w + '%');
    $('rvEval').classList.toggle('flip', r.flip);
    $('rvEvalText').textContent = ev ? fmt(ev) : '';
    $('rvEvalText').className = w >= 50 ? 'w' : 'b';
    // players and clocks
    const lastClock = (side) => { for (let k = r.ply - 1; k >= 0; k--) if (r.played[k].color === side && r.clocks[k] != null) return clock(r.clocks[k]); return ''; };
    const player = (side) => '<b>' + esc(side === 'w' ? r.meta.white : r.meta.black) + '</b>' + ((side === 'w' ? r.meta.whiteElo : r.meta.blackElo) ? ' <span class="note">(' + esc(side === 'w' ? r.meta.whiteElo : r.meta.blackElo) + ')</span>' : '') +
      '<span class="rv-clock">' + lastClock(side) + '</span>';
    $('rvTop').innerHTML = player(r.flip ? 'w' : 'b');
    $('rvBottom').innerHTML = player(r.flip ? 'b' : 'w');
    drawCoach(); drawGraph(); drawSummary(); drawMoves();
    $('rvDeepBox').hidden = !r.done;
  }

  function drawCoach() {
    const r = R, i = r.ply - 1, el = $('rvCoach');
    if (i < 0) {
      el.innerHTML = '<h3>' + esc(r.opening || 'Start of the game') + '</h3><p class="sub" style="margin:0">' + (r.done ? 'Step through with the arrows, or tap a move, a point on the graph or a number in the table.' : 'Stockfish is checking each move. You can step through while it works.') + '</p>';
      return;
    }
    const mv = r.played[i], c = r.cls[i], name = moveNo(i) + ' ' + mv.san;
    if (!c) { el.innerHTML = '<h3>' + esc(name) + '</h3><p class="sub" style="margin:0">Not checked yet…</p>'; return; }
    const k = KINDS[c.kind], best = r.info[i].lines[0], bestSan = best ? sanLine(r.fens[i], best.pv, 1).replace(/^\d+(\.|…) /, '') : '';
    const pts = Math.round(c.loss);
    let say;
    if (c.kind === 'brilliant') say = 'A piece is offered, and it is ' + (c.isBest ? 'the engine\'s top move' : 'as good as the engine\'s top move') + '.';
    else if (c.kind === 'great') say = 'The only move that works: the next best would have cost about ' + Math.round(c.wb - c.second) + ' points of winning chances.';
    else if (c.kind === 'best') say = c.isBest ? 'The engine\'s top move.' : 'As good as the engine\'s top move, ' + bestSan + '.';
    else if (c.kind === 'book') say = 'A known opening move' + (r.opening ? ': ' + r.opening : '') + '.';
    else if (c.kind === 'forced') say = 'There was nothing else to play.';
    else if (c.kind === 'excellent' || c.kind === 'good') say = 'Fine. The engine slightly prefers ' + bestSan + '.';
    else if (c.kind === 'miss') say = c.hadMate && pts <= 10 ? 'There was a forced mate, starting with ' + bestSan + '.' : 'The other side had just gone wrong, and ' + bestSan + ' would have punished it. This let about ' + pts + ' points of winning chances go.';
    else say = bestSan + ' was better. This cost about ' + pts + ' points of winning chances' + (r.ev[i + 1].mate != null && ((mv.color === 'w') === (r.ev[i + 1].mate < 0)) ? ', and it allows mate in ' + Math.abs(r.ev[i + 1].mate) : '') + '.';
    const line = best && !c.isBest && c.kind !== 'book' ? '<p class="rv-line"><b>Better:</b> ' + esc(sanLine(r.fens[i], best.pv, 8)) + ' <span class="note">(' + fmt(best) + ')</span></p>' : '';
    const follow = r.info[i + 1] && r.info[i + 1].lines[0] && (c.isBest || c.kind === 'book') ? '<p class="rv-line"><b>Then:</b> ' + esc(sanLine(r.fens[i + 1], r.info[i + 1].lines[0].pv, 6)) + '</p>' : '';
    el.innerHTML = '<div class="rv-head">' + badge(c.kind, true) + '<div><b>' + esc(name) + '</b> is ' + k.text + '<span class="note" style="display:block;margin:0">' + fmt(r.ev[i]) + ' → ' + fmt(r.ev[i + 1]) +
      ' · winning chances ' + Math.round(c.wb) + '% → ' + Math.round(c.wa) + '%</span></div></div><p style="margin:8px 0 0">' + esc(say) + '</p>' + line + follow;
  }

  function drawSummary() {
    const r = R, counts = { w: {}, b: {} };
    r.cls.forEach((c, i) => { if (c) counts[r.played[i].color][c.kind] = (counts[r.played[i].color][c.kind] || 0) + 1; });
    const acc = r.done && r.ev.every(Boolean) ? accuracy(r.ev) : null;
    const cell = (side, k) => (counts[side][k] ? '<button type="button" class="rv-count" data-next="' + side + k + '">' + counts[side][k] + '</button>' : '<span class="note">0</span>');
    $('rvSummary').innerHTML = '<table class="rv-sum"><tr><th></th><th class="num">' + esc(r.meta.white) + '</th><th class="num">' + esc(r.meta.black) + '</th></tr>' +
      '<tr class="acc"><td>Accuracy</td><td class="num">' + (acc && acc.w != null ? acc.w.toFixed(1) + '%' : '…') + '</td><td class="num">' + (acc && acc.b != null ? acc.b.toFixed(1) + '%' : '…') + '</td></tr>' +
      ORDER.filter((k) => counts.w[k] || counts.b[k] || !['forced', 'book', 'brilliant', 'great', 'miss'].includes(k)).map((k) => '<tr><td>' + badge(k) + ' ' + KINDS[k].label + '</td><td class="num">' + cell('w', k) + '</td><td class="num">' + cell('b', k) + '</td></tr>').join('') + '</table>' +
      '<p class="note">Tap a number to step through those moves. ' + (r.depth ? 'Stockfish' + (r.eng === 'full' ? ', full engine' : '') + ', depth ' + r.depth + '.' : '') + '</p>';
  }

  function drawMoves() {
    const r = R;
    let h = '';
    for (let i = 0; i < r.played.length; i += 2) {
      const cellOf = (k) => (k < r.played.length ? '<td><button type="button" class="rv-mv' + (k + 1 === r.ply ? ' on' : '') + '" data-ply="' + (k + 1) + '">' + esc(r.played[k].san) +
        (r.cls[k] && !['best', 'excellent', 'good', 'book', 'forced'].includes(r.cls[k].kind) ? badge(r.cls[k].kind) : '') + '</button></td>' : '<td></td>');
      h += '<tr><td class="note">' + (i / 2 + 1) + '.</td>' + cellOf(i) + cellOf(i + 1) + '</tr>';
    }
    $('rvMoves').innerHTML = '<table>' + h + '</table>';
    const on = $('rvMoves').querySelector('.on');
    if (on) { const box = $('rvMoves'), top = on.offsetTop - box.offsetTop; if (top < box.scrollTop + 30 || top > box.scrollTop + box.clientHeight - 50) box.scrollTop = top - box.clientHeight / 2; }
  }

  // White's winning chances after each move: one line, a marker on each key moment, a cursor on the current move
  function drawGraph() {
    const r = R, el = $('rvGraph'), W = Math.max(280, el.clientWidth || 600), H = 120, n = r.fens.length - 1;
    const x = (p) => 6 + (W - 12) * p / Math.max(1, n), y = (w) => 6 + (H - 12) * (1 - w / 100);
    let pts = '', last = 0;
    for (let p = 0; p <= n && r.ev[p]; p++) { pts += (p ? ' L' : 'M') + x(p).toFixed(1) + ',' + y(winOf(r.ev[p], 'w')).toFixed(1); last = p; }
    let marks = '';
    r.cls.forEach((c, i) => { if (c && KEY[c.kind] != null && c.kind !== 'inaccuracy') marks += '<circle class="k-' + c.kind + '" cx="' + x(i + 1).toFixed(1) + '" cy="' + y(winOf(r.ev[i + 1], 'w')).toFixed(1) + '" r="4.5"/>'; });
    el.innerHTML = '<svg viewBox="0 0 ' + W + ' ' + H + '" width="' + W + '" height="' + H + '" role="img" aria-label="White\'s winning chances after each move">' +
      '<rect class="bk" x="6" y="6" width="' + (W - 12) + '" height="' + (H - 12) + '" rx="4"/>' +
      (pts ? '<path class="wh" d="' + pts + ' L' + x(last).toFixed(1) + ',' + (H - 6) + ' L6,' + (H - 6) + ' Z"/><path class="ln" d="' + pts + '"/>' : '') +
      '<line class="mid" x1="6" x2="' + (W - 6) + '" y1="' + y(50) + '" y2="' + y(50) + '"/>' + marks +
      '<line class="cur" x1="' + x(r.ply) + '" x2="' + x(r.ply) + '" y1="4" y2="' + (H - 4) + '"/><line class="hov" id="rvHov" y1="4" y2="' + (H - 4) + '" hidden/></svg><div class="rv-tip" id="rvTip" hidden></div>';
    el._x = (px) => Math.max(0, Math.min(n, Math.round((px - 6) / Math.max(1, W - 12) * n)));
    el._at = x;
  }
  function hover(e) {
    const el = $('rvGraph'), r = R;
    if (!r || !el._x) return;
    const box = el.getBoundingClientRect(), p = el._x(e.clientX - box.left), hov = $('rvHov'), tip = $('rvTip');
    if (!hov || !r.ev[p]) return;
    hov.removeAttribute('hidden'); hov.setAttribute('x1', el._at(p)); hov.setAttribute('x2', el._at(p));
    const c = p ? r.cls[p - 1] : null;
    tip.hidden = false;
    tip.innerHTML = (p ? '<b>' + esc(moveNo(p - 1) + ' ' + r.played[p - 1].san) + '</b>' : '<b>Start</b>') + ' ' + fmt(r.ev[p]) + (c ? '<br>' + badge(c.kind) + ' ' + KINDS[c.kind].label : '');
    tip.style.left = Math.max(0, Math.min(box.width - 130, el._at(p) - 60)) + 'px';
    return p;
  }

  function go(p) {
    if (!R) return;
    stopDeep();
    R.ply = Math.max(0, Math.min(R.fens.length - 1, p));
    draw();
  }

  /* ----- a deeper look at the position on the board ----- */
  function stopDeep() {
    if (deep) { deep = null; if (engine) engine.stop(); }
    if ($('rvDeepGo')) { $('rvDeepGo').textContent = 'Look deeper at this position'; }
  }
  async function lookDeeper() {
    if (deep) { stopDeep(); return; }
    const r = R, fen = r.fens[r.ply], mine = deep = {};
    if (endEval(fen)) { $('rvDeep').innerHTML = '<p class="note">The game is over in this position.</p>'; deep = null; return; }
    $('rvDeepGo').textContent = 'Stop';
    const eng = await getEngine();
    if (deep !== mine) return;
    const showLines = (lines, d) => {
      if (deep !== mine) return;
      $('rvDeep').innerHTML = '<p class="note" style="margin:0 0 6px">Depth ' + d + ', the three best moves</p>' + lines.map((l) => '<p class="rv-line"><b class="rv-ev">' + fmt(l) + '</b> ' + esc(sanLine(fen, l.pv, 10)) + '</p>').join('');
    };
    await eng.analyse(fen, { depth: 30, multipv: 3, onInfo: (lines, d) => { if (d >= 8) showLines(lines, d); } });
    if (deep === mine) { deep = null; $('rvDeepGo').textContent = 'Look deeper at this position'; }
  }

  /* ----- which engine ----- */
  let loading = null;
  async function engineBox(message) {
    const kind = wanted(), stored = await haveFull();
    $('rvEngine').value = kind;
    $('rvEngineBox').hidden = kind === 'lite' && !stored && !message;
    $('rvEngineGet').hidden = kind !== 'full' || stored;
    $('rvEngineGet').textContent = loading ? 'Cancel' : 'Download 99 MB';
    $('rvEngineDrop').hidden = !stored || !!loading;
    if (!loading || message) $('rvEngineText').textContent = message || (stored ? 'The full engine is stored on this device (99 MB).' : 'The full engine is a one-time 99 MB download, kept on this device. Best on Wi-Fi.');
  }
  $('rvEngine').onchange = () => { store.set('engine', $('rvEngine').value); engineBox(); };
  $('rvEngineGet').onclick = async () => {
    if (loading) { loading.abort(); return; }
    const mine = loading = new AbortController();
    let said = '';
    engineBox('Downloading… 0%');
    try {
      await downloadFull((x) => { $('rvEngineText').textContent = x < 1 ? 'Downloading… ' + Math.floor(x * 100) + '%' : 'Checking the file…'; }, mine.signal);
    } catch (e) { said = mine.signal.aborted ? 'Download cancelled.' : e instanceof TypeError ? 'The download was interrupted. Check the connection and try again.' : e.message; }
    loading = null;
    engineBox(said);
  };
  $('rvEngineDrop').onclick = async () => {
    await removeFull();
    store.set('engine', 'lite');
    engineBox('Removed. The standard engine will be used.');
  };
  engineBox();
  $('rvStop').onclick = stopReview;
  document.addEventListener('visibilitychange', () => { if (!document.hidden && R && !R.done && !$('rvStop').hidden) { awake = null; stayAwake(true); } });

  /* ----- wiring ----- */
  $('rvGo').onclick = fromPgn;
  $('rvPick').onchange = () => { const g = api.games()[+$('rvPick').value]; if (g) { $('rvPick').value = ''; fromGame(g); } };
  $('rvAgain').onclick = () => { $('rvSetup').classList.remove('folded'); $('rvPgn').focus(); };
  $('rvRecent').onclick = (e) => { const b = e.target.closest('[data-open]'); if (b) open(b.getAttribute('data-open')); };
  $('rvCtl').onclick = (e) => {
    const b = e.target.closest('[data-act]');
    if (!b || !R) return;
    const a = b.getAttribute('data-act');
    if (a === 'first') go(0); else if (a === 'prev') go(R.ply - 1); else if (a === 'next') go(R.ply + 1); else if (a === 'last') go(R.fens.length - 1);
    else if (a === 'flip') { R.flip = !R.flip; draw(); }
    else if (a === 'arrow') { R.arrow = !R.arrow; b.setAttribute('aria-pressed', R.arrow); draw(); }
    else if (a === 'key') { for (let k = R.ply; k < R.played.length; k++) if (R.cls[k] && KEY[R.cls[k].kind]) { go(k + 1); return; } for (let k = 0; k < R.ply - 1; k++) if (R.cls[k] && KEY[R.cls[k].kind]) { go(k + 1); return; } }
  };
  $('rvMoves').onclick = (e) => { const b = e.target.closest('[data-ply]'); if (b) go(+b.getAttribute('data-ply')); };
  $('rvSummary').onclick = (e) => {
    const b = e.target.closest('[data-next]');
    if (!b || !R) return;
    const side = b.getAttribute('data-next')[0], kind = b.getAttribute('data-next').slice(1), n = R.played.length;
    for (let s = 0; s < n; s++) { const k = (R.ply + s) % n; if (R.played[k].color === side && R.cls[k] && R.cls[k].kind === kind) { go(k + 1); return; } }
  };
  $('rvGraph').addEventListener('mousemove', hover);
  $('rvGraph').addEventListener('mouseleave', () => { if ($('rvHov')) $('rvHov').setAttribute('hidden', ''); if ($('rvTip')) $('rvTip').hidden = true; });
  $('rvGraph').addEventListener('click', (e) => { const p = hover(e); if (p != null) go(p); });
  $('rvDeepGo').onclick = lookDeeper;
  $('rvBoard').onclick = (e) => { const box = $('rvBoard').getBoundingClientRect(); go(R.ply + (e.clientX - box.left < box.width / 2 ? -1 : 1)); };
  document.addEventListener('keydown', (e) => {
    if (!R || !root.classList.contains('on') || /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName)) return;
    const step = { ArrowLeft: R.ply - 1, ArrowRight: R.ply + 1, Home: 0, End: R.fens.length - 1 }[e.key];
    if (step != null) { e.preventDefault(); go(step); }
  });
  let resizeTimer = null;
  window.addEventListener('resize', () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(() => { if (R) drawGraph(); }, 150); });

  // the picker of loaded games, refreshed whenever the games change or the tab opens
  function fillPick() {
    const list = api.games().slice(0, 40);
    $('rvPickWrap').hidden = !list.length;
    $('rvPick').innerHTML = '<option value="">Choose one of your recent games…</option>' + list.map((g, i) => '<option value="' + i + '">' + new Date(g.date).toLocaleDateString('en-GB', { day: 'numeric', month: 'short' }) + ' · ' + g.result + ' v ' + esc(g.opp) + ' (' + (g.oppRating || '?') + ') · ' + esc(g.opening) + '</option>').join('');
  }
  recent();
  return { fillPick, shown: () => { fillPick(); if (R) drawGraph(); }, state: () => R, parsePgn };
}
