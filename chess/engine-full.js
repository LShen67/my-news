// The full-strength Stockfish: the same engine as the built-in one, with its full-size evaluation network. The 99 MB file
// is not in this repository: a device that wants it downloads it once from the engine's npm package (through unpkg.com,
// one fixed version), checks it against the official release's SHA-256, and keeps it in this browser's cache storage.
export const FULL = {
  version: '19.0.2', bytes: 99169054, sha256: '991bede2f253ebb08ff01fcc48270f4b9c8e66b12d5bd5f8d6f52eb3e3b3a740',
  url: 'https://unpkg.com/stockfish@19.0.2/bin/stockfish-19-single.wasm',
};
const CACHE = 'li-chess-engine', KEY = 'engine/stockfish-' + FULL.version + '-full.wasm';

export async function haveFull() {
  try { return !!(await (await caches.open(CACHE)).match(KEY)); } catch (e) { return false; }
}
export async function removeFull() { try { await caches.delete(CACHE); } catch (e) { /* nothing stored */ } }

export async function downloadFull(onProgress, signal) {
  if (!('caches' in window) || !window.crypto || !crypto.subtle) throw new Error('This browser can\'t store the engine (private browsing often can\'t).');
  const res = await fetch(FULL.url, { signal, cache: 'no-store', credentials: 'omit',   // no second copy, and never a damaged one again
     referrerPolicy: 'no-referrer' });
  if (!res.ok || !res.body) throw new Error('The download didn\'t start (HTTP ' + res.status + ').');
  const parts = [], reader = res.body.getReader();
  let got = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    parts.push(value);
    got += value.byteLength;
    onProgress(Math.min(1, got / FULL.bytes));
  }
  const blob = new Blob(parts, { type: 'application/wasm' });
  parts.length = 0;
  const hash = [...new Uint8Array(await crypto.subtle.digest('SHA-256', await blob.arrayBuffer()))].map((b) => b.toString(16).padStart(2, '0')).join('');
  if (hash !== FULL.sha256) throw new Error('The file that arrived isn\'t the official engine, so it wasn\'t kept.');
  try {
    if (navigator.storage && navigator.storage.persist) await navigator.storage.persist();   // ask the browser not to clear it
    await (await caches.open(CACHE)).put(KEY, new Response(blob, { headers: { 'Content-Type': 'application/wasm' } }));
  } catch (e) { throw new Error('There isn\'t enough space for it on this device.'); }
}

// Start it from the stored file. Throws if it is missing, or if this device can't run it (a phone short of memory).
export async function startFull(Engine) {
  const hit = await (await caches.open(CACHE)).match(KEY);
  if (!hit) throw new Error('not downloaded');
  const url = URL.createObjectURL(new Blob([await hit.blob()], { type: 'application/wasm' }));
  const engine = new Engine('vendor/stockfish-19-single.js#' + encodeURIComponent(url));
  try {
    await Promise.race([engine.ready, new Promise((_, no) => setTimeout(() => no(new Error('too slow to start')), 90000))]);
  } catch (e) { engine.w.terminate(); throw e; } finally { URL.revokeObjectURL(url); }
  engine.w.postMessage('setoption name Hash value 64');
  return engine;
}
