// BAROGROOVE v2 Progressive Web App Service Worker
// Content-hashed Vite assets (/assets/*) are cached cache-first;
// navigation documents and unhashed manifest/SW stay network-first;
// API, MCP, Auth, OAuth callbacks, and cross-origin URLs pass straight through.

const CACHE_PREFIX = 'barogroove-pwa-';
const CACHE_NAME = CACHE_PREFIX + 'v10';
const MAX_ENTRIES = 120;
const PRECACHE_URLS = [
  '/',
  '/index.html',
  '/manifest.json',
  '/favicon.png',
  '/icons/Icon-192.png',
  '/icons/Icon-512.png',
];
const PRECACHE_SET = new Set(PRECACHE_URLS);

function pruneCache(cacheName, maxEntries) {
  return caches.open(cacheName).then((cache) =>
    cache.keys().then((keys) => {
      if (keys.length <= maxEntries) return;
      const overflow = keys.length - maxEntries;
      const deletions = [];
      for (let i = 0; i < keys.length && deletions.length < overflow; i += 1) {
        try {
          const pathname = new URL(keys[i].url).pathname;
          if (PRECACHE_SET.has(pathname)) continue;
        } catch (_) {
          // allow eviction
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
    caches.open(CACHE_NAME).then((cache) => cache.addAll(PRECACHE_URLS).catch(() => {}))
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys.map((key) => {
            if (key !== CACHE_NAME) {
              return caches.delete(key);
            }
            return Promise.resolve();
          })
        )
      )
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;

  let url;
  try {
    url = new URL(req.url);
  } catch (_) {
    return;
  }

  if (url.origin !== self.location.origin) return;

  if (
    url.pathname.startsWith('/api/') ||
    url.pathname.startsWith('/mcp') ||
    url.pathname.startsWith('/__/auth/') ||
    url.pathname.startsWith('/auth/') ||
    url.pathname.startsWith('/callback') ||
    url.pathname.startsWith('/share/')
  ) {
    return;
  }

  // Vite content-hashed assets are immutable: serve cache-first.
  if (url.pathname.startsWith('/assets/')) {
    event.respondWith(
      caches.match(req).then((cached) => {
        if (cached) return cached;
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
  const isShellDoc = isNavigation || url.pathname === '/' || url.pathname.endsWith('.html');

  event.respondWith(
    fetch(req, isShellDoc ? { cache: 'no-cache' } : undefined)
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
          if (isNavigation) return caches.match('/index.html');
          return Response.error();
        })
      )
  );
});
