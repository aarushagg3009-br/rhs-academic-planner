// Service worker for Academic Planner.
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

// Paths that must NEVER be cached (SEC-02)
const NO_CACHE_PATHS = [
  "/admin", "/stats", "/admin/feedback", "/admin/export", "/admin/monthly-report",
  "/track/", "/feedback",
];

function _isNoCachePath(pathname) {
  return NO_CACHE_PATHS.some(p => pathname === p || pathname.startsWith(p));
}

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // Never cache admin, analytics, or sensitive paths
  if (_isNoCachePath(url.pathname)) return;

  // The main page (not admin): network first, cached copy if offline.
  if (req.mode === "navigate" && url.pathname === "/") {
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
