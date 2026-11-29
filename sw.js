// Offline support: always try the network first; if there's no signal (e.g. on the Tube), use the last copy saved.
var CACHE = 'my-news-v1';
self.addEventListener('install', function (e) { self.skipWaiting(); });
self.addEventListener('activate', function (e) { e.waitUntil(self.clients.claim()); });
self.addEventListener('fetch', function (e) {
  var req = e.request;
  if (req.method !== 'GET' || new URL(req.url).origin !== self.location.origin) { return; }
  var key = req.url.split('?')[0];  // ignore cache-busting ?t=…, but keep ?date= pages apart
  if (/[?&]date=/.test(req.url)) { key = req.url.replace(/[?&]t=\d+/, ''); }
  e.respondWith(
    fetch(req).then(function (res) {
      if (res && res.ok) { var copy = res.clone(); caches.open(CACHE).then(function (c) { c.put(key, copy); }); }
      return res;
    }).catch(function () {
      return caches.match(key).then(function (hit) { return hit || caches.match(self.registration.scope); });
    })
  );
});
