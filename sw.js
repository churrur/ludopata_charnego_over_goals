const CACHE_ESTATICO = "chivato-over-static-v4";
const CACHE_DATOS = "chivato-over-data-v4";

const ASSETS_ESTATICOS = [
  "./",
  "./index.html",
  "./styles.css",
  "./app.js",
  "./manifest.json",
  "./icon.svg"
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE_ESTATICO)
      .then((cache) => cache.addAll(ASSETS_ESTATICOS))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  const cachesValidos = new Set([CACHE_ESTATICO, CACHE_DATOS]);
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys
            .filter((key) => !cachesValidos.has(key))
            .map((key) => caches.delete(key))
        )
      )
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  if (event.request.method !== "GET") {
    return;
  }

  const url = new URL(event.request.url);
  if (url.origin !== self.location.origin) {
    return;
  }

  // Network-first para los partidos diarios: prioriza siempre datos frescos
  if (url.pathname.endsWith("/data/partidos_hoy.json") || url.pathname.endsWith("partidos_hoy.json")) {
    event.respondWith(
      fetch(event.request, { cache: "no-store" })
        .then((respuesta) => {
          if (respuesta && respuesta.ok) {
            const copia = respuesta.clone();
            caches.open(CACHE_DATOS).then((cache) => cache.put(event.request, copia));
          }
          return respuesta;
        })
        .catch(() => caches.match(event.request))
    );
    return;
  }

  // Cache-first con refresco en segundo plano para assets estáticos
  event.respondWith(
    caches.match(event.request).then((enCache) => {
      const enRed = fetch(event.request)
        .then((respuesta) => {
          if (respuesta && respuesta.ok) {
            const copia = respuesta.clone();
            caches.open(CACHE_ESTATICO).then((cache) => cache.put(event.request, copia));
          }
          return respuesta;
        })
        .catch(() => enCache);

      return enCache || enRed;
    })
  );
});
