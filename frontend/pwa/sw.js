// Service worker for RHS Academic Planner.
// Caches the app shell so the app opens instantly and shows something offline.
// API calls (anything that isn't the page or a /pwa/ asset) always go to the network.
const CACHE = "rhs-planner-v1";
const SHELL = ["/", "/pwa/manifest.webmanifest", "/pwa/icon-192.png", "/pwa/icon-512.png"];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)));
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // The page itself: network first (so updates show up), cached copy if offline.
  if (req.mode === "navigate") {
    event.respondWith(
      fetch(req)
        .then((res) => {
          const copy = res.clone();
          caches.open(CACHE).then((c) => c.put("/", copy));
          return res;
        })
        .catch(() => caches.match("/"))
    );
    return;
  }

  // Icons and manifest: cache first.
  if (url.pathname.startsWith("/pwa/")) {
    event.respondWith(caches.match(req).then((hit) => hit || fetch(req)));
  }
});
