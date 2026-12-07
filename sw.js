// Offline support and fast opening.
// - The page itself opens straight from the copy saved on this device, then a fresh copy is fetched in the background;
//   if it has changed, the page is told so it can offer "Reload" (otherwise the new version shows next time).
// - Everything else (report.json, prices.json, icons…) tries the network first; with no signal (e.g. on the Tube) the last
//   saved copy is used. The page shows its saved copy of the news straight away while the fresh one loads.
var CACHE = 'my-news-v1';
self.addEventListener('install', function (e) { self.skipWaiting(); });
self.addEventListener('activate', function (e) { e.waitUntil(self.clients.claim()); });
function keyOf(url) {  // ignore cache-busting ?t=… and app screens (?screen=, ?app=), but keep ?date= pages apart
  return /[?&]date=/.test(url) ? url.replace(/[?&]t=\d+/, '') : url.split('?')[0];
}
self.addEventListener('fetch', function (e) {
  var req = e.request;
  if (req.method !== 'GET' || new URL(req.url).origin !== self.location.origin) { return; }
  var key = keyOf(req.url);
  if (req.mode === 'navigate') {
    // copies are made as soon as the network answers, before anything reads the response
    var net = fetch(req).then(function (res) { return { res: res, keep: res.clone(), cmp: res.clone() }; });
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
