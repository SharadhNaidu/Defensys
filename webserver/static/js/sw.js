const CACHE = "defensys-shell-v1";
const SHELL = [
  "/static/css/main.css",
  "/static/js/dashboard.js",
  "/static/js/capture.js",
  "/static/icons/icon.svg",
  "/static/manifest.webmanifest",
];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;

  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // Bypass entirely: live data, streams, mutations, auth
  const bypass = [
    "/api/",
    "/video/",
    "/uploads/",
    "/gate/",
    "/login",
    "/logout",
  ];
  if (bypass.some((p) => url.pathname.startsWith(p))) return;

  // Cache-first for static shell
  if (url.pathname.startsWith("/static/")) {
    event.respondWith(
      caches.match(req).then((hit) => hit || fetch(req).then((res) => {
        const clone = res.clone();
        caches.open(CACHE).then((c) => c.put(req, clone));
        return res;
      }).catch(() => hit))
    );
    return;
  }

  // Network-first for the dashboard HTML — fall back to cached shell offline
  if (url.pathname === "/" || url.pathname === "/profiles") {
    event.respondWith(
      fetch(req).then((res) => {
        const clone = res.clone();
        caches.open(CACHE).then((c) => c.put(req, clone));
        return res;
      }).catch(() => caches.match(req))
    );
  }
});
