// Keeps the site's own files on the device, so it opens without a connection.
// Cards, pictures and answers are handled by offline.js.
const SHELL = [[SHELL]];
const CACHE = "shell-[[VERSION]]";

addEventListener("install", (e) => e.waitUntil((async () => {
  const cache = await caches.open(CACHE);
  await cache.addAll(SHELL.map((url) => new Request(url, { cache: "reload" })));
  await skipWaiting();
})()));

addEventListener("activate", (e) => e.waitUntil((async () => {
  for (const name of await caches.keys()) if (name.startsWith("shell-") && name !== CACHE) await caches.delete(name);
  await clients.claim();
})()));

// The newest page if the server answers quickly, otherwise the saved one.
async function page(request) {
  const saved = await caches.match("/", { cacheName: CACHE });
  if (!saved) return fetch(request);
  const slow = new Promise((resolve) => setTimeout(resolve, 4000));
  const res = await Promise.race([fetch(request).catch(() => null), slow]);
  return res?.ok ? res : saved;
}

addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin) return;
  if (url.pathname === "/") e.respondWith(page(e.request));
  else if (SHELL.includes(url.pathname + url.search)) {
    e.respondWith(caches.match(url.pathname + url.search, { cacheName: CACHE }).then((saved) => saved ?? fetch(e.request)));
  }
});
