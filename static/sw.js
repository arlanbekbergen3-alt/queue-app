// Service worker of the student page (DECISIONS.md, item 55). It makes the page installable
// and, without a connection, opens the last copy of the page instead of the browser's error
// (the page itself then says that there is no connection). The API is never cached: places
// in the queue must always come from the server.
const CACHE = "queue-shell-v1";
const SHELL = ["/", "/ui.css", "/ui.js", "/icons/icon-192.png", "/icons/icon.svg"];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((key) => key !== CACHE).map((key) => caches.delete(key))))
      .then(() => self.clients.claim())
  );
});

// Network first: a fresh page always wins, the cache only covers a lost connection.
function networkFirst(request, key) {
  return fetch(request)
    .then((response) => {
      if (response.ok) {
        const copy = response.clone();
        caches.open(CACHE).then((cache) => cache.put(key, copy));
      }
      return response;
    })
    .catch(() => caches.match(key).then((cached) => cached || Response.error()));
}

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (request.mode === "navigate" && url.pathname === "/") {
    event.respondWith(networkFirst(request, "/"));
  } else if (SHELL.includes(url.pathname) && url.pathname !== "/") {
    event.respondWith(networkFirst(request, url.pathname));
  }
});
