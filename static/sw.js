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

// Push notifications (DECISIONS.md, item 56): the server sends "next" and "called" for the
// entry this browser subscribed to. The payload holds no names, only the session title.
self.addEventListener("push", (event) => {
  let data = {};
  try { data = event.data ? event.data.json() : {}; } catch {}
  const called = data.kind === "called";
  event.waitUntil(
    self.registration.showNotification(data.title || "Очередь на сдачу", {
      body: data.body || "",
      tag: data.tag || "queue",
      renotify: true,
      requireInteraction: called,
      icon: "/icons/icon-192.png",
      badge: "/icons/icon-192.png",
      vibrate: called ? [300, 150, 300, 150, 600] : [200],
      data: { url: data.url || "/" },
    })
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const url = new URL((event.notification.data && event.notification.data.url) || "/", self.location.origin).href;
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((list) => {
      for (const client of list) {
        if (new URL(client.url).pathname === "/" && "focus" in client) return client.focus();
      }
      return self.clients.openWindow(url);
    })
  );
});
