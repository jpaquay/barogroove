// BAROGROOVE Progressive Web App Service Worker
// Enables Chrome Desktop & Mobile "Install App" / "Save as Chrome App" prompt
// and provides resilient network-first navigation with offline fallback.

const CACHE_PREFIX = 'barogroove-pwa-';
const CACHE_NAME = CACHE_PREFIX + 'v8';
const MAX_ENTRIES = 120;
const PRECACHE_URLS = [
  '/',
  '/index.html',
  '/manifest.json',
  '/favicon.png',
  '/icons/Icon-192.png',
  '/icons/Icon-512.png'
];
const PRECACHE_SET = new Set(PRECACHE_URLS);

function pruneCache(cacheName, maxEntries) {
  return caches.open(cacheName).then((cache) =>
    cache.keys().then((keys) => {
      if (keys.length <= maxEntries) {
        return;
      }
      const overflow = keys.length - maxEntries;
      const deletions = [];
      for (let i = 0; i < keys.length && deletions.length < overflow; i += 1) {
        try {
          const pathname = new URL(keys[i].url).pathname;
          if (PRECACHE_SET.has(pathname)) {
            continue;
          }
        } catch (_) {
          // If URL parsing fails, allow eviction.
        }
        deletions.push(cache.delete(keys[i]));
      }
      return Promise.all(deletions);
    })
  );
}

self.addEventListener('install', (event) => {
  self.skipWaiting();
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => {
      return cache.addAll(PRECACHE_URLS).catch(() => {});
    })
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(
        keys.map((key) => {
          if (key !== CACHE_NAME) {
            return caches.delete(key);
          }
        })
      )
    ).then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') {
    return;
  }

  let url;
  try {
    url = new URL(req.url);
  } catch (_) {
    return;
  }

  // Never intercept cross-origin requests (e.g. Google Auth apis.google.com,
  // accounts.google.com, Firebase Auth *.firebaseapp.com, Spotify, Last.fm).
  if (url.origin !== self.location.origin) {
    return;
  }

  // Pass through backend API, MCP, and Firebase Auth helper paths directly.
  if (
    url.pathname.startsWith('/api/') ||
    url.pathname.startsWith('/mcp') ||
    url.pathname.startsWith('/__/auth/') ||
    url.pathname.startsWith('/auth/') ||
    url.pathname.startsWith('/callback')
  ) {
    return;
  }

  // Immutable CanvasKit assets: serve cache-first and never force `no-cache`.
  const isCanvaskit = url.pathname.startsWith('/canvaskit/');
  if (isCanvaskit) {
    event.respondWith(
      caches.match(req).then((cached) => {
        if (cached) {
          return cached;
        }
        return fetch(req).then((res) => {
          if (res && res.status === 200 && res.type === 'basic') {
            const copy = res.clone();
            event.waitUntil(
              caches
                .open(CACHE_NAME)
                .then((cache) => cache.put(req, copy))
                .then(() => pruneCache(CACHE_NAME, MAX_ENTRIES))
            );
          }
          return res;
        });
      })
    );
    return;
  }

  const isNavigation = req.mode === 'navigate';
  const isCodeOrDoc =
    isNavigation ||
    url.pathname.endsWith('.js') ||
    url.pathname.endsWith('.html');

  event.respondWith(
    fetch(req, isCodeOrDoc ? { cache: 'no-cache' } : undefined)
      .then((res) => {
        if (res && res.status === 200 && res.type === 'basic') {
          const copy = res.clone();
          event.waitUntil(
            caches
              .open(CACHE_NAME)
              .then((cache) => cache.put(req, copy))
              .then(() => pruneCache(CACHE_NAME, MAX_ENTRIES))
          );
        }
        return res;
      })
      .catch(() =>
        caches.match(req).then((cached) => {
          if (cached) return cached;
          // Only return SPA index.html fallback for top-level page navigations.
          // Returning text/html for a failed script or asset request triggers
          // strict MIME-type (nosniff) execution failures.
          if (isNavigation) {
            return caches.match('/index.html');
          }
          return Response.error();
        })
      )
  );
});
