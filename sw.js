// Offline support and fast opening.
// - The page itself opens straight from the copy saved on this device, then a fresh copy is fetched in the background;
//   if it has changed, the page is told so it can offer "Reload" (otherwise the new version shows next time).
// - Everything else (report.json, prices.json, icons…) tries the network first; with no signal (e.g. on the Tube) the last
//   saved copy is used. The page shows its saved copy of the news straight away while the fresh one loads.
var CACHE = 'my-news-v1';
self.addEventListener('install', function (e) { self.skipWaiting(); });
self.addEventListener('activate', function (e) { e.waitUntil(self.clients.claim()); });
function keyOf(url) {  // ignore cache-busting ?t=… and app screens (?screen=, ?app=), but keep ?date= pages apart
  url = url.split('#')[0];   // a section's link (#sec4) is the same page
  if (/[?&]date=/.test(url)) { return url.replace(/[?&]t=\d+/, ''); }
  return url.split('?')[0].replace(/\/index\.html$/, '/');   // the same page by either name (the installed app opens index.html)
}
// The page asks "is there a newer version of me?" when you come back to it and every 30 minutes (apps left open for
// days, e.g. on a Chromebook, otherwise never see updates). Same check as on opening: fetch, save, and say if it changed.
self.addEventListener('message', function (e) {
  if (!e.data || e.data.type !== 'check-page' || !e.data.url) { return; }
  var key = keyOf(e.data.url);
  e.waitUntil(fetch(key, { cache: 'no-store' }).then(function (res) {
    if (!res.ok || res.redirected) { return; }
    var keep = res.clone();
    return caches.match(key).then(function (old) {
      return Promise.all([old ? old.text() : Promise.resolve(null), res.text()]).then(function (t) {
        return caches.open(CACHE).then(function (c) { return c.put(key, keep); }).then(function () {
          if (t[0] === null || t[0] === t[1]) { return; }
          return self.clients.matchAll({ type: 'window' }).then(function (cs) {   // every open window: the others would find nothing new any more
            cs.forEach(function (c) { c.postMessage({ type: 'new-version' }); });
          });
        });
      });
    });
  }).catch(function () {}));
});
self.addEventListener('fetch', function (e) {
  var req = e.request;
  if (req.method !== 'GET' || new URL(req.url).origin !== self.location.origin) { return; }
  var key = keyOf(req.url);
  if (req.mode === 'navigate') {
    // copies are made as soon as the network answers, before anything reads the response
    // no-cache: ask the server, or the browser's own 10-minute copy could put an old page back over a new one
    var net = fetch(req, { cache: 'no-cache' }).then(function (res) { return { res: res, keep: res.clone(), cmp: res.clone() }; });
    e.respondWith(caches.match(key).then(function (hit) {
      return hit || net.then(function (n) { return n.res; }).catch(function () {
        return caches.match(self.registration.scope).then(function (h) { return h || Response.error(); });
      });
    }));
    e.waitUntil(net.then(function (n) {
      if (!n.res.ok || n.res.redirected) { return; }
      return caches.match(key).then(function (old) {
        return caches.open(CACHE).then(function (c) { return c.put(key, n.keep); }).then(function () {
          if (!old) { return; }
          return Promise.all([old.text(), n.cmp.text()]).then(function (t) {
            if (t[0] === t[1]) { return; }
            return self.clients.matchAll({ type: 'window' }).then(function (cs) {
              cs.forEach(function (c) { c.postMessage({ type: 'new-version' }); });
            });
          });
        });
      });
    }).catch(function () {}));
    return;
  }
  e.respondWith(
    fetch(req).then(function (res) {
      if (res && res.ok) { var copy = res.clone(); caches.open(CACHE).then(function (c) { c.put(key, copy); }); }
      return res;
    }).catch(function () {
      return caches.match(key).then(function (hit) { return hit || Response.error(); });
    })
  );
});
